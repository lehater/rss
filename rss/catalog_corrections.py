from typing import Annotated, Literal

from pydantic import Field, model_validator

from . import catalog_i2 as c
from . import event_links as e
from . import identity
from . import identity_models as i
from . import models as m
from . import records as r
from .storage import now


class CorrectionInput(m.Model):
    expected_revision: m.Revision
    evidence: m.Evidence
    reason: m.Text


class RelinkPosition(m.Model):
    position_id: m.ID
    ti_id: m.ID
    identity_state: c.PositionIdentity


class RelinkPositionInput(CorrectionInput, RelinkPosition):
    action: Literal["relink_position"]


class ResolvePositionInput(CorrectionInput):
    action: Literal["resolve_position_identity"]
    position_id: m.ID


class PositionDuplicateProof(m.Model):
    duplicate_position_id: m.ID
    surviving_position_id: m.ID
    identity_state: c.PositionIdentity | None = None
    event_links: list[e.EventLinkProof] = Field(default_factory=list, max_length=64)


class PositionDuplicateInput(CorrectionInput, PositionDuplicateProof):
    action: Literal["retire_position_duplicate"]


class TradeItemDuplicate(m.Model):
    ti_id: m.ID
    surviving_ti_id: m.ID


class MasterCorrectionInput(CorrectionInput):
    identity_decisions: list[i.IdentityInput] = Field(default_factory=list, max_length=64)


class RetireDuplicateInput(MasterCorrectionInput):
    action: Literal["retire_duplicate"]
    duplicate_product_id: m.ID
    surviving_product_id: m.ID
    trade_items: Annotated[list[TradeItemDuplicate], Field(min_length=1, max_length=64)]
    positions: list[RelinkPosition] = Field(default_factory=list, max_length=64)
    position_duplicates: list[PositionDuplicateProof] = Field(default_factory=list, max_length=64)


class CorrectPropertiesInput(MasterCorrectionInput):
    action: Literal["correct_properties"]
    product_id: m.ID | None = None
    properties: m.FastenerProperties | None = None
    ti_id: m.ID | None = None
    form: m.TradeItemSpec | None = None

    @model_validator(mode="after")
    def select_target(self):
        if self.product_id is not None and self.properties is not None and self.ti_id is None and self.form is None:
            return self
        if self.ti_id is not None and self.form is not None and self.product_id is None and self.properties is None:
            if not self.form.identifiers:
                return self
        raise ValueError("Provide either product properties or trade item form without identifier changes.")


class CorrectionWrite(m.Model):
    correction_id: m.ID
    positions: list[m.PositionRead] = Field(default_factory=list)
    decision_ids: list[m.ID] = Field(default_factory=list)
    event_link_ids: list[m.ID] = Field(default_factory=list)


def conflict(code, message, **details):
    raise r.CommandError(409, code, message, **details)


def current_position(db, position_id):
    return db.execute(
        "SELECT * FROM current_position_correction WHERE position_id = ?", (position_id,),
    ).fetchone()


def position_ti(db, row):
    change = current_position(db, row["id"])
    return change["ti_id"] if change is not None else row["ti_id"]


def position_group(db, position_id):
    current = current_position(db, position_id)
    survivor = current["duplicate_of"] if current is not None and current["duplicate_of"] else position_id
    aliases = db.execute(
        "SELECT position_id FROM current_position_correction WHERE duplicate_of = ? ORDER BY position_id",
        (survivor,),
    )
    return (survivor, *(row["position_id"] for row in aliases))


def positions_for_ti(db, ti_id):
    return db.execute(
        "SELECT p.* FROM assortment_position AS p LEFT JOIN current_position_correction AS cc"
        " ON cc.position_id = p.id WHERE coalesce(cc.ti_id, p.ti_id) = ? ORDER BY p.id",
        (ti_id,),
    ).fetchall()


def active_positions(db, ti_id):
    return [row for row in positions_for_ti(db, ti_id) if c.position_state(db, row["id"])[0] == "active"]


def require_active_position(db, position_id):
    row = r.require_row(db, "assortment_position", position_id)
    if c.position_state(db, position_id)[0] == "retired":
        group = position_group(db, position_id)
        details = {"surviving_position_id": group[0]} if group[0] != position_id else {}
        conflict("position_retired", "Select an active assortment position.", position_id=position_id, **details)
    return row


def surviving_product(db, product_id):
    return db.execute(
        "SELECT surviving_product_id FROM product_duplicate WHERE product_id = ?", (product_id,),
    ).fetchone()


def require_active_product(db, product_id):
    row = r.require_row(db, "product", product_id)
    if surviving_product(db, product_id):
        conflict("product_retired", "The product is retired.", product_id=product_id)
    return row


