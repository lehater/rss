from fractions import Fraction
from sqlite3 import Connection, Row
from uuid import uuid4

from pydantic import TypeAdapter

from . import models as m
from .storage import now, revision

evidence_type = TypeAdapter(m.Evidence)


class CommandError(Exception):
    def __init__(self, status_code: int, code: str, message: str, **details):
        super().__init__(code)
        self.status_code = status_code
        self.error = m.ErrorInfo(code=code, message=message, details=details)


def new_id() -> str:
    return str(uuid4())


def encode_evidence(evidence: m.Evidence) -> str:
    return evidence_type.dump_json(evidence, exclude_unset=True).decode()


def decode_evidence(data: str) -> m.Evidence:
    return evidence_type.validate_json(data)


def require_row(db: Connection, table: str, record_id: str) -> Row:
    # Each table name comes from an application constant.
    row = db.execute(f"SELECT * FROM {table} WHERE id = ?", (record_id,)).fetchone()
    if row is None:
        raise CommandError(404, "record_not_found", "The requested record does not exist.")
    return row


def expect_revision(db: Connection, expected: int) -> None:
    current = revision(db)
    if current != expected:
        raise CommandError(
            409,
            "stale_revision",
            "Read the current state and confirm the decision again.",
            current_revision=current,
        )


def select_rows(db: Connection, query: str, **filters) -> list[Row]:
    clauses = [f"{column} = ?" for column, value in filters.items() if value is not None]
    params = [value for value in filters.values() if value is not None]
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return db.execute(query + where + " ORDER BY 1", params).fetchall()


def item_read(row: Row) -> m.ItemRead:
    return m.ItemRead(
        external_item_id=row["id"],
        source=row["source"],
        key_scope=row["key_scope"],
        external_key=row["external_key"],
        identity_evidence=decode_evidence(row["identity_evidence"]),
    )


def register_item(db: Connection, body: m.ExternalItemSpec) -> m.ItemWrite:
    existing = db.execute(
        "SELECT * FROM external_item WHERE source = ? AND key_scope = ? AND external_key = ?",
        (body.source, body.key_scope, body.external_key),
    ).fetchone()
    if existing is not None:
        if item_read(existing).identity_evidence != body.identity_evidence:
            raise CommandError(409, "identity_change_unsupported", "I1 cannot add a new item identity statement.")
        return m.ItemWrite(external_item_id=existing["id"], outcome="repeated")
    item_id = new_id()
    db.execute(
        "INSERT INTO external_item VALUES (?, ?, ?, ?, ?)",
        (item_id, body.source, body.key_scope, body.external_key, encode_evidence(body.identity_evidence)),
    )
    return m.ItemWrite(external_item_id=item_id, outcome="new")


def offer_read(row: Row) -> m.OfferRead:
    return m.OfferRead(
        offer_id=row["id"],
        external_item_id=row["external_item_id"],
        seller_scope=row["seller_scope"],
        offer_key_scope=row["offer_key_scope"],
        external_offer_key=row["external_offer_key"],
        variant_evidence=decode_evidence(row["variant_evidence"]),
    )


def register_offer(db: Connection, body: m.OfferSpec) -> m.OfferWrite:
    require_row(db, "external_item", body.external_item_id)
    existing = db.execute(
        "SELECT * FROM offer WHERE external_item_id = ? AND seller_scope = ?"
        " AND offer_key_scope = ? AND external_offer_key = ?",
        (body.external_item_id, body.seller_scope, body.offer_key_scope, body.external_offer_key),
    ).fetchone()
    if existing is not None:
        if offer_read(existing).variant_evidence != body.variant_evidence:
            raise CommandError(409, "identity_change_unsupported", "I1 cannot add a new offer identity statement.")
        return m.OfferWrite(offer_id=existing["id"], outcome="repeated")
    offer_id = new_id()
    db.execute(
        "INSERT INTO offer VALUES (?, ?, ?, ?, ?, ?)",
        (
            offer_id, body.external_item_id, body.seller_scope, body.offer_key_scope,
            body.external_offer_key, encode_evidence(body.variant_evidence),
        ),
    )
    return m.OfferWrite(offer_id=offer_id, outcome="new")


