import { useState } from 'react'
import { Alert, Button, Card, Checkbox, ConfigProvider, Flex, Form, Input } from 'antd'
import { api } from '@/shared/api'
import type { Schema } from '@/shared/api'
import { EditorGuard, EndEditor, useOfferCommand } from './command'
import { EvidenceFields, FactField, requiredText, textLength } from './form-fields'
import { ReportFacts, EvidenceList } from './report-facts'
import type { OfferSnapshot } from '../api/loaders'
import { cleanEvidence, sameRecordedFacts } from './reconcile'

type Correction = Schema<'CorrectionInput'>
type Price = Schema<'PriceValue-Input'>['amount']
type Draft = { amount?: Price; reason: string; evidence: Schema<'EvidenceReference'>[] }
type Basis = {
  revision: number
  event: Schema<'EventRead'>
  source: Schema<'ReportRead'>
}

export function correctionBasis(snapshot: OfferSnapshot, eventId: string, reportId: string): Basis | undefined {
  const event = snapshot.events.find((event) => event.event_id === eventId)
  const source = event?.reports.find((report) => report.report_id === reportId)
  if (event && source) return { event, source, revision: snapshot.revision }
}

function activeResolutions(event: Schema<'EventRead'>) {
  const resolutions = event.resolutions ?? []
  const replaced = new Set(resolutions.map((entry) => entry.replaces_id))
  return resolutions.filter((entry) => !replaced.has(entry.resolution_id))
}

export function CorrectionEditor({ start, snapshot, latest, refresh, close }: {
  start: Basis
  snapshot?: OfferSnapshot
  latest: number | null
  refresh: () => void
  close: () => void
}) {
  const [basis, setBasis] = useState(start)
  const [reviewed, setReviewed] = useState(false)
  const [dirty, setDirty] = useState(false)
  const command = useOfferCommand(api.correctObservation, refresh)
  const candidate = snapshot && correctionBasis(snapshot, start.event.event_id, start.source.report_id)
  const current = !!candidate && candidate.revision === basis.revision &&
    (latest === null || latest <= basis.revision) && command.result?.kind !== 'stale'
  const resolutions = activeResolutions(basis.event)
  const ready = current && reviewed && resolutions.length <= 1

  function acceptNewBasis() {
    if (!candidate || candidate.revision <= basis.revision || (latest !== null && candidate.revision < latest)) return
    setBasis(candidate)
    setReviewed(false)
    command.reset()
  }

  function submit(input: Draft) {
    if (!ready || !input.amount) return
    const evidence = cleanEvidence(input.evidence) ?? []
    const report = basis.source.report
    const payload: Correction = {
      expected_revision: basis.revision,
      event_id: basis.event.event_id,
      covered_report_ids: basis.event.reports.map((report) => report.report_id),
      corrected_report: {
        ...report,
        price_facts: {
          ...report.price_facts,
          ordinary: { ...report.price_facts.ordinary, amount: input.amount, evidence },
        },
      },
      replaces_id: resolutions[0]?.resolution_id ?? null,
      reason: input.reason,
      evidence,
    }
    void command.submit(payload)
  }

  async function checkWrite(input: Correction) {
    const result = await api.readObservations({ event_id: input.event_id })
    if (result.kind !== 'ok') return null
    const event = result.data.find((event) => event.event_id === input.event_id)
    if (!event) return null
    const sourceResolutionIds = new Set(basis.event.resolutions?.map((row) => row.resolution_id))
    return event.resolutions?.find((row) =>
      !sourceResolutionIds.has(row.resolution_id) &&
      row.replaces_id === input.replaces_id && row.reason === input.reason &&
      input.covered_report_ids.every((id) => row.covered_report_ids.includes(id)) &&
      sameRecordedFacts(row.evidence, input.evidence) &&
      event.reports.some((report) => report.report_id === row.selected_report_id &&
        sameRecordedFacts(report.report, input.corrected_report)))?.resolution_id ?? null
  }

  return (
    <Card title="Исправление обычной цены">
      <EditorGuard dirty={dirty && !command.confirmed} pending={command.pending} uncertain={command.uncertain} />
      <Flex vertical gap="middle">
        {!current && !command.confirmed && (
          <Alert type="warning" showIcon title="Основания требуют повторной проверки" />
        )}
        <Card size="small" title={`Основания на ревизии ${basis.revision}`}>
          <Flex vertical gap="small">
            {basis.event.reports.map((report) => (
              <Card size="small" key={report.report_id} title={
                `${report.reported_at}${basis.source.report_id === report.report_id ? ' · выбранное сообщение' : ''}`
              }>
                <ReportFacts report={report.report} />
              </Card>
            ))}
            {resolutions.map((row) => (
              <Card size="small" key={row.resolution_id} title="Действующее исправление">
                <p>{row.reason}</p>
                <EvidenceList evidence={row.evidence} />
              </Card>
            ))}
          </Flex>
        </Card>
        {!command.confirmed && !command.uncertain && !command.pending && candidate &&
          candidate.revision > basis.revision && (latest === null || candidate.revision >= latest) && (
          <Button onClick={acceptNewBasis}>Показать актуальные основания</Button>
        )}
        {resolutions.length > 1 && <Alert type="warning" showIcon title="Проверьте конфликт действующих решений" />}
        <Checkbox checked={reviewed && current} disabled={!current || command.locked}
          onChange={(event) => setReviewed(event.target.checked)}>
          Основания просмотрены
        </Checkbox>
        <Form<Draft>
          layout="vertical"
          initialValues={{ amount: start.source.report.price_facts.ordinary?.amount ?? { state: 'unknown' } }}
          onValuesChange={() => {
            setDirty(true)
            setReviewed(false)
          }}
          onFinish={submit}
        >
          <ConfigProvider componentDisabled={command.locked}>
            <FactField name={['amount']} label="Обычная цена" decimal />
            <Form.Item name="reason" label="Причина исправления" rules={requiredText}>
              <Input.TextArea rows={2} maxLength={textLength} />
            </Form.Item>
            <EvidenceFields name={['evidence']} title="Свидетельства исправления" required />
          </ConfigProvider>
          {command.feedback}
          <Flex gap="small" wrap className="offer-actions">
            <Button type="primary" htmlType="submit" disabled={!ready || command.locked} loading={command.pending}>
              Сохранить исправление
            </Button>
            {command.result?.kind === 'error' && (
              <Button onClick={() => { command.reset(); setReviewed(false) }}>Продолжить редактирование</Button>
            )}
            {command.uncertain && (
              <Button loading={command.checking} onClick={() => void command.check(checkWrite)}>
                Проверить состояние записи
              </Button>
            )}
            <EndEditor dirty={dirty && !command.confirmed} pending={command.pending}
              uncertain={command.uncertain} end={close} refresh={refresh} />
          </Flex>
        </Form>
      </Flex>
    </Card>
  )
}
