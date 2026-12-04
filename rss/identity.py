from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from fractions import Fraction
from itertools import combinations
from sqlite3 import Connection, Row
from typing import Literal

from pydantic import TypeAdapter

from . import catalog_i2 as catalog
from . import identity_models as i
from . import models as m
from .event_links import event_ids as linked_event_ids
from .records import (
    CommandError,
    decode_evidence,
    encode_evidence,
    event_read,
    expect_revision,
    new_id,
    product_read,
    require_row,
    trade_item_read,
)
from .storage import now


Membership = Literal["yes", "no", "unknown"]
scope_type = TypeAdapter(i.DecisionScope)
mask_type = TypeAdapter(i.ScopeMask)
Bound = tuple[datetime | None, datetime | None]


@dataclass
class IdentityAssessment:
    ti_id: str | None = None
    decision_ids: list[str] = field(default_factory=list)
    report_ids: list[str] = field(default_factory=list)
    resolution_ids: list[str] = field(default_factory=list)
    variant_change_ids: list[str] = field(default_factory=list)
    reasons: list[m.Reason] = field(default_factory=list)


def conflict(code: str, message: str, **details):
    raise CommandError(409, code, message, **details)


def subject_columns(subject: i.Subject) -> tuple[str | None, str | None]:
    return (subject.id, None) if subject.kind == "item" else (None, subject.id)


def read_subject(row: Row) -> i.Subject:
    if row["offer_id"] is not None:
        return i.Subject(kind="offer", id=row["offer_id"])
    return i.Subject(kind="item", id=row["external_item_id"])


def require_subject(db: Connection, subject: i.Subject) -> None:
    require_row(db, "offer" if subject.kind == "offer" else "external_item", subject.id)


def offer_group(db: Connection, offer_id: str) -> tuple[str, ...]:
    from .selection import equivalent_offer_ids

    return equivalent_offer_ids(db, offer_id)


def subject_applies(db: Connection, subject: i.Subject, event: Row) -> bool:
    if event["offer_id"] is None:
        return False
    return subject in event_subjects(db, event)


def related_subjects(db: Connection, subject: i.Subject) -> list[i.Subject]:
    if subject.kind == "offer":
        return group_subjects(db, offer_group(db, subject.id))
    offers = db.execute("SELECT id FROM offer WHERE external_item_id = ?", (subject.id,)).fetchall()
    group_ids = sorted({peer for offer in offers for peer in offer_group(db, offer["id"])})
    return group_subjects(db, group_ids) if group_ids else [subject]


def group_subjects(db: Connection, offer_ids: Sequence[str]) -> list[i.Subject]:
    item_ids = sorted({require_row(db, "offer", offer_id)["external_item_id"] for offer_id in offer_ids})
    return [
        *(i.Subject(kind="offer", id=offer_id) for offer_id in offer_ids),
        *(i.Subject(kind="item", id=item_id) for item_id in item_ids),
    ]


def subject_events(db: Connection, subject: i.Subject) -> list[Row]:
    return [
        event
        for related in related_subjects(db, subject) if related.kind == "offer"
        for event in db.execute(
            "SELECT * FROM observation_event WHERE offer_id = ? ORDER BY id", (related.id,),
        )
    ]


def _effective_reports(db: Connection, event: Row) -> list[m.ReportRead]:
    from .observation_resolutions import effective_reports

    return effective_reports(db, event_read(db, event))


def event_time(report: m.ObservationReport) -> datetime | None:
    value = m.value_of(report.observed_at)
    return datetime.fromisoformat(value) if value is not None else None


def variant_key(report: m.ObservationReport) -> str | None:
    scope = report.context.scope
    variant = m.value_of(scope.variant_scope)
    return variant.key if scope.evidence and isinstance(variant, m.ScopeExact) else None


def bounds(scope: i.VariantInterval) -> Bound:
    return tuple(
        datetime.fromisoformat(value) if isinstance(value, str) else None
        for value in (scope.effective_from, scope.effective_to)
    )


def inside(instant: datetime, extent: Bound) -> bool:
    start, stop = extent
    return (start is None or start <= instant) and (stop is None or instant < stop)


def interval_intersection(left: Bound, right: Bound) -> Bound | None:
    starts = [start for start in (left[0], right[0]) if start is not None]
    stops = [stop for stop in (left[1], right[1]) if stop is not None]
    start = max(starts) if starts else None
    stop = min(stops) if stops else None
    if start is not None and stop is not None and start >= stop:
        return None
    return start, stop


def scope_membership(
    scope: i.EventScope | i.VariantInterval | i.FullMask | i.UnknownScope,
    event_id: str | tuple[str, ...],
    report: m.ObservationReport,
) -> Membership:
    if isinstance(scope, i.FullMask):
        return "yes"
    if isinstance(scope, i.UnknownScope):
        return "unknown"
    if isinstance(scope, i.EventScope):
        members = (event_id,) if isinstance(event_id, str) else event_id
        return "yes" if any(member in scope.event_ids for member in members) else "no"
    instant = event_time(report)
    key = variant_key(report)
    if instant is not None and not inside(instant, bounds(scope)):
        return "no"
    if key is not None and key != scope.variant_signature.key:
        return "no"
    return "yes" if key is not None and instant is not None else "unknown"


