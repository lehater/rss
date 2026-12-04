from copy import deepcopy
from fractions import Fraction

import pytest
from fastapi.testclient import TestClient

from rss.api import create_app
from rss.storage import migrate
from tests.scenario_i1 import evidence, evaluate, known, observation, request, result_number, run_scenario


# The existing fixture supplies a known own price and external X0 at 9 per piece.
# Moving the evaluation moment forward puts X0 24 hours before the comparison.
T = "2026-01-04T11:00:00+00:00"
RECENT = "2026-01-04T10:00:00+00:00"


@pytest.fixture
def comparison(tmp_path):
    database = tmp_path / "rss.sqlite3"
    migrate(database)
    with TestClient(create_app(database), base_url="http://127.0.0.1") as client:
        _, payload, initial = run_scenario(client)
        payload["evaluation_at"] = T
        yield client, payload, initial


def current_revision(client):
    return request(client, "GET", "/health", 200)["revision"]


def write_offer(client, key, source="synthetic_source"):
    item = request(client, "POST", "/external/items", 201, {
        "source": source, "key_scope": "synthetic_items", "external_key": key,
        "identity_evidence": evidence("synthetic:item/" + key),
    })["data"]
    return request(client, "POST", "/external/offers", 201, {
        "external_item_id": item["external_item_id"], "seller_scope": "synthetic_seller",
        "offer_key_scope": "synthetic_seller_offers", "external_offer_key": key,
        "variant_evidence": evidence("synthetic:offer/" + key),
    })["data"]["offer_id"]


def confirm(client, offer_id, event_id, ti_id):
    return request(client, "POST", "/identity/decisions", 201, {
        "expected_revision": current_revision(client),
        "subject": {"kind": "offer", "id": offer_id}, "state": "confirmed", "ti_id": ti_id,
        "scope": {"kind": "events", "event_ids": [event_id], "evidence": evidence("synthetic:event-scope")},
        "evidence": evidence("synthetic:confirmation"), "reason": "Synthetic applicable event identity",
    })["data"]["decision_id"]


def external_fact(offer_id, key, *, moment=RECENT, price="720"):
    event = deepcopy(observation(
        "offer", offer_id, form="pack", q="20", n="3", quantity="60", price=price, delivery="0",
    ))
    event["event_key"] = key
    event["report"]["observed_at"] = known(moment) if moment is not None else {"state": "unknown"}
    return event


def record(client, event):
    return request(client, "POST", "/observations", 201, event)["data"]


def relation(client, left, right, value):
    return request(client, "POST", "/offer-relations", 201, {
        "expected_revision": current_revision(client), "left_offer_id": left, "right_offer_id": right,
        "relation": value, "evidence": evidence("synthetic:offer-relation"),
        "reason": "Synthetic representation relabeling",
    })["data"]["relation_id"]


