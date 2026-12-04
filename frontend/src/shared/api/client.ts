import createClient from "openapi-fetch";
import type { components, paths } from "./schema";
import {
  isEvent, isId, isItem, isList, isOffer, isRecord, isSafeInteger, isWriteResult,
} from "./runtime.ts";
import { isCurrentRead, observeRevision, readGeneration, rejectRevision } from "./revision.ts";

export type Schema<Name extends keyof components["schemas"]> = components["schemas"][Name];

type GetQuery<Path extends keyof paths> = NonNullable<paths[Path]["get"]>["parameters"] extends {
  query?: infer Query;
} ? NonNullable<Query> : never;

type Success<Data> = { kind: "ok"; data: Data; revision: number; status: number };
type Failure = { kind: "error"; code: string; status?: number };
type Stale = { kind: "stale"; code: "stale_revision"; status: 409; currentRevision?: number };
type Uncertain = { kind: "uncertain"; code: string; status?: number };

export type ReadResult<Data> = (Success<Data> & { generation: number }) | Failure;
export type WriteResult<Data> = Success<Data> | Failure | Stale | Uncertain;

type Reply<Data> = { data?: { data: Data; revision: number }; error?: unknown; response: Response };
type WriteRules = {
  ids: string[];
  conflicts?: string[];
  invalidInputCodes?: string[];
  expectedRevision?: number;
  check?: (value: unknown) => boolean;
};

const client = createClient<paths>({
  baseUrl: globalThis.location?.origin,
  cache: "no-store",
  mode: "same-origin",
  redirect: "error",
});

function errorInfo(value: unknown) {
  if (!isRecord(value) || !isRecord(value.error)) return undefined;
  const { code, message, details } = value.error;
  if (typeof code !== "string" || !/^[a-z][a-z0-9_]{0,63}$/u.test(code) || typeof message !== "string") {
    return undefined;
  }
  return { code, details: isRecord(details) ? details : undefined };
}

function exceptionCode(error: unknown): string {
  if (error instanceof Error && error.name === "AbortError") return "aborted";
  return error instanceof SyntaxError ? "invalid_response" : "network_error";
}

function recordError(reply: Reply<unknown>): string {
  const { status } = reply.response;
  const info = errorInfo(reply.error);
  if (status === 500 && info?.code === "internal_error") return info.code;
  if (status === 503 && info?.code === "database_busy") return info.code;
  if (status === 404 && info?.code === "record_not_found") return info.code;
  if (status === 422 && (info?.code === "invalid_subject_filter" || info?.code === "invalid_request")) {
    return info.code;
  }
  return "invalid_response";
}

async function read<Data>(
  request: () => Promise<Reply<Data>>,
  validate: (entry: unknown) => boolean,
): Promise<ReadResult<Data>> {
  const generation = readGeneration();
  let reply: Reply<Data>;
  try {
    reply = await request();
  } catch (error) {
    return { kind: "error", code: exceptionCode(error) };
  }
  const { data: envelope, response: { status } } = reply;
  if (status !== 200) return { kind: "error", status, code: recordError(reply) };
  if (!isSafeInteger(envelope?.revision, 0) || !isList(envelope.data, validate)) {
    return { kind: "error", status, code: "invalid_response" };
  }
  observeRevision(envelope.revision);
  if (!isCurrentRead(envelope.revision, generation)) {
    return { kind: "error", status, code: "outdated_revision" };
  }
  return { kind: "ok", status, data: envelope.data, revision: envelope.revision, generation };
}

