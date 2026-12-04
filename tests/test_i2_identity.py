from datetime import datetime
from fractions import Fraction

import pytest
from fastapi.testclient import TestClient

from rss import identity, identity_models as i, models as m, records as r
from rss.api import create_app
from rss.offer_relations import OfferRelationInput, add_offer_relation
from rss.storage import connection, migrate, revision, transaction
from tests.scenario_i1 import admission, evidence, known, observation, request
from tests.scenario_i2 import (
    BEFORE_CHANGE, CHANGE, VARIANT, Scenario, assert_offer_reason, cost, four_offers,
)
from tests.scenario_i2 import event_scope as http_event_scope


START = "2026-01-03T08:00:00Z"
OBSERVED = "2026-01-03T11:00:00Z"
CUTOFF = "2026-01-03T12:00:00Z"
STOP = "2026-01-04T00:00:00Z"
BEFORE_CUTOFF = "2026-01-03T11:59:59Z"


@pytest.fixture
def scenario(tmp_path):
    path = tmp_path / "synthetic.sqlite3"
    migrate(path)
    with connection(path) as db, transaction(db, write=True):
        ti_id = r.admit(db, m.AdmissionInput.model_validate(admission(0))).ti_id
        item_id = r.register_item(db, m.ExternalItemSpec(
            source="synthetic", identity_evidence=evidence("synthetic:item-evidence"),
        )).external_item_id
        offer = create_offer(db, item_id, "primary")
        yield db, ti_id, item_id, offer


def create_offer(db, item_id, seller):
    offer_id = r.register_offer(db, m.OfferSpec(
        external_item_id=item_id, seller_scope=seller,
        variant_evidence=evidence("synthetic:offer-evidence"),
    )).offer_id
    return i.Subject(kind="offer", id=offer_id)


def create_event(db, offer, key, at=OBSERVED, variant="variant-a"):
    payload = observation("offer", offer.id, form="single", q="1", n="1", quantity="1", price="8", delivery="0")
    payload["event_key"] = key
    payload["report"]["observed_at"] = known(at) if at else {"state": "unknown"}
    scope = payload["report"]["context"]["scope"]
    payload["report"]["context"]["scope"] = {**scope, "variant_scope": known({"kind": "exact", "key": variant})}
    return r.register_observation(db, m.ObservationInput.model_validate(payload))


def interval(start=START, stop=STOP, key="variant-a"):
    return i.VariantInterval(
        kind="variant_interval", effective_from=start, effective_to=stop,
        variant_signature=i.VariantSignature(key=key, evidence=evidence("synthetic:signature")),
        evidence=evidence("synthetic:interval"),
    )


def event_scope(*event_ids):
    return i.EventScope(kind="events", event_ids=list(event_ids), evidence=evidence("synthetic:event-scope"))


def decide(db, subject, state, scope, ti_id=None, replaces=None):
    return identity.confirm_identity(db, i.IdentityInput(
        expected_revision=revision(db), subject=subject, state=state, scope=scope, ti_id=ti_id,
        replaces=replaces or [], reason="Synthetic correspondence", evidence=evidence("synthetic:correspondence"),
    )).decision_id


def assess(db, event_id, at=CUTOFF):
    event = r.require_row(db, "observation_event", event_id)
    [report] = r.event_read(db, event).reports
    return identity.resolve_identity(db, event, report, datetime.fromisoformat(at))


def codes(result):
    return {reason.code for reason in result.reasons}


