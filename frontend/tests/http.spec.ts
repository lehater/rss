import { execFileSync, spawn } from "node:child_process";
import { once } from "node:events";
import { join } from "node:path";
import { evidence, exactPrice, expect, known, marker, observation, python, seedOffer, test, unknown, withRss } from "./fixture";
import type { APIResponse } from "@playwright/test";

test("F1 operations agree with the live OpenAPI response statuses and ErrorResponse", async ({ origin, request }) => {
  const api = origin + "/api/v1";
  const schemaResponse = await request.get(origin + "/openapi.json");
  expect(schemaResponse.status()).toBe(200);
  const schema = await schemaResponse.json();
  expect(schema.components.schemas.ErrorResponse.required).toEqual(["error"]);
  expect(schema.components.schemas.ErrorInfo.required).toEqual(["code", "message"]);

  async function check(response: APIResponse, path: string, method: "get" | "post", status: number) {
    expect(response.status(), `${method} ${path}`).toBe(status);
    const advertised = schema.paths[`/api/v1${path}`][method].responses[status].content["application/json"].schema.$ref;
    expect(advertised).toMatch(status < 400 ? /\/Response_/ : /\/ErrorResponse$/);
    expect(response.headers()["cache-control"]).toContain("no-store");
    const payload = await response.json();
    if (status < 400) {
      expect(payload).toEqual({ revision: expect.any(Number), data: expect.anything() });
      expect(Number.isSafeInteger(payload.revision) && payload.revision >= 0).toBe(true);
    } else {
      expect(payload).toEqual({
        error: { code: expect.any(String), message: expect.any(String), details: expect.any(Object) },
      });
      expect(JSON.stringify(payload)).not.toContain(marker);
    }
    return payload;
  }

  const itemInput = {
    source: "F1 contract",
    key_scope: "f1 items",
    external_key: "f1 item",
    identity_evidence: evidence("F1 listing"),
  };
  const initialItem = await check(await request.post(api + "/external/items", { data: itemInput }),
    "/external/items", "post", 201);
  expect(initialItem.data.outcome).toBe("new");
  const duplicateItem = await check(await request.post(api + "/external/items", { data: itemInput }),
    "/external/items", "post", 200);
  expect(duplicateItem).toEqual({ revision: initialItem.revision,
    data: { ...initialItem.data, outcome: "repeated" } });
  const unrelated409 = await check(await request.post(api + "/external/items", {
    data: { ...itemInput, identity_evidence: evidence(marker) },
  }), "/external/items", "post", 409);
  expect(unrelated409.error).toMatchObject({ code: "identity_report_required", details: {} });
  expect(unrelated409.error.details).not.toHaveProperty("current_revision");

  const itemId: string = initialItem.data.external_item_id;
  const offerInput = {
    external_item_id: itemId,
    seller_scope: "f1 seller",
    offer_key_scope: "f1 offers",
    external_offer_key: "f1 offer",
    variant_evidence: evidence("F1 variant marking"),
  };
  const newOffer = await check(await request.post(api + "/external/offers", { data: offerInput }),
    "/external/offers", "post", 201);
  const duplicateOffer = await check(await request.post(api + "/external/offers", { data: offerInput }),
    "/external/offers", "post", 200);
  expect(duplicateOffer).toEqual({ revision: newOffer.revision,
    data: { ...newOffer.data, outcome: "repeated" } });
  const offerId: string = newOffer.data.offer_id;
  const offerList = await check(await request.get(api + "/external/offers"), "/external/offers", "get", 200);
  expect(offerList.data).toMatchObject([{ offer_id: offerId, external_item_id: itemId }]);

  const input = observation(offerId);
  const first = await check(await request.post(api + "/observations", { data: input }), "/observations", "post", 201);
  expect(first).toMatchObject({ data: { outcome: "new", event_id: expect.any(String), report_id: expect.any(String) } });
  const repeat = await check(await request.post(api + "/observations", { data: input }), "/observations", "post", 200);
  expect(repeat).toEqual({ revision: first.revision, data: { ...first.data, outcome: "repeated" } });

  const conflict = await check(await request.post(api + "/observations", { data: observation(offerId, "12.00") }),
    "/observations", "post", 200);
  expect(conflict).toMatchObject({
    revision: first.revision + 1,
    data: { event_id: first.data.event_id, outcome: "conflict", issues: ["event_conflict"] },
  });
  const invalid = await check(await request.post(api + "/observations", { data: { unknown_field: marker } }),
    "/observations", "post", 422);
  expect(invalid.error.code).toBe("invalid_request");

  const correctionInput = {
    expected_revision: first.revision,
    event_id: first.data.event_id,
    covered_report_ids: [first.data.report_id, conflict.data.report_id],
    corrected_report: observation(offerId, "13.00").report,
    reason: "F1 correction",
    evidence: evidence("F1 correction reviewed"),
  };
  const stale = await check(await request.post(api + "/corrections/observations", { data: correctionInput }),
    "/corrections/observations", "post", 409);
  expect(stale.error).toMatchObject({ code: "stale_revision", details: { current_revision: conflict.revision } });
  const fresh = await check(await request.post(api + "/corrections/observations", {
    data: { ...correctionInput, expected_revision: conflict.revision },
  }), "/corrections/observations", "post", 201);
  expect(fresh).toMatchObject({
    revision: conflict.revision + 1,
    data: { outcome: "new", resolution_id: expect.any(String), report_id: expect.any(String) },
  });
  const event = await check(await request.get(api + "/observations", { params: { event_id: first.data.event_id } }),
    "/observations", "get", 200);
  const reports = event.data[0].reports;
  expect(reports).toHaveLength(3);
  const original = reports.find((r: { report_id: string }) => r.report_id === first.data.report_id);
  expect(original.report.price_facts).toMatchObject({
    ordinary: { amount: known(exactPrice) },
    mandatory_delivery: unknown,
  });
  expect(event.data[0].resolutions).toMatchObject([{ resolution_id: fresh.data.resolution_id }]);
  expect((await (await request.get(api + "/catalog")).json()).data).toEqual({ products: [], trade_items: [] });
  expect((await (await request.get(api + "/assortment")).json()).data).toEqual([]);
});

