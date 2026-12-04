"""Disposable §5 probe. Runs with synthetic data and a loopback listener."""

import json
import platform
import socket
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from decimal import Decimal
from fractions import Fraction
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import URLError
from urllib.request import build_opener, ProxyHandler


def connect(path):
    conn = sqlite3.connect(path, autocommit=True)
    conn.execute("PRAGMA foreign_keys = ON")
    assert conn.execute("PRAGMA foreign_keys").fetchone() == (1,)
    return conn


def sqlite_probe(path):
    with closing(connect(path)) as writer, closing(connect(path)) as reader:
        assert writer.execute("PRAGMA journal_mode = WAL").fetchone() == ("wal",)
        writer.execute("CREATE TABLE parent (id TEXT PRIMARY KEY NOT NULL)")
        writer.execute(
            "CREATE TABLE fact (id TEXT PRIMARY KEY NOT NULL, "
            "parent_id TEXT NOT NULL REFERENCES parent(id), price TEXT NOT NULL)"
        )
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("INSERT INTO parent VALUES ('synthetic')")
        writer.execute("INSERT INTO fact VALUES ('rolled-back', 'synthetic', '1')")
        try:
            writer.execute("INSERT INTO fact VALUES ('orphan', 'missing', '2')")
        except sqlite3.IntegrityError as exc:
            assert exc.sqlite_errorname == "SQLITE_CONSTRAINT_FOREIGNKEY"
            writer.execute("ROLLBACK")
        else:
            raise AssertionError("foreign key accepted an orphan")
        assert reader.execute("SELECT id FROM parent").fetchall() == []
        assert reader.execute("SELECT id FROM fact").fetchall() == []
        writer.execute("INSERT INTO parent VALUES ('synthetic')")
        reader.execute("BEGIN")
        assert reader.execute("SELECT id FROM parent").fetchall() == [("synthetic",)]
        price = "9007199254740993.000100"
        payload = json.dumps({"price": price})
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("INSERT INTO fact VALUES ('persisted', 'synthetic', ?)",
                       (json.loads(payload)["price"],))
        writer.execute("COMMIT")
        assert reader.execute("SELECT price FROM fact").fetchall() == []
        reader.execute("COMMIT")
        assert reader.execute("SELECT typeof(price), price FROM fact").fetchone() == ("text", price)
        assert Fraction(Decimal(price)) == Fraction(90071992547409930001, 10000)
    print("FK per connection, multi-write rollback, concurrent WAL reader snapshot, exact JSON/TEXT: OK")


def http_probe(directory):
    app = directory / "probe_app.py"
    app.write_text(
        """from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict
from pathlib import Path
import sqlite3

app = FastAPI(docs_url=None, redoc_url=None)

class Price(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    price: str

@app.post("/echo")
def echo(item: Price) -> Price:
    return item

@app.get("/fact")
def fact() -> Price:
    conn = sqlite3.connect(Path(__file__).with_name("probe.sqlite").as_uri() + "?mode=ro", uri=True)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        return Price(price=conn.execute("SELECT price FROM fact").fetchone()[0])
    finally:
        conn.close()
""",
        encoding="utf-8",
    )
    subprocess.run(
        [sys.executable, "-c",
         "from fastapi.testclient import TestClient; from probe_app import app\n"
         "with TestClient(app) as c:\n"
         " assert c.post('/echo', json={'price':1}).status_code == 422\n"
         " assert c.post('/echo', json={'price':'0001.20'}).json() == {'price':'0001.20'}"],
        cwd=directory, check=True,
    )
    # Pass a bound loopback socket to the child to avoid a port allocation race.
    opener = build_opener(ProxyHandler({}))
    for _ in range(2):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            base = f"http://127.0.0.1:{listener.getsockname()[1]}"
            with subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "probe_app:app",
                 "--fd", str(listener.fileno()), "--no-access-log", "--log-level", "warning"],
                pass_fds=(listener.fileno(),), cwd=directory,
            ) as process:
                try:
                    deadline = time.monotonic() + 10
                    while True:
                        try:
                            with opener.open(base + "/openapi.json", timeout=0.25) as response:
                                assert "/fact" in json.load(response)["paths"]
                            break
                        except (URLError, TimeoutError):
                            if process.poll() is not None or time.monotonic() >= deadline:
                                raise
                            time.sleep(0.05)
                    with opener.open(base + "/fact", timeout=2) as response:
                        assert json.load(response) == {"price": "9007199254740993.000100"}
                finally:
                    process.terminate()
                    process.wait(timeout=10)
    print("Strict FastAPI/Pydantic + TestClient, local HTTP/OpenAPI, new process + persisted SQLite: OK")


if __name__ == "__main__":
    print(f"Python {platform.python_version()}, SQLite {sqlite3.sqlite_version}", flush=True)
    for dependency in ("fastapi", "pydantic", "uvicorn", "httpx", "pytest"):
        print(f"{dependency} {version(dependency)}", flush=True)
    with TemporaryDirectory(prefix="rss-prerequisites-") as directory:
        sqlite_probe(Path(directory) / "probe.sqlite")
        http_probe(Path(directory))
