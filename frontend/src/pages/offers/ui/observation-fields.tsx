import { Card, Col, Collapse, Flex, Row } from 'antd'
import { EvidenceFields, FactField } from './form-fields'

const properties = [
  ['manufacturer', 'Производитель'], ['mpn', 'Номер модели'],
  ['length_mm', 'Длина, мм', true], ['diameter_mm', 'Диаметр, мм', true],
  ['thread_type', 'Тип резьбы'], ['material', 'Материал'], ['coating', 'Покрытие'],
  ['content_quantity', 'Количество в упаковке', true], ['unit', 'Единица товара'],
  ['package_form', 'Форма упаковки'],
] as const

const availability = [{ value: 'available', label: 'В наличии' }, { value: 'unavailable', label: 'Недоступно' }]
const retail = [{ value: 'retail', label: 'Розничное' }, { value: 'non_retail', label: 'Нерозничное' }]
const basis = [
  { value: 'whole_acquisition', label: 'За всё приобретение' },
  { value: 'per_trade_item', label: 'За товарную форму' },
]
const yesNo = [{ value: true, label: 'Да' }, { value: false, label: 'Нет' }]

export function ObservationFields() {
  const price = ['report', 'price_facts']
  const context = ['report', 'context']
  return (
    <>
      <FactField label="Время наблюдения" name={['report', 'observed_at']} timestamp />
      <EvidenceFields name={['report', 'raw_evidence']} title="Свидетельства наблюдения" required />
      <Collapse
        defaultActiveKey={['properties', 'context', 'prices']}
        items={[
          {
            key: 'properties',
            label: 'Свойства товара и упаковки',
            children: (
              <Row gutter={[16, 0]}>
                {properties.map(([name, label, decimal]) => (
                  <Col span={8} key={name}>
                    <FactField name={['report', 'variant_properties', name]} label={label} decimal={decimal} />
                  </Col>
                ))}
              </Row>
            ),
          },
          {
            key: 'context',
            label: 'Условия приобретения',
            children: (
              <>
                <Row gutter={[16, 0]}>
                  <Col span={12}><FactField name={[...context, 'retail_kind']} label="Вид продажи" options={retail} /></Col>
                  <Col span={12}><FactField name={[...context, 'availability']} label="Доступность" options={availability} /></Col>
                  <Col span={12}><FactField name={[...context, 'scope', 'buyer_scope']} label="Покупатель" keyed="scope" /></Col>
                  <Col span={12}><FactField name={[...context, 'scope', 'location_scope']} label="Регион" keyed="scope" /></Col>
                  <Col span={12}><FactField name={[...context, 'scope', 'fulfillment_scope']} label="Способ получения" keyed="scope" /></Col>
                  <Col span={12}><FactField name={[...context, 'scope', 'variant_scope']} label="Вариант предложения" keyed="scope" /></Col>
                </Row>
                <EvidenceFields name={[...context, 'scope', 'evidence']} title="Основания области приобретения" />
                <EvidenceFields name={[...context, 'evidence']} title="Свидетельства об условиях" />
              </>
            ),
          },
          {
            key: 'prices',
            label: 'Цена и количество',
            children: (
              <>
                <Row gutter={[16, 0]}>
                  <Col span={8}><FactField name={[...price, 'currency']} label="Валюта" /></Col>
                  <Col span={8}><FactField name={[...price, 'ordinary', 'amount']} label="Обычная цена" decimal /></Col>
                  <Col span={8}><FactField name={[...price, 'ordinary', 'basis']} label="База обычной цены" options={basis} /></Col>
                  <Col span={8}><FactField name={[...price, 'ordinary', 'linear_for_n']} label="Цена пропорциональна количеству форм" options={yesNo} /></Col>
                  <Col span={8}><FactField name={[...price, 'mandatory_delivery']} label="Обязательная доставка" decimal /></Col>
                  <Col span={8}><FactField name={[...price, 'unit']} label="Единица приобретения" /></Col>
                  <Col span={8}><FactField name={[...price, 'q']} label="Количество товара в одной форме" decimal /></Col>
                  <Col span={8}><FactField name={[...price, 'n']} label="Число товарных форм" decimal /></Col>
                  <Col span={8}><FactField name={[...price, 'Q']} label="Общее количество товара" decimal /></Col>
                </Row>
                <Flex vertical gap="middle">
                  <Card size="small" title="Условная цена и скидка">
                    <Row gutter={[16, 0]}>
                      <Col span={8}><FactField name={[...price, 'conditional', 'amount']} label="Условная цена" decimal /></Col>
                      <Col span={8}><FactField name={[...price, 'conditional', 'basis']} label="База условной цены" options={basis} /></Col>
                      <Col span={8}><FactField name={[...price, 'conditional', 'linear_for_n']} label="Условная цена пропорциональна количеству форм" options={yesNo} /></Col>
                      <Col span={12}><FactField name={[...price, 'discount_condition']} label="Условие скидки" keyed="discount" /></Col>
                    </Row>
                    <EvidenceFields name={[...price, 'conditional', 'evidence']} title="Свидетельства условной цены" />
                  </Card>
                  <EvidenceFields name={[...price, 'ordinary', 'evidence']} title="Свидетельства обычной цены" />
                  <EvidenceFields name={[...price, 'quantity_evidence']} title="Свидетельства о количестве" />
                  <EvidenceFields name={[...price, 'delivery_evidence']} title="Свидетельства доставки" />
                </Flex>
              </>
            ),
          },
        ]}
      />
    </>
  )
}
