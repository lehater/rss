"""Verify the canonical V01 baseline against a real loopback HTTP server."""

import argparse
import sqlite3
from contextlib import closing
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

from rss.storage import SCHEMA_VERSION
from scripts.check_i1 import serve
from scripts.check_i2 import migrate, stored_ids_and_payloads
from tests.scenario_i2 import BEFORE_CHANGE, CHANGE, cost, standalone_and_change
from tests.scenario_i3 import LABELS, number_or_none, run_scenario


def check_baseline():
    with TemporaryDirectory(prefix="rss-i3-") as directory:
        data_dir = Path(directory)
        migrate(data_dir)
        with serve(data_dir) as client:
            world, result = run_scenario(client)
        with serve(data_dir) as client:
            world.client = client
            assert world.evaluate() == result

    print(f"V01 HTTP baseline at {result['evaluation_at']}, revision {world.revision}, unchanged after restart")
    print("Position | Own cost | Reference | Delta (%) | Significant | Offers | Reasons")
    for label, row in zip(LABELS, result["positions"], strict=True):
        bases = [row, row["own_basis"], *row["offer_assessments"]]
        reasons = ", ".join(sorted({reason["code"] for basis in bases for reason in basis["reasons"]}))
        fields = (
            label, *(number_or_none(row[key]) for key in ("own_cost", "reference", "delta_pct")),
            row["significant"], row["eligible_offer_count"], reasons,
        )
        print(" | ".join("—" if field is None or field == "" else str(field) for field in fields))
    print("A09 covers the initial recognised TI. Duplicate discovery and V09 correction remain in I4.")


def identity_rows(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return (
            db.execute("SELECT * FROM identity_decision ORDER BY id").fetchall(),
            db.execute("SELECT * FROM scoped_identity_decision ORDER BY id").fetchall(),
            db.execute("SELECT * FROM identity_decision_mask ORDER BY new_id, old_id, legacy_id, mask").fetchall(),
            db.execute("SELECT * FROM external_identity_report ORDER BY id").fetchall(),
            db.execute("SELECT * FROM external_identity_resolution ORDER BY id").fetchall(),
            db.execute("SELECT * FROM external_report_dismissal ORDER BY resolution_id, report_id, mask").fetchall(),
        )


def comparison_results(world):
    before_change = world.compare(moment=BEFORE_CHANGE)
    at_change = world.compare(moment=CHANGE)
    current = world.compare()
    cost(before_change, 13, 4)
    cost(at_change, Fraction(44, 3), 3)
    cost(current, Fraction(44, 3), 3)
    fields = ("own_cost", "reference", "delta_pct", "significant", "eligible_offer_count", "status")
    return [
        (
            {field: row[field] for field in fields},
            {basis["offer_id"]: basis["identity_decision_ids"] for basis in row["offer_assessments"]},
        )
        for row in (before_change, at_change, current)
    ]


def check_i2_compatibility(i2_checkout):
    with TemporaryDirectory(prefix="rss-i2-compatibility-") as directory:
        data_dir = Path(directory)
        database = data_dir / "rss.sqlite3"
        migrate(data_dir, checkout=i2_checkout)
        with serve(data_dir, checkout=i2_checkout) as client:
            world, _, _ = standalone_and_change(client)
            expected = comparison_results(world)
        observations = stored_ids_and_payloads(database, 4)
        decisions = identity_rows(database)
        assert observations and decisions[1]

        migrate(data_dir)
        backups = list(data_dir.glob("*.backup"))
        if SCHEMA_VERSION == 4:
            assert not backups, "I3 uses the same schema version as I2"
        else:
            [backup] = backups
            assert backup.stat().st_mode & 0o777 == 0o600
            assert stored_ids_and_payloads(backup, 4) == observations
            assert identity_rows(backup) == decisions
        assert stored_ids_and_payloads(database, SCHEMA_VERSION) == observations
        assert identity_rows(database) == decisions
        with serve(data_dir) as client:
            world.client = client
            assert comparison_results(world) == expected

    print(f"I2 compatibility: schema 4 → {SCHEMA_VERSION}, revision {world.revision}, raw observations and decisions preserved")
    print("I2 replay: R = 13 before c, R = 44/3 at and after c")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--i2-checkout", type=Path, help="Checkout or archive of the accepted I2 source")
    args = parser.parse_args()
    check_baseline()
    if args.i2_checkout is not None:
        check_i2_compatibility(args.i2_checkout.resolve())
