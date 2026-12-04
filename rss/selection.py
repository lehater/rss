from dataclasses import dataclass, field
from datetime import datetime
from sqlite3 import Connection, Row

from . import models as m
from .event_links import event_ids, subjects_equivalent
from .observation_resolutions import effective_reports, reports_agree
from .offer_relations import offer_groups
from .records import event_read, require_row


DIMENSIONS = ("buyer_scope", "location_scope", "fulfillment_scope", "variant_scope")


def equivalent_offer_ids(db: Connection, offer_id: str) -> tuple[str, ...]:
    [group] = offer_groups(db, [offer_id])
    return group.offer_ids


def scope_problem(actual: m.AcquisitionScope, target: m.AcquisitionScope) -> str | None:
    if not actual.evidence or not target.evidence:
        return "context_unknown"
    unknown = False
    for name in DIMENSIONS:
        recorded = getattr(actual, name)
        requested = getattr(target, name)
        if recorded.state == requested.state == "not_applicable":
            continue
        actual_value = m.value_of(recorded)
        requested_value = m.value_of(requested)
        if isinstance(actual_value, m.ScopeExact) and isinstance(requested_value, m.ScopeExact):
            if actual_value.key != requested_value.key:
                return "different_context"
        elif not (isinstance(actual_value, m.ScopeAny) and requested_value is not None):
            unknown = True
    return "context_unknown" if unknown else None


@dataclass(frozen=True)
class Fact:
    row: Row
    report: m.ReportRead
    moment: datetime | None
    context_problem: str | None

    @property
    def ids(self) -> tuple[str, str]:
        return self.row["id"], self.report.report_id


@dataclass
class Selection:
    events: list[m.EventRead] = field(default_factory=list)
    latest: list[Fact] = field(default_factory=list)
    influential: list[Fact] = field(default_factory=list)
    exclusions: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)
    blocker: tuple[str, tuple[str, ...]] | None = None


def fact_ids(facts: list[Fact]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(record_id for fact in facts for record_id in fact.ids))


def select_latest(
    db: Connection, rows: list[Row], context: m.PositionContext, evaluation_at: datetime,
) -> Selection:
    selection = Selection()
    known = []
    uncertain = []
    seen = set()
    available_rows = {row["id"]: row for row in rows}
    for row in rows:
        if row["id"] in seen:
            continue
        member_ids = event_ids(db, row["id"])
        seen.update(member_ids)
        members = [
            available_rows.get(member) or require_row(db, "observation_event", member)
            for member in member_ids
        ]
        events = [event_read(db, member) for member in members]
        selection.events.extend(events)
        report_rows = {
            report.report_id: member for member, event in zip(members, events) for report in event.reports
        }
        linked_unresolved = not set(member_ids).issubset(available_rows) or not subjects_equivalent(db, members)
        effective = effective_reports(db, events[0], keep_agreeing=True)
        # An explicitly unresolved event can still affect ordering at the times originally reported.
        conflicted = linked_unresolved or not effective or any(
            not reports_agree(effective[0].report, report.report) for report in effective[1:]
        )
        reports = effective if effective and not linked_unresolved else [
            report for event in events for report in event.reports
        ]
        if not conflicted:
            reports = [report for report in reports if report.report.context.scope.evidence] or reports
        for report in reports:
            problem = scope_problem(report.report.context.scope, context.scope)
            observed_at = m.value_of(report.report.observed_at)
            moment = datetime.fromisoformat(observed_at) if observed_at is not None else None
            fact = Fact(report_rows[report.report_id], report, moment, problem)
            if moment is not None and moment > evaluation_at:
                selection.exclusions.append(("future_observation", fact.ids))
            elif problem == "different_context":
                selection.exclusions.append((problem, fact.ids))
            elif linked_unresolved:
                uncertain.append((fact, "event_link_unresolved"))
            elif conflicted:
                uncertain.append((fact, "event_conflict"))
            elif moment is None:
                uncertain.append((fact, "observation_time_unknown"))
            else:
                known.append(fact)

    latest_at = max((fact.moment for fact in known), default=None)
    latest = []
    for fact in known:
        if fact.moment == latest_at:
            latest.append(fact)
        else:
            selection.exclusions.append(("superseded_observation", fact.ids))
    blockers = []
    for fact, code in uncertain:
        if latest_at is None or fact.moment is None or fact.moment >= latest_at:
            blockers.append((fact, code))
        else:
            selection.exclusions.append(("superseded_observation", fact.ids))

    selection.influential = latest + [fact for fact, _ in blockers]
    if blockers:
        codes = {code for _, code in blockers}
        code = next(
            priority for priority in ("event_link_unresolved", "event_conflict", "observation_time_unknown")
            if priority in codes
        )
        selection.blocker = (code, fact_ids(selection.influential))
    elif latest and any(not reports_agree(latest[0].report.report, fact.report.report) for fact in latest[1:]):
        selection.blocker = ("event_conflict", fact_ids(latest))
    else:
        selection.latest = [fact for fact in latest if fact.context_problem is None] or latest
    return selection
