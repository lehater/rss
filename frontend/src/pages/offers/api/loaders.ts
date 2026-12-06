import type { LoaderFunctionArgs } from 'react-router'
import { api } from '@/shared/api'

export function isOfferId(value: string | undefined): value is string {
  return !!value && /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/.test(value)
}

const inconsistent = { kind: 'error', code: 'inconsistent_revision' } as const
const missing = { kind: 'error', code: 'record_not_found', status: 404 } as const
const wrongSubject = { kind: 'error', code: 'invalid_response' } as const

export async function loadOffers({ request }: LoaderFunctionArgs) {
  const [offers, items] = await Promise.all([
    api.readOffers({}, request.signal),
    api.readItems({}, request.signal),
  ])
  if (offers.kind === 'error') return offers
  if (items.kind === 'error') return items
  if (offers.revision !== items.revision || offers.generation !== items.generation) return inconsistent
  return {
    kind: 'ok', offers: offers.data, items: items.data, revision: offers.revision, generation: offers.generation,
  } as const
}

export async function loadOffer({ params, request }: LoaderFunctionArgs) {
  if (!isOfferId(params.offerId)) return missing
  const offers = await api.readOffers({ id: params.offerId }, request.signal)
  if (offers.kind === 'error') return offers
  const offer = offers.data[0]
  if (!offer) return missing
  if (offers.data.length !== 1 || offer.offer_id !== params.offerId) return wrongSubject
  const [items, events] = await Promise.all([
    api.readItems({ id: offer.external_item_id }, request.signal),
    api.readObservations({ subject_kind: 'offer', subject_id: offer.offer_id }, request.signal),
  ])
  if (items.kind === 'error') return items
  if (events.kind === 'error') return events
  const item = items.data[0]
  if (!item) return missing
  if (items.data.length !== 1 || item.external_item_id !== offer.external_item_id ||
    events.data.some((event) => event.subject.kind !== 'offer' || event.subject.id !== offer.offer_id)) {
    return wrongSubject
  }
  if (offers.revision !== items.revision || offers.revision !== events.revision ||
    offers.generation !== items.generation || offers.generation !== events.generation) return inconsistent
  return {
    kind: 'ok', offer, item, events: events.data, revision: offers.revision, generation: offers.generation,
  } as const
}

export type OfferSnapshot = Extract<Awaited<ReturnType<typeof loadOffer>>, { kind: 'ok' }>
