"""Addressed boundary cases from the integrated SR/V review."""

from copy import deepcopy
from fractions import Fraction

import pytest

from tests.scenario_i1 import admission, evidence, known, request, result_number, trade_item
from tests.scenario_i2 import Scenario, assert_offer_reason, cost, event_scope, interval
from tests.scenario_i3 import Baseline, seed_baseline
from tests.scenario_i4 import check_row, position_result
from tests.test_i2_http import client
from tests.test_i3_evaluation import codes, comparison, evaluate


@pytest.mark.parametrize(("alteration", "ref", "votes", "reason"), [
    ("identical_unavailable", 12, 1, "unavailable"),
    ("conflicting_amount", 12, 1, "event_conflict"),
    ("conflicting_time", 12, 1, "event_conflict"),
    ("new_8", 10, 2, "superseded_observation"),
    ("relevant_unknown_time", 12, 1, "observation_time_unknown"),
])
def test_v06_exact_a04_repeat_and_new_observation(client, alteration, ref, votes, reason):
    world = Scenario(client)
    x = world.offer("v06-x")
    y = world.offer("v06-y")
    x0 = world.event("offer", x, "x0", "8", moment="2026-01-02T12:00:00Z")
    y1 = world.event("offer", y, "y1", "12", moment="2026-01-03T11:00:00Z")
    x1_body = world.observed("offer", x, "x1", "8", moment="2026-01-03T11:00:00Z",
                           availability="available" if alteration == "new_8" else "unavailable")
    if alteration == "relevant_unknown_time":
        x1_body["report"]["observed_at"] = {"state": "unknown"}
    x1 = world.write("/observations", x1_body)
    world.decision(x, event_scope(x0["event_id"], x1["event_id"]))
    world.decision(y, event_scope(y1["event_id"]))
    if alteration == "identical_unavailable":
        repeated = world.write("/observations", x1_body, status=200, changed=False)
        assert repeated["outcome"] == "repeated" and repeated["event_id"] == x1["event_id"]
    elif alteration in {"conflicting_amount", "conflicting_time"}:
        if alteration == "conflicting_amount":
            x1_body["report"]["price_facts"]["ordinary"]["amount"] = known("9")
            x1_body["report"]["context"]["availability"] = known("available")
        else:
            x1_body["report"]["observed_at"] = known("2026-01-03T11:01:00Z")
        repeated = world.write("/observations", x1_body, status=200)
        assert repeated["outcome"] == "conflict" and repeated["event_id"] == x1["event_id"]
    result = world.compare()
    cost(result, ref, votes)
    basis = assert_offer_reason(result, x, reason)
    assert x0["event_id"] != x1["event_id"]
    assert {x0["event_id"], x1["event_id"]} == set(basis["related_event_ids"])
    if alteration == "conflicting_time" or alteration == "conflicting_amount":
        assert repeated["report_id"] in basis["report_ids"]


@pytest.mark.parametrize(("alteration", "ref", "own", "required"), [
    ("conflicting_amount", 12, False, "event_conflict"),
    ("conflicting_time", 12, False, "event_conflict"),
    ("future", 12, True, "future_observation"),
    ("external_age_unknown", None, True, "age_limit_unknown"),
])
def test_v08_own_repeat_future_and_external_age(client, alteration, ref, own, required):
    world = Scenario(client, own=False)
    offer = world.offer("v08")
    source = world.event("offer", offer, "v08", "12")
    world.decision(offer, event_scope(source["event_id"]))
    world.event("position", world.position, "old", "8", moment="2026-01-02T12:00:00Z")
    body = world.observed("position", world.position, "latest", "10", moment="2026-01-03T11:00:00Z")
    latest = world.write("/observations", body)
    payload = comparison(world)
    if alteration == "external_age_unknown":
        payload["external_max_age_seconds"] = {"state": "unknown"}
    elif alteration == "future":
        world.event("position", world.position, "future", "30", moment="2026-01-03T13:00:00Z")
    else:
        if alteration == "conflicting_amount":
            body["report"]["price_facts"]["ordinary"]["amount"] = known("11")
        else:
            body["report"]["observed_at"] = known("2026-01-03T11:01:00Z")
        duplicated = world.write("/observations", body, status=200)
        assert duplicated["outcome"] == "conflict" and duplicated["event_id"] == latest["event_id"]
    [result] = evaluate(client, payload, world.revision)
    assert (result["own_cost"] is not None) is own
    assert (result["delta_pct"] is not None) is (own and ref is not None)
    if own and ref is not None:
        assert result["delta_pct"]["numerator"] == "20"
    cost(result, ref, int(ref is not None))
    reason_basis = result["offer_assessments"][0] if alteration == "external_age_unknown" else result["own_basis"]
    assert required in codes(reason_basis)