def event_subject(row: Row) -> m.ObservationSubject:
    if row["offer_id"] is not None:
        return m.ObservationSubject(kind="offer", id=row["offer_id"])
    return m.ObservationSubject(kind="position", id=row["position_id"])


def report_read(row: Row) -> m.ReportRead:
    return m.ReportRead(
        report_id=row["id"],
        reported_at=row["reported_at"],
        report=m.ObservationReport.model_validate_json(row["payload"]),
    )


def event_read(db: Connection, row: Row) -> m.EventRead:
    return m.EventRead(
        event_id=row["id"],
        subject=event_subject(row),
        event_key=row["stable_event_key"],
        reports=[
            report_read(report)
            for report in select_rows(db, "SELECT * FROM observation_report", event_id=row["id"])
        ],
    )


def register_observation(db: Connection, body: m.ObservationInput) -> m.ObservationWrite:
    offer_id = body.subject.id if body.subject.kind == "offer" else None
    position_id = body.subject.id if body.subject.kind == "position" else None
    subject_table = "offer" if offer_id is not None else "assortment_position"
    require_row(db, subject_table, body.subject.id)
    if body.event_id is not None:
        event = require_row(db, "observation_event", body.event_id)
        if event_subject(event) != body.subject:
            raise CommandError(409, "event_subject_mismatch", "The event belongs to a different subject.")
    else:
        event = db.execute(
            "SELECT * FROM observation_event WHERE offer_id IS ? AND position_id IS ?"
            " AND stable_event_key = ?",
            (offer_id, position_id, body.event_key),
        ).fetchone()

    payload = body.report.model_dump_json(exclude_unset=True)
    if event is None:
        event_id = new_id()
        db.execute(
            "INSERT INTO observation_event VALUES (?, ?, ?, ?)",
            (event_id, offer_id, position_id, body.event_key),
        )
        previous_reports = []
    else:
        event_id = event["id"]
        previous_reports = select_rows(db, "SELECT * FROM observation_report", event_id=event_id)
        for previous in previous_reports:
            if m.ObservationReport.model_validate_json(previous["payload"]) == body.report:
                return m.ObservationWrite(event_id=event_id, report_id=previous["id"], outcome="repeated")

    report_id = new_id()
    db.execute("INSERT INTO observation_report VALUES (?, ?, ?, ?)", (report_id, event_id, now(), payload))
    if previous_reports:
        return m.ObservationWrite(
            event_id=event_id, report_id=report_id, outcome="conflict", issues=["event_conflict"],
        )
    return m.ObservationWrite(event_id=event_id, report_id=report_id, outcome="new")


def product_read(row: Row) -> m.ProductRead:
    return m.ProductRead(
        product_id=row["id"],
        profile_id=row["profile_id"],
        profile_version=row["profile_version"],
        properties=m.FastenerProperties.model_validate_json(row["verified_properties"]),
        evidence=decode_evidence(row["evidence"]),
        status="active",
        created_at=row["created_at"],
    )


def trade_item_read(db: Connection, row: Row) -> m.TradeItemRead:
    form = m.TradeItemSpec.model_validate_json(row["verified_form"])
    change = db.execute("SELECT * FROM catalog_change WHERE ti_id = ?", (row["id"],)).fetchone()
    admission = m.CatalogAdmission(
        change_id=change["id"], product_id=change["product_id"], ti_id=change["ti_id"],
        action=change["action"], evidence=decode_evidence(change["evidence"]), actor=change["actor"],
        recorded_at=change["recorded_at"],
    )
    return m.TradeItemRead(
        ti_id=row["id"], product_id=row["product_id"], status="active", admission=admission, **form.model_dump(),
    )


def admit(db: Connection, body: m.AdmissionInput) -> m.AdmissionWrite:
    expect_revision(db, body.expected_revision)
    match body.choice:
        case "existing_ti":
            if body.ti_id is None or any((body.product_id, body.product, body.trade_item)):
                raise CommandError(422, "invalid_admission", "Provide only the trade item ID for this choice.")
            ti = require_row(db, "trade_item", body.ti_id)
            return m.AdmissionWrite(product_id=ti["product_id"], ti_id=ti["id"], outcome="repeated")
        case "new_product_and_ti":
            if body.product is None or body.trade_item is None or any((body.ti_id, body.product_id)):
                raise CommandError(422, "invalid_admission", "Provide product and trade item specifications.")
            product_id = add_product(db, body.product)
        case "new_ti":
            if body.product_id is None or body.trade_item is None or any((body.ti_id, body.product)):
                raise CommandError(422, "invalid_admission", "Provide the product ID and trade item specification.")
            product_id = require_row(db, "product", body.product_id)["id"]

    ti_id = add_trade_item(db, product_id, body.trade_item)
    db.execute(
        "INSERT INTO catalog_change VALUES (?, ?, ?, ?, ?, 'S2', ?)",
        (new_id(), product_id, ti_id, body.choice, encode_evidence(body.evidence), now()),
    )
    return m.AdmissionWrite(product_id=product_id, ti_id=ti_id, outcome="new")


