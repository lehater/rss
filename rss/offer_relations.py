from collections.abc import Iterable
from dataclasses import dataclass
from sqlite3 import Connection, Row
from typing import Literal

from . import models as m
from . import records as r
from .storage import now


type Relation = Literal["possible_duplicate", "confirmed_same", "distinct"]


class OfferRelationInput(m.Model):
    expected_revision: m.Revision
    left_offer_id: m.ID
    right_offer_id: m.ID
    relation: Relation
    evidence: m.Evidence
    reason: m.Text
    replaces_id: m.ID | None = None


class OfferRelationWrite(m.Model):
    relation_id: m.ID
    outcome: Literal["new", "repeated"]


class OfferRelationRead(m.Model):
    relation_id: m.ID
    left_offer_id: m.ID
    right_offer_id: m.ID
    relation: Relation
    evidence: m.Evidence
    reason: m.Text
    actor: Literal["S2"]
    decided_at: m.Timestamp
    replaces_id: m.ID | None
    active: bool


@dataclass(frozen=True)
class OfferGroup:
    offer_ids: tuple[str, ...]
    relation_ids: tuple[str, ...]
    issues: tuple[str, ...]
    possible_offer_ids: tuple[str, ...] = ()


def active_relations(db: Connection) -> list[Row]:
    return db.execute(
        "SELECT relation.* FROM offer_relation AS relation WHERE NOT EXISTS"
        " (SELECT 1 FROM offer_relation AS newer WHERE newer.supersedes_id = relation.id) ORDER BY relation.id",
    ).fetchall()


def list_offer_relations(db: Connection, offer_id: str | None = None) -> list[OfferRelationRead]:
    if offer_id is not None:
        r.require_row(db, "offer", offer_id)
    rows = db.execute(
        "SELECT relation.*, NOT EXISTS (SELECT 1 FROM offer_relation AS newer WHERE newer.supersedes_id = relation.id)"
        " AS active FROM offer_relation AS relation"
        " WHERE ? IS NULL OR relation.left_offer_id = ? OR relation.right_offer_id = ? ORDER BY relation.id",
        (offer_id, offer_id, offer_id),
    )
    return [
        OfferRelationRead(
            relation_id=row["id"], left_offer_id=row["left_offer_id"], right_offer_id=row["right_offer_id"],
            relation=row["relation"], evidence=r.decode_evidence(row["evidence"]), reason=row["reason"],
            actor=row["actor"], decided_at=row["decided_at"], replaces_id=row["supersedes_id"], active=bool(row["active"]),
        )
        for row in rows
    ]


def group_for(ids: Iterable[str], links: Iterable[Row]) -> dict[str, set[str]]:
    adjacency = {offer_id: set() for offer_id in ids}
    for link in links:
        if link["relation"] == "confirmed_same":
            left, right = link["left_offer_id"], link["right_offer_id"]
            adjacency.setdefault(left, set()).add(right)
            adjacency.setdefault(right, set()).add(left)
    assignments = {}
    for offer_id in adjacency:
        if offer_id in assignments:
            continue
        members = {offer_id}
        nearby = [offer_id]
        while nearby:
            new_members = adjacency[nearby.pop()] - members
            members.update(new_members)
            nearby.extend(new_members)
        assignments.update(dict.fromkeys(members, members))
    return assignments