def test_v04_v05_card_proven_parallel(client):
    world = Baseline(client)
    a05 = world.add_offer("A05", "11")
    world.add_position("A05")
    check_row(position_result(world, "A05"), None, None, 0)
    world.confirm("A05")
    row = position_result(world, "A05")
    check_row(row, 11, 10, 1)
    original = deepcopy(world.read("/observations?event_id=" + a05["events"][0]["event_id"]))
    card = {"kind": "item", "id": a05["item_id"]}
    wrong = {"scope": {"kind": "unknown"}, "variant_properties": {"length_mm": known("40")},
             "evidence": evidence("synthetic:ambiguous-card-variant")}
    sent = request(client, "POST", "/external/identity-reports", 200, {"subject": card, "report": wrong})
    world.revision += 1
    assert sent["revision"] == world.revision and sent["data"]["outcome"] == "conflict"
    excluded = position_result(world, "A05")
    check_row(excluded, None, None, 0)
    [basis] = excluded["offer_assessments"]
    assert {r["code"] for r in basis["reasons"]} == {"identity_conflict"}
    assert basis["external_identity_report_ids"] == [sent["data"]["report_id"]]
    world.write("/corrections/external-identity", {
        "subject": card, "dismiss": [{"report_id": sent["data"]["report_id"], "mask": {"kind": "all"}}],
        "replacement": {
            **wrong,
            "scope": interval("2026-01-03T09:00:00Z", "2026-01-04T00:00:00Z",
                              {"key": "other-A05-variant", "evidence": evidence("synthetic:parallel-variant")}),
        }, "reason": "Synthetic proof of a parallel card variant",
        "evidence": evidence("synthetic:other-variant-not-this-offer"),
    }, guard=True)
    check_row(position_result(world, "A05"), 11, 10, 1)
    assert world.read("/observations?event_id=" + a05["events"][0]["event_id"]) == original


def test_v05_confirmed_x1_conflict_without_second_decision(client):
    world = seed_baseline(client)
    a01 = world.positions["A01"]
    x = world.offers["A01-X"]
    interval_scope = interval(
        "2026-01-03T09:00:00Z", "2026-01-04T00:00:00Z",
        {"key": "synthetic-A01-variant", "evidence": evidence("synthetic:proved-same-variant")},
    )
    subject = {"kind": "offer", "id": x["offer_id"]}
    original_report = deepcopy(x["events"][0]["body"]["report"])
    world.write("/external/identity-reports", {
        "subject": subject,
        "report": {"scope": interval_scope, "variant_properties": original_report["variant_properties"],
                   "evidence": evidence("synthetic:original-variant-proof")},
    })
    decision = world.write("/identity/decisions", {
        "subject": subject, "state": "confirmed", "ti_id": a01["ti_id"],
        "scope": interval_scope, "evidence": evidence("synthetic:confirmed-continuous-variant"),
        "reason": "Synthetic explicit proof of interval",
    }, guard=True)
    check_row(position_result(world, "A01"), 13, 30, 4)
    bad = deepcopy(original_report)
    bad["observed_at"] = known("2026-01-03T11:30:00Z")
    bad["variant_properties"]["length_mm"] = known("40")
    sent = request(client, "POST", "/observations", 200, {
        "subject": subject, "event_key": "A01-X1", "report": bad,
    })
    world.revision += 1
    assert sent["revision"] == world.revision and sent["data"]["outcome"] == "conflict"
    excluded = position_result(world, "A01")
    check_row(excluded, Fraction(44, 3), Fraction(140, 3), 3)
    [basis] = [row for row in excluded["offer_assessments"] if row["offer_id"] == x["offer_id"]]
    assert {r["code"] for r in basis["reasons"]} == {"identity_conflict", "superseded_observation"}
    assert basis["event_id"] == sent["data"]["event_id"] and decision["decision_id"] in basis["identity_decision_ids"]
    correction = world.write("/corrections/observations", {
        "event_id": sent["data"]["event_id"], "covered_report_ids": [sent["data"]["report_id"]],
        "corrected_report": {**original_report, "observed_at": bad["observed_at"]},
        "reason": "Synthetic proof of transcription error", "evidence": evidence("synthetic:verified-length-31"),
    }, guard=True)
    restored = position_result(world, "A01")
    check_row(restored, 13, 30, 4)
    [basis] = [row for row in restored["offer_assessments"] if row["offer_id"] == x["offer_id"]]
    assert basis["selected_report_id"] == correction["report_id"]
    assert basis["identity_decision_ids"] == [decision["decision_id"]]
    [stored] = world.read("/observations?event_id=" + sent["data"]["event_id"])
    by_id = {entry["report_id"]: entry["report"] for entry in stored["reports"]}
    assert by_id[sent["data"]["report_id"]]["variant_properties"]["length_mm"] == known("40")