def event_membership(db: Connection, scope, event: Row) -> Membership:
    if isinstance(scope, i.EventScope):
        return "yes" if any(member in scope.event_ids for member in linked_event_ids(db, event["id"])) else "no"
    if isinstance(scope, i.FullMask):
        return "yes"
    answers = {
        scope_membership(scope, event["id"], report.report) for report in _effective_reports(db, event)
    }
    return answers.pop() if len(answers) == 1 else "unknown"


def remaining(scope, masks, event_ids: tuple[str, ...], report: m.ObservationReport) -> Membership:
    applies = scope_membership(scope, event_ids, report)
    if applies == "no":
        return "no"
    memberships = {scope_membership(mask, event_ids, report) for mask in masks}
    if "yes" in memberships:
        return "no"
    return "unknown" if "unknown" in memberships else applies


def verify_scope(db: Connection, subject: i.Subject, scope) -> None:
    if isinstance(scope, i.EventScope):
        for event_id in scope.event_ids:
            event = require_row(db, "observation_event", event_id)
            if not subject_applies(db, subject, event):
                conflict("event_subject_mismatch", "The event does not belong to the subject.", event_id=event_id)


def scope_covers(db: Connection, outer, inner) -> bool:
    if isinstance(outer, i.FullMask):
        return True
    if isinstance(inner, i.EventScope):
        return all(
            event_membership(db, outer, require_row(db, "observation_event", event_id)) == "yes"
            for event_id in inner.event_ids
        )
    return (
        isinstance(outer, i.VariantInterval)
        and isinstance(inner, i.VariantInterval)
        and outer.variant_signature.key == inner.variant_signature.key
        and interval_intersection(bounds(outer), bounds(inner)) == bounds(inner)
    )


def scopes_may_overlap(db: Connection, left, right) -> bool:
    if isinstance(left, (i.FullMask, i.UnknownScope)) or isinstance(right, (i.FullMask, i.UnknownScope)):
        return True
    if isinstance(right, i.EventScope):
        return any(
            event_membership(db, left, require_row(db, "observation_event", event_id)) != "no"
            for event_id in right.event_ids
        )
    if isinstance(left, i.EventScope):
        return scopes_may_overlap(db, right, left)
    return (
        left.variant_signature.key == right.variant_signature.key
        and interval_intersection(bounds(left), bounds(right)) is not None
    )


def validate_mask(db: Connection, subject: i.Subject, scope, mask, previous) -> None:
    verify_scope(db, subject, mask)
    if any(isinstance(old, i.FullMask) for old in previous):
        conflict("scope_already_masked", "The original scope has already been fully masked.")
    if isinstance(mask, i.FullMask):
        return
    if not (
        scope_covers(db, scope, mask)
        or isinstance(scope, i.UnknownScope) and isinstance(mask, i.EventScope)
    ):
        conflict("mask_scope_unproven", "The mask is not proven inside the original scope.")
    if any(scopes_may_overlap(db, mask, old) for old in previous):
        conflict("scope_already_masked", "Part of the proposed mask is already masked or uncertain.")


def interval_covered(extent: Bound, masks: list[Bound]) -> bool:
    clipped = [overlap for mask in masks if (overlap := interval_intersection(extent, mask))]
    clipped.sort(key=lambda bound: (bound[0] is not None, bound[0]))
    start, end = extent
    for lower, upper in clipped:
        if lower is not None and (start is None or lower > start):
            return False
        if upper is None or end is not None and upper >= end:
            return True
        if start is None or upper > start:
            start = upper
    return False


def overlap_after_masks(db: Connection, old, new, masks) -> bool:
    if any(isinstance(mask, i.FullMask) for mask in masks):
        return False
    if not scopes_may_overlap(db, old, new):
        return False
    if isinstance(old, i.EventScope) or isinstance(new, i.EventScope):
        event_ids = old.event_ids if isinstance(old, i.EventScope) else new.event_ids
        for event_id in event_ids:
            event = require_row(db, "observation_event", event_id)
            if (
                event_membership(db, old, event) != "no"
                and event_membership(db, new, event) != "no"
                and all(event_membership(db, mask, event) != "yes" for mask in masks)
            ):
                return True
        return False
    if isinstance(old, i.VariantInterval) and isinstance(new, i.VariantInterval):
        extent = interval_intersection(bounds(old), bounds(new))
        return extent is not None and not interval_covered(extent, [
            bounds(mask) for mask in masks
            if isinstance(mask, i.VariantInterval)
            and mask.variant_signature.key == old.variant_signature.key
        ])
    return True


def decision_read(db: Connection, row: Row, *, legacy: bool = False) -> i.IdentityRead:
    if legacy:
        scope = i.EventScope(
            kind="events",
            event_ids=[item[0] for item in db.execute(
                "SELECT event_id FROM decision_event WHERE decision_id = ? ORDER BY event_id", (row["id"],),
            )],
            evidence=decode_evidence(row["scope_evidence"]),
        )
        replaces = []
    else:
        scope = scope_type.validate_json(row["scope"])
        replaces = [
            i.DecisionReplacement(decision_id=mask_row[0], mask=mask_type.validate_json(mask_row[1]))
            for mask_row in db.execute(
                "SELECT coalesce(old_id, legacy_id), mask FROM identity_decision_mask "
                "WHERE new_id = ? ORDER BY rowid", (row["id"],),
            )
        ]
    return i.IdentityRead(
        decision_id=row["id"], subject=read_subject(row), state=row["state"], ti_id=row["ti_id"],
        scope=scope, evidence=decode_evidence(row["evidence"]), reason=row["reason"],
        actor=row["actor"], decided_at=row["decided_at"], replaces=replaces,
        replaced_by=[
            i.DecisionReplacement(decision_id=decision_id, mask=mask)
            for decision_id, mask in decision_masks(db, row["id"])
        ],
    )


