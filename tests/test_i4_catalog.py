from fractions import Fraction

import pytest
from fastapi.testclient import TestClient

from rss.api import create_app
from rss.storage import migrate
from tests.scenario_i1 import evidence, known, request
from tests.scenario_i3 import Baseline, properties
from tests.scenario_i4 import (
    NEWER, check_row, correction, history, identity_replacement, master_merge, number, position_result,
    seed_legacy_duplicate, stored_events,
)


@pytest.fixture
def scenario(tmp_path):
    database = tmp_path / "synthetic.sqlite3"
    migrate(database)
    with TestClient(create_app(database), base_url="http://127.0.0.1") as client:
        world = Baseline(client)
        world.add_position("A09")
        world.add_offer("A09", "11")
        world.confirm("A09")
        yield world, database


@pytest.mark.parametrize(("price", "availability", "own", "delta"), [
    (None, "unavailable", None, None),
    (None, "available", None, None),
    ("12", "available", 12, Fraction(-25, 3)),
])
def test_position_duplicates_select_from_one_history(scenario, price, availability, own, delta):
    world, database = scenario
    _, duplicate_ti, duplicate = seed_legacy_duplicate(world, database, separate_position=True)
    survivor = world.positions["A09"]["position_id"]
    foreign = world.add_observation("A09", "position", duplicate, "legacy-own-new", price,
                                    moment=NEWER, availability=availability)
    before = stored_events(world, foreign)
    payload = correction(world.revision, "retire_position_duplicate", duplicate_position_id=duplicate,
                         surviving_position_id=survivor)
    saved = world.write("/corrections/catalog", payload)
    [active, retired] = saved["positions"]
    assert active["position_id"] == survivor and active["state"] == "active"
    assert retired["position_id"] == duplicate and retired["ti_id"] == duplicate_ti
    assert (retired["duplicate_of"], retired["state"]) == (survivor, "retired")
    row = position_result(world, "A09")
    check_row(row, 11, delta, 1)
    assert number(row, "own_cost") == own and row["own_basis"]["event_id"] == foreign["event_id"]
    assert saved["correction_id"] in row["own_basis"]["catalog_change_ids"]
    assert stored_events(world, foreign) == before
    for contexts in ([{**world.payload["positions"][0], "position_id": duplicate}], [
        *world.payload["positions"], {**world.payload["positions"][0], "position_id": duplicate},
    ]):
        rejected = request(world.client, "POST", "/price-evaluations", 409, {**world.payload, "positions": contexts})
        assert rejected["error"]["details"]["surviving_position_id"] == survivor
    rejected = request(world.client, "POST", "/observations", 409, {**foreign["body"], "event_key": "new-legacy-own"})
    assert rejected["error"]["details"]["surviving_position_id"] == survivor
    retired_history = history(world, "position", duplicate)
    assert {position["position_id"] for position in retired_history["positions"]} == {survivor, duplicate}
    assert {event["subject"]["id"] for event in retired_history["events"]} == {survivor, duplicate}

    world.write("/assortment/decisions", {
        "action": "dispute_identity", "position_id": survivor, "reason": "Synthetic unresolved identity",
        "evidence": evidence("synthetic:alternative-identification"),
    }, guard=True)
    check_row(position_result(world, "A09"), None, None, 0)
    world.write("/corrections/catalog", correction(world.revision, "resolve_position_identity", position_id=survivor))
    check_row(position_result(world, "A09"), 11, delta, 1)


