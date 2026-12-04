import argparse
from pathlib import Path
import sqlite3

import uvicorn

from .api import create_app
from .storage import StorageConfigurationError, connection, database_path, migrate, transaction, verify_schema


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m rss")
    commands = parser.add_subparsers(dest="command", required=True)
    migrate_cmd = commands.add_parser("migrate", help="Apply the database migration.")
    serve_cmd = commands.add_parser("serve", help="Run the API.")
    for command in (migrate_cmd, serve_cmd):
        command.add_argument("--data-dir", type=Path, required=True)
    serve_cmd.add_argument("--host", default="127.0.0.1", help="Listen address (default: %(default)s).")
    serve_cmd.add_argument("--port", type=int, default=8000, choices=range(1, 65536), metavar="PORT")
    args = parser.parse_args()

    try:
        db_path = database_path(args.data_dir)
        if args.command == "migrate":
            migrate(db_path)
            return
        with connection(db_path) as db, transaction(db):
            verify_schema(db)
    except StorageConfigurationError as exc:
        parser.exit(1, f"RSS: {exc}\n")
    except (OSError, sqlite3.Error):
        parser.exit(1, "RSS: Could not open or prepare the database. Check the directory and run migrate.\n")

    # Uvicorn's warning and error handlers may emit raw protocol or exception text.
    uvicorn.run(
        create_app(db_path),
        host=args.host,
        port=args.port,
        access_log=False,
        proxy_headers=False,
        log_level="critical",
    )


if __name__ == "__main__":
    main()
