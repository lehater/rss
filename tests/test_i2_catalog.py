import pytest

from rss import catalog_i2 as c
from rss import models as m
from rss import offer_relations as o
from rss import records as r
from rss.storage import connection, migrate, transaction
from tests.scenario_i1 import admission, evidence, known


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "synthetic.sqlite3"
    migrate(path)
    return path


def gtin(code):
    return m.Identifier(scheme="GTIN", raw_code=code, evidence=evidence("synthetic:assignment"))


@pytest.mark.parametrize(("code", "normalized"), [
    ("00000017", "00000000000017"),
    ("000000000017", "00000000000017"),
    ("0000000000017", "00000000000017"),
    ("00000000000017", "00000000000017"),
    ("00000000000018", None),
    ("００００００１７", None),
    ("0000001", None),
])
def test_normalize_gtin(code, normalized):
    assert c.normalize_gtin(code) == normalized


def test_catalog_candidates_and_historical_identifiers(database):
    payload = admission(0)
    payload["trade_item"]["identifiers"] = [gtin("00000017").model_dump()]
    body = m.AdmissionInput.model_validate(payload)
    with connection(database) as db, transaction(db, write=True):
        admitted = r.admit(db, body)
        properties = body.product.properties.model_dump()
        properties["length_mm"] = known("40")
        properties["coating"] = {"state": "unknown"}
        proposal = c.CatalogCandidatesInput(
            product=body.product.model_copy(update={"properties": m.FastenerProperties.model_validate(properties)}),
            trade_item=body.trade_item.model_copy(update={
                "identifiers": [gtin("00000000000017"), gtin("00000000000018")],
            }),
        )
        result = c.catalog_candidates(db, proposal)
        [candidate] = result.products
        assert candidate.product.product_id == admitted.product_id
        comparisons = {item.property: item.result for item in candidate.properties}
        assert comparisons["length_mm"] == "conflict"
        assert comparisons["coating"] == "unknown"
        assert result.trade_items[0].trade_item.ti_id == admitted.ti_id
        [assignment] = result.identifiers[0].assignments
        assert assignment.ti_id == admitted.ti_id
        assert assignment.raw_code == "00000017"
        assert c.current_identifiers(db, admitted.ti_id) == [gtin("00000017")]
        assert result.identifiers[1].issue == "invalid_gtin"

        with pytest.raises(r.CommandError) as duplicate:
            c.validate_identifiers(db, [gtin("0000000000017")])
        assert duplicate.value.error.code == "identifier_assignment_conflict"
        with pytest.raises(r.CommandError) as invalid:
            c.validate_identifiers(db, [gtin("00000000000018")])
        assert invalid.value.error.code == "invalid_gtin"

        correction = c.correct_identifier(db, c.IdentifierCorrectionInput(
            expected_revision=0, action="correct_identifier", identifier_id=assignment.identifier_id,
            replacement=gtin("00000000000024"), evidence=evidence("synthetic:correction"),
            reason="synthetic transcription error",
        ))
        assert correction.ti_id == admitted.ti_id
        assert c.catalog_candidates(db, proposal).identifiers[0].assignments[0].state == "erroneous"
        assert c.validate_identifiers(db, [gtin("00000000000017")])
        assert c.current_identifiers(db, admitted.ti_id) == [gtin("00000000000024")]

        c.retire_trade_item(db, admitted.ti_id, c.TradeItemRetirementInput(
            expected_revision=0, evidence=evidence("synthetic:retirement"), reason="synthetic retirement",
        ))
        assert c.trade_item_status(db, admitted.ti_id) == "retired"
        assert not c.current_identifiers(db, admitted.ti_id)
        with pytest.raises(r.CommandError) as historical:
            c.validate_identifiers(db, [gtin("00000024")])
        assert historical.value.error.details["state"] == "ended"