def test_v02_real_quantity_change_gets_distinct_trade_item_and_preserves_history(client):
    world = Scenario(client)
    [original] = world.read("/catalog?id=" + world.ti)["trade_items"]
    code = {"scheme": "GTIN", "raw_code": "00000000000017", "evidence": evidence("synthetic:pack-20-code")}
    pack20 = trade_item("20", "pack")
    pack20["identifiers"] = [code]

    def admit_pack(form):
        return world.write("/catalog/admissions", {
            "choice": "new_ti", "product_id": original["product_id"], "trade_item": form,
            "evidence": evidence("synthetic:verified-pack-form"),
        }, guard=True)["ti_id"]

    first = admit_pack(pack20)
    [historical] = world.read("/catalog?id=" + first)["trade_items"]
    world.write("/catalog/trade-items/" + first + "/retirement", {
        "evidence": evidence("synthetic:pack-discontinued"), "reason": "Pack of 20 discontinued",
    }, guard=True)
    pack25 = trade_item("25", "pack")
    conflicting = request(client, "POST", "/catalog/admissions", 409, {
        "expected_revision": world.revision, "choice": "new_ti", "product_id": original["product_id"],
        "trade_item": {**pack25, "identifiers": [code]}, "evidence": evidence("synthetic:pack-25-code-conflict"),
    })
    world.read("/health")
    assert conflicting["error"]["code"] == "identifier_assignment_conflict"
    pack25["identifiers"] = [{**code, "raw_code": "00000000000024"}]
    second = admit_pack(pack25)
    assert first != second
    [retired] = world.read("/catalog?id=" + first)["trade_items"]
    [active] = world.read("/catalog?id=" + second)["trade_items"]
    assert historical["content_quantity"] == retired["content_quantity"] == known("20")
    assert retired["status"] == "retired" and active["content_quantity"] == known("25")
    assert active["product_id"] == retired["product_id"] == original["product_id"]
    assert world.read("/assortment?state=active")[0]["ti_id"] == world.ti


def test_v07_v09_proven_position_alias_uses_applicable_evidence_until_corrected(client, tmp_path):
    from tests.scenario_i5 import assert_alias_dismissals, register_alias_evidence

    world, evidence_ids = register_alias_evidence(client, tmp_path / "i2.sqlite3", legacy=False)
    assert_alias_dismissals(world, evidence_ids)


