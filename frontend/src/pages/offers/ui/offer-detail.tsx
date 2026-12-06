import { useState } from 'react'
import { Alert, Button, Card, Descriptions, Empty, Flex, Tabs, Typography } from 'antd'
import { Link, useLoaderData, useParams, useRevalidator } from 'react-router'
import { isCurrentSnapshot, useRevision } from '@/shared/api'
import type { Schema } from '@/shared/api'
import { ReadProblem } from './command'
import { CorrectionEditor, correctionBasis } from './correction-editor'
import { ObservationEditor } from './observation-editor'
import { EvidenceList, ReportFacts } from './report-facts'
import type { loadOffer } from '../api/loaders'
import './offers.css'

type Event = Schema<'EventRead'>
type Report = Schema<'ReportRead'>
type Editor = { kind: 'new' }
  | { kind: 'repeat'; event: Event; report: Report }
  | { kind: 'correct'; basis: NonNullable<ReturnType<typeof correctionBasis>> }

const eventTitle = (event: Event) => event.event_key ?? 'Событие без ключа'

function OfferEvents({ events, disabled, onRepeat, onCorrect }: {
  events: Event[]
  disabled: boolean
  onRepeat: (event: Event, report: Report) => void
  onCorrect: (event: Event, report: Report) => void
}) {
  if (!events.length) return <Empty description="Наблюдений пока нет" />
  return (
    <Flex vertical gap="middle">
      {events.map((event) => (
        <Card key={event.event_id} size="small" title={eventTitle(event)}>
          <Flex vertical gap="small">
            {event.reports.map((report) => {
              const selection = event.resolutions?.find((resolution) => resolution.selected_report_id === report.report_id)
              return (
                <Card size="small" key={report.report_id} title={
                  `Сообщение от ${report.reported_at}${selection ? ' · выбрано в решении' : ''}`
                }>
                  <ReportFacts report={report.report} />
                  <Flex gap="small" wrap className="offer-actions">
                    <Button disabled={disabled} onClick={() => onRepeat(event, report)}>Повторить событие</Button>
                    <Button disabled={disabled} onClick={() => onCorrect(event, report)}>Исправить цену</Button>
                  </Flex>
                </Card>
              )
            })}
          </Flex>
        </Card>
      ))}
    </Flex>
  )
}

function OfferHistory({ events }: { events: Event[] }) {
  const decisions = events.flatMap((event) => (event.resolutions ?? []).map((decision) => ({ event, decision })))
  if (!decisions.length) return <Empty description="Исправлений пока нет" />
  return (
    <Flex vertical gap="middle">
      {decisions.map(({ event, decision }) => {
        const selected = event.reports.find((report) => report.report_id === decision.selected_report_id)
        return (
          <Card key={decision.resolution_id} size="small" title={eventTitle(event)}>
            <Typography.Text>{decision.decided_at} · {decision.reason}</Typography.Text>
            <EvidenceList evidence={decision.evidence} />
            {selected && <ReportFacts report={selected.report} />}
          </Card>
        )
      })}
    </Flex>
  )
}

function OfferDetail() {
  const result = useLoaderData<typeof loadOffer>()
  const latest = useRevision()
  const { offerId } = useParams()
  const revalidator = useRevalidator()
  const [editor, setEditor] = useState<Editor>()
  const snapshot = result.kind === 'ok' && isCurrentSnapshot(result, latest) ? result : undefined
  const refresh = () => { void revalidator.revalidate() }
  const closeEditor = () => setEditor(undefined)

  return (
    <Flex vertical gap="middle">
      <Link to="/offers">К списку предложений</Link>
      <Typography.Title level={1} className="offer-heading">
        {snapshot?.offer.external_offer_key ?? 'Внешнее предложение'}
      </Typography.Title>
      <Flex gap="small" wrap>
        <Button type="primary" disabled={!snapshot || !!editor} onClick={() => setEditor({ kind: 'new' })}>
          Добавить наблюдение
        </Button>
        <Button onClick={refresh} loading={revalidator.state === 'loading'}>Обновить</Button>
      </Flex>
      {!snapshot && (
        result.kind === 'error' && 'status' in result && result.status === 404 && !editor
          ? <Alert type="warning" showIcon title="Предложение не найдено" />
          : <ReadProblem code={result.kind === 'error' ? result.code : 'outdated_revision'} loading={revalidator.state === 'loading'} />
      )}
      {offerId && editor && (editor.kind === 'correct' ? (
        <CorrectionEditor start={editor.basis} snapshot={snapshot} latest={latest.maximum} refresh={refresh} close={closeEditor} />
      ) : (
        <ObservationEditor offerId={offerId} existing={editor.kind === 'repeat' ? editor : undefined}
          ready={!!snapshot} refresh={refresh} close={closeEditor} />
      ))}
      {snapshot && (
        <>
          <Card size="small" title="О предложении">
            <Descriptions size="small" column={{ xs: 1, md: 2, xl: 3 }} items={[
              { key: 'source', label: 'Источник', children: snapshot.item.source },
              { key: 'seller', label: 'Продавец', children: snapshot.offer.seller_scope },
              { key: 'item', label: 'Внешняя позиция', children: snapshot.item.external_key ?? 'Без ключа' },
              { key: 'scope', label: 'Область ключа предложения', children: snapshot.offer.offer_key_scope ?? 'Не указана' },
            ]} />
            <EvidenceList evidence={snapshot.offer.variant_evidence} />
          </Card>
          <Tabs items={[
            {
              key: 'observations',
              label: 'Наблюдения',
              children: (
                <OfferEvents
                  events={snapshot.events}
                  disabled={!!editor}
                  onRepeat={(event, report) => setEditor({ kind: 'repeat', event, report })}
                  onCorrect={(event, report) => {
                    const basis = correctionBasis(snapshot, event.event_id, report.report_id)
                    if (basis) setEditor({ kind: 'correct', basis })
                  }}
                />
              ),
            },
            { key: 'history', label: 'История решений', children: <OfferHistory events={snapshot.events} /> },
          ]} />
        </>
      )}
    </Flex>
  )
}

export function OfferDetailRoute() {
  const { offerId } = useParams()
  return <OfferDetail key={offerId} />
}
