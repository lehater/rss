from typing import Literal

from . import catalog_corrections as cc
from . import catalog_i2 as c
from . import event_links as e
from . import identity
from . import identity_models as i
from . import models as m
from . import offer_relations as relations
from . import records as r
from . import search


EntityType = Literal["product", "trade_item", "position", "event", "offer", "item"]
TABLES = {
    "product": "product", "trade_item": "trade_item", "position": "assortment_position",
    "event": "observation_event", "offer": "offer", "item": "external_item",
}


class RecordedDecision(m.Model):
    evidence: m.Evidence
    reason: m.Text
    actor: Literal["S2"]
    decided_at: m.Timestamp


class ProductChange(m.Model):
    product_id: m.ID
    surviving_product_id: m.ID | None
    before: m.FastenerProperties
    after: m.FastenerProperties | None


class TradeItemChange(m.Model):
    ti_id: m.ID
    surviving_ti_id: m.ID | None
    retirement_id: m.ID | None
    before: m.TradeItemSpec
    after: m.TradeItemSpec | None


class PositionChange(m.Model):
    position_id: m.ID
    previous_ti_id: m.ID
    ti_id: m.ID
    previous_state: c.TradeItemStatus
    state: c.TradeItemStatus
    previous_identity_state: c.PositionIdentity
    identity_state: c.PositionIdentity
    previous_duplicate_of: m.ID | None
    duplicate_of: m.ID | None


class CatalogCorrection(RecordedDecision):
    correction_id: m.ID
    action: Literal[
        "correct_properties", "retire_duplicate", "retire_position_duplicate", "relink_position", "resolve_position_identity",
    ]
    products: list[ProductChange]
    trade_items: list[TradeItemChange]
    positions: list[PositionChange]
    decisions: list[i.IdentityRead]
    dismissed_candidate_ids: list[m.ID]
    dismissed_search_evidence_ids: list[m.ID]


class AssortmentDecision(RecordedDecision):
    decision_id: m.ID
    position_id: m.ID
    action: Literal["include", "retire", "dispute_identity"]
    state: c.TradeItemStatus
    identity_state: c.PositionIdentity
    original_ti_id: m.ID | None = None


class IdentifierCorrection(RecordedDecision):
    correction_id: m.ID
    old_identifier_id: m.ID
    new_identifier_id: m.ID


class TradeItemRetirement(RecordedDecision):
    retirement_id: m.ID
    ti_id: m.ID


class HistoryRead(m.Model):
    products: list[m.ProductRead] = []
    trade_items: list[m.TradeItemRead] = []
    positions: list[m.PositionRead] = []
    assortment_decisions: list[AssortmentDecision] = []
    catalog_corrections: list[CatalogCorrection] = []
    identifiers: list[c.IdentifierAssignment] = []
    identifier_corrections: list[IdentifierCorrection] = []
    trade_item_retirements: list[TradeItemRetirement] = []
    events: list[m.EventRead] = []
    event_links: list[e.EventLinkRead] = []
    decisions: list[i.IdentityRead] = []
    external_identity: i.ExternalIdentityRead | None = None
    offer_relations: list[relations.OfferRelationRead] = []
    search_evidence: list[search.SearchRead] = []
    candidate_ids: list[m.ID] = []


def decision_proof(row, date="decided_at"):
    return {"evidence": r.decode_evidence(row["evidence"]), "reason": row["reason"],
            "actor": row["actor"], "decided_at": row[date]}


def catalog_correction(db, correction_id):
    row = r.require_row(db, "catalog_correction", correction_id)
    products = []
    for item in r.select_rows(db, "SELECT * FROM product_correction", correction_id=correction_id):
        products.append(ProductChange(
            product_id=item["product_id"], surviving_product_id=item["surviving_product_id"],
            before=m.FastenerProperties.model_validate_json(item["before_properties"]),
            after=m.FastenerProperties.model_validate_json(item["after_properties"]) if item["after_properties"] else None,
        ))
    trade_items = []
    for item in r.select_rows(db, "SELECT * FROM trade_item_correction", correction_id=correction_id):
        trade_items.append(TradeItemChange(
            ti_id=item["ti_id"], surviving_ti_id=item["surviving_ti_id"], retirement_id=item["retirement_id"],
            before=m.TradeItemSpec.model_validate_json(item["before_form"]),
            after=m.TradeItemSpec.model_validate_json(item["after_form"]) if item["after_form"] else None,
        ))
    return CatalogCorrection(
        correction_id=correction_id, action=row["action"], **decision_proof(row, "recorded_at"),
        products=products, trade_items=trade_items,
        positions=[PositionChange(**{field: item[field] for field in PositionChange.model_fields})
                   for item in r.select_rows(db, "SELECT * FROM position_correction", correction_id=correction_id)],
        decisions=[decision for item in r.select_rows(db, "SELECT * FROM catalog_correction_decision", correction_id=correction_id)
                   for decision in identity.list_identity_decisions(db, decision_id=item["decision_id"])],
        dismissed_candidate_ids=[item["candidate_id"] for item in
                                 r.select_rows(db, "SELECT * FROM candidate_link_dismissal", correction_id=correction_id)],
        dismissed_search_evidence_ids=[item["evidence_id"] for item in
                                       r.select_rows(db, "SELECT * FROM search_evidence_dismissal", correction_id=correction_id)],
    )