def test_same_event_proof_is_atomic_with_own_position_correction(scenario):
    world, database = scenario
    _, _, duplicate = seed_legacy_duplicate(world, database, separate_position=True)
    position = world.positions["A09"]
    survivor = position["position_id"]
    foreign = world.add_observation("A09", "position", duplicate, "legacy-own-new", "12", moment=NEWER)
    canonical = position["own_event"]
    proof = dict(event_id=foreign["event_id"], same_event_as=world.offers["A09"]["events"][0]["event_id"],
                 reason="Synthetic event source", evidence=evidence("synthetic:V09/compare-event-ids"))
    command = correction(world.revision, "retire_position_duplicate", duplicate_position_id=duplicate,
                         surviving_position_id=survivor, event_links=[proof])
    rejected = request(world.client, "POST", "/corrections/catalog", 409, command)
    assert rejected["error"]["code"] == "event_subject_mismatch"
    assert len(history(world, "position", duplicate)["positions"]) == 1
    assert history(world, "position", duplicate)["catalog_corrections"] == []
    proof["same_event_as"] = canonical["event_id"]
    saved = world.write("/corrections/catalog", command)
    assert len(saved["event_link_ids"]) == 1
    row = position_result(world, "A09")
    check_row(row, 11, None, 1)
    assert any(reason["code"] == "event_conflict" for reason in row["own_basis"]["reasons"])
    assert history(world, "position", duplicate)["event_links"][0]["change_id"] == saved["event_link_ids"][0]


def test_distinct_pack_blocks_product_and_position_merge(scenario):
    world, database = scenario
    duplicate_product, duplicate_ti, duplicate = seed_legacy_duplicate(
        world, database, separate_position=True, pack=True,
    )
    before = world.read("/catalog")
    result = request(world.client, "POST", "/corrections/catalog", 409,
                     master_merge(world, "A09", duplicate_product, duplicate_ti, with_position=False))
    assert result["error"]["code"] == "different_trade_item"
    result = request(world.client, "POST", "/corrections/catalog", 409, correction(
        world.revision, "retire_position_duplicate", duplicate_position_id=duplicate,
        surviving_position_id=world.positions["A09"]["position_id"],
    ))
    assert result["error"]["code"] == "position_group_mismatch"
    assert world.read("/catalog") == before
    assert history(world, "position", duplicate)["catalog_corrections"] == []


def test_correct_properties_keeps_before_state_and_requires_decision(scenario):
    world, _ = scenario
    position = world.positions["A09"]
    offer = world.offers["A09"]
    command = correction(world.revision, "correct_properties", product_id=position["product_id"],
                         properties={**properties("A09"), "length_mm": known("40")})
    rejected = request(world.client, "POST", "/corrections/catalog", 409, command)
    assert rejected["error"]["details"]["decision_ids"] == [offer["decision_id"]]
    check_row(position_result(world, "A09"), 11, 10, 1)
    command["identity_decisions"] = [identity_replacement(world, offer, "disputed", offer["decision_id"])]
    saved = world.write("/corrections/catalog", command)
    [change] = history(world, "product", position["product_id"])["catalog_corrections"]
    assert change["correction_id"] == saved["correction_id"]
    [item] = change["products"]
    assert item["before"]["length_mm"] == known("39")
    assert item["after"]["length_mm"] == known("40")
    assert saved["positions"][0]["identity_state"] == "disputed"
    check_row(position_result(world, "A09"), None, None, 0)


def test_relinked_target_cannot_be_readmitted_or_retired_under_active_position(scenario):
    world, database = scenario
    _, duplicate_ti, _ = seed_legacy_duplicate(world, database)
    position = world.positions["A09"]
    saved = world.write("/corrections/catalog", correction(
        world.revision, "relink_position", position_id=position["position_id"], ti_id=position["ti_id"],
        identity_state="confirmed",
    ))
    assert saved["positions"][0]["ti_id"] == position["ti_id"]
    rejected = request(world.client, "POST", "/catalog/trade-items/" + position["ti_id"] + "/retirement", 409, {
        "expected_revision": world.revision, "reason": "Synthetic retirement", "evidence": evidence("synthetic:V09"),
    })
    assert rejected["error"]["code"] == "active_assortment_position"
    rejected = request(world.client, "POST", "/assortment/decisions", 409, {
        "expected_revision": world.revision, "action": "include", "ti_id": position["ti_id"],
        "sku": "separate", "reason": "Synthetic inclusion", "evidence": evidence("synthetic:V09"),
    })
    assert rejected["error"]["code"] == "position_exists"
    assert history(world, "position", position["position_id"])["assortment_decisions"][0]["original_ti_id"] == duplicate_ti


