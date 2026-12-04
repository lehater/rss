import { useState } from 'react'
import { Button, Card, ConfigProvider, Flex, Form, Input, Select } from 'antd'
import { Link } from 'react-router'
import { api } from '@/shared/api'
import type { Schema } from '@/shared/api'
import { EditorGuard, EndEditor, useOfferCommand } from './command'
import { EvidenceFields, idLength, requiredText, textLength } from './form-fields'
import { isOfferId } from '../api/loaders'
import { cleanEvidence, sameRecordedFacts } from './reconcile'

function ItemForm({ onSelect, onClose, refresh, ready }: {
  onSelect: (id: string) => void
  onClose: () => void
  refresh: () => void
  ready: boolean
}) {
  const [dirty, setDirty] = useState(false)
  const command = useOfferCommand(api.createItem, refresh)
  const itemId = command.result?.kind === 'ok' ? command.result.data.external_item_id : command.locatedId
  return (
    <Form<Schema<'ExternalItemInput'>>
      layout="vertical"
      onValuesChange={() => setDirty(true)}
      onFinish={(input) => {
        if (!ready) return
        void command.submit({
          ...input,
          external_key: input.external_key || null,
          key_scope: input.key_scope || null,
          identity_evidence: cleanEvidence(input.identity_evidence) ?? [],
        })
      }}
    >
      <EditorGuard dirty={dirty && !command.confirmed} pending={command.pending} uncertain={command.uncertain} />
      <Form.Item label="Источник" name="source" rules={requiredText}><Input maxLength={textLength} disabled={command.locked} /></Form.Item>
      <Form.Item label="Область ключа позиции" name="key_scope" dependencies={['external_key']}
        rules={[({ getFieldValue }) => ({
          required: !!getFieldValue('external_key'), whitespace: true, message: 'Укажите область ключа',
        })]}>
        <Input maxLength={idLength} disabled={command.locked} />
      </Form.Item>
      <Form.Item label="Ключ позиции" name="external_key"><Input maxLength={idLength} disabled={command.locked} /></Form.Item>
      <ConfigProvider componentDisabled={command.locked}>
        <EvidenceFields name={['identity_evidence']} title="Свидетельства внешней позиции" required />
      </ConfigProvider>
      {command.feedback}
      <Flex gap="small" wrap className="offer-actions">
        <Button type="primary" htmlType="submit" disabled={command.locked || !ready} loading={command.pending}>
          Сохранить позицию
        </Button>
        {itemId && <Button onClick={() => onSelect(itemId)}>К предложению</Button>}
        {command.result?.kind === 'error' && <Button onClick={command.reset}>Продолжить редактирование</Button>}
        {command.uncertain && (
          <Button loading={command.checking} onClick={() => void command.check(async (input) => {
            const result = await api.readItems()
            if (result.kind !== 'ok' || !input.external_key || !input.key_scope) return null
            return result.data.find((item) => item.source === input.source && item.external_key === input.external_key
              && item.key_scope === input.key_scope
              && sameRecordedFacts(item.identity_evidence, input.identity_evidence))?.external_item_id ?? null
          })}>Проверить состояние записи</Button>
        )}
        <EndEditor dirty={dirty && !command.confirmed} pending={command.pending}
          uncertain={command.uncertain} end={onClose} refresh={refresh} />
      </Flex>
    </Form>
  )
}

export function Registration({ items, close, refresh, ready }: {
  items: Schema<'ItemRead'>[]
  close: () => void
  refresh: () => void
  ready: boolean
}) {
  const [itemMode, setItemMode] = useState(false)
  const [itemId, setItemId] = useState<string>()
  const [dirty, setDirty] = useState(false)
  const command = useOfferCommand(api.createOffer, refresh)
  const offerId = command.result?.kind === 'ok' ? command.result.data.offer_id : command.locatedId

  return (
    <Card title={itemMode ? 'Новая внешняя позиция' : 'Добавить предложение'}>
      {itemMode ? (
        <ItemForm
          onClose={() => setItemMode(false)}
          onSelect={(id) => {
            setItemId(id)
            setItemMode(false)
          }}
          refresh={refresh}
          ready={ready}
        />
      ) : (
        <Form<Schema<'OfferInput'>>
          layout="vertical"
          initialValues={{ external_item_id: itemId }}
          onValuesChange={() => setDirty(true)}
          onFinish={(input) => {
            if (!ready) return
            void command.submit({
              ...input,
              offer_key_scope: input.offer_key_scope || null,
              external_offer_key: input.external_offer_key || null,
              variant_evidence: cleanEvidence(input.variant_evidence) ?? [],
            })
          }}
        >
          <EditorGuard dirty={dirty && !command.confirmed} pending={command.pending} uncertain={command.uncertain} />
          <ConfigProvider componentDisabled={command.locked}>
            <Form.Item label="Внешняя позиция" name="external_item_id" rules={requiredText}>
              <Select
                showSearch={{ optionFilterProp: 'label' }}
                options={items.map((item) => ({
                  value: item.external_item_id,
                  label: [item.source, item.key_scope, item.external_key].filter(Boolean).join(' · ')
                    + (item.external_key ? '' : ` · ${item.identity_evidence[0]?.reference ?? 'Без ключа'}`),
                }))}
              />
            </Form.Item>
            <Button disabled={command.locked || dirty || !ready} onClick={() => setItemMode(true)}>Новая внешняя позиция</Button>
            <Form.Item label="Продавец" name="seller_scope" rules={requiredText}><Input maxLength={idLength} /></Form.Item>
            <Form.Item label="Область ключа предложения" name="offer_key_scope" dependencies={['external_offer_key']}
              rules={[({ getFieldValue }) => ({
                required: !!getFieldValue('external_offer_key'), whitespace: true, message: 'Укажите область ключа',
              })]}>
              <Input maxLength={idLength} />
            </Form.Item>
            <Form.Item label="Ключ предложения" name="external_offer_key"><Input maxLength={idLength} /></Form.Item>
            <EvidenceFields name={['variant_evidence']} title="Свидетельства предложения" required />
          </ConfigProvider>
          {command.feedback}
          <Flex gap="small" wrap className="offer-actions">
            <Button type="primary" htmlType="submit" disabled={command.locked || !ready} loading={command.pending}>
              Сохранить предложение
            </Button>
            {isOfferId(offerId) && <Link to={`/offers/${offerId}`}>Открыть предложение</Link>}
            {command.result?.kind === 'error' && <Button onClick={command.reset}>Продолжить редактирование</Button>}
            {command.uncertain && (
              <Button loading={command.checking} onClick={() => void command.check(async (input) => {
                const result = await api.readOffers({ item_id: input.external_item_id })
                if (result.kind !== 'ok' || !input.external_offer_key || !input.offer_key_scope) return null
                return result.data.find((offer) => offer.external_offer_key === input.external_offer_key
                  && offer.offer_key_scope === input.offer_key_scope
                  && offer.seller_scope === input.seller_scope
                  && sameRecordedFacts(offer.variant_evidence, input.variant_evidence))?.offer_id ?? null
              })}>Проверить состояние записи</Button>
            )}
            <EndEditor dirty={dirty && !command.confirmed} pending={command.pending}
              uncertain={command.uncertain} end={close} refresh={refresh} />
          </Flex>
        </Form>
      )}
    </Card>
  )
}
