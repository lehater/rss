"""Canonical ten-position V01 baseline from System Analysis §7.1."""

from copy import deepcopy
from fractions import Fraction

from tests.scenario_i1 import (
    AT, EVALUATION_AT, PROPERTIES, SCOPE, admission, assert_empty_master, assert_preserved,
    check_stored_observation, evidence, known, observation, request, result_number, trade_item,
)
from tests.scenario_i2 import event_scope

LABELS = tuple(f"A{number:02}" for number in range(1, 11))
DISCOUNT = {"kind": "card", "key": "synthetic_card_1"}
UNKNOWN = {"state": "unknown"}

# Reference, delta (%), significance, number of independent eligible offers.
EXPECTED = {
    "A01": (13, 30, True, 4),
    "A02": (9, -10, True, 1),
    "A03": (13, 30, True, 1),
    "A04": (12, 20, True, 1),
    "A05": (None, None, None, 0),
    "A06": (None, None, None, 0),
    "A07": (None, None, None, 0),
    "A08": (11, None, None, 1),
    "A09": (11, 10, True, 1),
    "A10": (Fraction(19, 2), -5, False, 1),
}


def properties(label):
    number = int(label[1:])
    return {**PROPERTIES, "mpn": known(f"M{number:02}"), "length_mm": known(str(30 + number))}


def scope(label):
    if label == "A02":
        return SCOPE
    return {
        **SCOPE,
        "variant_scope": known({"kind": "exact", "key": f"synthetic-{label}-variant"}),
        "evidence": evidence(f"synthetic:{label}/acquisition-scope"),
    }


def discount_eligibility():
    return {
        "condition": DISCOUNT,
        "satisfied": known(True),
        "scope": scope("A03"),
        "effective_from": "2026-01-03T00:00:00+00:00",
        "effective_to": "2026-01-04T00:00:00+00:00",
        "evidence": evidence("synthetic:A03/buyer-holds-the-card-for-this-offer"),
    }


