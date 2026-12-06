from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

from rss.api import create_app
from rss.storage import StorageConfigurationError, connection, migrate, revision, transaction
from tests.scenario_i1 import admission, evaluate, known, observation, request, run_scenario


@pytest.fixture
def database(tmp_path: Path):
    path = tmp_path / "rss.sqlite3"
    migrate(path)
    return path


def test_a02_positive_http_path_and_schema_replay(database):
    with TestClient(create_app(database), base_url="http://127.0.0.1") as client:
        assert client.get("/openapi.json").status_code == 200
        assert client.get("/docs").status_code == 200
        assert client.get("/redoc").status_code == 404
        revision, payload, expected = run_scenario(client)

    migrate(database)
    with TestClient(create_app(database), base_url="http://127.0.0.1") as client:
        assert evaluate(client, payload, revision) == expected


@pytest.mark.parametrize("damage", [
    "DROP TABLE observation_report",
    "ALTER TABLE observation_report DROP COLUMN payload",
])
def test_incomplete_database_cannot_start_even_with_current_version(database, damage):
    with connection(database) as db, transaction(db, write=True):
        db.execute(damage)

    with pytest.raises(StorageConfigurationError, match="schema is incomplete"):
        with TestClient(create_app(database), base_url="http://127.0.0.1"):
            pytest.fail("The server accepted a partial schema")


def test_structural_errors_do_not_echo_inputs(database):
    marker = "RSS-SYNTHETIC-private-marker"
    with TestClient(create_app(database), base_url="http://127.0.0.1") as client:
        response = client.post(
            "/api/v1/price-evaluations",
            params={"synthetic": marker},
            json={"positions": marker},
        )
        assert response.status_code == 422 and marker not in response.text
        assert set(response.json()["error"]) == {"code", "message", "details"}

        valid_structure = {"positions": [{"position_id": "synthetic-missing", "scope": {}}]}
        assert client.post("/api/v1/price-evaluations", json=valid_structure).status_code == 404
        response = client.post("/api/v1/price-evaluations", json={
            **valid_structure, "threshold_pct": {"state": "known", "value": 10.1},
        })
        assert response.status_code == 422

        health = request(client, "GET", "/health", 200)
        assert health["revision"] == 0


def test_unknown_local_read_filters_return_404(database):
    with TestClient(create_app(database), base_url="http://127.0.0.1") as client:
        for path in (
            "/catalog?id=synthetic-missing", "/assortment?id=synthetic-missing",
            "/external/items?id=synthetic-missing", "/external/offers?id=synthetic-missing",
            "/external/offers?item_id=synthetic-missing", "/observations?event_id=synthetic-missing",
            "/observations?subject_kind=offer&subject_id=synthetic-missing",
            "/observations?subject_kind=position&subject_id=synthetic-missing",
            "/identity/decisions?id=synthetic-missing", "/identity/decisions?ti_id=synthetic-missing",
            "/identity/decisions?subject_id=synthetic-missing",
        ):
            error = request(client, "GET", path, 404)["error"]
            assert error["code"] == "record_not_found"


def test_two_writes_with_same_revision_commit_only_once(database):
    with TestClient(create_app(database), base_url="http://127.0.0.1") as client, ThreadPoolExecutor(2) as pool:
        start = Barrier(2, timeout=5)

        def submit(mpn):
            start.wait()
            return client.post("/api/v1/catalog/admissions", json=admission(0, mpn=mpn))

        responses = list(pool.map(submit, ("M03", "M04")))
        assert sorted(response.status_code for response in responses) == [201, 409]
        catalog = request(client, "GET", "/catalog", 200)
        assert catalog["revision"] == 1
        [product] = catalog["data"]["products"]
        [trade_item] = catalog["data"]["trade_items"]
        assert trade_item["product_id"] == product["product_id"]


def test_snapshot_stays_consistent_while_http_writer_commits(database):
    with TestClient(create_app(database), base_url="http://127.0.0.1") as client, connection(database) as reader:
        assert reader.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        with transaction(reader):
            before = revision(reader)
            write = request(client, "POST", "/catalog/admissions", 201, admission(before))
            assert write["revision"] == before + 1
            assert reader.execute("SELECT id FROM product").fetchall() == []
            assert revision(reader) == before
        with transaction(reader):
            assert revision(reader) == before + 1
            [product] = reader.execute("SELECT id FROM product")
            assert product["id"] == write["data"]["product_id"]


def test_conflicting_own_identity_does_not_leave_external_reference(database):
    with TestClient(create_app(database), base_url="http://127.0.0.1") as client:
        before, payload, result = run_scenario(client)
        conflict = observation(
            "position", result["position_id"], form="single", q="1", n="1",
            quantity="1", price="10.00", delivery="0",
        )
        conflict["report"]["variant_properties"]["mpn"] = known("M99")
        saved = request(client, "POST", "/observations", 200, conflict)
        assert saved["data"]["outcome"] == "conflict" and saved["revision"] == before + 1
        updated = evaluate(client, payload, saved["revision"])
        assert updated["own_cost"] is updated["reference"] is updated["delta_pct"] is None
        assert updated["significant"] is None and updated["eligible_offer_count"] == 0