function writeError(reply: Reply<unknown>, rules: WriteRules): Failure | Stale | Uncertain {
  const { status } = reply.response;
  const info = errorInfo(reply.error);
  const code = info?.code;
  if (status === 409 && code === "stale_revision" && rules.expectedRevision !== undefined) {
    const current = info?.details?.current_revision;
    const currentRevision = isSafeInteger(current, 0) ? current : undefined;
    rejectRevision(rules.expectedRevision, currentRevision);
    const stale: Stale = { kind: "stale", status, code };
    return currentRevision === undefined ? stale : { ...stale, currentRevision };
  }
  if (code && ((status === 404 && code === "record_not_found") ||
      (status === 409 && rules.conflicts?.includes(code)) ||
      (status === 422 && (code === "invalid_request" || rules.invalidInputCodes?.includes(code))))) {
    return { kind: "error", status, code };
  }
  // An HTTP failure can occur after commit. No automatic replay.
  return { kind: "uncertain", status, code: recordError(reply) };
}

async function write<Data>(
  request: () => Promise<Reply<Data>>,
  rules: WriteRules,
): Promise<WriteResult<Data>> {
  let reply: Reply<Data>;
  try {
    reply = await request();
  } catch (error) {
    return { kind: "uncertain", code: exceptionCode(error) };
  }
  const { data: envelope, response: { status } } = reply;
  if (status !== 200 && status !== 201) return writeError(reply, rules);
  if (!isSafeInteger(envelope?.revision, 0) || !isWriteResult(envelope.data, status, rules.ids) ||
    (rules.check && !rules.check(envelope.data))) {
    return { kind: "uncertain", status, code: "invalid_response" };
  }
  observeRevision(envelope.revision);
  return { kind: "ok", status, data: envelope.data, revision: envelope.revision };
}

type ItemsQuery = Pick<GetQuery<"/api/v1/external/items">, "id">;
type OffersQuery = Pick<GetQuery<"/api/v1/external/offers">, "id" | "item_id">;
type ObservationsQuery = GetQuery<"/api/v1/observations">;

export const api = {
  readItems(query: ItemsQuery = {}, signal?: AbortSignal) {
    return read(() => client.GET("/api/v1/external/items", { params: { query }, signal }), isItem);
  },
  readOffers(query: OffersQuery = {}, signal?: AbortSignal) {
    return read(() => client.GET("/api/v1/external/offers", { params: { query }, signal }), isOffer);
  },
  readObservations(query: ObservationsQuery = {}, signal?: AbortSignal) {
    return read(() => client.GET("/api/v1/observations", { params: { query }, signal }), isEvent);
  },
  createItem(body: Schema<"ExternalItemInput">) {
    return write(() => client.POST("/api/v1/external/items", { body }), {
      ids: ["external_item_id"],
      conflicts: ["identity_report_required"],
    });
  },
  createOffer(body: Schema<"OfferInput">) {
    return write(() => client.POST("/api/v1/external/offers", { body }), {
      ids: ["offer_id"],
      conflicts: ["identity_report_required"],
    });
  },
  saveObservation(body: Schema<"ObservationInput">) {
    return write(() => client.POST("/api/v1/observations", { body }), {
      ids: ["event_id", "report_id"],
      conflicts: ["event_subject_mismatch"],
      check: (data) => isRecord(data) && isList(data.issues, (issue) => typeof issue === "string"),
    });
  },
  async correctObservation(body: Schema<"CorrectionInput">) {
    if (!isSafeInteger(body.expected_revision, 0)) {
      return { kind: "error", code: "unsafe_integer" } as const;
    }
    const createsReport = Boolean(body.corrected_report);
    const result = await write(() => client.POST("/api/v1/corrections/observations", { body }), {
      expectedRevision: body.expected_revision,
      ids: ["resolution_id"],
      conflicts: ["event_link_unresolved", "resolution_scope_conflict", "report_event_mismatch", "report_not_covered"],
      invalidInputCodes: ["duplicate_report_ids"],
      check: (data) => isRecord(data) && data.outcome === "new" &&
        (createsReport ? isId(data.report_id) : data.report_id === null),
    });
    return result.kind === "ok"
      ? { ...result, data: { ...result.data, outcome: "new" as const } }
      : result;
  },
};
