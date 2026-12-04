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


def register_item(db: Connection, body: m.ExternalItemSpec, *, has_identity_report: bool = False) -> m.ItemWrite:
    existing = db.execute(
        "SELECT * FROM external_item WHERE source = ? AND key_scope = ? AND external_key = ?",
        (body.source, body.key_scope, body.external_key),
    ).fetchone()
    if existing is not None:
        if not has_identity_report and item_read(existing).identity_evidence != body.identity_evidence:
            raise CommandError(409, "identity_report_required", "Supply the new evidence in an identity report.")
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


def register_offer(db: Connection, body: m.OfferSpec, *, has_identity_report: bool = False) -> m.OfferWrite:
    require_row(db, "external_item", body.external_item_id)
    existing = db.execute(
        "SELECT * FROM offer WHERE external_item_id = ? AND seller_scope = ?"
        " AND offer_key_scope = ? AND external_offer_key = ?",
        (body.external_item_id, body.seller_scope, body.offer_key_scope, body.external_offer_key),
    ).fetchone()
    if existing is not None:
        if not has_identity_report and offer_read(existing).variant_evidence != body.variant_evidence:
            raise CommandError(409, "identity_report_required", "Supply the new evidence in an identity report.")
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
    from .observation_resolutions import read_resolutions

    return m.EventRead(
        event_id=row["id"],
        subject=event_subject(row),
        event_key=row["stable_event_key"],
        reports=[
            report_read(report)
            for report in select_rows(db, "SELECT * FROM observation_report", event_id=row["id"])
        ],
        resolutions=read_resolutions(db, row["id"]),
    )


def register_observation(db: Connection, body: m.ObservationInput) -> m.ObservationWrite:
    from .catalog_corrections import require_active_position
    from .event_links import equivalent_event_subjects, event_ids
    from .identity import observation_identity_issues
    from .observation_resolutions import effective_reports, event_observation_reports, reports_agree

    offer_id = body.subject.id if body.subject.kind == "offer" else None
    position_id = body.subject.id if body.subject.kind == "position" else None
    subject_table = "offer" if offer_id is not None else "assortment_position"
    require_row(db, subject_table, body.subject.id)
    if position_id is not None:
        require_active_position(db, position_id)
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
        prior = None
    else:
        event_id = event["id"]
        prior = event_read(db, event)
        members = event_ids(db, event_id)
        reports = (event_observation_reports(db, prior)
                   if len(members) > 1 and equivalent_event_subjects(db, members) else prior.reports)
        for previous in reports:
            if previous.report == body.report:
                original = require_row(db, "observation_report", previous.report_id)
                return m.ObservationWrite(event_id=original["event_id"], report_id=previous.report_id, outcome="repeated")

    report_id = new_id()
    db.execute("INSERT INTO observation_report VALUES (?, ?, ?, ?)", (report_id, event_id, now(), payload))
    issues = observation_identity_issues(db, event_id, body.report) if offer_id is not None else []
    if prior is not None:
        effective = effective_reports(db, prior)
        if not effective or not all(reports_agree(report.report, body.report) for report in effective):
            issues.insert(0, "event_conflict")
    if issues:
        return m.ObservationWrite(event_id=event_id, report_id=report_id, outcome="conflict", issues=issues)
    return m.ObservationWrite(event_id=event_id, report_id=report_id, outcome="updated" if prior else "new")


def product_read(db: Connection, row: Row) -> m.ProductRead:
    from .catalog_corrections import surviving_product

    duplicate = surviving_product(db, row["id"])
    correction = db.execute(
        "SELECT cc.evidence FROM product_correction AS pc JOIN catalog_correction AS cc ON cc.id = pc.correction_id"
        " WHERE pc.product_id = ? AND pc.after_properties IS NOT NULL ORDER BY pc.rowid DESC LIMIT 1",
        (row["id"],),
    ).fetchone()
    return m.ProductRead(
        product_id=row["id"],
        profile_id=row["profile_id"],
        profile_version=row["profile_version"],
        properties=m.FastenerProperties.model_validate_json(row["verified_properties"]),
        evidence=decode_evidence((correction or row)["evidence"]),
        status="retired" if duplicate else "active",
        duplicate_of=duplicate["surviving_product_id"] if duplicate else None,
        created_at=row["created_at"],
    )


def trade_item_read(db: Connection, row: Row) -> m.TradeItemRead:
    from .catalog_i2 import current_identifiers, trade_item_status

    form = m.TradeItemSpec.model_validate_json(row["verified_form"])
    change = db.execute("SELECT * FROM catalog_change WHERE ti_id = ?", (row["id"],)).fetchone()
    admission = m.CatalogAdmission(
        change_id=change["id"], product_id=change["product_id"], ti_id=change["ti_id"],
        action=change["action"], evidence=decode_evidence(change["evidence"]), actor=change["actor"],
        recorded_at=change["recorded_at"],
    )
    duplicate = db.execute("SELECT surviving_ti_id FROM trade_item_duplicate WHERE ti_id = ?", (row["id"],)).fetchone()
    return m.TradeItemRead(
        duplicate_of=duplicate["surviving_ti_id"] if duplicate else None,
        ti_id=row["id"], product_id=row["product_id"], status=trade_item_status(db, row["id"]),
        admission=admission, **form.model_dump(exclude={"identifiers"}),
        identifiers=current_identifiers(db, row["id"]),
    )


