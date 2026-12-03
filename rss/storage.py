from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

SCHEMA_VERSION = 1
DATABASE_NAME = "rss.sqlite3"
REQUIRED_TABLES = frozenset({
    "metadata", "product", "trade_item", "catalog_change", "assortment_position",
    "external_item", "offer", "observation_event", "observation_report",
    "identity_decision", "decision_event",
})


class StorageConfigurationError(Exception):
    pass


def database_path(data_dir: Path) -> Path:
    directory = data_dir.resolve(strict=True)
    checkout = Path(__file__).resolve().parents[1]
    if (
        not directory.is_dir()
        or directory.is_relative_to(checkout)
        or any((parent / ".git").exists() for parent in (directory, *directory.parents))
    ):
        raise StorageConfigurationError("Use an existing data directory outside the Git working tree.")

    db_path = directory / DATABASE_NAME
    if db_path.is_symlink() or (db_path.exists() and not db_path.is_file()):
        raise StorageConfigurationError("The database must be a regular file in the data directory.")
    return db_path


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def connection(db_path: Path, *, initialize: bool = False):
    mode = "rwc" if initialize else "rw"
    db = sqlite3.connect(
        f"{db_path.absolute().as_uri()}?mode={mode}",
        uri=True,
        autocommit=True,
        timeout=5,
    )
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        if db.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
            raise StorageConfigurationError("SQLite foreign key enforcement is unavailable.")
        yield db
    finally:
        db.close()


@contextmanager
def transaction(db: sqlite3.Connection, *, write: bool = False):
    db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
    try:
        yield db
        db.execute("COMMIT")
    finally:
        if db.in_transaction:
            db.execute("ROLLBACK")


def schema_version(db: sqlite3.Connection) -> int:
    return db.execute("PRAGMA user_version").fetchone()[0]


def revision(db: sqlite3.Connection) -> int:
    row = db.execute("SELECT data_revision FROM metadata WHERE singleton = 1").fetchone()
    if row is None or type(row[0]) is not int or row[0] < 0:
        raise StorageConfigurationError("The database revision is missing or invalid.")
    return row[0]


def advance_revision(db: sqlite3.Connection) -> int:
    return db.execute(
        "UPDATE metadata SET data_revision = data_revision + 1 WHERE singleton = 1"
        " RETURNING data_revision"
    ).fetchone()[0]


def migrate(db_path: Path) -> None:
    with connection(db_path, initialize=True) as db, transaction(db, write=True):
        version = schema_version(db)
        if version == 0:
            if db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone() is not None:
                raise StorageConfigurationError("The unversioned database already contains objects.")
            migration = Path(__file__).with_name("migrations") / "001_initial.sql"
            statement = ""
            for line in migration.read_text(encoding="utf-8").splitlines(keepends=True):
                statement += line
                if sqlite3.complete_statement(statement):
                    db.execute(statement)
                    statement = ""
            if statement.strip():
                raise StorageConfigurationError("The migration is incomplete.")
            db.execute("PRAGMA user_version = 1")
        verify_schema(db)
    with connection(db_path) as db:
        if db.execute("PRAGMA journal_mode = WAL").fetchone()[0] != "wal":
            raise StorageConfigurationError("SQLite WAL mode is unavailable.")


def verify_schema(db: sqlite3.Connection) -> None:
    if schema_version(db) != SCHEMA_VERSION:
        raise StorageConfigurationError("Unsupported database schema version. Run the migration first.")
    tables = {row["name"] for row in db.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")}
    if not REQUIRED_TABLES.issubset(tables):
        raise StorageConfigurationError("The database schema is incomplete.")
    revision(db)
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise StorageConfigurationError("The database fails the foreign key check.")