def list_identity_decisions(
    db: Connection, *, subject: i.Subject | None = None, ti_id: str | None = None,
    decision_id: str | None = None, registered_offer_id: str | None = None,
) -> list[i.IdentityRead]:
    if registered_offer_id is not None:
        subject = i.Subject(kind="offer", id=registered_offer_id)
    results = []
    for legacy, table in ((True, "identity_decision"), (False, "scoped_identity_decision")):
        filters = {"ti_id": ti_id, "id": decision_id}
        if subject is not None:
            if legacy and subject.kind == "item":
                continue
            filters["offer_id" if subject.kind == "offer" else "external_item_id"] = subject.id
        terms = [(name, value) for name, value in filters.items() if value is not None]
        where = " WHERE " + " AND ".join(f"{name} = ?" for name, _ in terms) if terms else ""
        for row in db.execute(f"SELECT * FROM {table}" + where + " ORDER BY id", [v for _, v in terms]):
            results.append(decision_read(db, row, legacy=legacy))
    return sorted(results, key=lambda decision: (decision.decided_at, decision.decision_id))


def decision_masks(db: Connection, decision_id: str) -> list[tuple[str, i.ScopeMask]]:
    return [
        (row["new_id"], mask_type.validate_json(row["mask"]))
        for row in db.execute(
            "SELECT new_id, mask FROM identity_decision_mask WHERE old_id = ? OR legacy_id = ? ORDER BY rowid",
            (decision_id, decision_id),
        )
    ]


def decision_states_conflict(new: i.IdentityInput, old: i.IdentityRead) -> bool:
    if new.state == "confirmed":
        return old.state in ("ended", "disputed") or (
            old.state == "confirmed" and old.ti_id != new.ti_id
        ) or (old.state == "rejected" and old.ti_id in (None, new.ti_id))
    return new.state in ("ended", "rejected") and old.state == "confirmed" and (
        new.state == "ended" or new.ti_id in (None, old.ti_id)
    )


def master(db: Connection, ti_id: str) -> tuple[m.ProductRead, m.TradeItemRead]:
    ti = trade_item_read(db, require_row(db, "trade_item", ti_id))
    return product_read(db, require_row(db, "product", ti.product_id)), ti


def property_value(properties, name: str):
    value = m.value_of(getattr(properties, name))
    if value is not None and name in ("length_mm", "diameter_mm", "content_quantity"):
        return Fraction(value)
    return value


def property_conflicts(left, right) -> list[str]:
    codes = set()
    for name in m.VariantProperties.model_fields:
        left_props = left[0] if name in m.FastenerProperties.model_fields else left[1]
        right_props = right[0] if name in m.FastenerProperties.model_fields else right[1]
        a, b = property_value(left_props, name), property_value(right_props, name)
        if a is not None and b is not None and a != b:
            codes.add("identity_conflict" if name in m.FastenerProperties.model_fields else "trade_item_form_conflict")
    return sorted(codes)


def identity_issues(
    db: Connection, target: tuple[m.ProductRead, m.TradeItemRead], report, *,
    require_complete: bool = False,
) -> list[str]:
    product, ti = target
    props = report.variant_properties
    issues = property_conflicts((product.properties, ti), (props, props))
    if require_complete and any(
        property_value(props, name) is None for name in (*m.FastenerProperties.model_fields, "package_form")
    ):
        issues.append("identity_unconfirmed")
    issues.extend(catalog.claimed_identifier_problems(db, ti.ti_id, report.claimed_identifiers))
    if isinstance(report, m.ObservationReport):
        q = m.value_of(report.price_facts.q)
        if (
            q is not None and Fraction(q) > 0
            and m.value_of(report.price_facts.unit) == m.value_of(ti.unit)
            and Fraction(q) != property_value(ti, "content_quantity")
        ):
            issues.append("trade_item_form_conflict")
    return list(dict.fromkeys(issues))


def external_report_read(row: Row) -> i.ExternalIdentityReportRead:
    return i.ExternalIdentityReportRead(
        report_id=row["id"], subject=read_subject(row), reported_at=row["reported_at"],
        report=i.ExternalIdentityReport.model_validate_json(row["payload"]),
    )


def external_resolution_read(db: Connection, row: Row) -> i.ExternalIdentityResolutionRead:
    dismiss = [
        i.ReportDismissal(report_id=mask_row["report_id"], mask=mask_type.validate_json(mask_row["mask"]))
        for mask_row in db.execute(
            "SELECT report_id, mask FROM external_report_dismissal WHERE resolution_id = ? ORDER BY rowid",
            (row["id"],),
        )
    ]
    return i.ExternalIdentityResolutionRead(
        resolution_id=row["id"], subject=read_subject(row), dismiss=dismiss,
        replacement_report_id=row["replacement_report_id"],
        variant_change=(
            i.VariantChange.model_validate_json(row["variant_change"])
            if row["variant_change"] is not None else None
        ),
        evidence=decode_evidence(row["evidence"]), reason=row["reason"],
        actor=row["actor"], decided_at=row["decided_at"],
    )