def add_product(db: Connection, spec: m.ProductSpec) -> str:
    props = spec.properties
    length = m.value_of(props.length_mm)
    diameter = m.value_of(props.diameter_mm)
    if (
        any(value["state"] != "known" for value in props.model_dump().values())
        or Fraction(length) <= 0
        or Fraction(diameter) <= 0
    ):
        raise CommandError(409, "product_properties_incomplete", "Complete verified fastener properties are required.")
    manufacturer = m.value_of(props.manufacturer)
    mpn = m.value_of(props.mpn)
    existing = db.execute(
        "SELECT id FROM product WHERE manufacturer = ? AND mpn = ?", (manufacturer, mpn),
    ).fetchone()
    if existing is not None:
        raise CommandError(
            409, "existing_product", "Review the existing product before admission.", product_id=existing["id"],
        )
    product_id = new_id()
    db.execute(
        "INSERT INTO product VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            product_id, spec.profile_id, spec.profile_version, props.model_dump_json(exclude_unset=True),
            manufacturer, mpn, encode_evidence(spec.evidence), now(),
        ),
    )
    return product_id


def add_trade_item(db: Connection, product_id: str, spec: m.TradeItemSpec) -> str:
    quantity = m.value_of(spec.content_quantity)
    unit = m.value_of(spec.unit)
    package = m.value_of(spec.package_form)
    if spec.identifiers:
        raise CommandError(409, "identifiers_unsupported", "I1 records verified forms without master identifiers.")
    if (
        quantity is None
        or unit != "шт."
        or (package == "single" and Fraction(quantity) != 1)
        or (package == "pack" and (Fraction(quantity) <= 1 or Fraction(quantity).denominator != 1))
        or package not in ("single", "pack")
    ):
        raise CommandError(
            409, "trade_item_form_incomplete", "Provide a verified single item or homogeneous pack in pieces.",
        )
    canonical_quantity = str(Fraction(quantity).numerator)
    existing = db.execute(
        "SELECT id FROM trade_item WHERE product_id = ? AND content_quantity = ? AND unit = ? AND package_form = ?",
        (product_id, canonical_quantity, unit, package),
    ).fetchone()
    if existing is not None:
        raise CommandError(409, "existing_trade_item", "The verified form already exists.", ti_id=existing["id"])
    ti_id = new_id()
    db.execute(
        "INSERT INTO trade_item VALUES (?, ?, ?, ?, ?, ?)",
        (ti_id, product_id, spec.model_dump_json(exclude_unset=True), canonical_quantity, unit, package),
    )
    return ti_id


def position_read(row: Row) -> m.PositionRead:
    return m.PositionRead(
        position_id=row["id"],
        ti_id=row["ti_id"],
        sku=row["sku"],
        state="active",
        identity_state="confirmed",
        evidence=decode_evidence(row["evidence"]),
        reason=row["reason"],
        actor=row["actor"],
        decided_at=row["decided_at"],
    )


def include_position(db: Connection, body: m.AssortmentInput) -> m.AssortmentWrite:
    expect_revision(db, body.expected_revision)
    require_row(db, "trade_item", body.ti_id)
    existing = db.execute(
        "SELECT id FROM assortment_position WHERE ti_id = ? OR sku = ?", (body.ti_id, body.sku),
    ).fetchone()
    if existing is not None:
        raise CommandError(
            409, "position_exists", "Review the existing assortment position before inclusion.",
            position_id=existing["id"],
        )
    position_id = new_id()
    db.execute(
        "INSERT INTO assortment_position VALUES (?, ?, ?, ?, ?, 'S2', ?)",
        (position_id, body.ti_id, body.sku, encode_evidence(body.evidence), body.reason, now()),
    )
    return m.AssortmentWrite(position_id=position_id, state="active")