@pytest.mark.parametrize(("alteration", "expected_code", "votes"), [
    ("unavailable", "unavailable", 1),
    ("availability_unknown", "availability_unknown", 1),
    ("price_missing", "price_missing", 1),
    ("context_unknown", "context_unknown", 1),
    ("other_region", "different_context", 2),
    ("time_unknown", "observation_time_unknown", 1),
    ("future", "future_observation", 2),
])
def test_latest_potentially_relevant_fact_controls_offer_vote(comparison, alteration, expected_code, votes):
    client, payload, initial = comparison
    [x] = initial["offer_assessments"]
    y_id = write_offer(client, "synthetic_y")
    y = record(client, external_fact(y_id, "Y"))
    confirm(client, y_id, y["event_id"], x["ti_id"])
    later = external_fact(x["offer_id"], "X1", price="480")
    report = later["report"]
    if alteration == "unavailable":
        report["context"]["availability"] = known("unavailable")
    elif alteration == "availability_unknown":
        report["context"]["availability"] = {"state": "unknown"}
    elif alteration == "price_missing":
        report["price_facts"]["ordinary"]["amount"] = {"state": "unknown"}
    elif alteration == "context_unknown":
        report["context"]["scope"]["location_scope"] = {"state": "unknown"}
    elif alteration == "other_region":
        report["context"]["scope"]["location_scope"] = known({"kind": "exact", "key": "synthetic_region_2"})
    elif alteration == "time_unknown":
        report["observed_at"] = {"state": "unknown"}
    else:
        report["observed_at"] = known("2026-01-04T12:00:00+00:00")
    x1 = record(client, later)
    confirm(client, x["offer_id"], x1["event_id"], x["ti_id"])

    result = evaluate(client, payload, current_revision(client))
    assert result["eligible_offer_count"] == votes
    assert result_number(result["reference"]) == (12 if votes == 1 else Fraction(21, 2))
    match = next(basis for basis in result["offer_assessments"] if basis["offer_id"] == x["offer_id"])
    issue = next(issue for issue in match["reasons"] if issue["code"] == expected_code)
    assert x1["event_id"] in issue["related_ids"] and x1["report_id"] in issue["related_ids"]
    expected_event = None if alteration == "time_unknown" else x1["event_id"]
    assert match["event_id"] == (x["event_id"] if votes == 2 else expected_event)


@pytest.mark.parametrize(("moment", "eligible"), [
    ("2026-01-02T11:00:00+00:00", True),
    ("2026-01-02T10:59:59+00:00", False),
])
def test_relative_age_boundary_applies_to_own_and_external_prices(comparison, moment, eligible):
    client, payload, initial = comparison
    [original] = initial["offer_assessments"]
    payload["external_sources"] = ["synthetic_boundary_source"]
    offer_id = write_offer(client, "synthetic_boundary", payload["external_sources"][0])
    external = record(client, external_fact(offer_id, "boundary", moment=moment))
    confirm(client, offer_id, external["event_id"], original["ti_id"])

    # Evaluate the pre-existing own position at the exact limit, or just beyond it.
    payload["own_max_age_seconds"] = known(86400 if eligible else 86399)
    result = evaluate(client, payload, current_revision(client))
    assert result["eligible_offer_count"] == int(eligible)
    assert (result["reference"] is not None) == eligible
    assert (result["own_cost"] is not None) == eligible
    if not eligible:
        assert "stale_observation" in {item["code"] for item in result["own_basis"]["reasons"]}
        [match] = result["offer_assessments"]
        assert "stale_observation" in {item["code"] for item in match["reasons"]}


def test_confirmed_same_reads_unfiltered_group_history(comparison):
    client, payload, initial = comparison
    [original] = initial["offer_assessments"]
    payload["external_sources"] = ["synthetic_source"]
    alternate = write_offer(client, "synthetic_alternate", "synthetic_other_source")
    changed = external_fact(alternate, "X1", price="480")
    changed["report"]["context"]["availability"] = known("unavailable")
    x1 = record(client, changed)
    confirm(client, alternate, x1["event_id"], original["ti_id"])
    relation_id = relation(client, original["offer_id"], alternate, "confirmed_same")

    result = evaluate(client, payload, current_revision(client))
    assert result["reference"] is None and result["eligible_offer_count"] == 0
    [basis] = result["offer_assessments"]
    assert set(basis["offer_ids"]) == {original["offer_id"], alternate}
    assert relation_id in basis["offer_relation_ids"]
    assert x1["event_id"] == basis["event_id"]
    assert {item["code"] for item in basis["reasons"]} == {"unavailable", "superseded_observation"}


def test_equally_timed_incompatible_events_do_not_use_a_tie_break(comparison):
    client, payload, initial = comparison
    [original] = initial["offer_assessments"]
    events = [record(client, external_fact(original["offer_id"], f"X{index}", price=price))
              for index, price in enumerate(("480", "540"), start=1)]
    result = evaluate(client, payload, current_revision(client))
    assert result["reference"] is None and result["eligible_offer_count"] == 0
    [basis] = result["offer_assessments"]
    conflict = next(issue for issue in basis["reasons"] if issue["code"] == "event_conflict")
    assert set(conflict["related_ids"]) == {identifier for event in events for identifier in (event["event_id"], event["report_id"])}


