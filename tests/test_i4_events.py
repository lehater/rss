import pytest
from fastapi.testclient import TestClient

from rss.api import create_app
from rss.event_links import event_ids
from rss.storage import connection, migrate
from tests.scenario_i1 import evidence, request
from tests.scenario_i2 import CHANGE, Scenario, assert_offer_reason, cost, event_scope


@pytest.fixture
def world(tmp_path):
    database = tmp_path / "synthetic.sqlite3"
    migrate(database)
    with TestClient(create_app(database), base_url="http://127.0.0.1") as client:
        yield Scenario(client), database


def link(first, second):
    return {
        "action": "link_same_event",
        "event_id": first["event_id"],
        "same_event_as": second["event_id"],
        "evidence": evidence("synthetic:both-reports-name-the-same-source-event"),
        "reason": "Synthetic duplicate event proven from the source",
    }


def select(world, event, selected, members, *, replaces=None):
    return world.write("/corrections/observations", {
        "event_id": event["event_id"],
        "selected_report_id": selected["report_id"],
        "covered_report_ids": [member["report_id"] for member in members],
        "evidence": evidence("synthetic:correct-report-proven"),
        "reason": "Verified source event report",
        "replaces_id": replaces,
    }, guard=True)


def test_linked_reports_share_resolution_and_event_masks(world):
    world, database = world
    offer = world.offer("two-reports")
    first = world.event("offer", offer, "first", "11")
    second = world.event("offer", offer, "second", "12", moment=CHANGE)
    original = world.decision(offer, event_scope(first["event_id"]))
    linked = world.write("/corrections/catalog", link(first, second), guard=True)
    assert world.write(
        "/corrections/catalog", link(second, first), guard=True, status=200, changed=False,
    ) == {**linked, "outcome": "repeated"}
    [original_event] = world.read("/observations?event_id=" + first["event_id"])
    repeated = world.write("/observations", {
        "subject": original_event["subject"], "event_id": second["event_id"],
        "report": original_event["reports"][0]["report"],
    }, status=200, changed=False)
    assert (repeated["event_id"], repeated["report_id"], repeated["outcome"]) == (
        first["event_id"], first["report_id"], "repeated",
    )
    evaluation = world.compare()
    cost(evaluation, None, 0)
    basis = assert_offer_reason(evaluation, offer, "event_conflict")
    assert set(basis["related_event_ids"]) == {first["event_id"], second["event_id"]}
    assert set(basis["report_ids"]) == {first["report_id"], second["report_id"]}

    selected = select(world, first, second, [first, second])
    evaluation = world.compare()
    cost(evaluation, 12, 1)
    [basis] = evaluation["offer_assessments"]
    assert basis["event_id"] == second["event_id"]
    assert basis["selected_report_id"] == second["report_id"]
    assert selected["resolution_id"] in basis["observation_resolution_ids"]
    assert original in basis["identity_decision_ids"]
    assert linked["change_id"] in basis["catalog_change_ids"]
    history = world.read("/history?entity_type=event&id=" + second["event_id"])
    assert {event["event_id"] for event in history["events"]} == {first["event_id"], second["event_id"]}
    [stored_link] = history["event_links"]
    assert stored_link["change_id"] == linked["change_id"]
    assert stored_link["evidence"][0]["reference"] == link(first, second)["evidence"][0]["reference"]

    alias_scope = event_scope(second["event_id"])
    dispute = world.decision(offer, alias_scope, state="disputed", replaces=[{
        "decision_id": original, "mask": alias_scope,
    }])
    ended = world.decision(offer, alias_scope, state="ended", replaces=[{
        "decision_id": dispute, "mask": {"kind": "all"},
    }])
    evaluation = world.compare()
    cost(evaluation, None, 0)
    basis = assert_offer_reason(evaluation, offer, "identity_unconfirmed")
    assert {original, ended}.issubset(basis["identity_decision_ids"])

    # Replacing a resolution from the other ID carries forward prior coverage.
    changed = select(world, second, second, [second], replaces=selected["resolution_id"])
    [row] = world.read("/observations?event_id=" + second["event_id"])
    [resolution] = row["resolutions"]
    assert resolution["resolution_id"] == changed["resolution_id"]
    assert set(resolution["covered_report_ids"]) == {first["report_id"], second["report_id"]}
    assert resolution["replaces_id"] == selected["resolution_id"]
    world.decision(offer, event_scope(first["event_id"]), replaces=[{
        "decision_id": ended, "mask": {"kind": "all"},
    }])
    cost(world.compare(), 12, 1)

    # A new contradictory report outside the carried-forward coverage is still influential.
    payload = world.observed("offer", offer, "first", "13", moment=CHANGE)
    conflict = world.write("/observations", payload, status=200)
    assert conflict["outcome"] == "conflict"
    cost(world.compare(), None, 0)
    with connection(database) as db:
        original_references = dict(db.execute("SELECT id, event_id FROM observation_report"))
    assert original_references[first["report_id"]] == first["event_id"]
    assert original_references[second["report_id"]] == second["event_id"]