def identity_read(db: Connection, row: Row) -> m.IdentityRead:
    events = db.execute(
        "SELECT event_id FROM decision_event WHERE decision_id = ? ORDER BY event_id", (row["id"],),
    ).fetchall()
    return m.IdentityRead(
        decision_id=row["id"],
        subject=m.DecisionSubject(kind="offer", id=row["offer_id"]),
        state=row["state"],
        ti_id=row["ti_id"],
        scope=m.DecisionScope(
            kind="events", event_ids=[item["event_id"] for item in events],
            evidence=decode_evidence(row["scope_evidence"]),
        ),
        evidence=decode_evidence(row["evidence"]),
        reason=row["reason"],
        actor=row["actor"],
        decided_at=row["decided_at"],
    )


def form_problems(product: m.ProductRead, ti: m.TradeItemRead, report: m.ObservationReport) -> list[str]:
    problems = []
    properties = report.variant_properties
    for name in m.FastenerProperties.model_fields:
        observed = m.value_of(getattr(properties, name))
        established = m.value_of(getattr(product.properties, name))
        if observed is None:
            problems.append("identity_unconfirmed")
        elif name in ("length_mm", "diameter_mm"):
            if Fraction(observed) != Fraction(established):
                problems.append("identity_conflict")
        elif observed != established:
            problems.append("identity_conflict")
    if report.claimed_identifiers:
        problems.append("identifiers_unsupported")
    reported_form = m.value_of(properties.package_form)
    if reported_form != m.value_of(ti.package_form):
        problems.append("trade_item_form_conflict" if reported_form else "identity_unconfirmed")
    quantity = m.value_of(properties.content_quantity)
    unit = m.value_of(properties.unit)
    if (
        (quantity is not None and Fraction(quantity) != Fraction(m.value_of(ti.content_quantity)))
        or (unit is not None and unit != m.value_of(ti.unit))
    ):
        problems.append("trade_item_form_conflict")
    return list(dict.fromkeys(problems))


def confirm_identity(db: Connection, body: m.IdentityInput) -> m.IdentityWrite:
    expect_revision(db, body.expected_revision)
    require_row(db, "offer", body.subject.id)
    ti = trade_item_read(db, require_row(db, "trade_item", body.ti_id))
    product = product_read(require_row(db, "product", ti.product_id))
    if len(body.scope.event_ids) != 1:
        raise CommandError(409, "scope_unsupported", "I1 confirms one explicit event per decision.")
    event_id = body.scope.event_ids[0]
    event = require_row(db, "observation_event", event_id)
    if event["offer_id"] != body.subject.id:
        raise CommandError(409, "event_subject_mismatch", "The event does not belong to this offer.")
    existing = db.execute("SELECT decision_id FROM decision_event WHERE event_id = ?", (event_id,)).fetchone()
    if existing is not None:
        raise CommandError(
            409, "event_already_confirmed", "The event already has a confirmed decision.",
            decision_id=existing["decision_id"],
        )
    reports = event_read(db, event).reports
    if len(reports) != 1:
        raise CommandError(409, "confirmation_unresolved", "The event requires one unambiguous report.", event_id=event_id)
    problems = form_problems(product, ti, reports[0].report)
    q = m.value_of(reports[0].report.price_facts.q)
    if q is not None and Fraction(q) != Fraction(m.value_of(ti.content_quantity)):
        problems.append("trade_item_form_conflict")
    if problems:
        raise CommandError(
            409, "confirmation_unresolved", "The report does not establish the proposed form and product.",
            event_id=event_id, issues=list(dict.fromkeys(problems)),
        )

    decision_id = new_id()
    db.execute(
        "INSERT INTO identity_decision VALUES (?, ?, ?, ?, ?, ?, 'S2', ?, ?)",
        (
            decision_id, body.subject.id, body.ti_id, body.state, encode_evidence(body.scope.evidence),
            encode_evidence(body.evidence), body.reason, now(),
        ),
    )
    db.execute("INSERT INTO decision_event VALUES (?, ?)", (decision_id, event_id))
    return m.IdentityWrite(decision_id=decision_id)
