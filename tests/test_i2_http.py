from copy import deepcopy
from fractions import Fraction

import pytest
from fastapi.testclient import TestClient

from rss.api import create_app
from rss.storage import migrate
from tests.scenario_i1 import assert_preserved, evidence, known, request, result_number
from tests.scenario_i2 import (
    BEFORE_CHANGE, CHANGE, T0, VARIANT, Scenario, assert_offer_reason, cost, event_scope, interval,
    standalone_and_change,
)


@pytest.fixture
def client(tmp_path):
    db_path = tmp_path / "i2.sqlite3"
    migrate(db_path)
    with TestClient(create_app(db_path), base_url="http://127.0.0.1") as http:
        yield http


def test_v04_late_decision_and_partial_event_mask(client):
    world = Scenario(client)
    offer_id = world.offer("earlier")
    earlier = world.event("offer", offer_id, "old", "11")["event_id"]
    later = world.event("offer", offer_id, "later", "12", moment=CHANGE)["event_id"]
    cost(world.compare(moment=BEFORE_CHANGE), None, 0)
    world.decision(offer_id, event_scope(later), state="candidate")
    cost(world.compare(moment=BEFORE_CHANGE), None, 0)
    scope = interval("2026-01-03T09:00:00+00:00", "2026-01-04T00:00:00+00:00")
    original = world.decision(offer_id, scope)
    late_result = world.compare(moment=BEFORE_CHANGE)
    cost(late_result, 11, 1)
    assert result_number(late_result["delta_pct"]) == 10 and late_result["significant"]
    assert world.read("/observations?event_id=" + earlier)[0]["reports"][0]["report"]["observed_at"] == known(T0)
    mask = {"decision_id": original, "mask": event_scope(later)}
    ended = world.decision(offer_id, event_scope(later), state="ended", replaces=[mask])
    cost(world.compare(moment=BEFORE_CHANGE), 11, 1)
    cost(world.compare(), None, 0)
    decisions = world.read("/identity/decisions?subject_id=" + offer_id)
    [ending] = [row for row in decisions if row["decision_id"] == ended]
    assert_preserved(ending["replaces"], [mask])


def test_v04_confirmation_of_later_event_has_no_historical_effect(client):
    world = Scenario(client)
    offer_id = world.offer("later-only")
    world.event("offer", offer_id, "old", "11")
    later = world.event("offer", offer_id, "later", "12", moment=CHANGE)["event_id"]
    world.decision(offer_id, event_scope(later))
    earlier_result = world.compare(moment=BEFORE_CHANGE)
    cost(earlier_result, None, 0)
    assert_offer_reason(earlier_result, offer_id, "identity_unconfirmed")
    cost(world.compare(), 12, 1)


def test_v05_standalone_conflict_correction_replacement_and_retraction(client):
    world, subject, change = standalone_and_change(client)
    world.write("/corrections/external-identity", {
        "subject": subject, "variant_change": {
            "kind": "retracted", "affected_offer_id": subject["id"], "supersedes_id": change,
            "evidence": evidence("synthetic:replacement-record-proven-wrong"),
        }, "evidence": evidence("synthetic:continuing-variant-proven"), "reason": "Mistaken replacement record",
    }, guard=True)
    cost(world.compare(), 13, 4)


