import { useState } from 'react'
import { Button, Card, ConfigProvider, Flex, Form, Input, Radio, Typography } from 'antd'
import { api } from '@/shared/api'
import type { Schema } from '@/shared/api'
import { EditorGuard, EndEditor, useOfferCommand } from './command'
import { idLength, requiredText } from './form-fields'
import { ObservationFields } from './observation-fields'
import { cleanEvidence, sameRecordedFacts } from './reconcile'

type Report = Schema<'ObservationReport-Input'>
type Event = Schema<'EventRead'>
type Draft = {
  selection: 'key' | 'new' | 'existing'
  eventKey?: string
  report: Report
}

function prepareReport(report: Report): Report {
  const { ordinary, conditional } = report.price_facts ?? {}
  return {
    ...report,
    raw_evidence: cleanEvidence(report.raw_evidence) ?? [],
    context: {
      ...report.context,
      scope: { ...report.context?.scope, evidence: cleanEvidence(report.context?.scope?.evidence) },
      evidence: cleanEvidence(report.context?.evidence),
    },
    price_facts: {
      ...report.price_facts,
      quantity_evidence: cleanEvidence(report.price_facts?.quantity_evidence),
      delivery_evidence: cleanEvidence(report.price_facts?.delivery_evidence),
      ordinary: ordinary ? { ...ordinary, evidence: cleanEvidence(ordinary.evidence) } : undefined,
      conditional: conditional ? { ...conditional, evidence: cleanEvidence(conditional.evidence) } : undefined,
    },
  }
}

export function ObservationEditor({ offerId, existing, ready, refresh, close }: {
  offerId: string
  existing?: { event: Event; report: Schema<'ReportRead'> }
  ready: boolean
  refresh: () => void
  close: () => void
}) {
  const [form] = Form.useForm<Draft>()
  const [dirty, setDirty] = useState(false)
  const command = useOfferCommand(api.saveObservation, refresh)
  const selection = Form.useWatch('selection', form)
  const title = existing ? 'Повтор события' : 'Добавить наблюдение'

  async function checkWrite(input: Schema<'ObservationInput'>) {
    // Without a selected event or stable event key, an identical report can
    // belong to an unrelated acquisition. Leave the outcome unresolved.
    const result = await api.readObservations(input.event_id
      ? { event_id: input.event_id }
      : { subject_kind: 'offer', subject_id: offerId })
    if (result.kind !== 'ok' || (!input.event_id && !input.event_key)) return null
    const event = result.data.find((event) => event.subject.id === offerId &&
      (input.event_id ? event.event_id === input.event_id : event.event_key === input.event_key))
    return event?.reports.find((row) => sameRecordedFacts(row.report, input.report))?.report_id ?? null
  }

  return (
    <Card title={title}>
      <EditorGuard dirty={dirty && !command.confirmed} pending={command.pending} uncertain={command.uncertain} />
      <Form<Draft>
        form={form}
        layout="vertical"
        initialValues={{ selection: existing ? 'existing' : 'key', report: existing?.report.report }}
        onValuesChange={() => setDirty(true)}
        onFinish={(input) => {
          if (!ready) return
          const subject = { kind: 'offer', id: offerId } as const
          const report = prepareReport(form.getFieldsValue(true).report)
          if (existing) void command.submit({ subject, event_id: existing.event.event_id, report })
          else if (input.selection === 'new') void command.submit({ subject, new_event: true, report })
          else if (input.eventKey) void command.submit({ subject, event_key: input.eventKey, report })
        }}
      >
        <ConfigProvider componentDisabled={command.locked}>
          {existing ? (
            <Typography.Paragraph>
              Событие {existing.event.event_key ?? 'без ключа'} · сообщение от {existing.report.reported_at}
            </Typography.Paragraph>
          ) : (
            <>
              <Form.Item name="selection" label="Как определить событие">
                <Radio.Group options={[
                  { value: 'key', label: 'По ключу события' },
                  { value: 'new', label: 'Новое событие без ключа' },
                ]} />
              </Form.Item>
              {selection !== 'new' && (
                <Form.Item name="eventKey" label="Ключ события" rules={requiredText}>
                  <Input maxLength={idLength} />
                </Form.Item>
              )}
            </>
          )}
          <ObservationFields />
        </ConfigProvider>
        {command.feedback}
        <Flex gap="small" wrap className="offer-actions">
          <Button type="primary" htmlType="submit" disabled={!ready || command.locked} loading={command.pending}>
            Сохранить наблюдение
          </Button>
          {(command.result?.kind === 'ok' || command.result?.kind === 'error') && (
            <Button onClick={command.reset}>Продолжить редактирование</Button>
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
    </Card>
  )
}
