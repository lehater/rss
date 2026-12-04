import { Collapse, Descriptions, Flex, List, Typography } from 'antd'
import type { Schema } from '@/shared/api'
import { showFact } from './form-fields'

export function EvidenceList({ evidence }: { evidence?: Schema<'EvidenceReference'>[] | null }) {
  return (
    <List
      size="small"
      locale={{ emptyText: 'Свидетельства отсутствуют' }}
      dataSource={evidence ?? []}
      renderItem={(entry) => (
        <List.Item>
          <div>
            <Typography.Text strong>{entry.source}</Typography.Text> · {entry.reference}
            {entry.observed_at && <div>{entry.observed_at}</div>}
          </div>
        </List.Item>
      )}
    />
  )
}

export function ReportFacts({ report }: { report: Schema<'ObservationReport-Output'> }) {
  const { price_facts: prices, context, variant_properties: properties } = report
  return (
    <Flex vertical gap="small">
      <Descriptions
        size="small"
        column={{ xs: 1, md: 2, xl: 3 }}
        items={[
          { key: 'observed_at', label: 'Время наблюдения', children: showFact(report.observed_at) },
          { key: 'amount', label: 'Обычная цена', children: showFact(prices.ordinary?.amount) },
          { key: 'currency', label: 'Валюта', children: showFact(prices.currency) },
          { key: 'availability', label: 'Доступность', children: context.availability?.state === 'known'
            ? context.availability.value === 'available' ? 'В наличии' : 'Недоступно'
            : showFact(context.availability) },
          { key: 'mpn', label: 'Номер модели', children: showFact(properties?.mpn) },
          { key: 'delivery', label: 'Обязательная доставка', children: showFact(prices.mandatory_delivery) },
        ]}
      />
      <Collapse
        size="small"
        items={[
          {
            key: 'scope',
            label: 'Свойства и условия',
            children: (
              <Descriptions size="small" column={{ xs: 1, lg: 2 }}
                items={[
                  ['Производитель', showFact(properties?.manufacturer)],
                  ['Длина, мм', showFact(properties?.length_mm)],
                  ['Диаметр, мм', showFact(properties?.diameter_mm)],
                  ['Тип резьбы', showFact(properties?.thread_type)],
                  ['Материал', showFact(properties?.material)],
                  ['Покрытие', showFact(properties?.coating)],
                  ['Форма упаковки', showFact(properties?.package_form)],
                  ['Количество в упаковке', showFact(properties?.content_quantity)],
                  ['Единица товара', showFact(properties?.unit)],
                  ['Покупатель', showFact(context.scope.buyer_scope)],
                  ['Регион', showFact(context.scope.location_scope)],
                  ['Способ получения', showFact(context.scope.fulfillment_scope)],
                  ['Вариант предложения', showFact(context.scope.variant_scope)],
                  ['Розничное предложение', context.retail_kind?.state === 'known'
                    ? context.retail_kind.value === 'retail' ? 'Да' : 'Нет'
                    : showFact(context.retail_kind)],
                  ['База обычной цены', prices.ordinary?.basis?.state === 'known'
                    ? prices.ordinary.basis.value === 'whole_acquisition' ? 'За всё приобретение' : 'За товарную форму'
                    : showFact(prices.ordinary?.basis)],
                  ['Цена пропорциональна количеству форм', showFact(prices.ordinary?.linear_for_n)],
                  ['Условная цена', showFact(prices.conditional?.amount)],
                  ['Условие скидки', showFact(prices.discount_condition)],
                  ['Количество товара в одной форме', showFact(prices.q)],
                  ['Число товарных форм', showFact(prices.n)],
                  ['Общее количество товара', showFact(prices.Q)],
                  ['Единица приобретения', showFact(prices.unit)],
                ].map(([label, children]) => ({ key: label, label, children }))}
              />
            ),
          },
          {
            key: 'evidence',
            label: 'Свидетельства сообщения',
            children: (
              <EvidenceList evidence={[
                ...report.raw_evidence, ...(context.evidence ?? []), ...(context.scope.evidence ?? []),
                ...(prices.ordinary?.evidence ?? []), ...(prices.conditional?.evidence ?? []),
                ...(prices.quantity_evidence ?? []), ...(prices.delivery_evidence ?? []),
              ]} />
            ),
          },
        ]}
      />
    </Flex>
  )
}
