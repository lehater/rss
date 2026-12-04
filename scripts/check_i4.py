"""Verify V09, V11 and V12 through local HTTP, including an optional accepted-I3 migration."""

import argparse
from contextlib import closing
from copy import deepcopy
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from rss.storage import SCHEMA_VERSION
from scripts.check_i1 import serve
from scripts.check_i2 import migrate
from tests.scenario_i1 import known
from tests.scenario_i3 import run_scenario
from tests.scenario_i4 import check_row, check_v12, dispute_and_correct_a09, history, merge_a09, position_result


def check_corrections():
    with TemporaryDirectory(prefix="rss-i4-") as directory:
        data_dir = Path(directory)
        migrate(data_dir)
        with serve(data_dir) as client:
            world, baseline = run_scenario(client)
            a05_offer = world.offers["A05"]
            a05_path = "/observations?event_id=" + a05_offer["events"][0]["event_id"]
            original_fact = world.read(a05_path)
            world.confirm("A05")
            late = position_result(world, "A05")
            check_row(late, 11, 10, 1)
            assert late["significant"]
            assert late["offer_assessments"][0]["identity_decision_ids"] == [a05_offer["decision_id"]]
            assert world.read(a05_path) == original_fact
            decision = merge_a09(world, data_dir / "rss.sqlite3")
            dispute_and_correct_a09(world, decision)
            check_v12(world)
            expected = world.evaluate()
            corrected_ids = {world.positions[label]["position_id"] for label in ("A05", "A09")}
            for before, after in zip(baseline["positions"], expected["positions"], strict=True):
                assert before["position_id"] == after["position_id"]
                if after["position_id"] not in corrected_ids:
                    assert after == before
            a09 = world.positions["A09"]["position_id"]
            expected_history = history(world, "position", a09)
            a09_event = world.offers["A09"]["events"][0]["event_id"]
            expected_event_history = history(world, "event", a09_event)
        with serve(data_dir) as client:
            world.client = client
            assert world.evaluate() == expected
            assert history(world, "position", a09) == expected_history
            assert history(world, "event", a09_event) == expected_event_history
            median = deepcopy(world.payload)
            median["aggregate"] = known("median")
            a01 = world.evaluate(median)["positions"][0]
            check_row(a01, 12, 20, 4)
            assert a01["significant"]
    print("V04 HTTP: A05 late confirmation = 11/+10%, original observation remains unchanged")
    print("V09 HTTP: A09 11/+10% → disputed → 12/+20%, one vote; rollback and stale revision verified")
    print(f"V11 HTTP: ten positions and history identical after restart at revision {world.revision}; A01 median = 12/+20%")
    print("V12 HTTP: marker absent from 422/409/500 responses and server output; OpenAPI and Swagger UI local, ReDoc disabled")


def original_tables(path, version, names=None):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == version
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        if names is None:
            names = [name for (name,) in db.execute(
                "SELECT name FROM sqlite_schema WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )]
        # Table names come only from the accepted archived synthetic database.
        return {name: db.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall() for name in names}


def original_response(value):
    if isinstance(value, dict):
        return {key: original_response(item) for key, item in value.items() if key != "duplicate_of" or item is not None}
    if isinstance(value, list):
        return [original_response(item) for item in value]
    return value


def check_upgrade(i3_checkout):
    with TemporaryDirectory(prefix="rss-i4-upgrade-") as directory:
        data_dir = Path(directory)
        database = data_dir / "rss.sqlite3"
        migrate(data_dir, checkout=i3_checkout)
        with serve(data_dir, checkout=i3_checkout) as client:
            world, expected = run_scenario(client)
        old_rows = original_tables(database, 4)
        migrate(data_dir)
        [backup] = data_dir.glob("*.backup")
        assert backup.stat().st_mode & 0o777 == 0o600
        assert original_tables(backup, 4) == old_rows
        assert original_tables(database, SCHEMA_VERSION, old_rows) == old_rows
        with serve(data_dir) as client:
            world.client = client
            assert original_response(world.evaluate()) == expected

    print(f"I3 → I4: schema 4 → {SCHEMA_VERSION}, revision {world.revision}, mode-0600 backup")
    print(f"All {len(old_rows)} original tables identical, including report payloads, decisions, references and revision")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--i3-checkout", type=Path, help="Checkout or archive of the accepted I3 source")
    args = parser.parse_args()
    check_corrections()
    if args.i3_checkout is not None:
        check_upgrade(args.i3_checkout.resolve())