def test_interval_and_event_masks_preserve_neighbours(scenario):
    db, ti_id, item_id, offer = scenario
    first = create_event(db, offer, "first")
    neighbour = create_event(db, offer, "neighbour", "2026-01-03T11:10:00Z")
    boundary = create_event(db, offer, "boundary", CUTOFF)
    unknown = create_event(db, offer, "unknown", None)
    card = i.Subject(kind="item", id=item_id)
    original = decide(db, card, "confirmed", interval(), ti_id)
    end_scope = interval(CUTOFF)
    ended = decide(db, card, "ended", end_scope, replaces=[i.DecisionReplacement(decision_id=original, mask=end_scope)])
    one = event_scope(first.event_id)
    dispute = decide(db, card, "disputed", one, replaces=[i.DecisionReplacement(decision_id=original, mask=one)])

    assert codes(assess(db, first.event_id)) == {"identity_conflict"}
    assert assess(db, neighbour.event_id).ti_id == ti_id
    assert codes(assess(db, boundary.event_id)) == {"identity_unconfirmed"}
    assert assess(db, unknown.event_id).ti_id is None
    with pytest.raises(r.CommandError, match="scope_already_masked"):
        decide(db, card, "disputed", one, replaces=[i.DecisionReplacement(decision_id=original, mask=one)])
    with pytest.raises(r.CommandError, match="decision_scope_conflict"):
        decide(db, card, "confirmed", one, ti_id)
    corrected = decide(
        db, card, "confirmed", one, ti_id,
        replaces=[i.DecisionReplacement(decision_id=dispute, mask=i.FullMask(kind="all"))],
    )
    assert assess(db, first.event_id).ti_id == ti_id
    assert set(assess(db, first.event_id).decision_ids) == {original, dispute, corrected}
    assert {row.decision_id for row in identity.list_identity_decisions(db, subject=card)} == {
        original, ended, dispute, corrected,
    }


def test_standalone_conflict_and_scoped_correction_keep_original(scenario):
    db, ti_id, item_id, offer = scenario
    first = create_event(db, offer, "first")
    second = create_event(db, offer, "second", "2026-01-03T11:10:00Z")
    decide(db, offer, "confirmed", event_scope(first.event_id, second.event_id), ti_id)
    card = i.Subject(kind="item", id=item_id)
    wrong = i.ExternalIdentityReport(
        variant_properties=m.VariantProperties(length_mm=m.Known[m.DecimalText](state="known", value="40")),
        evidence=evidence("synthetic:incorrect-card"),
    )
    conflicting = identity.register_external_identity(db, card, wrong)
    repeated = identity.register_external_identity(db, card, wrong)
    assert conflicting.outcome == "conflict"
    assert repeated.outcome == "repeated"
    assert repeated.report_id == conflicting.report_id
    assert codes(assess(db, first.event_id)) == {"identity_conflict"}
    correction = identity.correct_external_identity(db, i.ExternalIdentityCorrectionInput(
        expected_revision=revision(db), subject=card,
        dismiss=[i.ReportDismissal(report_id=conflicting.report_id, mask=event_scope(first.event_id))],
        replacement=i.ExternalIdentityReport(
            scope=event_scope(first.event_id),
            variant_properties=m.VariantProperties(length_mm=m.Known[m.DecimalText](state="known", value="32")),
            evidence=evidence("synthetic:corrected-card"),
        ),
        evidence=evidence("synthetic:scoped-verification"), reason="Synthetic correction of the first observation",
    ))
    recovered = assess(db, first.event_id)
    assert recovered.reasons == []
    assert recovered.ti_id == ti_id
    assert recovered.resolution_ids == [correction.resolution_id]
    assert set(recovered.report_ids) == {conflicting.report_id, correction.replacement_report_id}
    assert codes(assess(db, second.event_id)) == {"identity_conflict"}
    stored = identity.list_external_identity(db, subject=card)
    assert {row.report_id for row in stored.reports} == {conflicting.report_id, correction.replacement_report_id}
    assert db.execute("SELECT count(*) FROM observation_event").fetchone()[0] == 2