def admit(db: Connection, body: m.AdmissionInput) -> m.AdmissionWrite:
    from .catalog_i2 import require_active_trade_item
    from .catalog_corrections import require_active_product

    expect_revision(db, body.expected_revision)
    match body.choice:
        case "existing_ti":
            if body.ti_id is None or any((body.product_id, body.product, body.trade_item)):
                raise CommandError(422, "invalid_admission", "Provide only the trade item ID for this choice.")
            ti = require_active_trade_item(db, body.ti_id)
            return m.AdmissionWrite(product_id=ti["product_id"], ti_id=ti["id"], outcome="repeated")
        case "new_product_and_ti":
            if body.product is None or body.trade_item is None or any((body.ti_id, body.product_id)):
                raise CommandError(422, "invalid_admission", "Provide product and trade item specifications.")
            product_id = add_product(db, body.product)
        case "new_ti":
            if body.product_id is None or body.trade_item is None or any((body.ti_id, body.product)):
                raise CommandError(422, "invalid_admission", "Provide the product ID and trade item specification.")
            product_id = require_active_product(db, body.product_id)["id"]

    ti_id = add_trade_item(db, product_id, body.trade_item)
    db.execute(
        "INSERT INTO catalog_change VALUES (?, ?, ?, ?, ?, 'S2', ?)",
        (new_id(), product_id, ti_id, body.choice, encode_evidence(body.evidence), now()),
    )
    return m.AdmissionWrite(product_id=product_id, ti_id=ti_id, outcome="new")


def verified_product_keys(props: m.FastenerProperties) -> tuple[str, str]:
    length = m.value_of(props.length_mm)
    diameter = m.value_of(props.diameter_mm)
    if (
        any(value["state"] != "known" for value in props.model_dump().values())
        or Fraction(length) <= 0
        or Fraction(diameter) <= 0
    ):
        raise CommandError(409, "product_properties_incomplete", "Complete verified fastener properties are required.")
    return m.value_of(props.manufacturer), m.value_of(props.mpn)


def add_product(db: Connection, spec: m.ProductSpec) -> str:
    props = spec.properties
    manufacturer, mpn = verified_product_keys(props)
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


def verified_form_keys(spec: m.TradeItemSpec) -> tuple[str, str, str]:
    quantity = m.value_of(spec.content_quantity)
    unit = m.value_of(spec.unit)
    package = m.value_of(spec.package_form)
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
    return str(Fraction(quantity).numerator), unit, package


def add_trade_item(db: Connection, product_id: str, spec: m.TradeItemSpec) -> str:
    from .catalog_i2 import add_identifiers, validate_identifiers

    canonical_quantity, unit, package = verified_form_keys(spec)
    existing = db.execute(
        "SELECT id FROM trade_item WHERE product_id = ? AND content_quantity = ? AND unit = ? AND package_form = ?",
        (product_id, canonical_quantity, unit, package),
    ).fetchone()
    if existing is not None:
        raise CommandError(409, "existing_trade_item", "The verified form already exists.", ti_id=existing["id"])
    identifiers = validate_identifiers(db, spec.identifiers)
    ti_id = new_id()
    db.execute(
        "INSERT INTO trade_item VALUES (?, ?, ?, ?, ?, ?)",
        (ti_id, product_id, spec.model_dump_json(exclude_unset=True), canonical_quantity, unit, package),
    )
    add_identifiers(db, ti_id, identifiers)
    return ti_id


def position_read(db: Connection, row: Row) -> m.PositionRead:
    from .catalog_i2 import position_decision
    from .catalog_corrections import current_position

    correction = current_position(db, row["id"])
    latest = position_decision(db, row["id"], correction)
    decision = latest if latest is not None else row
    return m.PositionRead(
        position_id=row["id"],
        ti_id=correction["ti_id"] if correction is not None else row["ti_id"],
        duplicate_of=correction["duplicate_of"] if correction is not None else None,
        sku=row["sku"],
        state=latest["state"] if latest is not None else "active",
        identity_state=latest["identity_state"] if latest is not None else "confirmed",
        evidence=decode_evidence(decision["evidence"]),
        reason=decision["reason"],
        actor=decision["actor"],
        decided_at=decision["decided_at"],
    )


def include_position(db: Connection, body: m.AssortmentInput) -> m.AssortmentWrite:
    from .catalog_i2 import require_active_trade_item
    from .catalog_corrections import positions_for_ti

    expect_revision(db, body.expected_revision)
    require_active_trade_item(db, body.ti_id)
    existing = db.execute(
        "SELECT id FROM assortment_position WHERE ti_id = ? OR sku = ?", (body.ti_id, body.sku),
    ).fetchone()
    current_positions = positions_for_ti(db, body.ti_id)
    if existing is None and current_positions:
        existing = current_positions[0]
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