def list_external_identity(
    db: Connection, *, subject: i.Subject | None = None, report_id: str | None = None,
    resolution_id: str | None = None,
) -> i.ExternalIdentityRead:
    filters = []
    params = []
    if subject is not None:
        column = "external_item_id" if subject.kind == "item" else "offer_id"
        filters.append(f"{column} = ?")
        params.append(subject.id)
    report_filters = filters.copy()
    report_params = params.copy()
    resolution_filters = filters.copy()
    resolution_params = params.copy()
    if report_id is not None:
        report_filters.append("id = ?")
        report_params.append(report_id)
        resolution_filters.append(
            "(replacement_report_id = ? OR id IN "
            "(SELECT resolution_id FROM external_report_dismissal WHERE report_id = ?))"
        )
        resolution_params.extend((report_id, report_id))
    if resolution_id is not None:
        resolution_filters.append("id = ?")
        resolution_params.append(resolution_id)
        report_filters.append(
            "id IN (SELECT replacement_report_id FROM external_identity_resolution WHERE id = ? "
            "UNION SELECT report_id FROM external_report_dismissal WHERE resolution_id = ?)"
        )
        report_params.extend((resolution_id, resolution_id))

    def where(clauses: list[str]) -> str:
        return " WHERE " + " AND ".join(clauses) if clauses else ""

    return i.ExternalIdentityRead(
        reports=[external_report_read(row) for row in db.execute(
            "SELECT * FROM external_identity_report" + where(report_filters) + " ORDER BY reported_at, id",
            report_params,
        )],
        resolutions=[external_resolution_read(db, row) for row in db.execute(
            "SELECT * FROM external_identity_resolution" + where(resolution_filters) + " ORDER BY decided_at, id",
            resolution_params,
        )],
    )


def report_masks(db: Connection, report_id: str) -> list[tuple[str, i.ScopeMask]]:
    return [
        (row["resolution_id"], mask_type.validate_json(row["mask"]))
        for row in db.execute("SELECT resolution_id, mask FROM external_report_dismissal WHERE report_id = ?",
                              (report_id,))
    ]


def external_active_at(db: Connection, subject: i.Subject, event: Row, report: m.ObservationReport):
    members = linked_event_ids(db, event["id"])
    for record in list_external_identity(db, subject=subject).reports:
        masks = report_masks(db, record.report_id)
        applies = remaining(record.report.scope, [mask for _, mask in masks], members, report)
        if applies != "no":
            yield record, applies


def relevant_replacement_ids(db: Connection, report_id: str) -> list[str]:
    return [
        row[0] for row in db.execute(
            "SELECT id FROM external_identity_resolution WHERE replacement_report_id = ? ORDER BY id", (report_id,),
        )
    ]


def event_subjects(db: Connection, event: Row, offer_ids: Sequence[str] = ()) -> list[i.Subject]:
    return group_subjects(db, offer_ids or offer_group(db, event["offer_id"]))


def decisions_for_subjects(db: Connection, subjects: Sequence[i.Subject]):
    for subject in subjects:
        yield from list_identity_decisions(db, subject=subject)


def remaining_decisions(
    decisions: Iterable[i.IdentityRead], event_ids: tuple[str, ...], report: m.ObservationReport,
):
    for decision in decisions:
        applies = remaining(
            decision.scope, [entry.mask for entry in decision.replaced_by], event_ids, report,
        )
        if applies != "no":
            yield decision, applies


def validate_confirmation(db: Connection, body: i.IdentityInput) -> None:
    target = master(db, body.ti_id)
    events = subject_events(db, body.subject)
    supported = False
    for event in events:
        basis = _effective_reports(db, event)
        if event_membership(db, body.scope, event) != "yes":
            continue
        if not basis:
            conflict("confirmation_unresolved", "The event requires resolved evidence.", event_id=event["id"])
        for read in basis:
            issues = identity_issues(db, target, read.report)
            established = [read.report]
            testimony = [read]
            for subject in event_subjects(db, event):
                for record, applies in external_active_at(db, subject, event, read.report):
                    testimony.append(record)
                    issues.extend(identity_issues(db, target, record.report))
                    if applies == "yes":
                        established.append(record.report)
            issues.extend(code for code, _ in testimony_conflicts(db, testimony))
            if not complete_identity(established):
                issues.append("identity_unconfirmed")
            if issues:
                conflict(
                    "confirmation_unresolved", "The evidence does not establish this trade item for the event.",
                    event_id=event["id"], issues=list(dict.fromkeys(issues)),
                )
            supported = True
    if isinstance(body.scope, i.VariantInterval):
        testimony = []
        for related in related_subjects(db, body.subject):
            testimony.extend(list_external_identity(db, subject=related).reports)
        applicable = []
        for record in testimony:
            report = record.report
            masks = [mask for _, mask in report_masks(db, record.report_id)]
            if not overlap_after_masks(db, report.scope, body.scope, masks):
                continue
            applicable.append(record)
            issues = identity_issues(db, target, report)
            if issues:
                conflict("confirmation_unresolved", "An external report conflicts with the proposed scope.",
                         report_id=record.report_id, issues=issues)
            if (
                record.subject == body.subject and not masks and scope_covers(db, report.scope, body.scope)
                and not identity_issues(db, target, report, require_complete=True)
            ):
                supported = True
        for code, report_ids in testimony_conflicts(db, applicable, confirmation_scope=body.scope):
            conflict(
                "confirmation_unresolved", "External reports conflict in the proposed scope.",
                report_ids=report_ids, issues=[code],
            )
    if not supported:
        conflict("confirmation_unresolved", "The scope requires independently established trade item evidence.")