def test_v05_two_confirmations_joined_then_one_proven_unrelated(client):
    world = Baseline(client)
    a05 = world.add_offer("A05", "11")
    world.add_position("A05")
    world.add_position("A10")
    world.confirm("A05")
    check_row(position_result(world, "A05"), 11, 10, 1)
    item = world.write("/external/items", {
        "source": "synthetic-v05", "key_scope": "synthetic-card-id", "external_key": "card",
        "identity_evidence": evidence("synthetic:second-card"),
    })
    card = {"kind": "item", "id": item["external_item_id"]}
    seller = world.write("/external/offers", {
        "external_item_id": item["external_item_id"], "seller_scope": "synthetic-seller",
        "offer_key_scope": "synthetic-offer-id", "external_offer_key": "other-offer",
        "variant_evidence": evidence("synthetic:yet-unrelated-seller"),
    })
    overlapping = interval("2026-01-03T09:00:00Z", "2026-01-04T00:00:00Z", {
        "key": "synthetic-A05-variant", "evidence": evidence("synthetic:originally-claimed-variant"),
    })
    wrong = {
        "scope": overlapping,
        "variant_properties": world.positions["A10"]["own_event"]["body"]["report"]["variant_properties"],
        "evidence": evidence("synthetic:other-variant-marking"),
    }
    observed = world.write("/external/identity-reports", {"subject": card, "report": wrong})
    other = world.write("/identity/decisions", {
        "subject": card, "ti_id": world.positions["A10"]["ti_id"], "state": "confirmed",
        "scope": overlapping, "reason": "Synthetic initially matching variant claim",
        "evidence": evidence("synthetic:marking-proof"),
    }, guard=True)
    check_row(position_result(world, "A05"), 11, 10, 1)
    world.write("/offer-relations", {
        "left_offer_id": a05["offer_id"], "right_offer_id": seller["offer_id"], "relation": "confirmed_same",
        "reason": "Synthetic independently verified two representations of one offer",
        "evidence": evidence("synthetic:proved-seller-offer-equivalence"),
    }, guard=True)
    conflicted = position_result(world, "A05")
    check_row(conflicted, None, None, 0)
    [assessment] = conflicted["offer_assessments"]
    assert {r["code"] for r in assessment["reasons"]} == {"identity_conflict"}
    assert set(assessment["identity_decision_ids"]) == {a05["decision_id"], other["decision_id"]}
    world.write("/corrections/external-identity", {
        "subject": card, "dismiss": [{"report_id": observed["report_id"], "mask": {"kind": "all"}}],
        "replacement": {**wrong, "scope": interval("2026-01-03T09:00:00Z", "2026-01-04T00:00:00Z", {
            "key": "synthetic-parallel-A10", "evidence": evidence("synthetic:proved-parallel-variant"),
        })},
        "reason": "Synthetic second confirmed variant not applicable to this offer event",
        "evidence": evidence("synthetic:other-variant-proof"),
    }, guard=True)
    world.write("/identity/decisions", {
        "subject": card, "ti_id": world.positions["A10"]["ti_id"], "state": "candidate",
        "scope": overlapping, "reason": "Prior confirmation was not applicable in the claimed variant scope",
        "evidence": evidence("synthetic:other-variant-proof"),
        "replaces": [{"decision_id": other["decision_id"], "mask": {"kind": "all"}}],
    }, guard=True)
    restored = position_result(world, "A05")
    check_row(restored, 11, 10, 1)
    [retained] = world.read("/identity/decisions?id=" + other["decision_id"])
    assert retained["state"] == "confirmed" and retained["replaced_by"][0]["mask"] == {"kind": "all"}


@pytest.mark.parametrize(("relation", "expected", "votes", "reason"), [
    ("confirmed_same", 13, 4, None),
    ("possible_duplicate", Fraction(44, 3), 3, "possible_duplicate"),
    (None, Fraction(44, 3), 3, "event_conflict"),
])
def test_v06_a01_duplicate_and_conflict_keep_three_independent_votes(client, relation, expected, votes, reason):
    world = seed_baseline(client)
    original = world.offers["A01-X"]
    if relation is None:
        fact = world.add_observation("A01", "offer", original["offer_id"], "A01-X-unresolved", "9")
    else:
        duplicate = world.add_offer("A01-duplicate", "8")
        world.confirm("A01-duplicate")
        relation_id = world.write("/offer-relations", {
            "left_offer_id": original["offer_id"], "right_offer_id": duplicate["offer_id"], "relation": relation,
            "reason": "Synthetic review of a second representation",
            "evidence": evidence("synthetic:proof-for-offer-comparison"),
        }, guard=True)["relation_id"]
    result = position_result(world, "A01")
    cost(result, expected, votes)
    [basis] = [row for row in result["offer_assessments"] if original["offer_id"] in row["offer_ids"]]
    if reason is not None:
        assert reason in codes(basis)
    if relation is None:
        assert fact["report_id"] in basis["report_ids"]
    else:
        assert relation_id in basis["offer_relation_ids"]