def record_position(db, correction_id, row, *, ti_id, state, identity_state, duplicate_of=None):
    position_id = row["id"]
    latest = c.latest_position_decision(db, position_id)
    before = r.position_read(db, row)
    db.execute(
        "INSERT INTO position_correction (correction_id, position_id, previous_ti_id, ti_id,"
        " previous_state, state, previous_identity_state, identity_state, previous_duplicate_of, duplicate_of,"
        " assortment_sequence) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (correction_id, position_id, before.ti_id, ti_id, before.state, state,
         before.identity_state, identity_state, before.duplicate_of, duplicate_of,
         latest["sequence"] if latest is not None else 0),
    )


def relink(db, correction_id, body):
    row = require_active_position(db, body.position_id)
    target = c.require_active_trade_item(db, body.ti_id)
    previous = position_ti(db, row)
    if any(other["id"] != body.position_id for other in active_positions(db, body.ti_id)):
        conflict("position_exists", "Resolve the existing assortment position before relinking.", ti_id=body.ti_id)
    if previous != body.ti_id and len(position_group(db, body.position_id)) > 1:
        old = r.require_row(db, "trade_item", previous)
        if not same_trade_item(db, old, target):
            conflict("position_group_mismatch", "The new trade item conflicts with the established position group.")
    if previous != body.ti_id:
        dismiss_position_evidence(db, correction_id, body.position_id)
    record_position(db, correction_id, row, ti_id=body.ti_id, state="active", identity_state=body.identity_state)
    return [row["id"]]


def dismiss_position_evidence(db, correction_id, position_id):
    members = [(correction_id, member) for member in position_group(db, position_id)]
    db.executemany(
        "INSERT INTO search_evidence_dismissal SELECT evidence.id, ? FROM search_evidence AS evidence"
        " WHERE evidence.position_id = ? AND NOT EXISTS"
        " (SELECT 1 FROM search_evidence_dismissal WHERE evidence_id = evidence.id)",
        members,
    )
    db.executemany(
        "INSERT INTO candidate_link_dismissal SELECT candidate.id, ? FROM candidate_link AS candidate"
        " WHERE candidate.position_id = ? AND NOT EXISTS"
        " (SELECT 1 FROM candidate_link_dismissal WHERE candidate_id = candidate.id)",
        members,
    )


def same_trade_item(db, left, right):
    left_product = r.require_row(db, "product", left["product_id"])
    right_product = r.require_row(db, "product", right["product_id"])
    properties = c.compare_properties(
        r.product_read(db, left_product).properties, r.product_read(db, right_product).properties,
        set(m.FastenerProperties.model_fields) - {"mpn"},
    )
    forms = c.compare_properties(
        r.trade_item_read(db, left), r.trade_item_read(db, right),
        ("content_quantity", "unit", "package_form"),
    )
    # S2 proves that the differing reference code was never a distinct product.
    return all(item.result == "match" for item in [*properties, *forms])


def require_consistent_position_group(db, survivor_id):
    members = position_group(db, survivor_id)
    if len(members) < 2:
        return
    trade_items = [
        r.require_row(db, "trade_item", position_ti(db, r.require_row(db, "assortment_position", item)))
        for item in members
    ]
    if any(not same_trade_item(db, trade_items[0], item) for item in trade_items[1:]):
        conflict("position_group_mismatch", "The established position group has conflicting trade items.",
                 position_id=survivor_id)


def retire_position_duplicate(db, correction_id, body):
    duplicate = require_active_position(db, body.duplicate_position_id)
    survivor = require_active_position(db, body.surviving_position_id)
    if duplicate["id"] == survivor["id"]:
        conflict("same_position", "Provide distinct assortment positions.")
    source_ti = r.require_row(db, "trade_item", position_ti(db, duplicate))
    target_ti = c.require_active_trade_item(db, position_ti(db, survivor))
    if not same_trade_item(db, source_ti, target_ti):
        conflict("position_group_mismatch", "The trade items do not establish the same verified form and product.")
    members = position_group(db, duplicate["id"])
    for member in members:
        row = r.require_row(db, "assortment_position", member)
        record_position(
            db, correction_id, row, ti_id=position_ti(db, row), state="retired",
            identity_state=c.position_state(db, member)[1], duplicate_of=survivor["id"],
        )
    identity_state = body.identity_state
    if identity_state is None:
        states = (c.position_state(db, member)[1] for member in (survivor["id"], duplicate["id"]))
        identity_state = "disputed" if "disputed" in states else "confirmed"
    record_position(db, correction_id, survivor, ti_id=target_ti["id"], state="active",
                    identity_state=identity_state)
    require_consistent_position_group(db, survivor["id"])
    group = position_group(db, survivor["id"])
    link_ids = []
    for proof in body.event_links:
        for event_id in (proof.event_id, proof.same_event_as):
            if r.require_row(db, "observation_event", event_id)["position_id"] not in group:
                conflict("event_subject_mismatch", "The event is outside the corrected position group.")
        link = e.link_same_event(db, e.LinkSameEventInput(
            action="link_same_event", expected_revision=body.expected_revision, **proof.model_dump(),
        ))
        link_ids.append(link.change_id)
    return [survivor["id"], *members], link_ids


