"""Synthetic V09 corrections using the public API after loading a legacy catalog fixture."""

from contextlib import closing, contextmanager
from copy import deepcopy
import sqlite3

from tests.scenario_i1 import evidence, known, request, result_number
from tests.scenario_i2 import event_scope


MARKER = "RSS-SYNTHETIC-no-echo"
NEWER = "2026-01-03T11:30:00+00:00"


def seed_legacy_duplicate(world, db_path, *, label="A09", separate_position=False, pack=False):
    """Populate only the pre-existing erroneous master and links. Normal admission stays guarded."""
    position = world.positions[label]
    duplicate_product = f"synthetic-{label}-duplicate-product"
    duplicate_ti = f"synthetic-{label}-duplicate-ti"
    duplicate_position = f"synthetic-{label}-duplicate-position"
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute(
            "INSERT INTO product SELECT ?, profile_id, profile_version,"
            " json_set(verified_properties, '$.mpn.value', mpn || '-legacy'), manufacturer, mpn || '-legacy',"
            " evidence, created_at FROM product WHERE id = ?", (duplicate_product, position["product_id"]),
        )
        db.execute(
            "INSERT INTO trade_item SELECT ?, ?, verified_form, content_quantity, unit, package_form"
            " FROM trade_item WHERE id = ?", (duplicate_ti, duplicate_product, position["ti_id"]),
        )
        if pack:
            db.execute(
                "UPDATE trade_item SET verified_form = json_set(verified_form, '$.content_quantity.value', '2',"
                " '$.package_form.value', 'pack'), content_quantity = '2', package_form = 'pack' WHERE id = ?",
                (duplicate_ti,),
            )
        db.execute(
            "INSERT INTO catalog_change SELECT ?, ?, ?, action, evidence, actor, recorded_at"
            " FROM catalog_change WHERE ti_id = ?", (duplicate_ti, duplicate_product, duplicate_ti, position["ti_id"]),
        )
        if separate_position:
            db.execute(
                "INSERT INTO assortment_position SELECT ?, ?, 'legacy-B', evidence, reason, actor, decided_at"
                " FROM assortment_position WHERE id = ?", (duplicate_position, duplicate_ti, position["position_id"]),
            )
        elif not pack:
            db.execute("UPDATE assortment_position SET ti_id = ? WHERE id = ?", (duplicate_ti, position["position_id"]))
            db.execute("UPDATE scoped_identity_decision SET ti_id = ? WHERE id = ?",
                       (duplicate_ti, world.offers[label]["decision_id"]))
        db.execute("UPDATE metadata SET data_revision = data_revision + 1")
    world.revision += 1
    return duplicate_product, duplicate_ti, duplicate_position


def correction(revision, action, **fields):
    return {"expected_revision": revision, "action": action, "reason": "Synthetic correction with verified evidence",
            "evidence": evidence(f"synthetic:V09/{action}"), **fields}


def identity_replacement(world, offer, state, old_id, *, ti_id=None):
    return {
        "expected_revision": world.revision, "subject": {"kind": "offer", "id": offer["offer_id"]},
        "ti_id": ti_id, "state": state,
        "scope": event_scope(*(fact["event_id"] for fact in offer["events"])),
        "replaces": [{"decision_id": old_id, "mask": {"kind": "all"}}],
        "reason": "Synthetic review of the affected event and its trade item",
        "evidence": evidence("synthetic:V09/review-the-specific-event"),
    }


def master_merge(world, label, duplicate_product, duplicate_ti, *, with_position=True):
    target = world.positions[label]
    return correction(
        world.revision, "retire_duplicate", duplicate_product_id=duplicate_product,
        surviving_product_id=target["product_id"],
        trade_items=[{"ti_id": duplicate_ti, "surviving_ti_id": target["ti_id"]}],
        positions=[{"position_id": target["position_id"], "ti_id": target["ti_id"],
                    "identity_state": "confirmed"}] if with_position else [],
        identity_decisions=[identity_replacement(world, world.offers[label], "confirmed",
                                                 world.offers[label]["decision_id"], ti_id=target["ti_id"])]
        if with_position else [],
    )