def test_variant_continuity_at_cutoff_and_retraction(scenario):
    db, ti_id, item_id, offer = scenario
    other = create_offer(db, item_id, "independent")
    old_event = create_event(db, offer, "old")
    new_old_event = create_event(db, offer, "old-after-cutoff", CUTOFF)
    independent = create_event(db, other, "independent")
    decide(db, offer, "confirmed", interval(), ti_id)
    decide(db, other, "confirmed", interval(), ti_id)
    signature = i.VariantSignature(key="variant-a", evidence=evidence("synthetic:old-variant"))

    def change(kind, **fields):
        return identity.correct_external_identity(db, i.ExternalIdentityCorrectionInput(
            expected_revision=revision(db), subject=offer,
            variant_change=i.VariantChange(kind=kind, affected_offer_id=offer.id,
                                           evidence=evidence("synthetic:change-proof"), **fields),
            evidence=evidence("synthetic:resolution-proof"), reason="Synthetic variant continuity review",
        )).resolution_id

    replaced = change("replaced", old_variant_signature=known(signature), effective_at=known(CUTOFF))
    assert assess(db, old_event.event_id, BEFORE_CUTOFF).reasons == []
    assert codes(assess(db, old_event.event_id)) == {"variant_replaced"}
    assert codes(assess(db, new_old_event.event_id)) == {"variant_continuity_unknown"}
    assert assess(db, independent.event_id).reasons == []
    retracted = change("retracted", supersedes_id=replaced)
    after = assess(db, old_event.event_id)
    assert after.reasons == []
    assert set(after.variant_change_ids) == {replaced, retracted}
    disputed = change("disputed")
    assert codes(assess(db, old_event.event_id)) == {"variant_continuity_unknown"}
    assert assess(db, independent.event_id).reasons == []
    assert set(assess(db, old_event.event_id).variant_change_ids) == {replaced, retracted, disputed}
    assert db.execute("SELECT count(*) FROM observation_event").fetchone()[0] == 3


def test_legacy_decision_retains_its_id_and_original_scope(scenario):
    db, ti_id, _, offer = scenario
    fact = create_event(db, offer, "legacy")
    legacy_id = "synthetic-legacy-decision"
    proof = r.encode_evidence([m.EvidenceReference(source="synthetic", reference="legacy-confirmation")])
    db.execute(
        "INSERT INTO identity_decision VALUES (?, ?, ?, 'confirmed', ?, ?, 'S2', ?, ?)",
        (legacy_id, offer.id, ti_id, proof, proof, "Synthetic I1 decision", OBSERVED),
    )
    db.execute("INSERT INTO decision_event VALUES (?, ?)", (legacy_id, fact.event_id))
    assert assess(db, fact.event_id).decision_ids == [legacy_id]

    scope = event_scope(fact.event_id)
    ended = decide(
        db, offer, "ended", scope,
        replaces=[i.DecisionReplacement(decision_id=legacy_id, mask=i.FullMask(kind="all"))],
    )
    assert set(assess(db, fact.event_id).decision_ids) == {legacy_id, ended}
    [original] = identity.list_identity_decisions(db, decision_id=legacy_id)
    assert original.ti_id == ti_id
    assert original.scope.event_ids == [fact.event_id]
    assert original.replaced_by == [i.DecisionReplacement(decision_id=ended, mask=i.FullMask(kind="all"))]
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_card_conflict_follows_proven_same_offer_group(scenario):
    db, ti_id, _, offer = scenario
    event = create_event(db, offer, "first")
    decide(db, offer, "confirmed", interval(), ti_id)
    other_item = r.register_item(db, m.ExternalItemSpec(
        source="synthetic", identity_evidence=evidence("synthetic:second-card"),
    )).external_item_id
    duplicate = create_offer(db, other_item, "second-representation")
    card = i.Subject(kind="item", id=other_item)
    wrong = i.ExternalIdentityReport(
        scope=interval(),
        variant_properties=m.VariantProperties(length_mm=m.Known[m.DecimalText](state="known", value="40")),
        evidence=evidence("synthetic:incorrect-other-card"),
    )
    saved = identity.register_external_identity(db, card, wrong)
    assert saved.outcome == "new"
    assert assess(db, event.event_id).reasons == []

    add_offer_relation(db, OfferRelationInput(
        expected_revision=revision(db), left_offer_id=offer.id, right_offer_id=duplicate.id,
        relation="confirmed_same", evidence=evidence("synthetic:independent-offer-evidence"),
        reason="Both cards represent the same synthetic offer",
    ))
    result = assess(db, event.event_id)
    assert codes(result) == {"identity_conflict"}
    assert result.report_ids == [saved.report_id]


