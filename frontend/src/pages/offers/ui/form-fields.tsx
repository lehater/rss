import type { AriaAttributes } from 'react'
import { Button, Card, Flex, Form, Input, Select, Space } from 'antd'
import { isDecimalText } from '@/shared/api'

export const requiredText = [{ required: true, whitespace: true, message: 'Заполните поле' }]
export const idLength = 128
export const textLength = 1024

const states = [
  { value: 'unknown', label: 'Неизвестно' },
  { value: 'known', label: 'Известно' },
  { value: 'absent', label: 'Отсутствует' },
  { value: 'not_applicable', label: 'Неприменимо' },
] as const

const keyTypes = {
  scope: [
    { value: 'exact', label: 'Конкретное значение' },
    { value: 'any', label: 'Любое значение' },
  ],
  discount: [
    { value: 'card', label: 'Карта' },
    { value: 'member', label: 'Участие в программе' },
    { value: 'coupon', label: 'Купон' },
  ],
} as const

type KeyKind = keyof typeof keyTypes
type KeyedValue = { kind: 'exact' | 'card' | 'member' | 'coupon'; key: string } | { kind: 'any' }
type KnownValue = string | boolean | KeyedValue
type Fact = { state: 'known'; value: KnownValue } | { state: 'unknown' | 'absent' | 'not_applicable' }
type Option = { value: string | boolean; label: string }

export function showFact(fact?: Fact) {
  if (fact?.state !== 'known') return states.find((state) => state.value === (fact?.state ?? 'unknown'))?.label
  if (typeof fact.value === 'boolean') return fact.value ? 'Да' : 'Нет'
  if (typeof fact.value === 'string') return fact.value
  const value = fact.value
  if (value.kind === 'any') return 'Любое значение'
  const discount = keyTypes.discount.find(({ value: kind }) => kind === value.kind)
  return discount ? `${discount.label} · ${value.key}` : value.key
}

function FactInput({ id, label, value, onChange, options, keyed, timestamp, ...accessibility }: AriaAttributes & {
  id?: string
  label: string
  value?: Fact
  onChange?: (fact: Fact) => void
  options?: Option[]
  keyed?: KeyKind
  timestamp?: boolean
}) {
  const known = value?.state === 'known' ? value.value : undefined
  return (
    <Flex vertical gap="small">
      <Select
        {...accessibility}
        virtual={false}
        id={id}
        aria-label={`${label}: состояние`}
        options={[...states]}
        value={value?.state ?? 'unknown'}
        onChange={(state: Fact['state']) => onChange?.(state === 'known'
          ? { state, value: keyed ? { kind: keyTypes[keyed][0].value, key: '' } : '' }
          : { state })}
      />
      {value?.state === 'known' && keyed && typeof known === 'object' && (
        <>
          <Select
            virtual={false}
            aria-label={`${label}: тип`}
            options={[...keyTypes[keyed]]}
            value={known.kind}
            onChange={(kind: KeyedValue['kind']) => onChange?.({
              state: 'known', value: kind === 'any' ? { kind } : { kind, key: '' },
            })}
          />
          {known.kind !== 'any' && (
            <Input aria-label={label} value={known.key} maxLength={idLength}
              onChange={(event) => onChange?.({ state: 'known', value: { kind: known.kind, key: event.target.value } })} />
          )}
        </>
      )}
      {value?.state === 'known' && !keyed && (options ? (
        <Select
          virtual={false}
          aria-label={label}
          value={typeof known === 'boolean' || (typeof known === 'string' && known !== '') ? known : undefined}
          options={options}
          placeholder="Выберите значение"
          onChange={(next: string | boolean) => onChange?.({ state: 'known', value: next })}
        />
      ) : (
        <Input
          aria-label={label}
          value={typeof known === 'string' ? known : ''}
          placeholder={timestamp ? '2026-01-03T11:00:00+00:00' : undefined}
          maxLength={textLength}
          onChange={(event) => onChange?.({ state: 'known', value: event.target.value })}
        />
      ))}
    </Flex>
  )
}

export function FactField({ label, name, decimal, options, keyed, timestamp }: {
  label: string
  name: string[]
  decimal?: boolean
  options?: Option[]
  keyed?: KeyKind
  timestamp?: boolean
}) {
  return (
    <Form.Item
      label={label}
      name={name}
      rules={[{
        validator: async (_, fact: Fact | undefined) => {
          if (fact?.state !== 'known') return
          const value = fact.value
          if (keyed && typeof value === 'object' && (value.kind === 'any' || value.key.trim())) return
          if (options?.some((option) => option.value === value)) return
          if (decimal && isDecimalText(value)) return
          if (timestamp && typeof value === 'string'
            && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})$/.test(value)
            && Number.isFinite(Date.parse(value))) return
          if (!keyed && !options && !decimal && !timestamp && typeof value === 'string' && value.trim()) return
          throw new Error(decimal ? 'Введите десятичное число с точкой' : timestamp
            ? 'Укажите время ISO 8601 с часовым поясом' : 'Укажите известное значение')
        },
      }]}
    >
      <FactInput label={label} options={options} keyed={keyed} timestamp={timestamp} />
    </Form.Item>
  )
}

export function EvidenceFields({ name, title, required = false }: {
  name: string[]
  title: string
  required?: boolean
}) {
  return (
    <Card title={title} size="small">
      <Form.List name={name} initialValue={required ? [{}] : undefined}>
        {(fields, { add, remove }) => (
          <>
            {fields.map((field, index) => {
              const suffix = index === 0 ? '' : ` ${index + 1}`
              return (
                <Space key={field.key} orientation="vertical" className="offer-stack">
                  <Form.Item
                    name={[field.name, 'source']}
                    label={`Источник свидетельства${suffix}`}
                    rules={requiredText}
                  >
                    <Input maxLength={textLength} />
                  </Form.Item>
                  <Form.Item
                    name={[field.name, 'reference']}
                    label={`Ссылка или описание свидетельства${suffix}`}
                    rules={requiredText}
                  >
                    <Input.TextArea rows={2} maxLength={textLength} />
                  </Form.Item>
                  <Form.Item name={[field.name, 'observed_at']} label={`Время свидетельства с поясом${suffix}`}>
                    <Input placeholder="2026-01-03T11:00:00Z" maxLength={40} />
                  </Form.Item>
                  {(!required || fields.length > 1) && (
                    <Button onClick={() => remove(field.name)}>Удалить свидетельство {index + 1}</Button>
                  )}
                </Space>
              )
            })}
            <Button onClick={() => add({})} disabled={fields.length >= 64}>Добавить свидетельство</Button>
          </>
        )}
      </Form.List>
    </Card>
  )
}