def dependent_decisions(db, ti_ids):
    for ti_id in ti_ids:
        for decision in identity.list_identity_decisions(db, ti_id=ti_id):
            if decision.state == "confirmed" and not any(
                isinstance(entry.mask, i.FullMask) for entry in decision.replaced_by
            ):
                yield decision.decision_id


def apply_identity_decisions(db, correction_id, body, affected):
    covered = {
        replacement.decision_id for decision in body.identity_decisions for replacement in decision.replaces
        if isinstance(replacement.mask, i.FullMask)
    }
    missing = set(affected) - covered
    if missing:
        conflict("decisions_require_review", "Explicitly replace each affected confirmation.",
                 decision_ids=sorted(missing))
    ids = []
    for decision in body.identity_decisions:
        if decision.expected_revision != body.expected_revision or not decision.replaces or not any(
            replacement.decision_id in affected for replacement in decision.replaces
        ):
            conflict("invalid_dependent_decision", "Review only affected confirmations in this correction.")
        decision_id = identity.confirm_identity(db, decision).decision_id
        db.execute("INSERT INTO catalog_correction_decision VALUES (?, ?)", (correction_id, decision_id))
        ids.append(decision_id)
    return ids


def correct_properties(db, correction_id, body):
    if body.product_id is not None:
        row = require_active_product(db, body.product_id)
        manufacturer, mpn = r.verified_product_keys(body.properties)
        existing = db.execute(
            "SELECT id FROM product WHERE manufacturer = ? AND mpn = ? AND id <> ?",
            (manufacturer, mpn, row["id"]),
        ).fetchone()
        if existing:
            conflict("existing_product", "Review the existing product before correction.", product_id=existing["id"])
        after = body.properties.model_dump_json(exclude_unset=True)
        db.execute("UPDATE product SET verified_properties = ?, manufacturer = ?, mpn = ? WHERE id = ?",
                   (after, manufacturer, mpn, row["id"]))
        db.execute("INSERT INTO product_correction VALUES (?, ?, NULL, ?, ?)",
                   (correction_id, row["id"], row["verified_properties"], after))
        ti_ids = [ti["id"] for ti in r.select_rows(db, "SELECT id FROM trade_item", product_id=row["id"])]
    else:
        row = c.require_active_trade_item(db, body.ti_id)
        quantity, unit, package = r.verified_form_keys(body.form)
        existing = db.execute(
            "SELECT id FROM trade_item WHERE product_id = ? AND content_quantity = ? AND unit = ?"
            " AND package_form = ? AND id <> ?",
            (row["product_id"], quantity, unit, package, row["id"]),
        ).fetchone()
        if existing:
            conflict("existing_trade_item", "Review the existing trade item before correction.", ti_id=existing["id"])
        after = body.form.model_copy(update={"evidence": body.evidence}).model_dump_json(exclude_unset=True)
        db.execute("UPDATE trade_item SET verified_form = ?, content_quantity = ?, unit = ?, package_form = ? WHERE id = ?",
                   (after, quantity, unit, package, row["id"]))
        db.execute("INSERT INTO trade_item_correction VALUES (?, ?, NULL, NULL, ?, ?)",
                   (correction_id, row["id"], row["verified_form"], after))
        ti_ids = [row["id"]]
    position_ids = {
        position_group(db, position["id"])[0] for ti_id in ti_ids for position in positions_for_ti(db, ti_id)
        if c.position_state(db, position_group(db, position["id"])[0])[0] == "active"
    }
    for position_id in sorted(position_ids):
        require_consistent_position_group(db, position_id)
        row = r.require_row(db, "assortment_position", position_id)
        dismiss_position_evidence(db, correction_id, position_id)
        record_position(db, correction_id, row, ti_id=position_ti(db, row), state="active", identity_state="disputed")
    active_tis = [ti_id for ti_id in ti_ids if c.trade_item_status(db, ti_id) == "active"]
    return sorted(position_ids), apply_identity_decisions(db, correction_id, body, set(dependent_decisions(db, active_tis)))


