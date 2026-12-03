"""Shared synthetic fixture and HTTP assertions for the positive A02 fragment."""

from fractions import Fraction


AT = "2026-01-03T11:00:00+00:00"
EVALUATION_AT = "2026-01-03T12:00:00+00:00"


def known(value):
    return {"state": "known", "value": value}


def evidence(reference):
    return [{"source": "synthetic-S2", "reference": reference}]


PROPERTIES = {
    key: known(value)
    for key, value in {
        "manufacturer": "FICT", "mpn": "M02", "length_mm": "32",
        "diameter_mm": "4", "thread_type": "R", "material": "S", "coating": "Z",
    }.items()
}
SCOPE = {
    "buyer_scope": known({"kind": "exact", "key": "synthetic_consumer"}),
    "location_scope": known({"kind": "exact", "key": "synthetic_region_1"}),
    "fulfillment_scope": known({"kind": "exact", "key": "delivery"}),
    "variant_scope": {"state": "not_applicable"},
    "evidence": evidence("synthetic:area-and-no-variant-restriction"),
}


def trade_item(quantity, form):
    return {
        "content_quantity": known(quantity),
        "unit": known("шт."),
        "package_form": known(form),
        "identifiers": [],
        "evidence": evidence("synthetic:A02/form/" + form),
    }


def admission(revision, *, mpn="M02", reference="synthetic:A02/admit-own-master"):
    return {
        "expected_revision": revision,
        "choice": "new_product_and_ti",
        "product": {
            "profile_id": "synthetic_fastener", "profile_version": 1,
            "properties": {**PROPERTIES, "mpn": known(mpn)},
            "evidence": evidence("synthetic:product/" + mpn),
        },
        "trade_item": trade_item("1", "single"),
        "evidence": evidence(reference),
    }


def observation(kind, local_id, *, form, q, n, quantity, price, delivery):
    return {
        "subject": {"kind": kind, "id": local_id},
        "event_key": "synthetic:A02/" + kind,
        "report": {
            "observed_at": known(AT),
            "raw_evidence": evidence("synthetic:A02/receipt/" + kind),
            "variant_properties": {
                **PROPERTIES,
                "package_form": known(form),
                "content_quantity": known(q),
                "unit": known("шт."),
            },
            "claimed_identifiers": [],
            "context": {
                "retail_kind": known("retail"), "availability": known("available"),
                "scope": SCOPE,
                "evidence": evidence("synthetic:A02/retail-and-availability/" + kind),
            },
            "price_facts": {
                "currency": known("RUB"),
                "q": known(q), "unit": known("шт."),
                "n": known(n), "Q": known(quantity),
                "ordinary": {
                    "amount": known(price), "basis": known("whole_acquisition"),
                    "evidence": evidence("synthetic:A02/whole-acquisition/" + kind),
                },
                "mandatory_delivery": known(delivery),
                "delivery_evidence": evidence("synthetic:A02/delivery/" + kind),
            },
        },
    }


def request(client, method, path, status, payload=None):
    response = client.request(
        method, "/api/v1" + path, **({"json": payload} if payload is not None else {})
    )
    assert response.status_code == status, (path, response.status_code, response.text)
    return response.json()


def result_number(value):
    assert set(value) == {"numerator", "denominator", "display"}, value
    assert all(isinstance(part, str) for part in value.values()), value
    return Fraction(int(value["numerator"]), int(value["denominator"]))


def evaluate(client, payload, revision):
    response = request(client, "POST", "/price-evaluations", 200, payload)
    assert response["revision"] == revision, response
    [position] = response["data"]["positions"]
    return position