test("observation with an event from another subject yields a distinct 409", async ({ origin, request }) => {
  const first = await seedOffer(request, origin);
  const second = await seedOffer(request, origin, "F1 alternate seller");
  const api = origin + "/api/v1";
  const initial = await request.post(api + "/observations", { data: observation(first.offerId) });
  expect(initial.status()).toBe(201);
  const { data: { event_id } } = await initial.json();
  const reply = await request.post(api + "/observations", {
    data: { ...observation(second.offerId), event_key: null, event_id },
  });
  expect(reply.status()).toBe(409);
  expect((await reply.json()).error).toMatchObject({ code: "event_subject_mismatch", details: {} });
});

test("native database faults return safe 500 and 503 envelopes without creating a report", async ({ request }) => {
  await withRss(async (origin, dataDir) => {
    const { offerId } = await seedOffer(request, origin);
    const commandUrl = origin + "/api/v1/observations";
    const db = join(dataDir, "rss.sqlite3");
    const [triggerOn, triggerOff] = [
      `CREATE TRIGGER f1_fixture_fail BEFORE INSERT ON observation_report BEGIN SELECT RAISE(ABORT, '${marker}'); END`,
      "DROP TRIGGER f1_fixture_fail",
    ];
    const execute = (statement: string) => {
      execFileSync(python, ["-c", "import sqlite3, sys; sqlite3.connect(sys.argv[1]).execute(sys.argv[2])",
        db, statement], { timeout: 5000 });
    };
    execute(triggerOn);
    const internalError = await request.post(commandUrl, { data: observation(offerId) });
    expect(internalError.status()).toBe(500);
    expect(internalError.headers()["cache-control"]).toContain("no-store");
    expect(await internalError.json()).toMatchObject({
      error: { code: "internal_error", message: expect.any(String), details: {} },
    });
    expect(await internalError.text()).not.toContain(marker);
    execute(triggerOff);

    const locker = spawn(python, [
      "-c",
      [
        "import sqlite3, sys",
        "db = sqlite3.connect(sys.argv[1], autocommit=True)",
        'db.execute("BEGIN IMMEDIATE")',
        'print("locked", flush=True)',
        "sys.stdin.readline()",
        'db.execute("ROLLBACK")',
      ].join("\n"),
      db,
    ], { stdio: ["pipe", "pipe", "ignore"] });
    const closed = once(locker, "close");
    try {
      const locked = await Promise.race([
        once(locker.stdout, "data"),
        closed.then(() => []),
      ]);
      expect(String(locked[0]).trim()).toBe("locked");
      const busy = await request.post(commandUrl, { data: observation(offerId) });
      expect(busy.status()).toBe(503);
      expect(busy.headers()["cache-control"]).toContain("no-store");
      expect(await busy.json()).toMatchObject({
        error: { code: "database_busy", message: expect.any(String), details: {} },
      });
      expect(await busy.text()).not.toContain(marker);
    } finally {
      locker.stdin.end("\n");
      await closed;
    }
    const result = await request.get(commandUrl, { params: { subject_kind: "offer", subject_id: offerId } });
    expect((await result.json()).data).toEqual([]);
  });
});
