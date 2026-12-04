from datetime import datetime
from fractions import Fraction
from sqlite3 import Connection
from typing import Annotated, Literal

from pydantic import Field, model_validator

from . import models as m
from . import records as r
from .event_links import equivalent_event_subjects, event_ids
from .storage import now


class CorrectionInput(m.Model):
    expected_revision: m.Revision
    event_id: m.ID
    corrected_report: m.ObservationReport | None = None
    selected_report_id: m.ID | None = None
    unresolved: Literal[True] | None = None
    covered_report_ids: Annotated[list[m.ID], Field(min_length=1, max_length=128)]
    evidence: m.Evidence
    reason: m.Text
    replaces_id: m.ID | None = None

    @model_validator(mode="after")
    def check_selection(self):
        if sum(item is not None for item in (self.corrected_report, self.selected_report_id, self.unresolved)) != 1:
            raise ValueError("Choose one of corrected report, selected report or unresolved")
        return self


class CorrectionWrite(m.Model):
    resolution_id: m.ID
    report_id: m.ID | None
    outcome: Literal["new"] = "new"


def _without_evidence(content):
    if isinstance(content, dict):
        return {
            key: _without_evidence(value)
            for key, value in content.items()
            if key not in {"raw_evidence", "evidence", "delivery_evidence", "quantity_evidence"}
        }
    if isinstance(content, list):
        return [_without_evidence(item) for item in content]
    return content


def _comparison_facts(report: m.ObservationReport) -> dict:
    facts = _without_evidence(report.model_dump())
    observed_at = facts["observed_at"]
    if observed_at["state"] == "known":
        observed_at["value"] = datetime.fromisoformat(observed_at["value"])
    numeric_fields = [
        *(facts["price_facts"][field] for field in ("q", "n", "Q", "mandatory_delivery")),
        *(facts["price_facts"][price]["amount"] for price in ("ordinary", "conditional")),
        *(facts["variant_properties"][field] for field in ("length_mm", "diameter_mm", "content_quantity")),
    ]
    for field in numeric_fields:
        if field["state"] == "known":
            field["value"] = Fraction(field["value"])
    return facts


def reports_agree(left: m.ObservationReport, right: m.ObservationReport) -> bool:
    return _comparison_facts(left) == _comparison_facts(right)


def _proof_count(report: m.ObservationReport) -> int:
    return sum(bool(item) for item in (
        report.context.evidence, report.context.scope.evidence,
        report.price_facts.ordinary.evidence, report.price_facts.conditional.evidence,
        report.price_facts.delivery_evidence,
    ))


def current_resolutions(db: Connection, event_ids: tuple[str, ...]):
    return [
        row for event_id in event_ids
        for row in db.execute(
            "SELECT * FROM observation_resolution AS current WHERE event_id = ? "
            "AND NOT EXISTS (SELECT 1 FROM observation_resolution AS next "
            "WHERE next.supersedes_id = current.id)",
            (event_id,),
        )
    ]


def _covered_reports(db: Connection, resolution_id: str) -> list[str]:
    return [
        row["report_id"] for row in r.select_rows(
            db, "SELECT report_id FROM resolution_report", resolution_id=resolution_id,
        )
    ]


def resolution_refs(db: Connection, event_id: str) -> list[str]:
    return [row["id"] for row in r.select_rows(db, "SELECT id FROM observation_resolution", event_id=event_id)]


def read_resolutions(db: Connection, event_id: str) -> list[m.ObservationResolutionRead]:
    return [
        m.ObservationResolutionRead(
            resolution_id=row["id"], event_id=event_id, selected_report_id=row["selected_report_id"],
            covered_report_ids=_covered_reports(db, row["id"]), evidence=r.decode_evidence(row["evidence"]),
            reason=row["reason"], actor=row["actor"], decided_at=row["decided_at"], replaces_id=row["supersedes_id"],
        )
        for row in r.select_rows(db, "SELECT * FROM observation_resolution", event_id=event_id)
    ]


def event_observation_reports(db: Connection, event: m.EventRead) -> list[m.ReportRead]:
    return [
        report for member in event_ids(db, event.event_id)
        for report in (
            event.reports if member == event.event_id else
            [r.report_read(row) for row in r.select_rows(db, "SELECT * FROM observation_report", event_id=member)]
        )
    ]


def effective_reports(
    db: Connection, event: m.EventRead, *, keep_agreeing: bool = False,
) -> list[m.ReportRead]:
    members = event_ids(db, event.event_id)
    if not equivalent_event_subjects(db, members):
        return []
    reports = event_observation_reports(db, event)
    resolutions = current_resolutions(db, members)
    if resolutions:
        [active] = resolutions
        if active["selected_report_id"] is None:
            return []
        selected = next(report for report in reports if report.report_id == active["selected_report_id"])
        covered = set(_covered_reports(db, active["id"]))
        return [selected, *(
            report for report in reports
            if report.report_id not in covered and not reports_agree(report.report, selected.report)
        )]

    if keep_agreeing or len(reports) < 2:
        return reports
    first = reports[0].report
    if all(reports_agree(first, report.report) for report in reports[1:]):
        return [max(reports, key=lambda report: _proof_count(report.report))]
    return reports


def correct_observation(db: Connection, body: CorrectionInput) -> CorrectionWrite:
    r.expect_revision(db, body.expected_revision)
    r.require_row(db, "observation_event", body.event_id)
    members = event_ids(db, body.event_id)
    if not equivalent_event_subjects(db, members):
        raise r.CommandError(409, "event_link_unresolved", "The linked events' subject equivalence is unresolved.")
    previous = current_resolutions(db, members)
    previous_id = previous[0]["id"] if previous else None
    if body.replaces_id != previous_id:
        if body.replaces_id is not None:
            r.require_row(db, "observation_resolution", body.replaces_id)
        raise r.CommandError(409, "resolution_scope_conflict", "Identify the resolution being replaced.",
                             resolution_id=previous_id)

    covered = set(body.covered_report_ids)
    if len(covered) != len(body.covered_report_ids):
        raise r.CommandError(422, "duplicate_report_ids", "Covered report IDs must be unique.")
    for report_id in covered:
        if r.require_row(db, "observation_report", report_id)["event_id"] not in members:
            raise r.CommandError(409, "report_event_mismatch", "The report belongs to a different event.")
    selected = body.selected_report_id
    if selected is not None and selected not in covered:
        r.require_row(db, "observation_report", selected)
        raise r.CommandError(409, "report_not_covered", "The selected report must be covered by the resolution.")
    if previous_id is not None:
        # Replacing a resolution must not reactivate reports it had already dismissed.
        covered.update(_covered_reports(db, previous_id))
    corrected_id = None
    if body.corrected_report is not None:
        corrected_id = r.new_id()
        db.execute(
            "INSERT INTO observation_report VALUES (?, ?, ?, ?)",
            (corrected_id, body.event_id, now(), body.corrected_report.model_dump_json(exclude_unset=True)),
        )
        selected = corrected_id
        covered.add(corrected_id)

    resolution_id = r.new_id()
    db.execute(
        "INSERT INTO observation_resolution VALUES (?, ?, ?, ?, ?, 'S2', ?, ?)",
        (resolution_id, body.event_id, selected, r.encode_evidence(body.evidence), body.reason, now(), previous_id),
    )
    db.executemany("INSERT INTO resolution_report VALUES (?, ?)",
                   [(resolution_id, report_id) for report_id in sorted(covered)])
    return CorrectionWrite(resolution_id=resolution_id, report_id=corrected_id)
