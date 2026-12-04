"""Run the fixture against a real loopback server and restart the process."""

import os
import socket
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from tests.scenario_i1 import admission, assert_empty_master, evaluate, request, run_scenario


@contextmanager
def serve(data_dir, *, checkout=None):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    command = [sys.executable, "-m", "rss", "serve", "--data-dir", str(data_dir),
               "--port", str(port)]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, cwd=checkout) as process:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False,
                          timeout=2) as client:
            try:
                deadline = time.monotonic() + 10
                while True:
                    try:
                        response = client.get("/api/v1/health")
                    except httpx.TransportError:
                        if process.poll() is not None or time.monotonic() >= deadline:
                            raise
                        time.sleep(0.05)
                    else:
                        response.raise_for_status()
                        break
                yield client
            finally:
                process.terminate()
                output, _ = process.communicate(timeout=10)
                assert "RSS-SYNTHETIC-no-echo" not in output, output
                if process.returncode not in (0, -15):
                    raise RuntimeError(f"server exited with {process.returncode}\n{output}")


def check_failed_write(data_dir, client, marker):
    with closing(sqlite3.connect(data_dir / "rss.sqlite3", autocommit=True)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute(
            "CREATE TRIGGER synthetic_failure BEFORE INSERT ON trade_item "
            "BEGIN SELECT RAISE(ABORT, 'RSS-SYNTHETIC-no-echo'); END"
        )
        try:
            response = client.post(
                "/api/v1/catalog/admissions", params={"s": marker},
                json=admission(0, reference=marker),
            )
            assert response.status_code == 500, response.text
            assert set(response.json()["error"]) == {"code", "message", "details"}
            assert marker not in response.text
            assert_empty_master(client, 0)
        finally:
            connection.execute("DROP TRIGGER synthetic_failure")


def main():
    marker = "RSS-SYNTHETIC-no-echo"
    with TemporaryDirectory(prefix="rss-i1-") as directory:
        data_dir = Path(directory)
        subprocess.run(
            [sys.executable, "-m", "rss", "migrate", "--data-dir", str(data_dir)],
            check=True,
        )
        with serve(data_dir) as client:
            assert client.get("/openapi.json").status_code == 200
            assert client.get("/docs").status_code == 200
            assert client.get("/redoc").status_code == 404
            check_failed_write(data_dir, client, marker)
            stale = request(client, "POST", "/catalog/admissions", 409, admission(1, reference=marker))
            assert stale["error"]["code"] == "stale_revision" and marker not in str(stale)
            revision, payload, expected = run_scenario(client)
            invalid = client.post("/api/v1/price-evaluations", params={"s": marker},
                                  json={"positions": marker})
            assert invalid.status_code == 422 and marker not in invalid.text
            assert marker not in client.get(f"/api/v1/unknown-{marker}").text
        with serve(data_dir) as client:
            assert request(client, "GET", "/health", 200)["revision"] == revision
            assert evaluate(client, payload, revision) == expected

    print(f"HTTP A02: own=10, reference=9, delta=-10%, significant=true, offers=1, revision={revision}")
    print("Source references, rollback and error redaction, loopback OpenAPI, identical result after restart: OK")


if __name__ == "__main__":
    main()