def number(row, field):
    return result_number(row[field]) if row[field] is not None else None


def check_row(row, reference, delta, count):
    assert (number(row, "reference"), number(row, "delta_pct"), row["eligible_offer_count"]) == (
        reference, delta, count,
    ), row


def position_result(world, label):
    payload = deepcopy(world.payload)
    payload["positions"] = [next(
        context for context in payload["positions"] if context["position_id"] == world.positions[label]["position_id"]
    )]
    [row] = world.evaluate(payload)["positions"]
    return row


def history(world, kind, record_id):
    return world.read(f"/history?entity_type={kind}&id={record_id}")


@contextmanager
def late_failure(db_path):
    with closing(sqlite3.connect(db_path, autocommit=True)) as db:
        db.execute(
            "CREATE TRIGGER synthetic_i4_failure BEFORE INSERT ON catalog_correction_decision"
            f" BEGIN SELECT RAISE(ABORT, '{MARKER}'); END"
        )
        try:
            yield
        finally:
            db.execute("DROP TRIGGER synthetic_i4_failure")


def stored_events(world, fact):
    return world.read("/observations?event_id=" + fact["event_id"])


def check_private_response(response, status, code, marker=MARKER):
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code
    assert marker not in response.text


def merge_a09(world, db_path):
    catalog_path = "/corrections/catalog"
    position = world.positions["A09"]
    offer = world.offers["A09"]
    fact = offer["events"][0]
    own = position["own_event"]
    duplicate_product, duplicate_ti, _ = seed_legacy_duplicate(world, db_path)
    old_own, old_external = stored_events(world, own), stored_events(world, fact)
    before = history(world, "position", position["position_id"])
    old_identity = history(world, "offer", offer["offer_id"])
    old_catalog = world.read("/catalog")
    body = master_merge(world, "A09", duplicate_product, duplicate_ti)
    stale = {**body, "expected_revision": world.revision - 1, "reason": MARKER}
    check_private_response(
        world.client.post("/api/v1" + catalog_path, params={"probe": MARKER}, json=stale), 409, "stale_revision",
    )
    with late_failure(db_path):
        check_private_response(
            world.client.post("/api/v1" + catalog_path, params={"probe": MARKER}, json={**body, "reason": MARKER}),
            500, "internal_error",
        )
    assert history(world, "position", position["position_id"]) == before
    assert history(world, "offer", offer["offer_id"]) == old_identity
    assert world.read("/catalog") == old_catalog

    saved = world.write(catalog_path, body)
    [new_decision] = saved["decision_ids"]
    assert saved["positions"][0]["position_id"] == position["position_id"]
    assert saved["positions"][0]["ti_id"] == position["ti_id"]
    row = position_result(world, "A09")
    check_row(row, 11, 10, 1)
    assert saved["correction_id"] in row["own_basis"]["catalog_change_ids"]
    assert stored_events(world, own) == old_own and stored_events(world, fact) == old_external

    trail = history(world, "position", position["position_id"])
    [change] = trail["catalog_corrections"]
    assert change["correction_id"] == saved["correction_id"] and change["evidence"] and change["reason"]
    assert change["products"][0]["surviving_product_id"] == position["product_id"]
    assert change["trade_items"][0]["surviving_ti_id"] == position["ti_id"]
    assert change["positions"][0]["previous_ti_id"] == duplicate_ti
    assert change["decisions"][0]["decision_id"] == new_decision
    assert next(item for item in trail["products"] if item["product_id"] == duplicate_product)["status"] == "retired"
    assert next(item for item in trail["trade_items"] if item["ti_id"] == duplicate_ti)["status"] == "retired"
    retired = request(world.client, "POST", "/catalog/admissions", 409, {
        "expected_revision": world.revision, "choice": "existing_ti", "ti_id": duplicate_ti, "evidence": body["evidence"],
    })
    assert retired["error"]["code"] == "trade_item_retired"
    assert len(world.read("/assortment?state=active")) == 10
    return new_decision