class Baseline:
    def __init__(self, client):
        self.client = client
        self.revision = request(client, "GET", "/health", 200)["revision"]
        self.positions = {}
        self.offers = {}
        self.payload = {
            "positions": [],
            "evaluation_at": EVALUATION_AT,
            "aggregate": known("mean"),
            "threshold_pct": known("10"),
            "own_max_age_seconds": known(172800),
            "external_max_age_seconds": known(172800),
        }

    def write(self, path, body, *, guard=False):
        if guard:
            body = {**body, "expected_revision": self.revision}
        response = request(self.client, "POST", path, 201, body)
        self.revision += 1
        assert response["revision"] == self.revision, response
        return response["data"]

    def read(self, path):
        response = request(self.client, "GET", path, 200)
        assert response["revision"] == self.revision, response
        return response["data"]

    def evaluate(self, payload=None):
        response = request(self.client, "POST", "/price-evaluations", 200, self.payload if payload is None else payload)
        assert response["revision"] == self.revision, response
        return response["data"]

    def add_position(self, label):
        number = label[1:]
        master = admission(self.revision, mpn=f"M{number}", reference=f"synthetic:{label}/admit-P{number}-U{number}")
        master["product"]["properties"] = properties(label)
        master["trade_item"]["evidence"] = evidence(f"synthetic:{label}/verified-single-piece-form")
        position = self.write("/catalog/admissions", master)
        assert position["outcome"] == "new", position
        position["position_id"] = self.write("/assortment/decisions", {
            "action": "include", "ti_id": position["ti_id"], "sku": label,
            "evidence": evidence(f"synthetic:{label}/include-U{number}"),
            "reason": "Synthetic assortment position with verified goods and form",
        }, guard=True)["position_id"]
        self.positions[label] = position
        self.payload["positions"].append({
            "position_id": position["position_id"],
            "common_unit": known("шт."),
            "quantity_min": known("1"),
            "quantity_max": known("60" if label == "A02" else "1"),
            "currency": known("RUB"),
            "price_mode": known("ordinary"),
            "scope": scope(label),
            "discount_eligibility": [discount_eligibility()] if label == "A03" else [],
        })
        if label != "A08":
            position["own_event"] = self.add_observation(
                label, "position", position["position_id"], "own", "10",
                conditional_price="10" if label == "A03" else None,
            )

    def add_observation(
        self, label, kind, subject_id, key, price, *, moment=AT, form="single", q="1", n="1",
        quantity="1", delivery="0", availability="available", retail_kind="retail",
        price_basis="whole_acquisition", price_reference="quoted-price", conditional_price=None,
    ):
        body = observation(
            kind, subject_id, form=form, q=q, n=n, quantity=quantity, price=price, delivery=delivery,
        )
        prefix = f"synthetic:{label}/{key}"
        body["event_key"] = prefix
        report = body["report"]
        report["observed_at"] = known(moment)
        report["raw_evidence"] = evidence(prefix + "/original-report")
        report["variant_properties"].update(properties(label))
        report["context"] = {
            "retail_kind": known(retail_kind),
            "availability": known(availability),
            "scope": scope(label),
            "evidence": evidence(prefix + "/retail-and-availability"),
        }
        price_facts = report["price_facts"]
        price_facts["ordinary"] = {
            "amount": known(price) if price is not None else UNKNOWN,
            "basis": known(price_basis),
            "evidence": evidence(f"{prefix}/{price_reference}"),
        }
        if price_basis == "per_trade_item":
            price_facts["ordinary"]["linear_for_n"] = known(True)
        price_facts["mandatory_delivery"] = known(delivery) if delivery is not None else UNKNOWN
        price_facts["delivery_evidence"] = evidence(
            prefix + ("/delivery-for-whole-acquisition" if delivery is not None else "/mandatory-delivery-unpriced")
        )
        if conditional_price is not None:
            price_facts["conditional"] = {
                "amount": known(conditional_price), "basis": known("whole_acquisition"),
                "evidence": evidence(prefix + "/price-with-card"),
            }
            price_facts["discount_condition"] = known(DISCOUNT)
        return {**self.write("/observations", body), "body": body}

    def add_offer(self, key, price, **observation_fields):
        item_id = self.write("/external/items", {
            "source": "synthetic-v01", "key_scope": "synthetic-items", "external_key": key,
            "identity_evidence": evidence(f"synthetic:{key}/distinct-item-listing"),
        })["external_item_id"]
        offer_id = self.write("/external/offers", {
            "external_item_id": item_id, "seller_scope": f"synthetic-seller-{key}",
            "offer_key_scope": "synthetic-seller-offers", "external_offer_key": key,
            "variant_evidence": evidence(f"synthetic:{key}/distinct-seller-offer"),
        })["offer_id"]
        fact = self.add_observation(key[:3], "offer", offer_id, key, price, **observation_fields)
        offer = {"offer_id": offer_id, "item_id": item_id, "events": [fact]}
        self.offers[key] = offer
        return offer

    def confirm(self, key, *, ti_id=None):
        offer = self.offers[key]
        target = self.positions[key[:3]]["ti_id"] if ti_id is None else ti_id
        offer["decision_id"] = self.write("/identity/decisions", {
            "subject": {"kind": "offer", "id": offer["offer_id"]},
            "state": "confirmed",
            "ti_id": target,
            "scope": event_scope(*(fact["event_id"] for fact in offer["events"])),
            "evidence": evidence(f"synthetic:{key}/verified-product-attributes-and-form-at-observation"),
            "reason": "Synthetic evidence verifies the full product profile and observed trade item form",
            "replaces": [],
        }, guard=True)["decision_id"]
        offer["ti_id"] = target


