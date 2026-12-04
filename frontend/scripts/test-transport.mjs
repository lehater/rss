import assert from "node:assert/strict";
import { test } from "node:test";

const origin = new URL("http://127.0.0.1:8000");
let respond;
let requests = [];
globalThis.location = origin;
globalThis.fetch = async (request) => {
  assert.equal(new URL(request.url).origin, origin.origin);
  assert.equal(request.cache, "no-store");
  assert.equal(request.redirect, "error");
  requests.push(request);
  return respond(request);
};

const { api, invalidateReads, isDecimalText, isSafeInteger, parseSafeInteger } =
  await import("../src/shared/api/index.ts");

const evidence = [{ source: "synthetic", reference: "test evidence", observed_at: null }];
const unknown = { state: "unknown" };
const absent = { state: "absent" };
const known = (value) => ({ state: "known", value });
const exactDecimal = "000123.123456789012345678901234567890";
const price = { amount: known(exactDecimal), basis: known("whole_acquisition"), linear_for_n: absent };
const report = {
  observed_at: unknown,
  raw_evidence: evidence,
  variant_properties: {
    manufacturer: unknown, mpn: unknown, length_mm: unknown, diameter_mm: unknown,
    thread_type: unknown, material: unknown, coating: unknown, unit: unknown,
    content_quantity: unknown, package_form: unknown,
  },
  context: {
    retail_kind: unknown,
    availability: unknown,
    scope: { buyer_scope: unknown, location_scope: unknown, fulfillment_scope: unknown, variant_scope: unknown },
  },
  price_facts: {
    currency: known("RUB"), q: unknown, n: unknown, Q: absent, unit: unknown,
    ordinary: price, conditional: { amount: absent, basis: absent, linear_for_n: absent },
    mandatory_delivery: { state: "not_applicable" }, discount_condition: unknown,
  },
};
const observation = { subject: { kind: "offer", id: "offer-1" }, new_event: true, report };
const correction = (expected_revision) => ({
  expected_revision, event_id: "event-1", corrected_report: report,
  covered_report_ids: ["report-1"], reason: "Synthetic correction", evidence,
});

function response(status, data, revision) {
  return Response.json({ data, revision }, { status });
}

function error(status, code, details) {
  return Response.json({ error: { code, message: "Internal test marker", details } }, { status });
}

function observationResult(outcome) {
  return { outcome, event_id: "event-1", report_id: "report-1", issues: [] };
}

test("decimal lexeme and signed int64 are checked before conversion to number", () => {
  assert.equal(isDecimalText(exactDecimal), true);
  assert.equal(isDecimalText("-0.00"), true);
  for (const invalid of ["1e-8", " 12", "12\n", "4.", "12,01", 12, "0".repeat(65)]) {
    assert.equal(isDecimalText(invalid), false);
  }
  assert.equal(parseSafeInteger("9007199254740991"), 9007199254740991);
  assert.equal(parseSafeInteger("-9007199254740991"), -9007199254740991);
  assert.equal(parseSafeInteger("9007199254740992"), undefined);
  assert.equal(parseSafeInteger("-9007199254740992"), undefined);
  assert.equal(parseSafeInteger("9223372036854775807"), undefined);
  assert.equal(parseSafeInteger("-9223372036854775808"), undefined);
  assert.equal(parseSafeInteger("-1", 0), undefined);
  assert.equal(parseSafeInteger("9.0"), undefined);
  assert.equal(parseSafeInteger("9e0"), undefined);
  assert.equal(parseSafeInteger("0", 0), 0);
  assert.equal(isSafeInteger(1.25), false);
  assert.equal(isSafeInteger(9007199254740992), false);
});

test("observation writes preserve DecimalText and distinguish actual 200/201 outcomes", async () => {
  for (const [status, outcome, revision] of [
    [201, "new", 1],
    [200, "repeated", 1],
    [200, "conflict", 2],
    [200, "updated", 3],
  ]) {
    respond = async (request) => {
      assert.equal(request.method, "POST");
      assert.equal(new URL(request.url).pathname, "/api/v1/observations");
      assert.equal(new URL(request.url).search, "");
      assert.deepEqual(await request.json(), observation);
      return response(status, observationResult(outcome), revision);
    };
    assert.deepEqual(await api.saveObservation(observation), {
      kind: "ok", status, data: observationResult(outcome), revision,
    });
  }

  respond = () => response(201, observationResult("repeated"), 4);
  assert.deepEqual(await api.saveObservation(observation), {
    kind: "uncertain", status: 201, code: "invalid_response",
  });
  respond = () => response(200, observationResult("conflict"), 9007199254740992);
  assert.deepEqual(await api.saveObservation(observation), {
    kind: "uncertain", status: 200, code: "invalid_response",
  });
});

