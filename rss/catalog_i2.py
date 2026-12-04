from collections.abc import Iterable
from fractions import Fraction
import re
from sqlite3 import Connection, Row
from typing import Literal

from pydantic import model_validator

from . import models as m
from . import records as r
from .storage import now


type TradeItemStatus = Literal["active", "retired"]
type PositionIdentity = Literal["confirmed", "disputed"]


class CatalogCandidatesInput(m.Model):
    product: m.ProductSpec | None = None
    trade_item: m.TradeItemSpec | None = None

    @model_validator(mode="after")
    def requires_specification(self):
        if self.product is None and self.trade_item is None:
            raise ValueError("Provide a product or trade item specification.")
        return self


class PropertyComparison(m.Model):
    property: str
    result: Literal["match", "conflict", "unknown"]


class ProductCandidate(m.Model):
    product: m.ProductRead
    properties: list[PropertyComparison]


class TradeItemCandidate(m.Model):
    trade_item: m.TradeItemRead
    form: list[PropertyComparison]


class IdentifierAssignment(m.Identifier):
    identifier_id: m.ID
    ti_id: m.ID
    normalized_code: str
    state: Literal["confirmed", "ended", "erroneous"]
    decided_at: m.Timestamp


class IdentifierCandidate(m.Model):
    identifier: m.Identifier
    normalized_code: str | None
    issue: Literal["invalid_gtin", "identifier_scheme_unsupported"] | None
    assignments: list[IdentifierAssignment]


class CatalogCandidatesRead(m.Model):
    products: list[ProductCandidate]
    trade_items: list[TradeItemCandidate]
    identifiers: list[IdentifierCandidate]


class AssortmentChangeInput(m.Model):
    expected_revision: m.Revision
    action: Literal["retire", "dispute_identity"]
    position_id: m.ID
    evidence: m.Evidence
    reason: m.Text


class PositionChangeWrite(m.Model):
    position_id: m.ID
    state: TradeItemStatus
    identity_state: PositionIdentity
    outcome: Literal["new", "repeated"]


class IdentifierCorrectionInput(m.Model):
    expected_revision: m.Revision
    action: Literal["correct_identifier"]
    identifier_id: m.ID
    replacement: m.Identifier
    evidence: m.Evidence
    reason: m.Text


class IdentifierCorrectionWrite(m.Model):
    correction_id: m.ID
    ti_id: m.ID
    identifier_id: m.ID


class TradeItemRetirementInput(m.Model):
    expected_revision: m.Revision
    evidence: m.Evidence
    reason: m.Text


class TradeItemRetirementWrite(m.Model):
    retirement_id: m.ID
    ti_id: m.ID
    status: Literal["retired"] = "retired"
    outcome: Literal["new", "repeated"]


def normalize_gtin(code: str) -> str | None:
    if len(code) not in (8, 12, 13, 14) or not re.fullmatch(r"[0-9]+", code):
        return None
    checksum = sum(int(digit) * (3 if index % 2 else 1) for index, digit in enumerate(reversed(code)))
    return code.zfill(14) if checksum % 10 == 0 else None


def identifier_status(identifier: m.Identifier) -> tuple[str | None, str | None]:
    if identifier.scheme.lower() != "gtin":
        return None, "identifier_scheme_unsupported"
    normalized = normalize_gtin(identifier.raw_code)
    return (normalized, None) if normalized is not None else (None, "invalid_gtin")


def validate_identifiers(
    db: Connection, identifiers: Iterable[m.Identifier],
) -> tuple[tuple[m.Identifier, str], ...]:
    validated = []
    codes = set()
    for identifier in identifiers:
        code, issue = identifier_status(identifier)
        if issue is not None:
            raise r.CommandError(409, issue, "The claimed identifier cannot be assigned to the master.")
        if code in codes:
            raise r.CommandError(409, "duplicate_identifier", "The specification repeats the same normalized identifier.")
        existing = db.execute(
            "SELECT id, ti_id, state FROM ti_identifier WHERE normalized_code = ? AND state <> 'erroneous'",
            (code,),
        ).fetchone()
        if existing is not None:
            raise r.CommandError(
                409, "identifier_assignment_conflict", "Review the prior trusted assignment of this GTIN.",
                identifier_id=existing["id"], ti_id=existing["ti_id"], state=existing["state"],
                normalized_code=code,
            )
        codes.add(code)
        validated.append((identifier, code))
    return tuple(validated)


def add_identifiers(
    db: Connection, ti_id: str, identifiers: Iterable[tuple[m.Identifier, str]],
) -> list[str]:
    ids = []
    for identifier, code in identifiers:
        identifier_id = r.new_id()
        db.execute(
            "INSERT INTO ti_identifier VALUES (?, ?, ?, ?, ?, 'confirmed', ?, ?)",
            (identifier_id, ti_id, identifier.scheme, identifier.raw_code, code,
             r.encode_evidence(identifier.evidence), now()),
        )
        ids.append(identifier_id)
    return ids