@pytest.mark.parametrize(("section", "field", "value", "status", "reason"), [
    ("variant_properties", "length_mm", known("40"), 200, "identity_conflict"),
    ("variant_properties", "package_form", known("mixed_set"), 200, "trade_item_form_conflict"),
    ("price_facts", "unit", known("кг"), 201, "incompatible_unit"),
    ("context", "retail_kind", {"state": "unknown"}, 201, "retail_kind_unknown"),
    ("context", "retail_kind", known("non_retail"), 201, "non_retail"),
])
def test_v05_latest_fact_with_conflict_or_ineligible_terms_blocks_old_price(client, section, field, value, status, reason):
    world = Scenario(client)
    offer_id = world.offer("latest-conflict")
    world.event("offer", offer_id, "original", "8")
    world.decision(offer_id, interval("2026-01-03T09:00:00+00:00", "2026-01-04T00:00:00+00:00"))
    cost(world.compare(), 8, 1)

    latest = world.observed("offer", offer_id, "latest", "8", moment=CHANGE)
    latest["report"][section][field] = value
    persisted = world.write("/observations", latest, status=status)
    outcome = world.compare()
    cost(outcome, None, 0)
    basis = assert_offer_reason(outcome, offer_id, reason)
    assert basis["event_id"] == persisted["event_id"]
    assert persisted["report_id"] in basis["report_ids"]
    if field == "length_mm":
        repaired = deepcopy(latest["report"])
        repaired["variant_properties"]["length_mm"] = known("32")
        world.write("/corrections/observations", {
            "event_id": persisted["event_id"], "corrected_report": repaired,
            "covered_report_ids": [persisted["report_id"]], "reason": "Synthetic marking error proven",
            "evidence": evidence("synthetic:verified-latest-retail-item"),
        }, guard=True)
        cost(world.compare(), 8, 1)


def test_v06_conflicting_repeat_correction_and_uncovered_report(client):
    world = Scenario(client)
    offer_id = world.offer("repeat")
    original = world.observed("offer", offer_id, "same-event", "8.00")
    saved = world.write("/observations", original)
    event_id = saved["event_id"]
    world.decision(offer_id, event_scope(event_id))
    cost(world.compare(), 8, 1)
    world.write("/observations", original, status=200, changed=False)
    corroboration = deepcopy(original)
    corroboration["report"]["raw_evidence"] = evidence("synthetic:independent-corroboration")
    assert world.write("/observations", corroboration, status=200)["outcome"] == "updated"
    cost(world.compare(), 8, 1)

    conflicting = deepcopy(original)
    conflicting["report"]["observed_at"] = known(CHANGE)
    conflicted = world.write("/observations", conflicting, status=200)
    assert conflicted["outcome"] == "conflict" and conflicted["event_id"] == event_id
    excluded = world.compare()
    cost(excluded, None, 0)
    assert conflicted["report_id"] in assert_offer_reason(excluded, offer_id, "event_conflict")["report_ids"]
    before = world.read("/observations?event_id=" + event_id)[0]
    corrected = world.write("/corrections/observations", {
        "event_id": event_id, "corrected_report": original["report"],
        "covered_report_ids": [item["report_id"] for item in before["reports"]],
        "evidence": evidence("synthetic:proved-time-error"), "reason": "Original time confirmed",
    }, guard=True)
    restored = world.compare()
    cost(restored, 8, 1)
    [basis] = restored["offer_assessments"]
    assert corrected["resolution_id"] in basis["observation_resolution_ids"]
    after = world.read("/observations?event_id=" + event_id)[0]
    assert all(report in after["reports"] for report in before["reports"])
    assert after["resolutions"][0]["selected_report_id"] == corrected["report_id"]

    conflicting["report"]["observed_at"] = known("2026-01-03T11:30:00+00:00")
    assert world.write("/observations", conflicting, status=200)["outcome"] == "conflict"
    cost(world.compare(), None, 0)


def test_v07_negative_search_scope_and_unconfirmed_found_candidate(client):
    world = Scenario(client, own=False)
    initial = world.compare()
    cost(initial, None, 0)
    assert "no_collected_evidence" in {item["code"] for item in initial["reasons"]}
    context = {key: value for key, value in world.context.items() if key != "position_id"}
    search_id = world.write("/search-evidence", {
        "position_id": world.position, "source": "synthetic-source", "observed_at": known(T0),
        "context": context, "outcome": "not_found", "evidence": evidence("synthetic:searched-for-one"),
    })["evidence_id"]
    assert world.compare()["search_evidence_ids"] == [search_id]
    for newer in (
        {**world.context, "quantity_min": known("2"), "quantity_max": known("2")},
        {**world.context, "scope": {**world.context["scope"], "location_scope": {"state": "unknown"}}},
    ):
        result = world.compare(context=newer)
        assert result["search_evidence_ids"] == []
        assert "not_found_in_reported_scope" not in {item["code"] for item in result["reasons"]}
    offer_id = world.offer("candidate")
    observed = world.event("offer", offer_id, "unconfirmed", "11")["event_id"]
    candidate = world.write("/identity/candidates", {
        "position_id": world.position, "offer_id": offer_id, "scope": event_scope(observed),
        "evidence": evidence("synthetic:candidate-proven-found"),
    })["candidate_id"]
    result = world.compare()
    cost(result, None, 0)
    assert result["search_evidence_ids"] == []
    assert_offer_reason(result, offer_id, "identity_unconfirmed")
    [record] = world.read("/identity/candidates?id=" + candidate)
    assert record["offer_id"] == offer_id and record["scope"]["event_ids"] == [observed]
    saved = world.read("/search-evidence?position_id=" + world.position)
    assert saved[0]["evidence_id"] == search_id and saved[0]["outcome"] == "not_found"


