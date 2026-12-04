from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from rss import models as m
from rss.api import create_app
from rss.eligibility import condition_satisfaction
from rss.storage import migrate
from tests.scenario_i1 import EVALUATION_AT, assert_preserved, evidence, known, request
from tests.scenario_i2 import CHANGE, SCOPE_A, T0, Scenario


CARD = {"kind": "card", "key": "synthetic_card_1"}
COUPON = {"kind": "coupon", "key": "synthetic_coupon_1"}
UNKNOWN = {"state": "unknown"}
OTHER_REGION = {**SCOPE_A, "location_scope": known({"kind": "exact", "key": "synthetic_region_2"})}
UNKNOWN_REGION = {**SCOPE_A, "location_scope": UNKNOWN}
OPEN = {"state": "unbounded", "evidence": evidence("synthetic:open-eligibility-bound")}


def eligibility(condition=CARD, *, satisfied=True, scope=SCOPE_A, start=T0, stop=OPEN):
    return {
        "condition": condition,
        "satisfied": UNKNOWN if satisfied is None else known(satisfied),
        "scope": scope,
        "effective_from": start,
        "effective_to": stop,
        "evidence": evidence("synthetic:eligibility"),
    }


@pytest.mark.parametrize(("records", "at", "expected"), [
    ([eligibility(stop=CHANGE)], T0, True),
    ([eligibility(stop=CHANGE)], CHANGE, None),
    ([eligibility(start=CHANGE)], T0, None),
    ([eligibility(satisfied=False)], EVALUATION_AT, False),
    ([eligibility(COUPON)], EVALUATION_AT, None),
    ([eligibility({**CARD, "kind": "member"})], EVALUATION_AT, None),
    ([eligibility(), eligibility(satisfied=False)], EVALUATION_AT, None),
    ([eligibility(), eligibility(satisfied=None)], EVALUATION_AT, None),
    ([eligibility(), eligibility(satisfied=False, scope=UNKNOWN_REGION)], EVALUATION_AT, None),
    ([eligibility(), eligibility(satisfied=False, scope=OTHER_REGION)], EVALUATION_AT, True),
    ([eligibility(), eligibility(satisfied=False, scope=UNKNOWN_REGION, stop=CHANGE)], EVALUATION_AT, True),
    ([eligibility(), eligibility()], EVALUATION_AT, True),
])
def test_condition_satisfaction_resolves_applicable_evidence(records, at, expected):
    context = m.SearchContext.model_validate({"scope": SCOPE_A, "discount_eligibility": records})
    assert condition_satisfaction(context, m.DiscountCondition.model_validate(CARD), datetime.fromisoformat(at)) is expected


@pytest.fixture
def world(tmp_path):
    db_path = tmp_path / "i3-search.sqlite3"
    migrate(db_path)
    with TestClient(create_app(db_path), base_url="http://127.0.0.1") as client:
        yield Scenario(client, own=False)


def store_search(world, context, *, source="synthetic-source", at=T0, outcome="not_found"):
    return world.write("/search-evidence", {
        "position_id": world.position, "source": source, "observed_at": known(at) if at else UNKNOWN,
        "context": {key: value for key, value in context.items() if key != "position_id"},
        "outcome": outcome, "evidence": evidence("synthetic:search"),
    })["evidence_id"]


def assert_search_ids(result, ids, *, found=()):
    assert sorted(result["search_evidence_ids"]) == sorted([*ids, *found])
    assert sorted(
        reason["related_ids"] for reason in result["reasons"] if reason["code"] == "not_found_in_reported_scope"
    ) == [[result["position_id"], evidence_id] for evidence_id in sorted(ids)]
    assert sorted(
        reason["related_ids"] for reason in result["reasons"] if reason["code"] == "found_in_reported_scope"
    ) == [[result["position_id"], evidence_id] for evidence_id in sorted(found)]


def test_v07_conditional_search_matches_normalized_scopes_and_respective_times(world):
    searched = {
        **world.context,
        "price_mode": known("conditional"),
        "quantity_max": known("3"),
        "scope": {**SCOPE_A, "location_scope": known({"kind": "any"})},
    }
    search_records = [
        eligibility(scope=searched["scope"], stop=CHANGE),
        eligibility(COUPON, scope=searched["scope"], satisfied=False, stop=CHANGE),
    ]
    searched["discount_eligibility"] = search_records
    search_id = store_search(world, searched)
    requested = {
        **world.context,
        "price_mode": known("conditional"),
        "quantity_min": known("2.00"),
        "quantity_max": known("2.00"),
        "discount_eligibility": [
            eligibility(COUPON, satisfied=False, start=CHANGE),
            eligibility(start=CHANGE),
            eligibility(start=CHANGE),
            eligibility(satisfied=False, start=CHANGE, scope=OTHER_REGION),
            eligibility(satisfied=False, stop=CHANGE),
        ],
    }
    assert_search_ids(world.compare(context=requested), [search_id])

    [saved] = world.read("/search-evidence?position_id=" + world.position)
    assert saved["evidence_id"] == search_id and saved["observed_at"] == known(T0)
    assert_preserved(saved["context"]["discount_eligibility"], search_records)