def confirm_identity(db: Connection, body: i.IdentityInput) -> i.IdentityWrite:
    expect_revision(db, body.expected_revision)
    require_subject(db, body.subject)
    if body.ti_id is not None:
        require_row(db, "trade_item", body.ti_id)
    verify_scope(db, body.subject, body.scope)
    pending = {}
    for replacement in body.replaces:
        old_id = replacement.decision_id
        existing = list_identity_decisions(db, decision_id=old_id)
        if not existing:
            raise CommandError(404, "record_not_found", "The decision does not exist.", decision_id=old_id)
        old = existing[0]
        if old.subject != body.subject and not (
            old.subject.kind == body.subject.kind == "offer"
            and old.subject.id in offer_group(db, body.subject.id)
        ):
            conflict("decision_subject_mismatch", "The replaced decision belongs to another subject.",
                     decision_id=old_id)
        mask = replacement.mask
        masks = [entry.mask for entry in old.replaced_by]
        validate_mask(db, old.subject, old.scope, mask, masks + pending.get(old_id, []))
        if not scope_covers(db, body.scope, old.scope if isinstance(mask, i.FullMask) else mask):
            conflict("mask_scope_unproven", "The new scope does not cover the replacement mask.",
                     decision_id=old_id)
        pending.setdefault(old_id, []).append(mask)
    for subject in related_subjects(db, body.subject):
        for old in list_identity_decisions(db, subject=subject):
            if not decision_states_conflict(body, old):
                continue
            masks = [entry.mask for entry in old.replaced_by] + pending.get(old.decision_id, [])
            if overlap_after_masks(db, old.scope, body.scope, masks):
                conflict("decision_scope_conflict", "A competing decision remains in the proposed scope.",
                         decision_id=old.decision_id)
    if body.state == "confirmed":
        catalog.require_active_trade_item(db, body.ti_id)
        validate_confirmation(db, body)

    decision_id = new_id()
    db.execute(
        "INSERT INTO scoped_identity_decision VALUES (?, ?, ?, ?, ?, ?, ?, 'S2', ?, ?)",
        (
            decision_id, *subject_columns(body.subject), body.ti_id, body.state, body.scope.model_dump_json(),
            encode_evidence(body.evidence), body.reason, now(),
        ),
    )
    for replacement in body.replaces:
        old_id = replacement.decision_id
        legacy = db.execute("SELECT 1 FROM identity_decision WHERE id = ?", (old_id,)).fetchone() is not None
        db.execute(
            "INSERT INTO identity_decision_mask VALUES (?, ?, ?, ?)",
            (decision_id, None if legacy else old_id, old_id if legacy else None, replacement.mask.model_dump_json()),
        )
    return i.IdentityWrite(decision_id=decision_id)


def insert_external_report(db: Connection, subject: i.Subject, report: i.ExternalIdentityReport) -> str:
    report_id = new_id()
    db.execute(
        "INSERT INTO external_identity_report VALUES (?, ?, ?, ?, ?)",
        (report_id, *subject_columns(subject), now(), report.model_dump_json()),
    )
    return report_id


def report_pair_issues(
    left: i.ExternalIdentityReport | m.ObservationReport,
    right: i.ExternalIdentityReport | m.ObservationReport,
) -> list[str]:
    left_props, right_props = left.variant_properties, right.variant_properties
    issues = property_conflicts((left_props, left_props), (right_props, right_props))
    codes_left = {catalog.identifier_status(identifier)[0] for identifier in left.claimed_identifiers} - {None}
    codes_right = {catalog.identifier_status(identifier)[0] for identifier in right.claimed_identifiers} - {None}
    if codes_left and codes_right and codes_left != codes_right:
        issues.append("identifier_assignment_conflict")
    return issues


def testimony_conflicts(
    db: Connection, reports: Sequence[i.ExternalIdentityReportRead | m.ReportRead],
    *, confirmation_scope: i.VariantInterval | None = None,
) -> Iterable[tuple[str, list[str]]]:
    for left, right in combinations(reports, 2):
        issues = report_pair_issues(left.report, right.report)
        if issues and isinstance(left, i.ExternalIdentityReportRead) and isinstance(right, i.ExternalIdentityReportRead):
            overlap = (
                testimony_overlap(db, left, right, confirmation_scope) if confirmation_scope is not None
                else scopes_may_overlap(db, left.report.scope, right.report.scope)
            )
            if not overlap:
                continue
        for code in issues:
            yield code, [left.report_id, right.report_id]