def seed_baseline(client):
    world = Baseline(client)
    a05 = world.add_offer("A05", "11")
    assert_empty_master(client, world.revision)
    assert world.read("/identity/decisions?subject_id=" + a05["offer_id"]) == []

    # A09 enters with the identity recognised at baseline. V09 discovers the
    # duplicate later and exercises the controlled I4 correction.
    for label in LABELS:
        world.add_position(label)

    pack = trade_item("20", "pack")
    pack["evidence"] = evidence("synthetic:A02/verified-pack-of-20-identical-pieces")
    pack_ti = world.write("/catalog/admissions", {
        "choice": "new_ti", "product_id": world.positions["A02"]["product_id"],
        "trade_item": pack, "evidence": evidence("synthetic:A02/admit-form-for-the-same-product"),
    }, guard=True)["ti_id"]

    for key, price in (("A01-X", "8"), ("A01-Y", "12"), ("A01-Z", "12"), ("A01-W", "20")):
        world.add_offer(key, price)
        world.confirm(key)

    world.add_offer("A02-pack", "480", form="pack", q="20", n="3", quantity="60", delivery="60")
    world.confirm("A02-pack", ti_id=pack_ti)
    world.add_offer("A02-bulk", "6000", n="100", quantity="100", delivery="500")
    world.confirm("A02-bulk")

    world.add_offer("A03", "12", delivery="1", conditional_price="9")
    world.confirm("A03")

    x = world.add_offer("A04-X", "8", moment="2026-01-02T12:00:00+00:00")
    x["events"].append(world.add_observation(
        "A04", "offer", x["offer_id"], "A04-X-unavailable", None, availability="unavailable",
    ))
    world.confirm("A04-X")
    world.add_offer("A04-Y", "12")
    world.confirm("A04-Y")

    a05["candidate_id"] = world.write("/identity/candidates", {
        "position_id": world.positions["A05"]["position_id"],
        "offer_id": a05["offer_id"],
        "scope": event_scope(a05["events"][0]["event_id"]),
        "evidence": evidence("synthetic:A05/unconfirmed-similar-listing"),
    })["candidate_id"]

    world.add_offer(
        "A06-wholesale", "6", retail_kind="non_retail", n="100", quantity="100",
        price_basis="per_trade_item", price_reference="6-per-piece-wholesale-minimum-100",
    )
    world.confirm("A06-wholesale")
    world.add_offer("A06-retail", "10", delivery=None)
    world.confirm("A06-retail")

    for label, price in (("A08", "11"), ("A09", "11"), ("A10", "9.5")):
        world.add_offer(label, price)
        world.confirm(label)

    return world


def number_or_none(number):
    return result_number(number) if number is not None else None


def assert_reasons(basis, *codes):
    reasons = {reason["code"]: reason for reason in basis["reasons"]}
    for code in codes:
        assert code in reasons, basis
        assert reasons[code]["message"] and reasons[code]["related_ids"], reasons[code]
    return reasons


def assert_catalog_basis(basis, ti_id, products, items):
    trade_item_record = items[ti_id]
    assert basis["ti_id"] == ti_id
    assert basis["trade_item"] == trade_item_record
    product_id = trade_item_record["product_id"]
    assert basis["product_id"] == product_id
    assert basis["product"] == products[product_id]
    assert trade_item_record["admission"]["change_id"] in basis["catalog_change_ids"]
    assert trade_item_record["admission"]["evidence"]


def assert_event_basis(basis, facts):
    assert set(basis["related_event_ids"]) == {fact["event_id"] for fact in facts}
    assert set(basis["report_ids"]) == {fact["report_id"] for fact in facts}
    assert basis["event_id"] == facts[-1]["event_id"]


def assert_ordinary_acquisition(basis, fact):
    acquisition = basis["acquisition"]
    assert acquisition["unit"] == "шт." and acquisition["currency"] == "RUB"
    assert acquisition["price_basis"] == "whole_acquisition"
    assert acquisition["price_mode"] == "ordinary" and acquisition["discount_condition"] is None
    prices = fact["body"]["report"]["price_facts"]
    quantity = Fraction(prices["Q"]["value"])
    delivery = Fraction(prices["mandatory_delivery"]["value"])
    price = Fraction(prices["ordinary"]["amount"]["value"])
    assert result_number(acquisition["quantity"]) == quantity
    assert result_number(acquisition["mandatory_delivery"]) == delivery
    assert result_number(acquisition["price"]) == price
    assert result_number(basis["cost"]) == (price + delivery) / quantity