@pytest.mark.parametrize("changes", [
    {"quantity_min": known("2"), "quantity_max": known("2")},
    {"currency": known("USD")},
    {"common_unit": known("kg")},
    {"scope": OTHER_REGION},
    {"scope": UNKNOWN_REGION},
    {"price_mode": known("ordinary")},
    {"price_mode": UNKNOWN},
    {"discount_eligibility": []},
    {"discount_eligibility": [eligibility(COUPON)]},
    {"discount_eligibility": [eligibility(), eligibility(COUPON, satisfied=False)]},
    {"discount_eligibility": [eligibility(satisfied=False)]},
    {"discount_eligibility": [eligibility(satisfied=None)]},
    {"discount_eligibility": [eligibility(), eligibility(satisfied=False, scope=UNKNOWN_REGION)]},
    {"discount_eligibility": [eligibility(stop=EVALUATION_AT)]},
])
def test_v07_conditional_search_rejects_uncovered_request(world, changes):
    searched = {**world.context, "price_mode": known("conditional"), "discount_eligibility": [eligibility()]}
    store_search(world, searched)
    assert_search_ids(world.compare(context={**searched, **changes}), [])


@pytest.mark.parametrize("records", [
    [eligibility(satisfied=False)],
    [eligibility(), eligibility(COUPON, satisfied=None)],
])
def test_v07_conditional_search_requires_true_and_only_known_states(world, records):
    context = {
        **world.context, "price_mode": known("conditional"), "discount_eligibility": records,
    }
    store_search(world, context)
    assert_search_ids(world.compare(context=context), [])


def test_v07_search_respects_time_source_and_found_ordinary_evidence(world):
    source = "synthetic-source"
    ordinary = {**world.context, "discount_eligibility": [eligibility(satisfied=None, scope=UNKNOWN_REGION)]}
    store_search(world, ordinary, at=None)
    store_search(world, ordinary, at="2026-01-03T13:00:00+00:00")
    search_id = store_search(world, ordinary)
    other_search_id = store_search(world, ordinary, source="synthetic-other-source")
    assert_search_ids(world.compare(), [search_id, other_search_id])

    response = request(world.client, "POST", "/price-evaluations", 200, {
        "positions": [world.context], "evaluation_at": EVALUATION_AT, "external_sources": [source],
    })
    [position] = response["data"]["positions"]
    assert_search_ids(position, [search_id])

    found = store_search(world, ordinary, source=source, at=EVALUATION_AT, outcome="found")
    assert_search_ids(world.compare(), [other_search_id], found=[found])


def test_v07_found_in_part_of_request_supersedes_absence_for_whole_request(world):
    broad = {
        **world.context, "quantity_max": known("60"),
        "scope": {**world.context["scope"], "location_scope": known({"kind": "any"})},
    }
    search_id = store_search(world, broad)
    found = store_search(world, world.context, at=CHANGE, outcome="found")
    assert_search_ids(world.compare(context=broad), [], found=[found])
    result = world.compare(context={**broad, "quantity_min": known("2")})
    assert_search_ids(result, [search_id])


def test_v07_found_in_broader_search_does_not_establish_a_match_in_narrow_request(world):
    search_id = store_search(world, world.context)
    broad = {**world.context, "quantity_max": known("60")}
    store_search(world, broad, at=CHANGE, outcome="found")
    assert_search_ids(world.compare(), [search_id])


def test_v07_standalone_found_evidence_remains_visible_without_a_price_fact(world):
    found = store_search(world, world.context, outcome="found")
    result = world.compare()
    assert_search_ids(result, [], found=[found])
    assert result["reference"] is None
    assert all(reason["code"] != "no_collected_evidence" for reason in result["reasons"])


def test_v07_unsupported_common_measure_cannot_support_a_search_conclusion(world):
    context = {**world.context, "common_unit": known("kg")}
    store_search(world, context)
    result = world.compare(context=context)
    assert_search_ids(result, [])
    assert "context_incomplete" in {reason["code"] for reason in result["reasons"]}