def test_equally_timed_compatible_events_contribute_one_vote(comparison):
    client, payload, initial = comparison
    [original] = initial["offer_assessments"]
    event = external_fact(original["offer_id"], "equivalent", moment="2026-01-03T12:00:00+01:00", price="480")
    event["report"]["price_facts"]["mandatory_delivery"] = known("60")
    second = record(client, event)
    decision_id = confirm(client, original["offer_id"], second["event_id"], original["ti_id"])

    result = evaluate(client, payload, current_revision(client))
    assert result["eligible_offer_count"] == 1 and result_number(result["reference"]) == 9
    [basis] = result["offer_assessments"]
    assert set(basis["related_event_ids"]) == {original["event_id"], second["event_id"]}
    assert set(basis["identity_decision_ids"]) == {*original["identity_decision_ids"], decision_id}


def test_latest_unconfirmed_fact_excludes_older_confirmed_cost(comparison):
    client, payload, initial = comparison
    [original] = initial["offer_assessments"]
    new_fact = record(client, external_fact(original["offer_id"], "unconfirmed-latest"))

    result = evaluate(client, payload, current_revision(client))
    assert result["reference"] is None and result["eligible_offer_count"] == 0
    [basis] = result["offer_assessments"]
    assert basis["event_id"] == new_fact["event_id"]
    assert {issue["code"] for issue in basis["reasons"]} == {"identity_unconfirmed", "superseded_observation"}


def test_possible_duplicate_excludes_the_affected_group_only(comparison):
    client, payload, initial = comparison
    [original] = initial["offer_assessments"]
    unknown_duplicate = write_offer(client, "synthetic_possible_duplicate")
    relation_id = relation(client, original["offer_id"], unknown_duplicate, "possible_duplicate")
    y_id = write_offer(client, "synthetic_independent")
    y = record(client, external_fact(y_id, "Y", price="540"))
    confirm(client, y_id, y["event_id"], original["ti_id"])

    result = evaluate(client, payload, current_revision(client))
    assert result["eligible_offer_count"] == 1 and result_number(result["reference"]) == 9
    affected = next(basis for basis in result["offer_assessments"] if basis["offer_id"] == original["offer_id"])
    [duplicate] = [issue for issue in affected["reasons"] if issue["code"] == "possible_duplicate"]
    assert set(duplicate["related_ids"]) == {original["offer_id"], unknown_duplicate, relation_id}


@pytest.mark.parametrize(("alteration", "code"), [
    ("missing_price", "price_missing"),
    ("unknown_age", "age_limit_unknown"),
    ("unknown_time", "observation_time_unknown"),
])
def test_own_price_exclusion_can_leave_an_independent_reference(comparison, alteration, code):
    client, payload, initial = comparison
    event = observation(
        "position", initial["position_id"], form="single", q="1", n="1",
        quantity="1", price="10", delivery="0",
    )
    event["event_key"] = "synthetic:recent-own"
    event["report"]["observed_at"] = known(RECENT)
    if alteration == "missing_price":
        event["report"]["price_facts"]["ordinary"]["amount"] = {"state": "unknown"}
    elif alteration == "unknown_age":
        payload["own_max_age_seconds"] = {"state": "unknown"}
    else:
        event["report"]["observed_at"] = {"state": "unknown"}
    updated = record(client, event)

    result = evaluate(client, payload, current_revision(client))
    assert result["status"] == "partial" and result_number(result["reference"]) == 9
    assert result["own_cost"] is result["delta_pct"] is result["significant"] is None
    own_basis = result["own_basis"]
    assert initial["own_basis"]["event_id"] in own_basis["related_event_ids"]
    [issue] = [issue for issue in own_basis["reasons"] if issue["code"] == code]
    assert updated["event_id"] in issue["related_ids"] and updated["report_id"] in issue["related_ids"]
