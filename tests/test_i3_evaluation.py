from copy import deepcopy
from fractions import Fraction

import pytest

from tests.scenario_i1 import SCOPE, admission, assert_preserved, evidence, known, request, result_number, run_scenario
from tests.scenario_i2 import Scenario, assert_offer_reason, cost, event_scope, four_offers
from tests.test_i2_http import client


UNKNOWN = {"state": "unknown"}
CARD = {"kind": "card", "key": "synthetic_card_1"}


def evaluate(client, payload, revision):
    response = request(client, "POST", "/price-evaluations", 200, payload)
    assert response["revision"] == revision
    return response["data"]["positions"]


@pytest.mark.parametrize(("aggregate", "reference", "delta"), [
    ("min", 8, -20), ("max", 20, 100), ("mean", 13, 30), ("median", 12, 20),
    (None, None, None),
])
def test_v03_aggregates(client, aggregate, reference, delta):
    world = Scenario(client)
    four_offers(world)
    payload = comparison(world)
    payload["aggregate"] = known(aggregate) if aggregate is not None else UNKNOWN
    [result] = evaluate(client, payload, world.revision)
    cost(result, reference, 4)
    if delta is not None:
        assert result_number(result["delta_pct"]) == delta
        assert result["significant"] is True
    else:
        assert result["delta_pct"] is result["significant"] is None
        assert "aggregate_unknown" in codes(result)


def comparison(world):
    return {
        "positions": [world.context], "evaluation_at": "2026-01-03T12:00:00+00:00",
        "aggregate": known("mean"), "threshold_pct": known("10"),
        "own_max_age_seconds": known(172800), "external_max_age_seconds": known(172800),
    }


def codes(basis):
    return {reason["code"] for reason in basis["reasons"]}


@pytest.mark.parametrize(("changes", "price_changes", "problem"), [
    ({}, {"amount": known("160"), "basis": known("per_trade_item"), "linear_for_n": known(True)}, None),
    ({}, {"amount": known("160"), "basis": known("per_trade_item")}, "linearity_unproven"),
    ({"q": UNKNOWN, "Q": UNKNOWN}, {}, None),
    ({"q": UNKNOWN, "n": UNKNOWN, "quantity_evidence": evidence("synthetic:three-verified-packs")}, {}, None),
    ({"n": UNKNOWN, "quantity_evidence": evidence("synthetic:three-verified-packs")}, {
        "amount": known("160"), "basis": known("per_trade_item"), "linear_for_n": known(True),
    }, None),
    ({"n": UNKNOWN}, {}, "quantity_unknown"),
    ({"n": UNKNOWN, "Q": known("50"), "quantity_evidence": evidence("synthetic:reported-quantity")}, {}, "quantity_conflict"),
    ({"q": known("25"), "Q": known("75")}, {}, "trade_item_form_conflict"),
    ({"Q": known("50")}, {}, "quantity_conflict"),
    ({"n": known("1.5")}, {}, "quantity_invalid"),
    ({"n": known("0")}, {}, "quantity_invalid"),
    ({"n": known("-1")}, {}, "quantity_invalid"),
    ({"Q": known("0")}, {}, "quantity_invalid"),
    ({"Q": known("-1")}, {}, "quantity_invalid"),
    ({"q": UNKNOWN, "n": UNKNOWN, "Q": UNKNOWN}, {}, "quantity_unknown"),
    ({}, {"basis": UNKNOWN}, "price_basis_unknown"),
    ({"currency": UNKNOWN}, {}, "currency_unknown"),
    ({"currency": known("EUR")}, {}, "currency_mismatch"),
    ({}, {"amount": known("0")}, "price_not_interpretable"),
    ({}, {"amount": known("-1")}, "price_not_interpretable"),
    ({"mandatory_delivery": UNKNOWN}, {}, "delivery_unknown"),
])
def test_v03_a02_normalization_preserves_input(client, changes, price_changes, problem):
    revision, payload, baseline = run_scenario(client)
    [basis] = baseline["offer_assessments"]
    event_id = basis["event_id"]
    [event] = request(client, "GET", "/observations?event_id=" + event_id, 200)["data"]
    report = event["reports"][0]["report"]
    facts = report["price_facts"]
    facts.update(changes)
    facts["ordinary"].update(price_changes)
    corrected = request(client, "POST", "/corrections/observations", 201, {
        "event_id": event_id, "corrected_report": report, "covered_report_ids": basis["report_ids"],
        "expected_revision": revision, "reason": "Synthetic normalization variation",
        "evidence": evidence("synthetic:independent-A02-variation"),
    })["data"]
    [result] = evaluate(client, payload, revision + 1)
    if problem:
        cost(result, None, 0)
        assessed = assert_offer_reason(result, basis["offer_id"], problem)
    else:
        cost(result, 9, 1)
        assert result_number(result["delta_pct"]) == -10 and result["significant"] is True
        [assessed] = result["offer_assessments"]
        assert result_number(assessed["acquisition"]["price"]) == 480
        assert result_number(assessed["acquisition"]["quantity"]) == 60
        assert assessed["acquisition"]["price_basis"] == facts["ordinary"]["basis"]["value"]
    assert assessed["event_id"] == event_id
    assert corrected["report_id"] in assessed["report_ids"]
    assert corrected["resolution_id"] in assessed["observation_resolution_ids"]
    [stored] = request(client, "GET", "/observations?event_id=" + event_id, 200)["data"]
    by_id = {entry["report_id"]: entry["report"] for entry in stored["reports"]}
    assert_preserved(by_id[corrected["report_id"]], report)
    assert by_id[basis["report_ids"][0]]["price_facts"]["ordinary"]["amount"] == known("480.0000")