def testimony_overlap(
    db: Connection, left: i.ExternalIdentityReportRead, right: i.ExternalIdentityReportRead,
    confirmation_scope: i.VariantInterval,
) -> bool:
    scopes = (left.report.scope, right.report.scope, confirmation_scope)
    masks = [mask for record in (left, right) for _, mask in report_masks(db, record.report_id)]
    for scope in scopes:
        if isinstance(scope, i.EventScope):
            for event_id in scope.event_ids:
                event = require_row(db, "observation_event", event_id)
                if (
                    all(event_membership(db, item, event) != "no" for item in scopes)
                    and all(event_membership(db, mask, event) != "yes" for mask in masks)
                ):
                    return True
            return False
    extent = bounds(confirmation_scope)
    for scope in scopes[:2]:
        if isinstance(scope, i.VariantInterval):
            if scope.variant_signature.key != confirmation_scope.variant_signature.key:
                return False
            extent = interval_intersection(extent, bounds(scope))
            if extent is None:
                return False
    return not any(isinstance(mask, i.FullMask) for mask in masks) and not interval_covered(extent, [
        bounds(mask) for mask in masks
        if isinstance(mask, i.VariantInterval)
        and mask.variant_signature.key == confirmation_scope.variant_signature.key
    ])


def external_report_issues(db: Connection, subject: i.Subject, report: i.ExternalIdentityReport) -> list[str]:
    issues = [
        problem for identifier in report.claimed_identifiers
        if (problem := catalog.identifier_status(identifier)[1]) is not None
    ]
    for related in related_subjects(db, subject):
        for record in list_external_identity(db, subject=related).reports:
            masks = [mask for _, mask in report_masks(db, record.report_id)]
            if overlap_after_masks(db, record.report.scope, report.scope, masks):
                issues.extend(report_pair_issues(report, record.report))
        for decision in list_identity_decisions(db, subject=related):
            if decision.state != "confirmed":
                continue
            masks = [entry.mask for entry in decision.replaced_by]
            if overlap_after_masks(db, decision.scope, report.scope, masks):
                issues.extend(identity_issues(db, master(db, decision.ti_id), report))
    return list(dict.fromkeys(issues))


def register_external_identity(
    db: Connection, subject: i.Subject, report: i.ExternalIdentityReport,
) -> i.ExternalIdentityWrite:
    require_subject(db, subject)
    verify_scope(db, subject, report.scope)
    for existing in list_external_identity(db, subject=subject).reports:
        if existing.report == report:
            return i.ExternalIdentityWrite(report_id=existing.report_id, outcome="repeated")
    issues = external_report_issues(db, subject, report)
    return i.ExternalIdentityWrite(
        report_id=insert_external_report(db, subject, report), outcome="conflict" if issues else "new", issues=issues,
    )


def signature_key(signature: m.Known[i.VariantSignature] | m.Unspecified) -> str | None:
    value = m.value_of(signature)
    return value.key if value is not None else None


def change_instant(change: i.VariantChange) -> datetime | None:
    value = m.value_of(change.effective_at)
    return datetime.fromisoformat(value) if value is not None else None


def check_variant_change(db: Connection, subject: i.Subject, change: i.VariantChange) -> None:
    if subject.kind != "offer" or subject.id != change.affected_offer_id:
        conflict("variant_subject_mismatch", "The affected offer must be the correction subject.")
    old_key = signature_key(change.old_variant_signature)
    if change.supersedes_id is not None:
        row = require_row(db, "external_identity_resolution", change.supersedes_id)
        previous = external_resolution_read(db, row).variant_change
        if previous is None or previous.affected_offer_id not in offer_group(db, subject.id):
            conflict("variant_change_scope_unproven", "The prior change is outside the proven offer group.")
        if db.execute(
            "SELECT 1 FROM external_identity_resolution WHERE supersedes_id = ?", (change.supersedes_id,),
        ).fetchone() is not None:
            conflict("variant_change_already_superseded", "The prior change has already been superseded.")
        previous_cutoff = change_instant(previous)
        cutoff = change_instant(change)
        if (
            previous.kind != "retracted" and change.kind != "retracted" and cutoff is not None
            and (previous_cutoff is None or cutoff > previous_cutoff)
        ):
            conflict(
                "variant_change_scope_unproven",
                "The proposed change leaves part of the prior continuity decision unresolved.",
            )
        previous_key = signature_key(previous.old_variant_signature)
        if previous_key is not None and (
            old_key not in (None, previous_key) or old_key is None and change.kind != "retracted"
        ):
            conflict("variant_change_scope_unproven", "The correction must cover the prior change's variant.")
        if previous_key is None and old_key is not None:
            affected_keys = {
                variant_key(read.report)
                for event in subject_events(db, subject)
                for read in _effective_reports(db, event)
                if previous_cutoff is None or event_time(read.report) is None
                or event_time(read.report) < previous_cutoff
            }
            if affected_keys != {old_key}:
                conflict(
                    "variant_change_scope_unproven",
                    "The known signature does not establish the full scope of the previous uncertainty.",
                )
    if change.kind != "replaced":
        return
    if old_key == signature_key(change.successor_signature):
        conflict("variant_change_scope_unproven", "The old and successor signatures describe the same variant.")

    cutoff = change_instant(change)
    for event in subject_events(db, subject):
        for report in _effective_reports(db, event):
            instant = event_time(report.report)
            if variant_key(report.report) != old_key or instant is None or instant >= cutoff:
                continue
            if any(
                decision.state == "confirmed" and applies == "yes"
                for decision, applies in remaining_decisions(
                    decisions_for_subjects(db, event_subjects(db, event)),
                    linked_event_ids(db, event["id"]), report.report,
                )
            ):
                return

    for related in related_subjects(db, subject):
        if related.kind != "offer":
            continue
        for decision in list_identity_decisions(db, subject=related):
            scope = decision.scope
            if decision.state != "confirmed" or not isinstance(scope, i.VariantInterval):
                continue
            start, end = bounds(scope)
            masks = [entry.mask for entry in decision.replaced_by]
            if scope.variant_signature.key == old_key and (end is None or cutoff <= end) and (
                start is None or start < cutoff
            ) and overlap_after_masks(db, scope, scope, masks):
                return
    conflict("variant_change_scope_unproven", "The old variant is not established by a prior applicable mapping.")


