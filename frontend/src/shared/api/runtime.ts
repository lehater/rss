export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function isId(value: unknown): value is string {
  return typeof value === "string" && value.length <= 128 && /\S/u.test(value);
}

export function isDecimalText(value: unknown): value is string {
  return typeof value === "string" && value.length <= 64 && /^-?[0-9]+(?:\.[0-9]+)?$/u.test(value);
}

export function isSafeInteger(value: unknown, minimum = Number.MIN_SAFE_INTEGER): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= minimum;
}

export function parseSafeInteger(text: string, minimum = Number.MIN_SAFE_INTEGER): number | undefined {
  if (!/^-?[0-9]+$/u.test(text)) return undefined;

  // Validate the exact digits before any conversion to an IEEE 754 number.
  const exact = BigInt(text);
  if (exact < BigInt(minimum) || exact > BigInt(Number.MAX_SAFE_INTEGER)) return undefined;
  return Number(exact);
}

function isText(value: unknown): value is string {
  return typeof value === "string";
}

export function isList(value: unknown, validate: (entry: unknown) => boolean): boolean {
  return Array.isArray(value) && value.every(validate);
}

function isEvidence(value: unknown): boolean {
  return Array.isArray(value) && value.length > 0 && value.every((entry) => isRecord(entry) && isText(entry.source) &&
    isText(entry.reference) && isNullable(entry.observed_at, isText));
}

function isOptionalEvidence(value: unknown): boolean {
  return value === undefined || isNullable(value, isEvidence);
}

function isNullable(value: unknown, validate: (entry: unknown) => boolean): boolean {
  return value === null || validate(value);
}

function isValue(value: unknown, validate: (entry: unknown) => boolean): boolean {
  if (!isRecord(value)) return false;
  if (value.state === "known") return validate(value.value);
  return !("value" in value) &&
    (value.state === "unknown" || value.state === "absent" || value.state === "not_applicable");
}

function isPrices(value: unknown): boolean {
  if (!isRecord(value)) return false;
  return ["q", "n", "Q", "mandatory_delivery"].every((key) => isValue(value[key], isDecimalText)) &&
    ["currency", "unit"].every((key) => isValue(value[key], isText)) &&
    [value.ordinary, value.conditional].every((price) => isRecord(price) &&
      isOptionalEvidence(price.evidence) && isValue(price.amount, isDecimalText) &&
      isValue(price.basis, (entry) => entry === "whole_acquisition" || entry === "per_trade_item") &&
      isValue(price.linear_for_n, (entry) => typeof entry === "boolean")) &&
    isValue(value.discount_condition, (entry) => isRecord(entry) && isText(entry.kind) && isId(entry.key));
}

function isProperties(value: unknown): boolean {
  if (!isRecord(value)) return false;
  return ["length_mm", "diameter_mm", "content_quantity"].every((key) => isValue(value[key], isDecimalText)) &&
    ["manufacturer", "mpn", "thread_type", "material", "coating", "unit", "package_form"]
      .every((key) => isValue(value[key], isText));
}

function isScope(value: unknown): boolean {
  return isRecord(value) && (value.kind === "any" || (value.kind === "exact" && isId(value.key)));
}

function isContext(value: unknown): boolean {
  if (!isRecord(value) || !isRecord(value.scope)) return false;
  const scope = value.scope;
  return isOptionalEvidence(value.evidence) && isOptionalEvidence(scope.evidence) &&
    isValue(value.retail_kind, (entry) => entry === "retail" || entry === "non_retail") &&
    isValue(value.availability, (entry) => entry === "available" || entry === "unavailable") &&
    ["buyer_scope", "location_scope", "fulfillment_scope", "variant_scope"]
      .every((key) => isValue(scope[key], isScope));
}

function isReport(value: unknown): boolean {
  return isRecord(value) && isId(value.report_id) && isText(value.reported_at) &&
    isRecord(value.report) && isValue(value.report.observed_at, isText) &&
    isEvidence(value.report.raw_evidence) && isProperties(value.report.variant_properties) &&
    isContext(value.report.context) && isPrices(value.report.price_facts);
}

function isResolution(value: unknown): boolean {
  return isRecord(value) && isId(value.resolution_id) && isId(value.event_id) &&
    isNullable(value.selected_report_id, isId) && isNullable(value.replaces_id, isId) &&
    isList(value.covered_report_ids, isId) && isText(value.reason) && isEvidence(value.evidence);
}

// These checks cover identity and values consumed by F1. The schema and backend
// remain the authority for the full subject model.
export function isEvent(value: unknown): boolean {
  return isRecord(value) && isId(value.event_id) && isNullable(value.event_key, isId) &&
    isRecord(value.subject) && (value.subject.kind === "offer" || value.subject.kind === "position") &&
    isId(value.subject.id) && isList(value.reports, isReport) && isList(value.resolutions, isResolution);
}

export function isItem(value: unknown): boolean {
  return isRecord(value) && isId(value.external_item_id) && isText(value.source) &&
    isNullable(value.key_scope, isId) && isNullable(value.external_key, isId) &&
    isEvidence(value.identity_evidence);
}

export function isOffer(value: unknown): boolean {
  return isRecord(value) && isId(value.offer_id) && isId(value.external_item_id) &&
    isId(value.seller_scope) && isNullable(value.offer_key_scope, isId) &&
    isNullable(value.external_offer_key, isId) && isEvidence(value.variant_evidence) &&
    isList(value.possible_duplicate_offer_ids, isId);
}

export function isWriteResult(value: unknown, status: number, ids: string[]): boolean {
  if (!isRecord(value) || !ids.every((key) => isId(value[key]))) return false;
  if (status === 201) return value.outcome === "new";
  return status === 200 && (value.outcome === "repeated" ||
    value.outcome === "updated" || value.outcome === "conflict");
}