def assert_baseline(world, result):
    assert result["evaluation_at"] == EVALUATION_AT
    assert result["aggregate"] == known("mean") and result["threshold"] == known("10")
    assert result["max_age"] == {"own_seconds": known(172800), "external_seconds": known(172800)}
    assert result["source_scope"] is None
    rows = result["positions"]
    selected = world.payload["positions"]
    assert [row["position_id"] for row in rows] == [context["position_id"] for context in selected]
    results = dict(zip(LABELS, rows, strict=True))
    catalog = world.read("/catalog")
    products = {row["product_id"]: row for row in catalog["products"]}
    items = {row["ti_id"]: row for row in catalog["trade_items"]}
    assortment_rows = world.read("/assortment")
    assortment = {row["sku"]: row for row in assortment_rows}
    assert len(products) == 10 and len(items) == 11
    assert len(assortment_rows) == len(LABELS) and set(assortment) == set(LABELS)
    assert "recommended_price" not in result and "price_recommendation" not in result

    for label, context, row in zip(LABELS, selected, rows, strict=True):
        assert_preserved(row["context"], context)
        expected_reference, expected_delta, significant, offer_count = EXPECTED[label]
        assert (
            number_or_none(row["reference"]), number_or_none(row["delta_pct"]),
            row["significant"], row["eligible_offer_count"],
        ) == (expected_reference, expected_delta, significant, offer_count), (label, row)
        assert number_or_none(row["own_cost"]) == (None if label == "A08" else 10), (label, row)
        assert row["status"] == ("full" if significant is not None else "partial"), (label, row)
        assert row["search_evidence_ids"] == []
        assert row["reference_note"] == ("One eligible offer." if offer_count == 1 else None)
        assert "recommended_price" not in row and "price_recommendation" not in row

        position = world.positions[label]
        own_basis = row["own_basis"]
        assert assortment[label]["position_id"] == position["position_id"]
        assert assortment[label]["ti_id"] == position["ti_id"]
        assert assortment[label]["identity_state"] == "confirmed"
        assert assortment[label]["evidence"]
        assert_catalog_basis(own_basis, position["ti_id"], products, items)
        assert_preserved(own_basis["product"]["properties"], properties(label))
        if label == "A08":
            assert own_basis["event_id"] is None and not own_basis["report_ids"]
            assert own_basis["result"] == "excluded"
            assert_reasons(own_basis, "own_price_missing")
        else:
            fact = position["own_event"]
            assert_event_basis(own_basis, [fact])
            assert own_basis["result"] == "used" and result_number(own_basis["cost"]) == 10
            assert_ordinary_acquisition(own_basis, fact)
            check_stored_observation(world.client, fact, fact["body"], world.revision)

        assert len(row["offer_assessments"]) == sum(key.startswith(label) for key in world.offers)
        assert sum(basis["result"] == "used" for basis in row["offer_assessments"]) == offer_count

    assessments = {
        basis["offer_id"]: basis for row in rows for basis in row["offer_assessments"]
    }
    assert set(assessments) == {offer["offer_id"] for offer in world.offers.values()}
    for key, offer in world.offers.items():
        basis = assessments[offer["offer_id"]]
        assert basis in results[key[:3]]["offer_assessments"], (key, basis)
        assert basis["offer_ids"] == [offer["offer_id"]]
        assert_event_basis(basis, offer["events"])
        if key == "A05":
            assert basis["identity_decision_ids"] == []
            assert basis["candidate_ids"] == [offer["candidate_id"]]
            assert basis["ti_id"] is None
            [candidate] = world.read("/identity/candidates?id=" + offer["candidate_id"])
            assert candidate["scope"]["event_ids"] == [basis["event_id"]] and candidate["evidence"]
        else:
            assert_catalog_basis(basis, offer["ti_id"], products, items)
            assert basis["identity_decision_ids"] == [offer["decision_id"]]
            [decision] = world.read("/identity/decisions?id=" + offer["decision_id"])
            assert set(decision["scope"]["event_ids"]) == set(basis["related_event_ids"])
            assert decision["ti_id"] == basis["ti_id"] and decision["evidence"]
            if basis["result"] == "used":
                assert_ordinary_acquisition(basis, offer["events"][-1])
        for fact in offer["events"]:
            check_stored_observation(world.client, fact, fact["body"], world.revision)

    exclusion_reasons = {
        "A02-bulk": ("quantity_outside_context",),
        "A04-X": ("unavailable", "superseded_observation"),
        "A05": ("identity_unconfirmed",),
        "A06-wholesale": ("non_retail",),
        "A06-retail": ("delivery_unknown",),
    }
    for key, codes in exclusion_reasons.items():
        basis = assessments[world.offers[key]["offer_id"]]
        assert basis["result"] == "excluded" and basis["cost"] is None, (key, basis)
        assert_reasons(basis, *codes)

    earlier, latest = world.offers["A04-X"]["events"]
    x_reasons = assert_reasons(assessments[world.offers["A04-X"]["offer_id"]], "unavailable", "superseded_observation")
    assert latest["event_id"] in x_reasons["unavailable"]["related_ids"]
    assert earlier["event_id"] in x_reasons["superseded_observation"]["related_ids"]
    assert_reasons(results["A07"], "no_collected_evidence")
    assert world.read("/search-evidence?position_id=" + results["A07"]["position_id"]) == []
    return results


def run_scenario(client):
    world = seed_baseline(client)
    result = world.evaluate()
    assert_baseline(world, result)
    return world, result
