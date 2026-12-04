"""Verify migration of a schema-6 database created by the accepted I4 server."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from rss.storage import SCHEMA_VERSION
from scripts.check_i1 import serve
from scripts.check_i2 import migrate
from scripts.check_i4 import original_tables
from tests.scenario_i5 import assert_alias_dismissals, register_alias_evidence


def check_i4_upgrade(checkout):
    with TemporaryDirectory(prefix="rss-i5-upgrade-") as directory:
        data_dir = Path(directory)
        database = data_dir / "rss.sqlite3"
        migrate(data_dir, checkout=checkout)
        with serve(data_dir, checkout=checkout) as client:
            world, evidence_ids = register_alias_evidence(client, database, legacy=True)
        old_rows = original_tables(database, 6)
        migrate(data_dir)
        [backup] = data_dir.glob("*.backup")
        assert backup.stat().st_mode & 0o777 == 0o600
        assert original_tables(backup, 6) == old_rows
        migrated_rows = original_tables(database, SCHEMA_VERSION, old_rows)
        for table, rows in old_rows.items():
            if table in ("search_evidence_dismissal", "candidate_link_dismissal"):
                assert set(rows).issubset(migrated_rows[table]), table
            else:
                assert migrated_rows[table] == rows, table
        with serve(data_dir) as client:
            world.client = client
            assert_alias_dismissals(world, evidence_ids)
    print(f"I4 → I5: schema 6 → {SCHEMA_VERSION}, revision {world.revision}, unchanged original facts and mode-0600 backup")
    print("Old alias search/candidate evidence remains in history, including a search submitted after alias retirement")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--i4-checkout", type=Path, required=True, help="Checkout or archive of the accepted I4 source")
    check_i4_upgrade(parser.parse_args().i4_checkout.resolve())