def identifier_assignment(row: Row) -> IdentifierAssignment:
    return IdentifierAssignment(
        identifier_id=row["id"], ti_id=row["ti_id"], scheme=row["scheme"], raw_code=row["raw_code"],
        normalized_code=row["normalized_code"], state=row["state"],
        evidence=r.decode_evidence(row["evidence"]), decided_at=row["decided_at"],
    )


def current_identifiers(db: Connection, ti_id: str) -> list[m.Identifier]:
    return [
        m.Identifier(scheme=row["scheme"], raw_code=row["raw_code"], evidence=r.decode_evidence(row["evidence"]))
        for row in db.execute(
            "SELECT * FROM ti_identifier WHERE ti_id = ? AND state = 'confirmed' ORDER BY normalized_code",
            (ti_id,),
        )
    ]


def claimed_identifier_problems(
    db: Connection, ti_id: str, identifiers: Iterable[m.Identifier],
) -> list[str]:
    confirmed_codes = {
        row["normalized_code"]
        for row in db.execute("SELECT normalized_code FROM ti_identifier WHERE ti_id = ? AND state = 'confirmed'", (ti_id,))
    }
    problems = []
    for identifier in identifiers:
        code, issue = identifier_status(identifier)
        if issue is not None:
            problems.append(issue)
            continue
        conflicting = db.execute(
            "SELECT 1 FROM ti_identifier WHERE normalized_code = ? AND ti_id <> ? AND state <> 'erroneous'",
            (code, ti_id),
        ).fetchone()
        if conflicting is not None or (confirmed_codes and code not in confirmed_codes):
            problems.append("identifier_assignment_conflict")
    return list(dict.fromkeys(problems))


def trade_item_status(db: Connection, ti_id: str) -> TradeItemStatus:
    return "retired" if db.execute("SELECT 1 FROM trade_item_retirement WHERE ti_id = ?", (ti_id,)).fetchone() else "active"


def require_active_trade_item(db: Connection, ti_id: str) -> Row:
    ti = r.require_row(db, "trade_item", ti_id)
    if trade_item_status(db, ti_id) == "retired":
        raise r.CommandError(409, "trade_item_retired", "The trade item is retired.", ti_id=ti_id)
    return ti


def correct_identifier(db: Connection, body: IdentifierCorrectionInput) -> IdentifierCorrectionWrite:
    r.expect_revision(db, body.expected_revision)
    previous = r.require_row(db, "ti_identifier", body.identifier_id)
    ti_id = previous["ti_id"]
    require_active_trade_item(db, ti_id)
    if previous["state"] != "confirmed":
        raise r.CommandError(409, "identifier_not_current", "Only a current identifier assignment can be corrected.")
    validated = validate_identifiers(db, [body.replacement])
    decided_at = now()
    db.execute("UPDATE ti_identifier SET state = 'erroneous' WHERE id = ?", (body.identifier_id,))
    [identifier_id] = add_identifiers(db, ti_id, validated)
    correction_id = r.new_id()
    db.execute(
        "INSERT INTO ti_identifier_correction VALUES (?, ?, ?, ?, ?, 'S2', ?)",
        (correction_id, body.identifier_id, identifier_id, r.encode_evidence(body.evidence), body.reason, decided_at),
    )
    return IdentifierCorrectionWrite(correction_id=correction_id, ti_id=ti_id, identifier_id=identifier_id)


def retire_trade_item(
    db: Connection, ti_id: str, body: TradeItemRetirementInput,
) -> TradeItemRetirementWrite:
    r.expect_revision(db, body.expected_revision)
    r.require_row(db, "trade_item", ti_id)
    retired = db.execute("SELECT id FROM trade_item_retirement WHERE ti_id = ?", (ti_id,)).fetchone()
    if retired is not None:
        return TradeItemRetirementWrite(retirement_id=retired["id"], ti_id=ti_id, outcome="repeated")
    from .catalog_corrections import active_positions

    positions = active_positions(db, ti_id)
    if positions:
        raise r.CommandError(
            409, "active_assortment_position", "Retire the assortment position before retiring its trade item.",
            position_id=positions[0]["id"],
        )
    retirement_id = r.new_id()
    db.execute(
        "INSERT INTO trade_item_retirement VALUES (?, ?, ?, ?, 'S2', ?)",
        (retirement_id, ti_id, r.encode_evidence(body.evidence), body.reason, now()),
    )
    db.execute("UPDATE ti_identifier SET state = 'ended' WHERE ti_id = ? AND state = 'confirmed'", (ti_id,))
    return TradeItemRetirementWrite(retirement_id=retirement_id, ti_id=ti_id, outcome="new")


def latest_position_decision(db: Connection, position_id: str) -> Row | None:
    return db.execute(
        "SELECT * FROM assortment_decision WHERE position_id = ? ORDER BY sequence DESC LIMIT 1", (position_id,),
    ).fetchone()