def test_link_needs_current_proven_offer_equivalence(world):
    world, _ = world
    left = world.offer("same-one")
    right = world.offer("same-two")
    first = world.event("offer", left, "first", "11")
    second = world.event("offer", right, "second", "11")
    world.decision(left, event_scope(first["event_id"]))
    world.decision(right, event_scope(second["event_id"]))
    body = link(first, second)
    failure = request(world.client, "POST", "/corrections/catalog", 409, {
        **body, "expected_revision": world.revision,
    })
    assert failure["error"]["code"] == "event_subject_mismatch"
    cost(world.compare(), 11, 2)

    proof = {
        "left_offer_id": left, "right_offer_id": right,
        "evidence": evidence("synthetic:offer-equivalence"), "reason": "Synthetic same offer",
    }
    relation = world.write("/offer-relations", {**proof, "relation": "confirmed_same"}, guard=True)
    world.write("/corrections/catalog", body, guard=True)
    cost(world.compare(), 11, 1)

    world.write("/offer-relations", {
        **proof, "relation": "distinct", "replaces_id": relation["relation_id"],
    }, guard=True)
    evaluation = world.compare()
    cost(evaluation, None, 0)
    for offer in (left, right):
        assert_offer_reason(evaluation, offer, "event_link_unresolved")


def test_two_active_resolutions_block_event_link_atomically(world):
    world, _ = world
    offer = world.offer("independent-resolutions")
    first = world.event("offer", offer, "first", "11")
    second = world.event("offer", offer, "second", "12", moment=CHANGE)
    world.decision(offer, event_scope(first["event_id"], second["event_id"]))
    select(world, first, first, [first])
    select(world, second, second, [second])
    revision = world.revision
    failure = request(world.client, "POST", "/corrections/catalog", 409, {
        **link(first, second), "expected_revision": revision,
    })
    assert failure["error"]["code"] == "event_link_resolution_conflict"
    assert request(world.client, "GET", "/health", 200)["revision"] == revision
    cost(world.compare(), 12, 1)


def test_linked_event_group_is_transitive_without_cycles(world):
    world, database = world
    offer = world.offer("event-group")
    first, second, third = (
        world.event("offer", offer, key, "11") for key in ("first", "second", "third")
    )
    world.decision(offer, event_scope(first["event_id"]))
    world.write("/corrections/catalog", link(first, second), guard=True)
    world.write("/corrections/catalog", link(third, second), guard=True)
    with connection(database) as db:
        expected = tuple(sorted(event["event_id"] for event in (first, second, third)))
        assert all(event_ids(db, event_id) == expected for event_id in expected)
    failure = request(world.client, "POST", "/corrections/catalog", 409, {
        **link(first, third), "expected_revision": world.revision,
    })
    assert failure["error"]["code"] == "event_link_already_connected"
    cost(world.compare(), 11, 1)
