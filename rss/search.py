from datetime import datetime
from fractions import Fraction
from sqlite3 import Connection
from typing import Literal

from . import models as m
from . import records as r
from .catalog_corrections import require_active_position
from .eligibility import eligibility_states
from .selection import scope_problem
from .storage import now


class SearchInput(m.Model):
    position_id: m.ID
    source: m.Text
    observed_at: m.Value[m.Timestamp]
    context: m.SearchContext
    outcome: Literal["found", "not_found"]
    evidence: m.Evidence


class SearchWrite(m.Model):
    evidence_id: m.ID


class SearchRead(SearchInput):
    evidence_id: m.ID
    reported_at: m.Timestamp


def record_search(db: Connection, body: SearchInput) -> SearchWrite:
    require_active_position(db, body.position_id)
    evidence_id = r.new_id()
    db.execute(
        "INSERT INTO search_evidence VALUES (?, ?, ?, ?, ?)",
        (evidence_id, body.position_id, body.source, body.model_dump_json(exclude_unset=True), now()),
    )
    return SearchWrite(evidence_id=evidence_id)


def read_search(db: Connection, position_id=None, source=None, *, include_dismissed=True) -> list[SearchRead]:
    query = "SELECT * FROM search_evidence"
    if not include_dismissed:
        query += " AS evidence LEFT JOIN search_evidence_dismissal AS dismissal ON dismissal.evidence_id = evidence.id"
        rows = db.execute(query + " WHERE position_id = ? AND dismissal.evidence_id IS NULL ORDER BY evidence.id",
                          (position_id,))
    else:
        rows = r.select_rows(db, query, position_id=position_id, source=source)
    return [
        SearchRead(evidence_id=row["id"], reported_at=row["reported_at"],
                   **SearchInput.model_validate_json(row["payload"]).model_dump())
        for row in rows
    ]


def _search_applies(
    search: m.SearchContext, searched_at: datetime, request: m.PositionContext, evaluation_at: datetime,
    *, found: bool,
) -> bool:
    mode = m.value_of(search.price_mode)
    if mode is None or mode != m.value_of(request.price_mode):
        return False
    for name in ("common_unit", "currency"):
        actual = m.value_of(getattr(search, name))
        if actual is None or actual != m.value_of(getattr(request, name)):
            return False
    limits = [
        m.value_of(value)
        for value in (search.quantity_min, request.quantity_min, request.quantity_max, search.quantity_max)
    ]
    if any(value is None for value in limits):
        return False
    search_min, request_min, request_max, search_max = map(Fraction, limits)
    # A positive report proves a match somewhere in its stated scope. A negative
    # report can cover a subset of the scope that was searched.
    if found:
        quantity_matches = 0 < request_min <= search_min <= search_max <= request_max
        scope_matches = scope_problem(request.scope, search.scope) is None
    else:
        quantity_matches = 0 < search_min <= request_min <= request_max <= search_max
        scope_matches = scope_problem(search.scope, request.scope) is None
    if not quantity_matches or not scope_matches:
        return False
    if mode == "ordinary":
        return True

    searched_states = eligibility_states(search, searched_at)
    requested_states = eligibility_states(request, evaluation_at)
    return (
        searched_states == requested_states
        and None not in searched_states.values()
        and True in searched_states.values()
    )


def applicable_evidence(
    db: Connection, position_ids: tuple[str, ...], context: m.PositionContext, evaluation_at: datetime,
    source_scope: list[str] | None, assessments: list[m.CostBasis],
) -> list[SearchRead]:
    # A recorded candidate or applicable price is evidence of a found offer. Never
    # describe an already found candidate as absent on its source.
    found_sources = set()
    for basis in assessments:
        if basis.offer_id is not None and (basis.candidate_ids or basis.report_ids):
            if not basis.candidate_ids and basis.reasons and all(
                reason.code in {"future_observation", "different_context"} for reason in basis.reasons
            ):
                continue
            offer_ids = basis.offer_ids or [basis.offer_id]
            found_sources.update(
                db.execute(
                    "SELECT external_item.source FROM offer JOIN external_item ON external_item.id = offer.external_item_id "
                    "WHERE offer.id = ?", (offer_id,),
                ).fetchone()["source"]
                for offer_id in offer_ids
            )
    applicable = []
    searches = (
        row for position_id in position_ids for row in read_search(db, position_id=position_id, include_dismissed=False)
    )
    for row in searches:
        if source_scope is not None and row.source not in source_scope:
            continue
        at = m.value_of(row.observed_at)
        if at is None:
            continue
        searched_at = datetime.fromisoformat(at)
        found = row.outcome == "found"
        if searched_at > evaluation_at or not _search_applies(
            row.context, searched_at, context, evaluation_at, found=found,
        ):
            continue
        if found:
            found_sources.add(row.source)
        applicable.append(row)
    return [row for row in applicable if row.outcome == "found" or row.source not in found_sources]
