"""Search and candidate evidence around a proven own-position alias."""

from copy import deepcopy

from tests.scenario_i1 import evidence, known, request
from tests.scenario_i2 import event_scope
from tests.scenario_i3 import Baseline, properties
from tests.scenario_i4 import NEWER, correction, history, position_result, seed_legacy_duplicate


def register_alias_evidence(client, database, *, legacy):
    world = Baseline(client)
    world.add_position("A09")
    position = world.positions["A09"]
    survivor = position["position_id"]
    _, _, duplicate = seed_legacy_duplicate(world, database, separate_position=True)
    offer = world.add_offer("A09-candidate", "12")
    candidate = world.write("/identity/candidates", {
        "position_id": duplicate, "offer_id": offer["offer_id"],
        "scope": event_scope(offer["events"][0]["event_id"]), "evidence": evidence("synthetic:alias-candidate"),
    })["candidate_id"]
    search_body = {
        "position_id": duplicate, "source": "synthetic-store", "observed_at": known(NEWER),
        "context": {key: value for key, value in world.payload["positions"][0].items() if key != "position_id"},
        "outcome": "not_found", "evidence": evidence("synthetic:search-on-duplicate"),
    }
    search = world.write("/search-evidence", search_body)["evidence_id"]
    before = position_result(world, "A09")
    assert before["search_evidence_ids"] == [] and before["offer_assessments"] == []
    retired_by = world.write("/corrections/catalog", correction(
        world.revision, "retire_position_duplicate", duplicate_position_id=duplicate, surviving_position_id=survivor,
    ))["correction_id"]

    if not legacy:
        after = position_result(world, "A09")
        assert after["search_evidence_ids"] == [search]
        assert {search, duplicate} <= set(next(
            row["related_ids"] for row in after["reasons"] if row["code"] == "not_found_in_reported_scope"
        ))
        [result] = after["offer_assessments"]
        assert result["candidate_ids"] == [candidate] and result["cost"] is None

    corrected_by = world.write("/corrections/catalog", correction(
        world.revision, "correct_properties", product_id=position["product_id"],
        properties={**properties("A09"), "mpn": known("corrected-M09")},
    ))["correction_id"]
    late_body = {
        **search_body, "source": "synthetic-second-store",
        "evidence": evidence("synthetic:search-against-retired-alias"),
    }
    if legacy:
        late_search = world.write("/search-evidence", late_body)["evidence_id"]
    else:
        denied = request(client, "POST", "/search-evidence", 409, late_body)
        assert denied["error"]["code"] == "position_retired"
        assert denied["error"]["details"]["surviving_position_id"] == survivor
        late_search = None

    world.write("/corrections/catalog", correction(world.revision, "resolve_position_identity", position_id=survivor))
    own = deepcopy(position["own_event"]["body"])
    own["event_key"] = "own-after-correction"
    own["report"]["observed_at"] = known(NEWER)
    own["report"]["variant_properties"]["mpn"] = known("corrected-M09")
    world.write("/observations", own)
    return world, (search, candidate, corrected_by, late_search, retired_by)


def assert_alias_dismissals(world, evidence_ids):
    search, candidate, corrected_by, late_search, retired_by = evidence_ids
    result = position_result(world, "A09")
    assert result["search_evidence_ids"] == [] and result["offer_assessments"] == []
    trail = history(world, "position", world.positions["A09"]["position_id"])
    by_id = {change["correction_id"]: change for change in trail["catalog_corrections"]}
    assert by_id[corrected_by]["dismissed_candidate_ids"] == [candidate]
    assert by_id[corrected_by]["dismissed_search_evidence_ids"] == [search]
    assert trail["candidate_ids"] == [candidate]
    assert {row["evidence_id"] for row in trail["search_evidence"]} == (
        {search, late_search} if late_search else {search}
    )
    if late_search:
        assert by_id[retired_by]["dismissed_search_evidence_ids"] == [late_search]