def add_offer_relation(db: Connection, body: OfferRelationInput) -> OfferRelationWrite:
    r.expect_revision(db, body.expected_revision)
    left, right = sorted((body.left_offer_id, body.right_offer_id))
    if left == right:
        raise r.CommandError(422, "self_offer_relation", "Provide two different offer representations.")
    r.require_row(db, "offer", left)
    r.require_row(db, "offer", right)

    relations = active_relations(db)
    for row in relations:
        if (
            row["left_offer_id"] == left and row["right_offer_id"] == right and row["relation"] == body.relation
            and row["supersedes_id"] == body.replaces_id and row["reason"] == body.reason
            and r.decode_evidence(row["evidence"]) == body.evidence
        ):
            return OfferRelationWrite(relation_id=row["id"], outcome="repeated")
    if body.replaces_id is not None:
        previous = r.require_row(db, "offer_relation", body.replaces_id)
        if (previous["left_offer_id"], previous["right_offer_id"]) != (left, right):
            raise r.CommandError(409, "offer_relation_pair_mismatch", "The replaced decision concerns another pair.")
        if not any(row["id"] == body.replaces_id for row in relations):
            raise r.CommandError(409, "offer_relation_not_current", "The decision has already been replaced.")

    if body.relation == "confirmed_same":
        remaining = [row for row in relations if row["id"] != body.replaces_id]
        groups = group_for([left, right], remaining)
        combined = groups[left] | groups[right]
        conflicts = [
            row["id"] for row in remaining
            if row["relation"] == "distinct" and row["left_offer_id"] in combined and row["right_offer_id"] in combined
        ]
        if conflicts:
            raise r.CommandError(
                409, "offer_relation_conflict", "This equivalence would conflict with an active distinct decision.",
                relation_ids=conflicts,
            )
    relation_id = r.new_id()
    db.execute(
        "INSERT INTO offer_relation VALUES (?, ?, ?, ?, ?, ?, 'S2', ?, ?)",
        (relation_id, left, right, body.relation, r.encode_evidence(body.evidence),
         body.reason, now(), body.replaces_id),
    )
    return OfferRelationWrite(relation_id=relation_id, outcome="new")


def implicit_duplicate_pairs(
    db: Connection, groups: dict[str, set[str]], relations: list[Row],
) -> list[tuple[str, str]]:
    def canonical(offer_id: str) -> str:
        return min(groups.get(offer_id, (offer_id,)))

    distinct = {
        tuple(sorted((canonical(row["left_offer_id"]), canonical(row["right_offer_id"]))))
        for row in relations if row["relation"] == "distinct"
    }
    possible_pairs = db.execute(
        "SELECT a.id AS left_id, b.id AS right_id FROM offer AS a JOIN offer AS b"
        " ON a.external_item_id = b.external_item_id AND a.seller_scope = b.seller_scope AND a.id < b.id"
        " WHERE a.external_offer_key IS NULL OR b.external_offer_key IS NULL"
    )
    pairs = []
    for row in possible_pairs:
        left, right = row["left_id"], row["right_id"]
        left_group, right_group = canonical(left), canonical(right)
        if left_group != right_group and tuple(sorted((left_group, right_group))) not in distinct:
            pairs.append((left, right))
    return pairs


def possible_neighbors(members: set[str], pairs: Iterable[tuple[str, str]]) -> set[str]:
    return {
        other
        for left, right in pairs
        for member, other in ((left, right), (right, left))
        if member in members
    }


def possible_offer_duplicates(db: Connection, offer_id: str) -> list[str]:
    r.require_row(db, "offer", offer_id)
    relations = active_relations(db)
    groups = group_for([offer_id], relations)
    pairs = implicit_duplicate_pairs(db, groups, relations)
    pairs.extend(
        (row["left_offer_id"], row["right_offer_id"]) for row in relations if row["relation"] == "possible_duplicate"
    )
    return sorted(possible_neighbors(groups[offer_id], pairs) - {offer_id})


def offer_groups(db: Connection, candidate_offer_ids: Iterable[str]) -> list[OfferGroup]:
    candidates = set(candidate_offer_ids)
    relations = active_relations(db)
    groups = group_for(candidates, relations)
    implicit_pairs = implicit_duplicate_pairs(db, groups, relations)
    result = []
    remaining = set(candidates)
    while remaining:
        members = groups[min(remaining)]
        remaining.difference_update(members)
        possible = possible_neighbors(members, implicit_pairs)
        issues = set()
        relation_ids = []
        for row in relations:
            left_in_group = row["left_offer_id"] in members
            right_in_group = row["right_offer_id"] in members
            if not (left_in_group or right_in_group):
                continue
            relation_ids.append(row["id"])
            if row["relation"] == "distinct" and left_in_group and right_in_group:
                issues.add("offer_relation_conflict")
            if row["relation"] == "possible_duplicate":
                if left_in_group:
                    possible.add(row["right_offer_id"])
                if right_in_group:
                    possible.add(row["left_offer_id"])
        if possible:
            issues.add("possible_duplicate")
        result.append(OfferGroup(
            tuple(sorted(members)), tuple(relation_ids), tuple(sorted(issues)), tuple(sorted(possible)),
        ))
    return result