def test_offer_relations_preserve_unresolved_and_transitive_groups(database):
    def register(db, key, seller="synthetic:seller"):
        return r.register_offer(db, m.OfferSpec(
            external_item_id=item, seller_scope=seller,
            offer_key_scope="synthetic:offer_scope" if key else None, external_offer_key=key,
            variant_evidence=evidence("synthetic:variant"),
        )).offer_id

    def relate(db, left, right, relation, replaces_id=None):
        return o.add_offer_relation(db, o.OfferRelationInput(
            expected_revision=0, left_offer_id=left, right_offer_id=right, relation=relation, replaces_id=replaces_id,
            evidence=evidence("synthetic:relationship"), reason="synthetic grounding",
        ))

    with connection(database) as db, transaction(db, write=True):
        item = r.register_item(db, m.ExternalItemSpec(
            source="synthetic:source", identity_evidence=evidence("synthetic:item"),
        )).external_item_id
        a, b = register(db, "A"), register(db, None)
        assert o.possible_offer_duplicates(db, a) == [b]
        assert o.offer_groups(db, [a])[0].issues == ("possible_duplicate",)
        same = relate(db, a, b, "confirmed_same")
        assert relate(db, b, a, "confirmed_same").outcome == "repeated"
        assert o.offer_groups(db, [a]) == [o.OfferGroup(tuple(sorted((a, b))), (same.relation_id,), ())]
        c_offer, independent = register(db, "C"), register(db, "D", "synthetic:other_seller")
        assert o.possible_offer_duplicates(db, c_offer) == [b]

        distinct = relate(db, a, c_offer, "distinct")
        assert not o.possible_offer_duplicates(db, c_offer)
        with pytest.raises(r.CommandError) as conflict:
            relate(db, b, c_offer, "confirmed_same")
        assert conflict.value.error.details["relation_ids"] == [distinct.relation_id]

        possible = relate(db, a, c_offer, "possible_duplicate", distinct.relation_id)
        grouped = {group.offer_ids: group for group in o.offer_groups(db, [a, independent])}
        assert grouped[(independent,)].issues == ()
        assert grouped[tuple(sorted((a, b)))].issues == ("possible_duplicate",)
        assert possible.relation_id in grouped[tuple(sorted((a, b)))].relation_ids

        last = relate(db, a, c_offer, "confirmed_same", possible.relation_id)
        [group] = o.offer_groups(db, [b, c_offer])
        assert group.offer_ids == tuple(sorted((a, b, c_offer)))
        assert group.issues == ()
        assert set(group.relation_ids) == {same.relation_id, last.relation_id}
        history = {decision.relation_id: decision.active for decision in o.list_offer_relations(db, a)}
        assert history == {
            same.relation_id: True, distinct.relation_id: False, possible.relation_id: False, last.relation_id: True,
        }


def test_assortment_dispute_and_retirement_preserve_original_links(database):
    with connection(database) as db, transaction(db, write=True):
        admitted = r.admit(db, m.AdmissionInput.model_validate(admission(0)))
        position = r.include_position(db, m.AssortmentInput.model_validate({
            "expected_revision": 0, "action": "include", "ti_id": admitted.ti_id,
            "evidence": evidence("synthetic:inclusion"), "reason": "synthetic inclusion",
        }))
        assert c.position_state(db, position.position_id) == ("active", "confirmed")
        body = c.AssortmentChangeInput(
            expected_revision=0, action="dispute_identity", position_id=position.position_id,
            evidence=evidence("synthetic:dispute"), reason="synthetic conflict",
        )
        dispute = c.change_position(db, body)
        assert (dispute.state, dispute.identity_state, dispute.outcome) == ("active", "disputed", "new")
        assert c.change_position(db, body).outcome == "repeated"

        retirement = c.TradeItemRetirementInput(
            expected_revision=0, evidence=evidence("synthetic:retirement"), reason="synthetic retirement",
        )
        with pytest.raises(r.CommandError) as active_position:
            c.retire_trade_item(db, admitted.ti_id, retirement)
        assert active_position.value.error.code == "active_assortment_position"

        c.change_position(db, body.model_copy(update={"action": "retire", "reason": "synthetic retirement"}))
        assert c.position_state(db, position.position_id) == ("retired", "disputed")
        persisted = r.require_row(db, "assortment_position", position.position_id)
        assert persisted["ti_id"] == admitted.ti_id
        assert persisted["reason"] == "synthetic inclusion"
        assert c.trade_item_status(db, admitted.ti_id) == "active"

        c.retire_trade_item(db, admitted.ti_id, retirement)
        assert c.trade_item_status(db, admitted.ti_id) == "retired"


def test_conflicting_admission_rolls_back_new_product_and_accepts_distinct_form(database):
    original = admission(0)
    original["trade_item"]["identifiers"] = [gtin("00000017").model_dump()]
    with connection(database) as db, transaction(db, write=True):
        admitted = r.admit(db, m.AdmissionInput.model_validate(original))

    conflicting = admission(0, mpn="synthetic:different_article")
    conflicting["product"]["properties"]["length_mm"] = known("40")
    conflicting["trade_item"]["identifiers"] = [gtin("00000000000017").model_dump()]
    with pytest.raises(r.CommandError) as attempt:
        with connection(database) as db, transaction(db, write=True):
            r.admit(db, m.AdmissionInput.model_validate(conflicting))
    assert attempt.value.error.code == "identifier_assignment_conflict"

    pack = original["trade_item"] | {
        "package_form": known("pack"), "content_quantity": known("25"),
        "identifiers": [gtin("00000024").model_dump()],
    }
    with connection(database) as db, transaction(db, write=True):
        [only_product] = r.select_rows(db, "SELECT * FROM product")
        assert only_product["id"] == admitted.product_id
        admitted_pack = r.admit(db, m.AdmissionInput.model_validate({
            "expected_revision": 0, "choice": "new_ti", "product_id": admitted.product_id,
            "trade_item": pack, "evidence": evidence("synthetic:new package"),
        }))
        assert admitted_pack.product_id == admitted.product_id
        assert admitted_pack.ti_id != admitted.ti_id
        assert r.require_row(db, "trade_item", admitted.ti_id)["content_quantity"] == "1"
        assert r.require_row(db, "trade_item", admitted_pack.ti_id)["content_quantity"] == "25"
