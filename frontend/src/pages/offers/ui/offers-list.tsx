import { useState } from 'react'
import { Button, Empty, Flex, Input, Table, Typography } from 'antd'
import { Link, useLoaderData, useRevalidator } from 'react-router'
import { isCurrentSnapshot, useRevision } from '@/shared/api'
import type { Schema } from '@/shared/api'
import { ReadProblem } from './command'
import { isOfferId } from '../api/loaders'
import type { loadOffers } from '../api/loaders'
import { Registration } from './registration'
import './offers.css'

export function OffersList() {
  const result = useLoaderData<typeof loadOffers>()
  const revision = useRevision()
  const { state, revalidate } = useRevalidator()
  const [adding, setAdding] = useState(false)
  const [search, setSearch] = useState('')
  const snapshot = result.kind === 'ok' ? result : undefined
  const items = snapshot?.items ?? []
  const byId = new Map(items.map((item) => [item.external_item_id, item]))
  const ready = !!snapshot && isCurrentSnapshot(snapshot, revision)
  const searchTerm = search.trim().toLocaleLowerCase('ru')
  const rows = snapshot?.offers.filter((offer) =>
    [offer.seller_scope, offer.external_offer_key, byId.get(offer.external_item_id)?.source]
      .some((value) => value?.toLocaleLowerCase('ru').includes(searchTerm))) ?? []

  return (
    <Flex vertical gap="middle">
      <Typography.Title level={1} className="offer-heading">Внешние предложения</Typography.Title>
      <Flex gap="small" wrap>
        <Button type="primary" disabled={adding || !ready} onClick={() => setAdding(true)}>Добавить предложение</Button>
        <Button loading={state === 'loading'} onClick={() => void revalidate()}>Обновить</Button>
      </Flex>
      {!ready && <ReadProblem code={result.kind === 'error' ? result.code : 'outdated_revision'} loading={state === 'loading'} />}
      {adding && <Registration items={items} ready={ready} close={() => setAdding(false)} refresh={() => void revalidate()} />}
      {ready && (
        <>
          <Input
            allowClear
            aria-label="Фильтр по ключу, продавцу или источнику"
            placeholder="Ключ, продавец или источник"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
          <Table<Schema<'OfferRead'>>
            rowKey="offer_id"
            dataSource={rows}
            locale={{ emptyText: <Empty description={searchTerm ? 'Предложения не найдены' : 'Предложений пока нет'} /> }}
            columns={[
              {
                title: 'Предложение',
                dataIndex: 'external_offer_key',
                render: (key: string | null, offer) => isOfferId(offer.offer_id)
                  ? <Link to={`/offers/${offer.offer_id}`}>{key || `Предложение продавца ${offer.seller_scope}`}</Link>
                  : key || 'Предложение без ключа',
              },
              { title: 'Продавец', dataIndex: 'seller_scope', sorter: (a, b) => a.seller_scope.localeCompare(b.seller_scope) },
              { title: 'Источник', render: (_, offer) => byId.get(offer.external_item_id)?.source ?? 'Неизвестно' },
              { title: 'Внешняя позиция', render: (_, offer) => byId.get(offer.external_item_id)?.external_key ?? 'Без ключа' },
            ]}
          />
        </>
      )}
    </Flex>
  )
}
