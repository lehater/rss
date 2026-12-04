import pytest
from fastapi.testclient import TestClient

from rss import evaluation
from rss.api import create_app
from rss.storage import migrate
from tests.scenario_i1 import known, request, result_number
from tests.scenario_i3 import Baseline, run_scenario, seed_baseline


@pytest.fixture
def database(tmp_path):
    database = tmp_path / "rss.sqlite3"
    migrate(database)
    return database


def test_v01_canonical_ten_position_baseline(database):
    with TestClient(create_app(database), base_url="http://127.0.0.1") as client:
        world, ordinary = run_scenario(client)
        [a03] = [row for row in ordinary["positions"] if row["position_id"] == world.positions["A03"]["position_id"]]
        conditional = {**a03["context"], "price_mode": known("conditional")}
        [recalculated] = world.evaluate({**world.payload, "positions": [conditional]})["positions"]
        assert result_number(recalculated["own_cost"]) == result_number(recalculated["reference"]) == 10
        assert result_number(recalculated["delta_pct"]) == 0
        assert recalculated["significant"] is False
        assert recalculated["own_basis"]["event_id"] == a03["own_basis"]["event_id"]
        assert recalculated["offer_assessments"][0]["event_id"] == a03["offer_assessments"][0]["event_id"]


def test_v01_evaluation_keeps_one_snapshot_across_position_reads(database, monkeypatch):
    with TestClient(create_app(database), base_url="http://127.0.0.1") as client, TestClient(create_app(database), base_url="http://127.0.0.1") as writer:
        world = seed_baseline(client)
        expected = world.evaluate()
        before = world.revision
        writing_world = Baseline(writer)
        evaluate_position = evaluation.evaluate_position
        first_id = world.positions["A01"]["position_id"]
        second_id = world.positions["A02"]["position_id"]
        fact = None

        def evaluate_then_write(db, body, context, evaluation_at):
            nonlocal fact
            row = evaluate_position(db, body, context, evaluation_at)
            if context.position_id == first_id and fact is None:
                # Commit a new fact for A02 after reading A01 but before reading A02.
                fact = writing_world.add_observation(
                    "A02", "position", second_id, "own-new", "12",
                    moment="2026-01-03T11:30:00+00:00",
                )
            return row

        monkeypatch.setattr(evaluation, "evaluate_position", evaluate_then_write)
        snapshot = request(client, "POST", "/price-evaluations", 200, world.payload)
        assert fact is not None and writing_world.revision == before + 1
        assert snapshot == {"revision": before, "data": expected}

        world.revision = before + 1
        updated = world.evaluate()
        a02 = updated["positions"][1]
        assert a02["position_id"] == second_id
        assert a02["own_basis"]["event_id"] == fact["event_id"]
        assert result_number(a02["own_cost"]) == 12
        assert result_number(a02["reference"]) == 9
        assert result_number(a02["delta_pct"]) == -25
        assert a02["significant"] is True
        assert updated["positions"][:1] == expected["positions"][:1]
        assert updated["positions"][2:] == expected["positions"][2:]