def append_catalog_history(db, result, ti_ids, product_ids, position_ids):
    change_ids = set()
    for product_id in sorted(product_ids):
        result.products.append(r.product_read(db, r.require_row(db, "product", product_id)))
        change_ids.update(row["correction_id"] for row in db.execute(
            "SELECT correction_id FROM product_correction WHERE product_id = ? OR surviving_product_id = ?",
            (product_id, product_id),
        ))
    for ti_id in sorted(ti_ids):
        result.trade_items.append(r.trade_item_read(db, r.require_row(db, "trade_item", ti_id)))
        result.decisions.extend(identity.list_identity_decisions(db, ti_id=ti_id))
        result.trade_item_retirements.extend(
            TradeItemRetirement(retirement_id=item["id"], ti_id=ti_id, **decision_proof(item))
            for item in r.select_rows(db, "SELECT * FROM trade_item_retirement", ti_id=ti_id)
        )
        result.identifiers.extend(c.identifier_assignment(item) for item in
                                  r.select_rows(db, "SELECT * FROM ti_identifier", ti_id=ti_id))
        result.identifier_corrections.extend(
            IdentifierCorrection(correction_id=item["id"], old_identifier_id=item["old_identifier_id"],
                                 new_identifier_id=item["new_identifier_id"], **decision_proof(item))
            for item in db.execute(
                "SELECT correct.* FROM ti_identifier_correction AS correct"
                " JOIN ti_identifier AS old ON correct.old_identifier_id = old.id WHERE old.ti_id = ? ORDER BY correct.id",
                (ti_id,),
            )
        )
        change_ids.update(item["correction_id"] for item in db.execute(
            "SELECT correction_id FROM trade_item_correction WHERE ti_id = ? OR surviving_ti_id = ?",
            (ti_id, ti_id),
        ))
    for position_id in position_ids:
        pos = r.require_row(db, "assortment_position", position_id)
        result.positions.append(r.position_read(db, pos))
        result.assortment_decisions.append(AssortmentDecision(
            decision_id=position_id, position_id=position_id, original_ti_id=pos["ti_id"],
            action="include", state="active", identity_state="confirmed", **decision_proof(pos),
        ))
        for item in r.select_rows(db, "SELECT * FROM assortment_decision", position_id=position_id):
            result.assortment_decisions.append(AssortmentDecision(
                decision_id=item["id"], position_id=position_id, action=item["action"],
                state=item["state"], identity_state=item["identity_state"], **decision_proof(item),
            ))
        change_ids.update(item["correction_id"] for item in db.execute(
            "SELECT correction_id FROM position_correction WHERE position_id = ? OR previous_duplicate_of = ?",
            (position_id, position_id),
        ))
        result.search_evidence.extend(search.read_search(db, position_id, None))
        result.candidate_ids.extend(item["id"] for item in
                                    r.select_rows(db, "SELECT id FROM candidate_link", position_id=position_id))
    result.catalog_corrections = sorted((catalog_correction(db, item) for item in change_ids),
                                        key=lambda change: (change.decided_at, change.correction_id))


def read_history(db, entity_type, record_id):
    row = r.require_row(db, TABLES[entity_type], record_id)
    result = HistoryRead()
    ti_ids, product_ids = set(), set()
    positions, events = (), []
    match entity_type:
        case "product":
            product_ids.add(record_id)
            ti_ids.update(item["id"] for item in r.select_rows(db, "SELECT id FROM trade_item", product_id=record_id))
        case "trade_item":
            product_ids.add(row["product_id"])
            ti_ids.add(record_id)
        case "position":
            positions = cc.position_group(db, record_id)
            for position_id in positions:
                ti_ids.update(item[0] for item in db.execute(
                    "SELECT ti_id FROM assortment_position WHERE id = ?"
                    " UNION SELECT ti_id FROM position_correction WHERE position_id = ?",
                    (position_id, position_id),
                ))
                events.extend(item["id"] for item in
                              r.select_rows(db, "SELECT id FROM observation_event", position_id=position_id))
            product_ids.update(r.require_row(db, "trade_item", ti_id)["product_id"] for ti_id in ti_ids)
        case "event":
            events = [record_id]
        case "offer" | "item":
            subject = i.Subject(kind=entity_type, id=record_id)
            result.decisions = identity.list_identity_decisions(db, subject=subject)
            result.external_identity = identity.list_external_identity(db, subject=subject)
            events = [item["id"] for item in identity.subject_events(db, subject)]
            if entity_type == "offer":
                result.offer_relations = relations.list_offer_relations(db, record_id)
    append_catalog_history(db, result, ti_ids, product_ids, positions)
    linked_ids = {alias for event_id in events for alias in e.event_ids(db, event_id)}
    result.events = [r.event_read(db, r.require_row(db, "observation_event", event_id)) for event_id in sorted(linked_ids)]
    links = {link.change_id: link for event_id in linked_ids for link in e.read_event_links(db, event_id)}
    result.event_links = [links[key] for key in sorted(links)]
    return result
