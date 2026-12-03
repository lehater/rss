"""Synthetic I2 fixtures shared by pytest and a real HTTP client."""

from fractions import Fraction

from tests.scenario_i1 import (
    EVALUATION_AT, SCOPE, admission, evidence, evaluate, known, observation, request, result_number,
)

T0 = "2026-01-03T10:00:00+00:00"
CHANGE = "2026-01-03T11:00:00+00:00"
BEFORE_CHANGE = "2026-01-03T10:59:59+00:00"
VARIANT = {"key": "synthetic-variant-a", "evidence": evidence("synthetic:variant-a")}
SCOPE_A = {**SCOPE, "variant_scope": known({"kind": "exact", "key": VARIANT["key"]})}


def event_scope(*ids):
    return {"kind": "events", "event_ids": list(ids), "evidence": evidence("synthetic:explicit-events")}


def interval(start, stop, signature=VARIANT):
    return {
        "kind": "variant_interval", "variant_signature": signature,
        "effective_from": start, "effective_to": stop, "evidence": evidence("synthetic:variant-interval"),
    }


def cost(position, expected, votes):
    actual = position["reference"]
    assert (result_number(actual) if actual is not None else None) == expected, position
    assert position["eligible_offer_count"] == votes, position


class Scenario:
    def __init__(self, client, *, own=True):
        self.client = client
        self.revision = request(client, "GET", "/health", 200)["revision"]
        master = admission(self.revision)
        self.properties = master["product"]["properties"]
        self.ti = self.write("/catalog/admissions", master)["ti_id"]
        self.position = self.write("/assortment/decisions", {
            "action": "include", "ti_id": self.ti, "sku": "synthetic-I2",
            "evidence": evidence("synthetic:I2/assortment"), "reason": "Synthetic selection",
        }, guard=True)["position_id"]
        self.context = {
            "position_id": self.position, "common_unit": known("шт."),
            "quantity_min": known("1"), "quantity_max": known("1"), "currency": known("RUB"),
            "price_mode": known("ordinary"), "scope": SCOPE_A, "discount_eligibility": [],
        }
        if own:
            self.event("position", self.position, "own", "10.00")

    def read(self, path):
        response = request(self.client, "GET", path, 200)
        assert response["revision"] == self.revision
        return response["data"]

    def write(self, path, body, *, guard=False, status=201, changed=True):
        if guard:
            body = {**body, "expected_revision": self.revision}
        response = request(self.client, "POST", path, status, body)
        self.revision += int(changed)
        assert response["revision"] == self.revision, response
        return response["data"]

    def offer(self, label, *, existing_item=None, source="synthetic-source"):
        item_id = existing_item or self.write("/external/items", {
            "source": source, "key_scope": "synthetic-catalog", "external_key": label,
            "identity_evidence": evidence("synthetic:item/" + label),
        })["external_item_id"]
        offer_id = self.write("/external/offers", {
            "external_item_id": item_id, "seller_scope": "synthetic-seller-" + label,
            "offer_key_scope": "synthetic-offers", "external_offer_key": label,
            "variant_evidence": evidence("synthetic:offer/" + label),
        })["offer_id"]
        return offer_id

    def observed(self, kind, subject_id, key, price, *, moment=T0, scope=SCOPE_A, availability="available"):
        body = observation(kind, subject_id, form="single", q="1", n="1", quantity="1", price=price, delivery="0")
        body["event_key"] = key
        body["report"]["observed_at"] = known(moment) if moment is not None else {"state": "unknown"}
        body["report"]["context"]["scope"] = scope
        body["report"]["context"]["availability"] = known(availability)
        return body

    def event(self, kind, subject_id, key, price, *, status=201, **kwargs):
        return self.write("/observations", self.observed(kind, subject_id, key, price, **kwargs), status=status)

    def decision(self, offer_id, scope, *, state="confirmed", replaces=(), ti=None):
        body = {
            "subject": {"kind": "offer", "id": offer_id}, "state": state, "scope": scope,
            "evidence": evidence("synthetic:decision/" + state), "reason": "Synthetic decision",
            "replaces": list(replaces),
        }
        if state in ("candidate", "confirmed"):
            body["ti_id"] = ti or self.ti
        return self.write("/identity/decisions", body, guard=True)["decision_id"]

    def compare(self, *, moment=EVALUATION_AT, context=None, own_age=172800, external_age=172800):
        return evaluate(self.client, {
            "positions": [context or self.context], "evaluation_at": moment, "aggregate": known("mean"),
            "threshold_pct": known("10"), "own_max_age_seconds": known(own_age),
            "external_max_age_seconds": known(external_age),
        }, self.revision)