@pytest.mark.parametrize(("state", "reference", "problem"), [
    ("true", 10, None), ("false", None, "discount_not_applicable"),
    ("unknown", None, "discount_condition_unknown"), ("mismatch", None, "discount_condition_unknown"),
    ("conflict", None, "discount_condition_unknown"), ("expired", None, "discount_condition_unknown"),
    ("price_missing", None, "price_missing"), ("delivery_unknown", None, "delivery_unknown"),
    ("ordinary", 13, None),
])
def test_v03_conditional_requires_current_explicit_eligibility(client, state, reference, problem):
    world = Scenario(client, own=False)
    offer = world.offer("card")
    for kind, subject, ordinary, conditional, delivery in (
        ("position", world.position, "10", "10", "0"), ("offer", offer, "12", "9", "1")
    ):
        obs = world.observed(kind, subject, "card-price", ordinary)
        facts = obs["report"]["price_facts"]
        facts["mandatory_delivery"] = UNKNOWN if kind == "offer" and state == "delivery_unknown" else known(delivery)
        facts["discount_condition"] = known(CARD)
        facts["conditional"] = deepcopy(facts["ordinary"])
        facts["conditional"]["amount"] = UNKNOWN if kind == "offer" and state == "price_missing" else known(conditional)
        fact = world.write("/observations", obs)
        if kind == "offer":
            world.decision(offer, event_scope(fact["event_id"]))
    context = deepcopy(world.context)
    if state != "ordinary":
        context["price_mode"] = known("conditional")
        eligibility = {
            "condition": CARD if state != "mismatch" else {**CARD, "key": "another-card"},
            "satisfied": UNKNOWN if state == "unknown" else known(state != "false"),
            "scope": context["scope"], "effective_from": "2026-01-03T00:00:00Z",
            "effective_to": "2026-01-04T00:00:00Z" if state != "expired" else "2026-01-03T12:00:00Z",
            "evidence": evidence("synthetic:eligibility-under-the-card-terms"),
        }
        context["discount_eligibility"] = [eligibility]
        if state == "conflict":
            context["discount_eligibility"].append({**eligibility, "satisfied": known(False)})
    result = world.compare(context=context)
    cost(result, reference, int(reference is not None))
    if problem:
        assert_offer_reason(result, offer, problem)
    else:
        assert result_number(result["delta_pct"]) == (0 if state == "true" else 30)
        [basis] = result["offer_assessments"]
        assert basis["acquisition"]["discount_condition"] == (CARD if state == "true" else None)


