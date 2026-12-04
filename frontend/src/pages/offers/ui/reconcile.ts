import type { Schema } from '@/shared/api'

export type Evidence = Schema<'EvidenceReference'>[]

export function cleanEvidence(evidence?: Evidence | null): Evidence | undefined {
  if (!evidence?.length) return undefined
  return evidence.map(({ source, reference, observed_at }) =>
    observed_at ? { source, reference, observed_at } : { source, reference })
}

// Read responses include defaults omitted by the editor. Compare retained facts
// and evidence, including the original decimal strings, independently of key order.
function canonical(value: unknown): unknown {
  if (Array.isArray(value)) return value.length ? value.map(canonical) : undefined
  if (value === null) return undefined
  if (typeof value !== 'object') return value
  const entries = Object.entries(value)
  if (entries.length === 1 && entries[0]?.[0] === 'state' && entries[0][1] === 'unknown') return undefined
  const properties = entries
    .sort(([left], [right]) => left.localeCompare(right))
    .map(([key, inner]) => [key, canonical(inner)])
    .filter(([, inner]) => inner !== undefined)
  return properties.length ? Object.fromEntries(properties) : undefined
}

export function sameRecordedFacts(left: unknown, right: unknown) {
  return JSON.stringify(canonical(left)) === JSON.stringify(canonical(right))
}