def assert_offer_reason(result, offer_id, code):
    [assessment] = [row for row in result["offer_assessments"] if offer_id in (row["offer_ids"] or [row["offer_id"]])]
    assert code in {reason["code"] for reason in assessment["reasons"]}, assessment
    return assessment


def four_offers(scenario):
    references = {}
    for label, amount in (("x", "8"), ("y", "12"), ("z", "12"), ("w", "20")):
        offer = scenario.offer(label)
        event_id = scenario.event("offer", offer, label + "-price", amount)["event_id"]
        scenario.decision(offer, event_scope(event_id))
        references[label] = (offer, event_id)
    return references


def standalone_and_change(client):
    scenario = Scenario(client)
    offers = four_offers(scenario)
    offer_id, event_id = offers["x"]
    subject = {"kind": "offer", "id": offer_id}
    cost(scenario.compare(), 13, 4)
    bad = {
        "scope": {"kind": "unknown"},
        "variant_properties": {"length_mm": known("40")},
        "observed_at": known(CHANGE),
        "evidence": evidence("synthetic:standalone-conflicting-marking"),
    }
    bad_id = scenario.write("/external/identity-reports", {"subject": subject, "report": bad}, status=200)["report_id"]
    result = scenario.compare()
    cost(result, Fraction(44, 3), 3)
    conflict = assert_offer_reason(result, offer_id, "identity_conflict")
    assert bad_id in conflict["external_identity_report_ids"]
    assert conflict["event_id"] == event_id

    good = {
        **bad,
        "variant_properties": {"length_mm": known("32")},
        "evidence": evidence("synthetic:standalone-corrected-marking"),
    }
    correction = scenario.write("/corrections/external-identity", {
        "subject": subject, "dismiss": [{"report_id": bad_id, "mask": {"kind": "all"}}],
        "replacement": good, "evidence": evidence("synthetic:bad-reading-proven-erroneous"),
        "reason": "The original marking was misread",
    }, guard=True)
    cost(scenario.compare(), 13, 4)
    history = scenario.read("/external/identity-reports?subject_id=" + offer_id)
    assert {row["report_id"] for row in history["reports"]} == {bad_id, correction["replacement_report_id"]}
    assert history["resolutions"][0]["dismiss"][0]["report_id"] == bad_id

    change = scenario.write("/corrections/external-identity", {
        "subject": subject, "variant_change": {
            "kind": "replaced", "affected_offer_id": offer_id, "old_variant_signature": known(VARIANT),
            "effective_at": known(CHANGE), "evidence": evidence("synthetic:same-offer-variant-ended"),
        }, "evidence": evidence("synthetic:proved-continuity-end"), "reason": "Actual replacement",
    }, guard=True)
    cost(scenario.compare(moment=BEFORE_CHANGE), 13, 4)
    at_change = scenario.compare(moment=CHANGE)
    cost(at_change, Fraction(44, 3), 3)
    replaced = assert_offer_reason(at_change, offer_id, "variant_replaced")
    assert change["resolution_id"] in replaced["variant_change_ids"]
    cost(scenario.compare(), Fraction(44, 3), 3)
    events = scenario.read("/observations?subject_kind=offer&subject_id=" + offer_id)
    assert [row["event_id"] for row in events] == [event_id]
    return scenario, subject, change["resolution_id"]