def correct_external_identity(db: Connection, body: i.ExternalIdentityCorrectionInput) -> i.ExternalIdentityCorrectionWrite:
    expect_revision(db, body.expected_revision)
    require_subject(db, body.subject)
    pending = {}
    for entry in body.dismiss:
        old = external_report_read(require_row(db, "external_identity_report", entry.report_id))
        if old.subject != body.subject:
            conflict("report_subject_mismatch", "The report belongs to another subject.", report_id=entry.report_id)
        masks = [mask for _, mask in report_masks(db, entry.report_id)] + pending.get(entry.report_id, [])
        validate_mask(db, body.subject, old.report.scope, entry.mask, masks)
        pending.setdefault(entry.report_id, []).append(entry.mask)
    if body.variant_change is not None:
        check_variant_change(db, body.subject, body.variant_change)
    if body.replacement is not None:
        verify_scope(db, body.subject, body.replacement.scope)
        issues = replacement_issues(db, body.subject, body.replacement, pending)
        if issues:
            conflict("external_identity_correction_unresolved", "The replacement evidence remains contradictory.",
                     issues=issues)

    resolution_id = new_id()
    replacement_id = None
    if body.replacement is not None:
        replacement_id = insert_external_report(db, body.subject, body.replacement)
    change = body.variant_change
    db.execute(
        "INSERT INTO external_identity_resolution VALUES (?, ?, ?, ?, ?, ?, ?, 'S2', ?, ?)",
        (
            resolution_id, *subject_columns(body.subject), replacement_id,
            change.model_dump_json() if change is not None else None,
            change.supersedes_id if change is not None else None,
            encode_evidence(body.evidence), body.reason, now(),
        ),
    )
    for entry in body.dismiss:
        db.execute(
            "INSERT INTO external_report_dismissal VALUES (?, ?, ?)",
            (resolution_id, entry.report_id, entry.mask.model_dump_json()),
        )
    return i.ExternalIdentityCorrectionWrite(resolution_id=resolution_id, replacement_report_id=replacement_id)


def replacement_issues(db: Connection, subject: i.Subject, report: i.ExternalIdentityReport, pending) -> list[str]:
    issues = [
        problem for identifier in report.claimed_identifiers
        if (problem := catalog.identifier_status(identifier)[1]) is not None
    ]
    for related in related_subjects(db, subject):
        for record in list_external_identity(db, subject=related).reports:
            masks = [mask for _, mask in report_masks(db, record.report_id)] + pending.get(record.report_id, [])
            if overlap_after_masks(db, record.report.scope, report.scope, masks):
                issues.extend(report_pair_issues(report, record.report))
    return list(dict.fromkeys(issues))


def continuity_reasons(
    db: Connection, event_id: str, report: m.ObservationReport, evaluation_at: datetime, subjects,
) -> tuple[list[str], list[m.Reason]]:
    changes = [
        read for subject in subjects if subject.kind == "offer"
        for read in list_external_identity(db, subject=subject).resolutions if read.variant_change is not None
    ]
    superseded = {read.variant_change.supersedes_id for read in changes}
    by_id = {read.resolution_id: read.variant_change for read in changes}
    signature = variant_key(report)
    instant = event_time(report)
    replaced = []
    pending_replacements = []
    uncertain = []
    related_ids = set()
    for read in changes:
        change = read.variant_change
        key = signature_key(change.old_variant_signature)
        if key is None and change.kind == "retracted" and change.supersedes_id in by_id:
            key = signature_key(by_id[change.supersedes_id].old_variant_signature)
        if key is not None and signature is not None and key != signature:
            continue
        related_ids.add(read.resolution_id)
        if read.resolution_id in superseded or change.kind == "retracted":
            continue
        cutoff = change_instant(change)
        if change.kind == "replaced":
            pending_replacements.append(read)
        if cutoff is not None and evaluation_at < cutoff:
            continue
        if change.kind == "disputed" or cutoff is None or key is None or signature is None or instant is None:
            uncertain.append(read.resolution_id)
        elif instant >= cutoff:
            uncertain.append(read.resolution_id)
        else:
            replaced.append(read)
    change_times = {change_instant(read.variant_change) for read in pending_replacements}
    successor_keys = {
        signature_key(read.variant_change.successor_signature) for read in pending_replacements
    } - {None}
    inconsistent = replaced and (len(change_times) > 1 or len(successor_keys) > 1)
    reasons = []
    if uncertain or inconsistent:
        ids = sorted(set(uncertain) | {read.resolution_id for read in pending_replacements})
        reasons.append(m.Reason(
            code="variant_continuity_unknown", scope="event", related_ids=[event_id, *ids],
            message="Continuity of the observed variant at the evaluation moment is unresolved.",
        ))
    elif replaced:
        reasons.append(m.Reason(
            code="variant_replaced", scope="event",
            related_ids=[event_id, *(read.resolution_id for read in replaced)],
            message="The observed variant ceased by the evaluation moment.",
        ))
    return sorted(related_ids), reasons