@pytest.mark.parametrize(("amount", "economic_basis"), [("0", False), ("-1", False), ("0", True), ("-1", True)])
def test_v07_nonpositive_own_price_never_produces_delta(client, amount, economic_basis):
    world = Scenario(client, own=False)
    offer = world.offer("confirmed")
    offered = world.event("offer", offer, "offer-11", "11")
    world.decision(offer, event_scope(offered["event_id"]))
    obs = world.observed("position", world.position, "own", amount)
    if economic_basis:
        obs["report"]["price_facts"]["economic_basis"] = {
            "description": "Complete synthetic retail acquisition price",
            "evidence": evidence("synthetic:verified-total-price-for-this-acquisition"),
        }
    world.write("/observations", obs)
    result = world.compare()
    cost(result, 11, 1)
    assert result["status"] == "partial"
    assert result["delta_pct"] is result["significant"] is None
    if economic_basis:
        assert result_number(result["own_cost"]) == int(amount)
        assert "own_basis_nonpositive" in codes(result)
    else:
        assert result["own_cost"] is None
        assert "price_not_interpretable" in codes(result)


@pytest.mark.parametrize(("price", "threshold", "delta", "significant"), [
    ("9.5", "10", Fraction(-5), False), ("9.5", "5", Fraction(-5), True),
    ("9.0001", "10", Fraction(-9999, 1000), False), ("9", "10", Fraction(-10), True),
    ("9.0000001", "10", Fraction(-9999999, 1000000), False),
    ("13", "0", Fraction(30), None), ("13", "-1", Fraction(30), None), ("13", None, Fraction(30), None),
])
def test_v10_threshold_uses_exact_delta(client, price, threshold, delta, significant):
    world = Scenario(client)
    offer = world.offer("threshold")
    fact = world.event("offer", offer, "threshold", price)
    world.decision(offer, event_scope(fact["event_id"]))
    payload = comparison(world)
    if threshold is not None:
        payload["threshold_pct"] = known(threshold)
    else:
        del payload["threshold_pct"]
    [result] = evaluate(client, payload, world.revision)
    assert result_number(result["delta_pct"]) == delta
    assert result["significant"] is significant
    if price == "9.0000001":
        assert result["delta_pct"]["display"] == "-10.0000"
    if significant is None:
        assert "threshold_invalid_or_unknown" in codes(result)
    assert result["offer_assessments"][0]["event_id"] == fact["event_id"]


def test_v07_selection_preserves_order_and_rejects_bad_ids(client):
    revision, payload, first = run_scenario(client)
    # Use another product so one evaluation can distinguish its own offer set.
    second_ti = request(client, "POST", "/catalog/admissions", 201, admission(revision, mpn="synthetic-second"))["data"]["ti_id"]
    revision += 1
    second_id = request(client, "POST", "/assortment/decisions", 201, {
        "action": "include", "ti_id": second_ti, "expected_revision": revision,
        "evidence": evidence("synthetic:second"), "reason": "Another synthetic selected row",
    })["data"]["position_id"]
    revision += 1
    original = payload["positions"][0]
    second = {**original, "position_id": second_id, "scope": SCOPE}
    payload["positions"] = [second, original]
    missing, found = evaluate(client, payload, revision)
    assert found == first
    assert missing["position_id"] == second_id and missing["status"] == "undefined"
    assert {"own_price_missing", "no_collected_evidence"} <= codes(missing)
    for position, status in ((original, 422), ({**second, "position_id": "unregistered"}, 404)):
        request(client, "POST", "/price-evaluations", status, {**payload, "positions": [original, position]})
    request(client, "POST", "/assortment/decisions", 201, {
        "action": "retire", "position_id": second_id, "expected_revision": revision,
        "evidence": evidence("synthetic:retired"), "reason": "Retire synthetic position",
    })
    request(client, "POST", "/price-evaluations", 409, payload)