def retire_duplicate(db, correction_id, body):
    duplicate = require_active_product(db, body.duplicate_product_id)
    survivor = require_active_product(db, body.surviving_product_id)
    if duplicate["id"] == survivor["id"]:
        conflict("same_product", "Provide distinct products.")
    current = {
        row["id"]: row for row in r.select_rows(db, "SELECT * FROM trade_item", product_id=duplicate["id"])
        if c.trade_item_status(db, row["id"]) == "active"
    }
    pairs = {pair.ti_id: pair.surviving_ti_id for pair in body.trade_items}
    if set(current) != pairs.keys() or len(pairs) != len(body.trade_items) or len(set(pairs.values())) != len(pairs):
        conflict("duplicate_trade_items_incomplete", "Review all active forms with distinct surviving trade items.")
    for ti_id, target_id in pairs.items():
        target = c.require_active_trade_item(db, target_id)
        if target["product_id"] != survivor["id"] or not same_trade_item(db, current[ti_id], target):
            conflict("different_trade_item", "Distinct product properties or pack forms cannot be merged.",
                     ti_id=ti_id, surviving_ti_id=target_id)
    reviewed_positions, links = [], []
    for proof in body.position_duplicates:
        source = require_active_position(db, proof.duplicate_position_id)
        target = require_active_position(db, proof.surviving_position_id)
        if pairs.get(position_ti(db, source)) != position_ti(db, target):
            conflict("position_target_mismatch", "Review the position duplicate against its surviving trade item.")
        reviewed, saved_links = retire_position_duplicate(db, correction_id, PositionDuplicateInput(
            action="retire_position_duplicate", expected_revision=body.expected_revision,
            evidence=body.evidence, reason=body.reason, **proof.model_dump(),
        ))
        reviewed_positions.extend(reviewed)
        links.extend(saved_links)
    positions = {row["id"]: ti_id for ti_id in pairs for row in active_positions(db, ti_id)}
    if set(positions) != {item.position_id for item in body.positions} or len(positions) != len(body.positions):
        conflict("positions_require_review", "Explicitly review each affected active position.",
                 position_ids=sorted(positions))
    for item in body.positions:
        if pairs[positions[item.position_id]] != item.ti_id:
            conflict("position_target_mismatch", "Use the reviewed surviving trade item.")
        relink(db, correction_id, item)
    for ti_id, target_id in pairs.items():
        retirement = c.retire_trade_item(db, ti_id, c.TradeItemRetirementInput(
            expected_revision=body.expected_revision, evidence=body.evidence, reason=body.reason,
        ))
        db.execute("INSERT INTO trade_item_duplicate VALUES (?, ?)", (ti_id, target_id))
        db.execute("INSERT INTO trade_item_correction VALUES (?, ?, ?, ?, ?, NULL)",
                   (correction_id, ti_id, target_id, retirement.retirement_id, current[ti_id]["verified_form"]))
    db.execute("INSERT INTO product_duplicate VALUES (?, ?)", (duplicate["id"], survivor["id"]))
    db.execute("INSERT INTO product_correction VALUES (?, ?, ?, ?, NULL)",
               (correction_id, duplicate["id"], survivor["id"], duplicate["verified_properties"]))
    decisions = apply_identity_decisions(db, correction_id, body, set(dependent_decisions(db, pairs)))
    return [*dict.fromkeys([*reviewed_positions, *positions])], decisions, links


def correct_catalog(db, body):
    r.expect_revision(db, body.expected_revision)
    correction_id = r.new_id()
    db.execute("INSERT INTO catalog_correction VALUES (?, ?, ?, ?, 'S2', ?)",
               (correction_id, body.action, r.encode_evidence(body.evidence), body.reason, now()))
    decisions, links = [], []
    match body:
        case RelinkPositionInput():
            positions = relink(db, correction_id, body)
        case ResolvePositionInput():
            row = require_active_position(db, body.position_id)
            ti_id = position_ti(db, row)
            c.require_active_trade_item(db, ti_id)
            require_consistent_position_group(db, row["id"])
            record_position(db, correction_id, row, ti_id=ti_id, state="active", identity_state="confirmed")
            positions = [row["id"]]
        case PositionDuplicateInput():
            positions, links = retire_position_duplicate(db, correction_id, body)
        case CorrectPropertiesInput():
            positions, decisions = correct_properties(db, correction_id, body)
        case RetireDuplicateInput():
            positions, decisions, links = retire_duplicate(db, correction_id, body)
    return CorrectionWrite(
        correction_id=correction_id, decision_ids=decisions, event_link_ids=links,
        positions=[r.position_read(db, r.require_row(db, "assortment_position", item)) for item in positions],
    )