def dispute_and_correct_a09(world, new_decision):
    offer = world.offers["A09"]
    [fact] = offer["events"]
    ti_id = world.positions["A09"]["ti_id"]
    disputed = world.write("/identity/decisions", identity_replacement(world, offer, "disputed", new_decision))
    excluded = position_result(world, "A09")
    check_row(excluded, None, None, 0)
    assert "identity_conflict" in {item["code"] for item in excluded["offer_assessments"][0]["reasons"]}

    report = deepcopy(fact["body"]["report"])
    report["price_facts"]["ordinary"]["amount"] = known("12")
    report["raw_evidence"] = evidence("synthetic:V09/exact-price-12-not-11")
    resolution = world.write("/corrections/observations", {
        "event_id": fact["event_id"], "corrected_report": report, "covered_report_ids": [fact["report_id"]],
        "evidence": evidence("synthetic:V09/verified-report-correction"), "reason": "Synthetic transcription correction",
    }, guard=True)
    check_row(position_result(world, "A09"), None, None, 0)
    restore = identity_replacement(world, offer, "confirmed", disputed["decision_id"], ti_id=ti_id)
    denied = request(world.client, "POST", "/identity/decisions", 409, {**restore, "replaces": []})
    assert denied["error"]["code"] == "decision_scope_conflict"
    current = world.write("/identity/decisions", restore)
    row = position_result(world, "A09")
    check_row(row, 12, 20, 1)
    [basis] = row["offer_assessments"]
    assert basis["selected_report_id"] == resolution["report_id"]
    [event] = history(world, "event", fact["event_id"])["events"]
    reports = {item["report_id"]: item["report"] for item in event["reports"]}
    assert reports[fact["report_id"]]["price_facts"]["ordinary"]["amount"] == known("11")
    assert reports[resolution["report_id"]]["price_facts"]["ordinary"]["amount"] == known("12")
    [saved] = event["resolutions"]
    assert saved["resolution_id"] == resolution["resolution_id"] and saved["evidence"]
    decisions = {item["decision_id"]: item for item in history(world, "offer", offer["offer_id"])["decisions"]}
    for previous, following in (
        (offer["decision_id"], new_decision), (new_decision, disputed["decision_id"]),
        (disputed["decision_id"], current["decision_id"]),
    ):
        assert decisions[previous]["replaced_by"][0]["decision_id"] == following


def check_v12(world):
    client = world.client
    check_private_response(client.post("/api/v1/price-evaluations", params={"probe": MARKER},
                                       json={"positions": MARKER}), 422, "invalid_request")
    check_private_response(client.get("/api/v1/history", params={"entity_type": MARKER, "id": MARKER}),
                           422, "invalid_request")
    path_marker = MARKER * 12
    check_private_response(client.post(f"/api/v1/catalog/trade-items/{path_marker}/retirement",
                                       params={"probe": MARKER}, json={"reason": MARKER}), 422, "invalid_request")
    schema = client.get("/openapi.json")
    assert schema.status_code == 200
    assert "/docs" not in schema.json()["paths"]
    assert "servers" not in schema.json()
    docs = client.get("/docs")
    assert docs.status_code == 200
    assert '"validatorUrl": null' in docs.text
    assert "url: '/openapi.json'" in docs.text
    assert "connect-src 'self'" in docs.headers["content-security-policy"]
    for asset, media_type in (
        ("swagger-ui-bundle.js", "javascript"),
        ("swagger-ui.css", "text/css"),
        ("favicon-32x32.png", "image/png"),
    ):
        url = f"/swagger-ui/{asset}"
        assert f'"{url}"' in docs.text
        response = client.get(url)
        assert response.status_code == 200
        assert media_type in response.headers["content-type"]
        assert response.content
    assert client.get("/redoc").status_code == 404
