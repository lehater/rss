from sqlite3 import Connection, Row
from typing import Literal

from . import models as m
from . import records as r
from .offer_relations import offer_groups
from .storage import now


class EventLinkProof(m.Model):
    event_id: m.ID
    same_event_as: m.ID
    evidence: m.Evidence
    reason: m.Text


class LinkSameEventInput(EventLinkProof):
    action: Literal["link_same_event"]
    expected_revision: m.Revision


class EventLinkWrite(m.Model):
    change_id: m.ID
    event_id: m.ID
    same_event_as: m.ID
    outcome: Literal["new", "repeated"]


class EventLinkRead(m.Model):
    change_id: m.ID
    event_id: m.ID
    same_event_as: m.ID
    evidence: m.Evidence
    reason: m.Text
    actor: Literal["S2"]
    decided_at: m.Timestamp


def event_ids(db: Connection, event_id: str) -> tuple[str, ...]:
    return tuple(row[0] for row in db.execute(
        "WITH RECURSIVE linked(id) AS ("
        " SELECT ? UNION"
        " SELECT CASE WHEN link.event_id = linked.id THEN link.same_event_as ELSE link.event_id END"
        " FROM observation_event_link AS link JOIN linked"
        " ON link.event_id = linked.id OR link.same_event_as = linked.id"
        ") SELECT id FROM linked ORDER BY id",
        (event_id,),
    ))


def read_event_links(db: Connection, event_id: str) -> list[EventLinkRead]:
    return sorted((
        EventLinkRead(
            change_id=row["id"], event_id=row["event_id"], same_event_as=row["same_event_as"],
            evidence=r.decode_evidence(row["evidence"]), reason=row["reason"],
            actor=row["actor"], decided_at=row["decided_at"],
        )
        for member in event_ids(db, event_id)
        for row in r.select_rows(db, "SELECT * FROM observation_event_link", event_id=member)
    ), key=lambda link: (link.decided_at, link.change_id))


def subjects_equivalent(db: Connection, rows: list[Row]) -> bool:
    offers = {row["offer_id"] for row in rows}
    if None not in offers:
        if len(offers) == 1:
            return True
        [group] = offer_groups(db, [min(offers)])
        return offers.issubset(group.offer_ids) and not group.issues
    if offers != {None}:
        return False
    positions = {row["position_id"] for row in rows}
    if len(positions) == 1:
        return True

    from .catalog_corrections import position_group

    return any(positions.issubset(position_group(db, position_id)) for position_id in positions)


def link_same_event(db: Connection, body: LinkSameEventInput) -> EventLinkWrite:
    from .observation_resolutions import current_resolutions

    r.expect_revision(db, body.expected_revision)
    if body.event_id == body.same_event_as:
        raise r.CommandError(422, "self_event_link", "Provide two different event IDs.")
    for event_id in (body.event_id, body.same_event_as):
        r.require_row(db, "observation_event", event_id)
    left = event_ids(db, body.event_id)
    right = event_ids(db, body.same_event_as)
    if body.same_event_as in left:
        for link in read_event_links(db, body.event_id):
            if (
                {link.event_id, link.same_event_as} == {body.event_id, body.same_event_as}
                and link.evidence == body.evidence and link.reason == body.reason
            ):
                return EventLinkWrite(
                    change_id=link.change_id, event_id=link.event_id, same_event_as=link.same_event_as,
                    outcome="repeated",
                )
        raise r.CommandError(409, "event_link_already_connected", "The event IDs are already connected.")

    members = left + right
    if not equivalent_event_subjects(db, members):
        raise r.CommandError(409, "event_subject_mismatch", "The events require proven equivalent subjects.")
    if len(current_resolutions(db, members)) > 1:
        raise r.CommandError(
            409, "event_link_resolution_conflict", "The event groups have separate active resolutions.",
        )

    change_id = r.new_id()
    db.execute(
        "INSERT INTO observation_event_link VALUES (?, ?, ?, ?, ?, 'S2', ?)",
        (change_id, body.event_id, body.same_event_as, r.encode_evidence(body.evidence), body.reason, now()),
    )
    return EventLinkWrite(
        change_id=change_id, event_id=body.event_id, same_event_as=body.same_event_as, outcome="new",
    )


def equivalent_event_subjects(db: Connection, members: tuple[str, ...]) -> bool:
    return len(members) == 1 or subjects_equivalent(
        db, [r.require_row(db, "observation_event", member) for member in members],
    )