test("validates the nested fields used by the offer editor without changing Value states", async () => {
  const given = [{
    event_id: "event-1", event_key: null, subject: observation.subject,
    reports: [{ report_id: "report-1", reported_at: "2026-01-03T12:00Z", report }],
    resolutions: [],
  }];
  respond = () => response(200, given, 4);
  assert.deepEqual(await api.readObservations({ event_id: "event-1" }), {
    kind: "ok", status: 200, data: given, revision: 4, generation: 0,
  });

  for (const invalid of [known(0.1), { state: "unknown", value: 0 }, { state: "missing" }]) {
    const broken = structuredClone(given);
    broken[0].reports[0].report.price_facts.ordinary.amount = invalid;
    respond = () => response(200, broken, 5);
    assert.deepEqual(await api.readObservations({ event_id: "event-1" }), {
      kind: "error", status: 200, code: "invalid_response",
    });
  }
  respond = () => response(200, [], 4);
  assert.equal((await api.readOffers()).kind, "ok");
});

test("revision-guarded writes invalidate stale snapshots even if reread fails", async () => {
  requests = [];
  assert.deepEqual(await api.correctObservation(correction(9007199254740992)), {
    kind: "error", code: "unsafe_integer",
  });
  assert.equal(requests.length, 0);

  respond = () => error(409, "stale_revision", { current_revision: 5 });
  assert.deepEqual(await api.correctObservation(correction(4)), {
    kind: "stale", status: 409, code: "stale_revision", currentRevision: 5,
  });

  respond = () => error(503, "database_busy");
  assert.deepEqual(await api.readOffers(), {
    kind: "error", status: 503, code: "database_busy",
  });
  respond = () => response(200, [], 4);
  assert.deepEqual(await api.readOffers(), {
    kind: "error", status: 200, code: "outdated_revision",
  });

  let finishOldRead;
  respond = () => new Promise((resolve) => { finishOldRead = resolve; });
  const oldRead = api.readOffers();

  respond = () => error(409, "stale_revision", { current_revision: 9007199254740992 });
  assert.deepEqual(await api.correctObservation(correction(5)), {
    kind: "stale", status: 409, code: "stale_revision",
  });
  finishOldRead(response(200, [], 6));
  assert.deepEqual(await oldRead, {
    kind: "error", status: 200, code: "outdated_revision",
  });

  respond = () => response(200, [], 5);
  assert.equal((await api.readOffers()).kind, "error");
  respond = () => response(200, [], 6);
  assert.equal((await api.readOffers()).kind, "ok");

  respond = () => response(201, { outcome: "new", resolution_id: "resolution-1", report_id: "report-2" }, 7);
  assert.equal((await api.correctObservation(correction(6))).kind, "ok");
});

test("returns only safe codes, and never retries a write without an established outcome", async () => {
  for (const [status, responseCode, kind, expectedCode] of [
    [409, "event_subject_mismatch", "error", "event_subject_mismatch"],
    [409, "unknown_failure", "uncertain", "invalid_response"],
    [409, "stale_revision", "uncertain", "invalid_response"],
    [422, "invalid_request", "error", "invalid_request"],
    [404, "record_not_found", "error", "record_not_found"],
    [500, "internal_error", "uncertain", "internal_error"],
    [503, "database_busy", "uncertain", "database_busy"],
  ]) {
    requests = [];
    respond = () => error(status, responseCode);
    assert.deepEqual(await api.saveObservation(observation), { kind, status, code: expectedCode });
    assert.equal(requests.length, 1);
  }

  requests = [];
  respond = () => new Response("{", { status: 201 });
  assert.deepEqual(await api.saveObservation(observation), { kind: "uncertain", code: "invalid_response" });
  assert.equal(requests.length, 1);

  requests = [];
  respond = () => { throw new DOMException("Aborted", "AbortError"); };
  assert.deepEqual(await api.saveObservation(observation), { kind: "uncertain", code: "aborted" });
  assert.equal(requests.length, 1);

  requests = [];
  respond = () => { throw new TypeError("fetch failed"); };
  assert.deepEqual(await api.saveObservation(observation), { kind: "uncertain", code: "network_error" });
  assert.equal(requests.length, 1);
});


test("after an uncertain editor is abandoned, an earlier read of the same revision cannot unlock a new editor", async () => {
  let finishOldRead;
  respond = () => new Promise((resolve) => { finishOldRead = resolve; });
  const oldRead = api.readOffers();

  invalidateReads();
  finishOldRead(response(200, [], 7));
  assert.deepEqual(await oldRead, { kind: "error", status: 200, code: "outdated_revision" });

  respond = () => response(200, [], 7);
  assert.equal((await api.readOffers()).kind, "ok");
});