def test_v07_a07_negative_search_is_limited_to_reported_ozon_scope(client):
    world = Baseline(client)
    world.add_position("A07")
    [context] = world.payload["positions"]
    before = position_result(world, "A07")
    assert "no_collected_evidence" in codes(before)
    evidence_id = world.write("/search-evidence", {
        "position_id": context["position_id"], "source": "Ozon",
        "observed_at": known("2026-01-03T11:00:00Z"),
        "context": {key: value for key, value in context.items() if key != "position_id"},
        "outcome": "not_found", "evidence": evidence("synthetic:searched-for-one-piece"),
    })["evidence_id"]
    within = position_result(world, "A07")
    assert within["search_evidence_ids"] == [evidence_id] and "not_found_in_reported_scope" in codes(within)
    [saved] = world.read("/search-evidence?position_id=" + context["position_id"])
    assert saved["source"] == "Ozon" and saved["context"]["quantity_max"] == known("1")

    different = {**context, "quantity_min": known("2"), "quantity_max": known("2")}
    [outside] = world.evaluate({**world.payload, "positions": [different]})["positions"]
    assert outside["search_evidence_ids"] == [] and "no_collected_evidence" in codes(outside)
    assert "not_found_in_reported_scope" not in codes(outside)


@pytest.mark.parametrize(("moment", "reference", "own", "reason"), [
    ("2026-01-01T12:00:00Z", 12, 10, None),
    ("2026-01-01T11:59:59Z", None, None, "stale_observation"),
    ("2026-01-03T13:00:00Z", None, None, "future_observation"),
])
def test_v08_exact_48_hour_limits_for_own_and_external_evidence(client, moment, reference, own, reason):
    world = Scenario(client, own=False)
    offer = world.offer("v08-boundary")
    source = world.event("offer", offer, "v08-boundary", "12", moment=moment)
    world.decision(offer, event_scope(source["event_id"]))
    own_fact = world.event("position", world.position, "own", "10", moment=moment)
    result = world.compare()
    cost(result, reference, int(reference is not None))
    if reason is None:
        assert result_number(result["own_cost"]) == own
        assert result_number(result["delta_pct"]) == 20
    else:
        assert result["own_cost"] is None and result["delta_pct"] is None
        basis = assert_offer_reason(result, offer, reason)
        for actual, fact in ((basis, source), (result["own_basis"], own_fact)):
            [excluded] = [item for item in actual["reasons"] if item["code"] == reason]
            assert {fact["event_id"], fact["report_id"]} <= set(excluded["related_ids"])


def test_v02_rejected_master_forms_leave_catalog_and_revision_unchanged(client):
    world = Scenario(client)
    before = world.read("/catalog")
    duplicate = {
        "expected_revision": world.revision, "choice": "new_ti", "product_id": before["products"][0]["product_id"],
        "trade_item": trade_item("1", "single"), "evidence": evidence("synthetic:duplicate-form-attempt"),
    }
    unknown_form = {**duplicate, "trade_item": {**duplicate["trade_item"], "content_quantity": {"state": "unknown"}}}
    unknown_product = admission(world.revision, mpn="synthetic-undetermined-product")
    unknown_product["product"]["properties"]["coating"] = {"state": "unknown"}
    for body, expected in (
        (duplicate, "existing_trade_item"),
        (unknown_form, "trade_item_form_incomplete"),
        (unknown_product, "product_properties_incomplete"),
    ):
        result = request(client, "POST", "/catalog/admissions", 409, body)
        assert result["error"]["code"] == expected
        assert world.read("/catalog") == before