@pytest.fixture
def client(tmp_path):
    database = tmp_path / "synthetic-identity-http.sqlite3"
    migrate(database)
    with TestClient(create_app(database), base_url="http://127.0.0.1") as http:
        yield http


def test_unassigned_gtin_claims_conflict_with_one_another(client):
    world = Scenario(client)
    offer_id, event_id = four_offers(world)["x"]
    subject = {"kind": "offer", "id": offer_id}
    scope = http_event_scope(event_id)
    cost(world.compare(), 13, 4)

    def claim(code, status):
        return world.write("/external/identity-reports", {
            "subject": subject,
            "report": {
                "scope": scope,
                "claimed_identifiers": [{"scheme": "GTIN", "raw_code": code, "evidence": evidence("synthetic:code")}],
                "evidence": evidence("synthetic:separate-code-claim"),
            },
        }, status=status)

    first = claim("00000000000017", 201)
    cost(world.compare(), 13, 4)
    second = claim("00000000000024", 200)
    assert second["outcome"] == "conflict"
    assert second["issues"] == ["identifier_assignment_conflict"]

    result = world.compare()
    cost(result, Fraction(44, 3), 3)
    assessment = assert_offer_reason(result, offer_id, "identifier_assignment_conflict")
    report_ids = {first["report_id"], second["report_id"]}
    assert set(assessment["external_identity_report_ids"]) == report_ids
    [reason] = [row for row in assessment["reasons"] if row["code"] == "identifier_assignment_conflict"]
    assert set(reason["related_ids"]) == report_ids | {event_id}
    rejection = request(client, "POST", "/identity/decisions", 409, {
        "expected_revision": world.revision, "subject": subject, "state": "confirmed",
        "ti_id": world.ti, "scope": scope, "reason": "Synthetic renewed confirmation",
        "evidence": evidence("synthetic:renewed-confirmation"),
    })["error"]
    assert rejection["code"] == "confirmation_unresolved"
    assert rejection["details"]["issues"] == ["identifier_assignment_conflict"]
    cost(world.compare(), Fraction(44, 3), 3)
    world.write("/corrections/external-identity", {
        "subject": subject, "dismiss": [{"report_id": second["report_id"], "mask": {"kind": "all"}}],
        "reason": "Synthetic erroneous claim resolved", "evidence": evidence("synthetic:code-proof"),
    }, guard=True)
    cost(world.compare(), 13, 4)


def test_later_disputed_cutoff_cannot_supersede_earlier_uncertainty(client):
    world = Scenario(client)
    offer_id, _ = four_offers(world)["x"]
    subject = {"kind": "offer", "id": offer_id}
    path = "/corrections/external-identity"
    dispute = {
        "kind": "disputed", "affected_offer_id": offer_id, "old_variant_signature": known(VARIANT),
        "effective_at": known(CHANGE), "evidence": evidence("synthetic:uncertain-variant-continuity"),
    }

    def correction(change):
        return {"subject": subject, "variant_change": change,
                "reason": "Synthetic continuity review", "evidence": evidence("synthetic:review")}

    previous = world.write(path, correction(dispute), guard=True)["resolution_id"]
    cost(world.compare(moment=BEFORE_CHANGE), 13, 4)
    at_cutoff = world.compare(moment=CHANGE)
    cost(at_cutoff, Fraction(44, 3), 3)
    assert_offer_reason(at_cutoff, offer_id, "variant_continuity_unknown")

    narrowed = {**dispute, "supersedes_id": previous, "effective_at": known("2026-01-03T11:30:00+00:00")}
    refusal = request(client, "POST", path, 409, {
        **correction(narrowed), "expected_revision": world.revision,
    })["error"]
    assert refusal["code"] == "variant_change_scope_unproven"
    assert world.compare(moment=CHANGE) == at_cutoff

    world.write(path, correction({
        "kind": "retracted", "affected_offer_id": offer_id, "supersedes_id": previous,
        "evidence": evidence("synthetic:dispute-proven-wrong"),
    }), guard=True)
    cost(world.compare(moment=CHANGE), 13, 4)