def run_scenario(client):
    revision = 0

    def write(path, payload):
        nonlocal revision
        response = request(client, "POST", path, 201, payload)
        revision += 1
        assert response["revision"] == revision, response
        return response["data"]

    item_id = write("/external/items", {
        "source": "synthetic_source",
        "key_scope": "synthetic_items",
        "external_key": "synthetic_A02",
        "identity_evidence": evidence("synthetic:A02/item"),
    })["external_item_id"]
    offer_id = write("/external/offers", {
        "external_item_id": item_id,
        "seller_scope": "synthetic_seller",
        "offer_key_scope": "synthetic_seller_offers",
        "external_offer_key": "synthetic_A02_pack",
        "variant_evidence": evidence("synthetic:A02/offer-identity"),
    })["offer_id"]
    external = observation(
        "offer", offer_id, form="pack", q="20", n="3", quantity="60",
        price="480.0000", delivery="60.00",
    )
    offer_fact = write("/observations", external)
    persisted_report = check_stored_observation(client, offer_fact, external, revision)
    assert_empty_master(client, revision)
    assert request(client, "GET", "/identity/decisions?subject_id=" + offer_id, 200)["data"] == []
    repeated = request(client, "POST", "/observations", 200, external)
    assert repeated["revision"] == revision
    assert repeated["data"]["outcome"] == "repeated"
    assert repeated["data"]["report_id"] == offer_fact["report_id"]
    repeated = request(client, "POST", "/observations", 200, {
        "subject": external["subject"],
        "event_id": offer_fact["event_id"],
        "report": persisted_report,
    })
    assert repeated["revision"] == revision
    assert repeated["data"] == {
        "event_id": offer_fact["event_id"], "report_id": offer_fact["report_id"],
        "outcome": "repeated", "issues": [],
    }

    own_master = write("/catalog/admissions", admission(revision))
    pack_master = write("/catalog/admissions", {
        "expected_revision": revision, "choice": "new_ti",
        "product_id": own_master["product_id"], "trade_item": trade_item("20", "pack"),
        "evidence": evidence("synthetic:A02/admit-pack-for-the-same-product"),
    })
    position_payload = {
        "expected_revision": revision, "action": "include", "ti_id": own_master["ti_id"],
        "sku": "synthetic_A02", "evidence": evidence("synthetic:A02/include"),
        "reason": "Synthetic position selected for comparison",
    }
    position_id = write("/assortment/decisions", position_payload)["position_id"]
    stale = request(client, "POST", "/assortment/decisions", 409, position_payload)
    assert stale["error"]["code"]

    own = observation(
        "position", position_id, form="single", q="1", n="1", quantity="1",
        price="10.00", delivery="0",
    )
    own_fact = write("/observations", own)
    payload = {
        "positions": [{
            "position_id": position_id, "common_unit": known("шт."),
            "quantity_min": known("1"), "quantity_max": known("60"),
            "currency": known("RUB"), "price_mode": known("ordinary"),
            "scope": SCOPE, "discount_eligibility": [],
        }],
        "evaluation_at": EVALUATION_AT,
        "aggregate": known("mean"),
        "threshold_pct": known("10"),
        "own_max_age_seconds": known(172800),
        "external_max_age_seconds": known(172800),
    }
    unconfirmed = evaluate(client, payload, revision)
    assert unconfirmed["reference"] is None and unconfirmed["eligible_offer_count"] == 0

    decision_id = write("/identity/decisions", {
        "expected_revision": revision, "subject": {"kind": "offer", "id": offer_id},
        "state": "confirmed", "ti_id": pack_master["ti_id"],
        "scope": {
            "kind": "events", "event_ids": [offer_fact["event_id"]],
            "evidence": evidence("synthetic:A02/offer-event-scope"),
        },
        "evidence": evidence("synthetic:A02/explicit-product-and-pack-confirmation"),
        "reason": "The package and product in the observed event were verified synthetically",
        "replaces": [],
    })["decision_id"]

    decisions = request(client, "GET", "/identity/decisions?ti_id=" + pack_master["ti_id"], 200)
    assert decisions["revision"] == revision
    [decision] = decisions["data"]
    assert decision["decision_id"] == decision_id and decision["actor"] == "S2"
    assert decision["scope"]["event_ids"] == [offer_fact["event_id"]]

    position = evaluate(client, payload, revision)
    assert position["position_id"] == position_id and position["status"] == "full", position
    assert result_number(position["own_cost"]) == 10
    assert result_number(position["reference"]) == 9
    assert result_number(position["delta_pct"]) == -10
    assert position["significant"] is True and position["eligible_offer_count"] == 1
    assert_basis(position, own_fact, offer_fact, decision_id, offer_id)
    for basis in [position["own_basis"], *position["offer_assessments"]]:
        catalog = request(client, "GET", "/catalog?id=" + basis["ti_id"], 200)
        assert catalog["revision"] == revision
        [trade_item_record] = catalog["data"]["trade_items"]
        assert trade_item_record == basis["trade_item"]
        assert trade_item_record["admission"]["change_id"] in basis["catalog_change_ids"]
        assert trade_item_record["admission"]["evidence"]
        assert trade_item_record["admission"]["actor"] == "S2"
    check_stored_observation(client, own_fact, own, revision)
    check_stored_observation(client, offer_fact, external, revision)
    return revision, payload, position


def assert_empty_master(client, revision):
    catalog = request(client, "GET", "/catalog", 200)
    assortment = request(client, "GET", "/assortment", 200)
    assert catalog["revision"] == assortment["revision"] == revision
    assert catalog["data"] == {"products": [], "trade_items": []}
    assert assortment["data"] == []


def check_stored_observation(client, fact, original, revision):
    read = request(client, "GET", "/observations?event_id=" + fact["event_id"], 200)
    assert read["revision"] == revision
    [event] = read["data"]
    assert event["event_id"] == fact["event_id"] and event["subject"] == original["subject"]
    assert event["event_key"] == original["event_key"]
    [report] = event["reports"]
    assert report["report_id"] == fact["report_id"]
    assert_preserved(report["report"], original["report"])
    return report["report"]


def assert_preserved(stored, original):
    """Check all submitted fields, allowing explicit defaults in the API response."""
    if isinstance(original, dict):
        for key, value in original.items():
            assert_preserved(stored[key], value)
    elif isinstance(original, list):
        assert len(stored) == len(original)
        for actual, expected in zip(stored, original, strict=True):
            assert_preserved(actual, expected)
    else:
        assert stored == original


def assert_basis(position, own_fact, offer_fact, decision_id, offer_id):
    own = position["own_basis"]
    assert own["event_id"] == own_fact["event_id"] and own_fact["report_id"] in own["report_ids"]
    [offer] = position["offer_assessments"]
    assert offer["offer_id"] == offer_id and offer["event_id"] == offer_fact["event_id"]
    assert offer_fact["report_id"] in offer["report_ids"]
    assert decision_id in offer["identity_decision_ids"]