def test_v07_found_candidate_without_price_supersedes_negative_search_in_scope(client):
    world = Scenario(client, own=False)
    context = {key: value for key, value in world.context.items() if key != "position_id"}
    search_id = world.write("/search-evidence", {
        "position_id": world.position, "source": "synthetic-source", "observed_at": known(T0),
        "context": context, "outcome": "not_found", "evidence": evidence("synthetic:prior-negative"),
    })["evidence_id"]
    offer_id = world.offer("candidate-without-price")
    candidate_id = world.write("/identity/candidates", {
        "position_id": world.position, "offer_id": offer_id,
        "scope": interval(CHANGE, "2026-01-04T00:00:00+00:00"),
        "evidence": evidence("synthetic:applicable-candidate-without-price"),
    })["candidate_id"]
    assert world.compare(moment=BEFORE_CHANGE)["search_evidence_ids"] == [search_id]
    current = world.compare(moment=CHANGE)
    cost(current, None, 0)
    assert current["search_evidence_ids"] == []
    basis = assert_offer_reason(current, offer_id, "identity_unconfirmed")
    assert basis["candidate_ids"] == [candidate_id] and not basis["report_ids"]
    future = world.event("offer", offer_id, "future-only", "11", moment="2026-01-03T14:00:00+00:00")
    current = world.compare(moment=CHANGE)
    cost(current, None, 0)
    assert current["search_evidence_ids"] == []
    basis = assert_offer_reason(current, offer_id, "identity_unconfirmed")
    assert basis["candidate_ids"] == [candidate_id]
    assert future["report_id"] in assert_offer_reason(current, offer_id, "future_observation")["report_ids"]


def test_v07_missing_price_retains_reference_unless_own_identity_disputed(client):
    world = Scenario(client, own=False)
    offer_id = world.offer("external-11")
    event_id = world.event("offer", offer_id, "offer-11", "11")["event_id"]
    world.decision(offer_id, event_scope(event_id))
    result = world.compare()
    cost(result, 11, 1)
    assert result["status"] == "partial" and result["delta_pct"] is None
    world.write("/assortment/decisions", {
        "action": "dispute_identity", "position_id": world.position,
        "evidence": evidence("synthetic:identity-unresolved"), "reason": "Synthetic dispute",
    }, guard=True)
    result = world.compare()
    cost(result, None, 0)
    assert "own_identity_unresolved" in {reason["code"] for reason in result["reasons"]}
    assert request(client, "GET", "/assortment?id=synthetic-unknown-position", 404)["error"]["code"] == "record_not_found"


@pytest.mark.parametrize("price", ["0", "-1"])
def test_v07_nonpositive_own_price_retains_independent_reference(client, price):
    world = Scenario(client, own=False)
    world.event("position", world.position, "own-nonpositive", price)
    offer_id = world.offer("valid")
    event_id = world.event("offer", offer_id, "valid-price", "11")["event_id"]
    world.decision(offer_id, event_scope(event_id))
    result = world.compare()
    cost(result, 11, 1)
    assert result["delta_pct"] is result["significant"] is None
    assert "price_not_interpretable" in {reason["code"] for reason in result["own_basis"]["reasons"]}