def resolve_identity(
    db: Connection, event: Row, report: m.ReportRead, evaluation_at: datetime, *,
    offer_ids: Sequence[str] = (), effective_reports: Sequence[m.ReportRead] = (),
) -> IdentityAssessment:
    assessment = IdentityAssessment()
    subjects = event_subjects(db, event, offer_ids)
    event_id = event["id"]
    members = linked_event_ids(db, event_id)
    assessment.variant_change_ids, assessment.reasons = continuity_reasons(
        db, event_id, report.report, evaluation_at, subjects,
    )
    decisions = list(decisions_for_subjects(db, subjects))
    matches = list(remaining_decisions(decisions, members, report.report))
    decisive = [(d, applies) for d, applies in matches if d.state != "candidate"]
    assessment.decision_ids = sorted({
        d.decision_id for d, _ in matches
    } | {
        identifier for d in decisions
        if scope_membership(d.scope, members, report.report) != "no"
        for entry in d.replaced_by
        if scope_membership(entry.mask, members, report.report) != "no"
        for identifier in (d.decision_id, entry.decision_id)
    })
    for subject in subjects:
        for record in list_external_identity(db, subject=subject).reports:
            if scope_membership(record.report.scope, members, report.report) == "no":
                continue
            assessment.report_ids.append(record.report_id)
            assessment.resolution_ids.extend(relevant_replacement_ids(db, record.report_id))
            assessment.resolution_ids.extend(
                resolution_id for resolution_id, mask in report_masks(db, record.report_id)
                if scope_membership(mask, members, report.report) != "no"
            )
    assessment.report_ids = sorted(set(assessment.report_ids))
    assessment.resolution_ids = sorted(set(assessment.resolution_ids))
    confirmed = {d.ti_id for d, applies in decisive if d.state == "confirmed" and applies == "yes"}
    possible = {d.ti_id for d, _ in decisive if d.state == "confirmed"}
    blockers = [
        d for d, _ in decisive if d.state in ("disputed", "ended")
        or d.state == "rejected" and (d.ti_id is None or d.ti_id in possible)
    ]

    def explain(code: str, message: str, ids: list[str] | None = None) -> None:
        if all(reason.code != code for reason in assessment.reasons):
            assessment.reasons.append(
                m.Reason(code=code, scope="event", related_ids=[event_id, *(ids or [])], message=message)
            )

    if len(possible) > 1 or any(d.state == "disputed" for d in blockers):
        explain("identity_conflict", "The applicable correspondence is disputed or conflicting.", assessment.decision_ids)
    elif blockers or not confirmed:
        code = "identity_scope_unknown" if possible and not blockers else "identity_unconfirmed"
        explain(code, "There is no established correspondence applicable to this event.", assessment.decision_ids)
    else:
        assessment.ti_id = next(iter(confirmed))
        target = master(db, assessment.ti_id)
        if catalog.trade_item_status(db, assessment.ti_id) == "retired":
            explain("trade_item_retired", "The mapped trade item is retired.", [assessment.ti_id])
        active = [
            (record, applies) for subject in subjects
            for record, applies in external_active_at(db, subject, event, report.report)
        ]
        testimony = [report, *(item for item in effective_reports if item.report_id != report.report_id)]
        testimony.extend(record for record, _ in active)
        for code, report_ids in testimony_conflicts(db, testimony):
            explain(code, "Applicable identity evidence is contradictory.", report_ids)
        for read in [report, *effective_reports]:
            for code in identity_issues(db, target, read.report):
                explain(code, "The observation is inconsistent with the confirmed trade item.", [read.report_id])
        for record, _ in active:
            for code in identity_issues(db, target, record.report):
                explain(code, "An external identity report conflicts with the confirmed trade item.", [record.report_id])
        for read in [report, *effective_reports]:
            established = [read.report, *(record.report for record, applies in active if applies == "yes")]
            if not complete_identity(established):
                explain("identity_unconfirmed", "The applicable evidence does not establish the reported form and product.",
                        [read.report_id])
    return assessment


def complete_identity(reports) -> bool:
    return all(
        any(property_value(report.variant_properties, name) is not None for report in reports)
        for name in (*m.FastenerProperties.model_fields, "package_form")
    )


def observation_identity_issues(db: Connection, event_id: str, report: m.ObservationReport) -> list[str]:
    event = require_row(db, "observation_event", event_id)
    if event["offer_id"] is None:
        return []
    subjects = event_subjects(db, event)
    issues = []
    for decision, _ in remaining_decisions(
        decisions_for_subjects(db, subjects), linked_event_ids(db, event_id), report,
    ):
        if decision.state != "confirmed":
            continue
        target = master(db, decision.ti_id)
        issues.extend(identity_issues(db, target, report))
        for subject in subjects:
            for record, _ in external_active_at(db, subject, event, report):
                issues.extend(identity_issues(db, target, record.report))
    return list(dict.fromkeys(issues))
