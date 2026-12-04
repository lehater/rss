"""Verify I2 on a real HTTP server, optionally upgrading an actual I1 database."""

import argparse
import sqlite3
import subprocess
import sys
from contextlib import closing
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

from rss.storage import SCHEMA_VERSION
from scripts.check_i1 import serve
from tests.scenario_i1 import evaluate, run_scenario
from tests.scenario_i2 import BEFORE_CHANGE, CHANGE, cost, standalone_and_change


def migrate(data_dir, *, checkout=None):
    subprocess.run([sys.executable, "-m", "rss", "migrate", "--data-dir", str(data_dir)],
                   cwd=checkout, check=True)


def check_i2():
    with TemporaryDirectory(prefix="rss-i2-") as directory:
        data_dir = Path(directory)
        migrate(data_dir)
        assert not list(data_dir.glob("*.backup"))
        with serve(data_dir) as client:
            world, _, _ = standalone_and_change(client)
            revision = world.revision
            result = world.compare()
        migrate(data_dir)
        with serve(data_dir) as client:
            world.client = client
            assert world.revision == revision and world.compare() == result
            cost(world.compare(moment=BEFORE_CHANGE), 13, 4)
            cost(world.compare(moment=CHANGE), Fraction(44, 3), 3)
    print("I2 real HTTP: standalone conflict and correction; R before c = 13, at c = 44/3; restart identical")


def stored_ids_and_payloads(path, version):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == version
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        return db.execute(
            "SELECT observation_report.id, observation_event.id, observation_report.payload "
            "FROM observation_report JOIN observation_event ON observation_event.id = observation_report.event_id "
            "ORDER BY observation_report.id"
        ).fetchall()


def check_upgrade(i1_checkout):
    with TemporaryDirectory(prefix="rss-i1-upgrade-") as directory:
        data_dir = Path(directory)
        migrate(data_dir, checkout=i1_checkout)
        with serve(data_dir, checkout=i1_checkout) as client:
            revision, payload, expected = run_scenario(client)
        old_rows = stored_ids_and_payloads(data_dir / "rss.sqlite3", 1)
        migrate(data_dir)
        [backup] = data_dir.glob("*.backup")
        assert backup.stat().st_mode & 0o777 == 0o600
        assert stored_ids_and_payloads(backup, 1) == old_rows
        assert stored_ids_and_payloads(data_dir / "rss.sqlite3", SCHEMA_VERSION) == old_rows
        with serve(data_dir) as client:
            result = evaluate(client, payload, revision)
            for field in ("own_cost", "reference", "delta_pct", "significant", "eligible_offer_count"):
                assert result[field] == expected[field], field
            [external] = result["offer_assessments"]
            assert external["identity_decision_ids"] == expected["offer_assessments"][0]["identity_decision_ids"]
    print(f"I1 upgrade to schema {SCHEMA_VERSION}: mode-0600 backup, raw reports and IDs, revision=8, A02 result preserved")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--i1-checkout", type=Path)
    args = parser.parse_args()
    check_i2()
    if args.i1_checkout is not None:
        check_upgrade(args.i1_checkout.resolve())