def position_decision(db: Connection, position_id: str, correction: Row | None) -> Row | None:
    latest = latest_position_decision(db, position_id)
    if correction is not None and (latest is None or latest["sequence"] <= correction["assortment_sequence"]):
        return db.execute(
            "SELECT p.state, p.identity_state, cc.evidence, cc.reason, cc.actor, cc.recorded_at AS decided_at"
            " FROM position_correction AS p JOIN catalog_correction AS cc ON cc.id = p.correction_id"
            " WHERE p.sequence = ?", (correction["sequence"],),
        ).fetchone()
    return latest


def position_state(db: Connection, position_id: str) -> tuple[TradeItemStatus, PositionIdentity]:
    from .catalog_corrections import current_position

    latest = position_decision(db, position_id, current_position(db, position_id))
    return (latest["state"], latest["identity_state"]) if latest is not None else ("active", "confirmed")


def change_position(db: Connection, body: AssortmentChangeInput) -> PositionChangeWrite:
    r.expect_revision(db, body.expected_revision)
    from .catalog_corrections import position_group

    r.require_row(db, "assortment_position", body.position_id)
    state, identity = position_state(db, body.position_id)
    if state == "retired" and body.action == "dispute_identity":
        raise r.CommandError(409, "position_retired", "The assortment position is retired.", position_id=body.position_id)
    if state == "active" and body.action == "retire" and len(position_group(db, body.position_id)) > 1:
        raise r.CommandError(409, "position_group_requires_survivor", "An established position group requires an active survivor.")
    requested = ("retired", identity) if body.action == "retire" else (state, "disputed")
    outcome = "repeated" if requested == (state, identity) else "new"
    if outcome == "new":
        db.execute(
            "INSERT INTO assortment_decision (id, position_id, action, state, identity_state, evidence, reason,"
            " actor, decided_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'S2', ?)",
            (r.new_id(), body.position_id, body.action, *requested, r.encode_evidence(body.evidence), body.reason, now()),
        )
    return PositionChangeWrite(
        position_id=body.position_id, state=requested[0], identity_state=requested[1], outcome=outcome,
    )


def compare_properties(supplied, verified, names: Iterable[str]) -> list[PropertyComparison]:
    comparisons = []
    for name in names:
        proposed = m.value_of(getattr(supplied, name))
        established = m.value_of(getattr(verified, name))
        if proposed is None or established is None:
            result = "unknown"
        else:
            if name in ("length_mm", "diameter_mm", "content_quantity"):
                proposed, established = Fraction(proposed), Fraction(established)
            result = "match" if proposed == established else "conflict"
        comparisons.append(PropertyComparison(property=name, result=result))
    return comparisons


def catalog_candidates(db: Connection, body: CatalogCandidatesInput) -> CatalogCandidatesRead:
    identifiers = []
    matching_tis = set()
    for identifier in body.trade_item.identifiers if body.trade_item is not None else ():
        code, issue = identifier_status(identifier)
        assignments = [
            identifier_assignment(row) for row in r.select_rows(
                db, "SELECT * FROM ti_identifier", normalized_code=code,
            )
        ] if code is not None else []
        matching_tis.update(assignment.ti_id for assignment in assignments)
        identifiers.append(IdentifierCandidate(
            identifier=identifier, normalized_code=code, issue=issue, assignments=assignments,
        ))

    product_matches = set()
    product_comparisons = {}
    products = [r.product_read(db, row) for row in r.select_rows(db, "SELECT * FROM product")]
    if body.product is not None:
        for product in products:
            comparisons = compare_properties(
                body.product.properties, product.properties, m.FastenerProperties.model_fields,
            )
            product_comparisons[product.product_id] = comparisons
            identity_match = any(
                item.property in ("manufacturer", "mpn") and item.result == "match" for item in comparisons
            )
            other_properties_match = (
                any(item.result == "match" for item in comparisons)
                and all(item.result != "conflict" for item in comparisons)
            )
            if identity_match or other_properties_match:
                product_matches.add(product.product_id)

    trade_items = []
    relevant_products = set(product_matches)
    for row in r.select_rows(db, "SELECT * FROM trade_item"):
        if body.product is not None and row["product_id"] not in product_matches and row["id"] not in matching_tis:
            continue
        ti = r.trade_item_read(db, row)
        form = compare_properties(
            body.trade_item, ti, ("content_quantity", "unit", "package_form"),
        ) if body.trade_item is not None else []
        form_match = any(item.result == "match" for item in form) and all(item.result != "conflict" for item in form)
        if ti.ti_id in matching_tis or ti.product_id in product_matches or form_match:
            relevant_products.add(ti.product_id)
            trade_items.append(TradeItemCandidate(trade_item=ti, form=form))

    return CatalogCandidatesRead(
        products=[
            ProductCandidate(product=product, properties=product_comparisons.get(product.product_id, []))
            for product in products if product.product_id in relevant_products
        ],
        trade_items=trade_items,
        identifiers=identifiers,
    )