@pytest.mark.parametrize(("changes", "problem"), [
    ({"quantity_max": UNKNOWN}, "context_incomplete"),
    ({"quantity_min": known("2")}, "context_conflict"),
    ({"currency": UNKNOWN}, "context_incomplete"),
    ({"price_mode": UNKNOWN}, "context_incomplete"),
])
def test_v07_incomplete_context_blocks_even_partial_reference(client, changes, problem):
    world = Scenario(client, own=False)
    offer_id = world.offer("partial-reference")
    fact = world.event("offer", offer_id, "with-price", "11")
    world.decision(offer_id, event_scope(fact["event_id"]))
    cost(world.compare(), 11, 1)
    result = world.compare(context={**world.context, **changes})
    cost(result, None, 0)
    assert result["status"] == "undefined"
    assert problem in codes(result)
    assert_offer_reason(result, offer_id, problem)


def test_v03_agreeing_reports_select_proof_for_the_requested_price(client):
    world = Scenario(client, own=False)
    offer_id = world.offer("agreeing-reports")
    ordinary = world.observed("offer", offer_id, "one-event", "12")
    prices = ordinary["report"]["price_facts"]
    prices["conditional"] = {"amount": known("9"), "basis": known("whole_acquisition")}
    prices["discount_condition"] = known(CARD)
    first = world.write("/observations", ordinary)
    world.decision(offer_id, event_scope(first["event_id"]))

    conditional = deepcopy(ordinary)
    prices = conditional["report"]["price_facts"]
    del prices["ordinary"]["evidence"]
    prices["conditional"]["evidence"] = evidence("synthetic:only-conditional-price-proven")
    prices["quantity_evidence"] = evidence("synthetic:already-known-quantity")
    repeat = world.write("/observations", conditional, status=200)
    assert repeat["outcome"] == "updated" and repeat["event_id"] == first["event_id"]

    result = world.compare()
    cost(result, 12, 1)
    [basis] = result["offer_assessments"]
    assert basis["selected_report_id"] == first["report_id"]
    assert set(basis["report_ids"]) == {first["report_id"], repeat["report_id"]}

    context = {
        **world.context, "price_mode": known("conditional"),
        "discount_eligibility": [{
            "condition": CARD, "satisfied": known(True), "scope": world.context["scope"],
            "effective_from": "2026-01-03T00:00:00Z", "effective_to": "2026-01-04T00:00:00Z",
            "evidence": evidence("synthetic:holds-card"),
        }],
    }
    result = world.compare(context=context)
    cost(result, 9, 1)
    assert result["offer_assessments"][0]["selected_report_id"] == repeat["report_id"]


def test_v03_agreeing_repeat_without_scope_proof_does_not_hide_proven_other_region(client):
    world = Scenario(client)
    offer_id = world.offer("different-region")
    inside = world.event("offer", offer_id, "in-requested-region", "8")
    other_scope = {**world.context["scope"], "location_scope": known({"kind": "exact", "key": "other-region"})}
    outside = world.observed(
        "offer", offer_id, "in-other-region", "12",
        moment="2026-01-03T11:00:00+00:00", scope=other_scope,
    )
    other = world.write("/observations", outside)
    world.decision(offer_id, event_scope(inside["event_id"], other["event_id"]))
    cost(world.compare(), 8, 1)

    weaker_repeat = deepcopy(outside)
    del weaker_repeat["report"]["context"]["scope"]["evidence"]
    repeat = world.write("/observations", weaker_repeat, status=200)
    assert repeat["outcome"] == "updated"
    result = world.compare()
    cost(result, 8, 1)
    [basis] = result["offer_assessments"]
    assert basis["selected_report_id"] == inside["report_id"]
    assert {"different_context"} <= codes(basis)
    assert repeat["report_id"] in basis["report_ids"]