def test_duplicate_merge_requires_explicit_resolution_of_prior_dispute(scenario):
    world, database = scenario
    _, _, duplicate = seed_legacy_duplicate(world, database, separate_position=True)
    survivor = world.positions["A09"]["position_id"]
    world.write("/assortment/decisions", {
        "action": "dispute_identity", "position_id": survivor, "reason": "Synthetic unresolved identity",
        "evidence": evidence("synthetic:prior-dispute"),
    }, guard=True)
    saved = world.write("/corrections/catalog", correction(
        world.revision, "retire_position_duplicate", duplicate_position_id=duplicate, surviving_position_id=survivor,
    ))
    assert saved["positions"][0]["identity_state"] == "disputed"
    check_row(position_result(world, "A09"), None, None, 0)


def test_relink_keeps_preceding_search_and_candidates_as_history(scenario):
    from tests.scenario_i1 import admission
    from tests.scenario_i2 import event_scope

    world, _ = scenario
    survivor = world.positions["A09"]["position_id"]
    untouched = world.add_offer("A09-candidate", "12")
    candidate = world.write("/identity/candidates", {
        "position_id": survivor, "offer_id": untouched["offer_id"],
        "scope": event_scope(untouched["events"][0]["event_id"]), "evidence": evidence("synthetic:previous-candidate"),
    })
    search = world.write("/search-evidence", {
        "position_id": survivor, "source": "synthetic-other-store", "observed_at": known(NEWER),
        "context": {key: value for key, value in world.payload["positions"][0].items() if key != "position_id"},
        "outcome": "not_found", "evidence": evidence("synthetic:search-for-previous-product"),
    })
    before = position_result(world, "A09")
    assert before["search_evidence_ids"] == [search["evidence_id"]]
    assert candidate["candidate_id"] in {item for offer in before["offer_assessments"] for item in offer["candidate_ids"]}
    target = world.write("/catalog/admissions", admission(world.revision, mpn="synthetic-new-product"))
    saved = world.write("/corrections/catalog", correction(
        world.revision, "relink_position", position_id=survivor, ti_id=target["ti_id"], identity_state="confirmed",
    ))
    after = position_result(world, "A09")
    assert after["search_evidence_ids"] == [] and after["offer_assessments"] == []
    trail = history(world, "position", survivor)
    assert trail["candidate_ids"] == [candidate["candidate_id"]]
    assert trail["search_evidence"][0]["evidence_id"] == search["evidence_id"]
    [change] = trail["catalog_corrections"]
    assert change["correction_id"] == saved["correction_id"]
    assert change["dismissed_candidate_ids"] == [candidate["candidate_id"]]
    assert change["dismissed_search_evidence_ids"] == [search["evidence_id"]]


def test_form_correction_checks_retired_alias_dependents(scenario):
    from tests.scenario_i1 import trade_item

    world, database = scenario
    _, duplicate_ti, duplicate = seed_legacy_duplicate(world, database, separate_position=True)
    survivor = world.positions["A09"]["position_id"]
    world.write("/corrections/catalog", correction(
        world.revision, "retire_position_duplicate", duplicate_position_id=duplicate, surviving_position_id=survivor,
    ))
    error = request(world.client, "POST", "/corrections/catalog", 409, correction(
        world.revision, "correct_properties", ti_id=duplicate_ti, form=trade_item("2", "pack"),
    ))
    assert error["error"]["code"] == "position_group_mismatch"
    [item] = history(world, "trade_item", duplicate_ti)["trade_items"]
    assert item["package_form"] == known("single")


def test_catalog_and_position_duplicates_can_retire_atomically(scenario):
    world, database = scenario
    product_id, ti_id, duplicate = seed_legacy_duplicate(world, database, separate_position=True)
    survivor = world.positions["A09"]["position_id"]
    command = master_merge(world, "A09", product_id, ti_id, with_position=False)
    command["position_duplicates"] = [{"duplicate_position_id": duplicate, "surviving_position_id": survivor}]
    saved = world.write("/corrections/catalog", command)
    [change] = history(world, "position", survivor)["catalog_corrections"]
    assert change["correction_id"] == saved["correction_id"]
    assert change["products"][0]["product_id"] == product_id
    assert change["trade_items"][0]["ti_id"] == ti_id
    assert {row["position_id"] for row in change["positions"]} == {survivor, duplicate}
    check_row(position_result(world, "A09"), 11, 10, 1)
