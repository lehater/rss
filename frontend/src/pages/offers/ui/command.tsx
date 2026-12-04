import { useEffect, useRef, useState } from 'react'
import { Alert, Button, Flex, Modal } from 'antd'
import { useBlocker, useBeforeUnload } from 'react-router'
import { invalidateReads } from '@/shared/api'
import type { WriteResult } from '@/shared/api'

const rejection: Record<string, string> = {
  identity_report_required: 'Для этой записи уже есть другие свидетельства. Проверьте зарегистрированную запись и её основания.',
  event_subject_mismatch: 'Выбранное событие принадлежит другому предложению.',
  resolution_scope_conflict: 'Основание исправления изменилось. Проверьте действующее решение по событию.',
  report_event_mismatch: 'Сообщение относится к другому событию.',
  invalid_request: 'API отклонил структуру записи. Проверьте введённые поля.',
  record_not_found: 'Запись недоступна. Обновите данные и проверьте выбранное предложение.',
  inconsistent_revision: 'Данные изменились во время чтения. Обновите данные.',
  outdated_revision: 'Повторите чтение. Если экземпляр RSS был заменён, завершите редактирование и откройте страницу заново.',
}

export function ReadProblem({ code, loading }: { code: string; loading: boolean }) {
  if (loading) return <div role="status">Обновление данных…</div>
  return (
    <Alert
      showIcon
      type="warning"
      title="Не удалось обновить данные"
      description={rejection[code] ?? 'Повторите чтение. Действия, зависящие от этих данных, приостановлены.'}
      action={<small>{code}</small>}
    />
  )
}

type Outcome = 'new' | 'repeated' | 'updated' | 'conflict'
type WriteData = { outcome: Outcome; issues?: string[] }

const outcomeLabels: Record<Outcome, string> = {
  new: 'Запись сохранена',
  repeated: 'Повтор: сохранённое сообщение уже есть',
  updated: 'Дополнение сохранено',
  conflict: 'Сообщение сохранено с конфликтом',
}

type Operation<Payload, Data> =
  | { kind: 'idle' }
  | { kind: 'pending'; payload: Payload }
  | { kind: 'finished'; payload: Payload; result: WriteResult<Data> }
  | { kind: 'located'; id: string }

export function useOfferCommand<Payload, Data extends WriteData>(
  write: (payload: Payload) => Promise<WriteResult<Data>>,
  refresh: () => void,
) {
  const [operation, setOperation] = useState<Operation<Payload, Data>>({ kind: 'idle' })
  const operationRef = useRef(operation)
  const active = useRef(false)
  const checkingRef = useRef(false)
  useEffect(() => {
    active.current = true
    return () => { active.current = false }
  }, [])
  const [checking, setChecking] = useState(false)
  const [notLocated, setNotLocated] = useState(false)

  function setCurrent(next: Operation<Payload, Data>) {
    operationRef.current = next
    setOperation(next)
  }

  function currentOperation() {
    return operationRef.current
  }

  async function submit(draft: Payload) {
    if (currentOperation().kind !== 'idle') return
    const pending = { kind: 'pending', payload: structuredClone(draft) } as const
    setCurrent(pending)
    const result = await write(pending.payload)
    if (!active.current || currentOperation() !== pending) return
    setCurrent({ kind: 'finished', payload: pending.payload, result })
    if (result.kind === 'ok' || result.kind === 'stale') refresh()
  }

  async function check(read: (payload: Payload) => Promise<string | null>) {
    const current = operationRef.current
    if (current.kind !== 'finished' || current.result.kind !== 'uncertain' || checkingRef.current) return
    checkingRef.current = true
    setChecking(true)
    setNotLocated(false)
    try {
      const id = await read(current.payload)
      if (!active.current || currentOperation() !== current) return
      if (id) setCurrent({ kind: 'located', id })
      else setNotLocated(true)
      refresh()
    } finally {
      checkingRef.current = false
      if (active.current) setChecking(false)
    }
  }

  const result = operation.kind === 'finished' ? operation.result : undefined
  return {
    result,
    locatedId: operation.kind === 'located' ? operation.id : undefined,
    pending: operation.kind === 'pending',
    uncertain: result?.kind === 'uncertain',
    checking,
    locked: operation.kind !== 'idle',
    confirmed: result?.kind === 'ok' || operation.kind === 'located',
    submit,
    check,
    reset: () => {
      if (operationRef.current.kind === 'finished' && operationRef.current.result.kind !== 'uncertain') {
        setCurrent({ kind: 'idle' })
      }
    },
    feedback: (
      <Flex vertical gap="small">
        {operation.kind === 'pending' && <Alert type="info" showIcon title="Команда выполняется" />}
        {operation.kind === 'located' && (
          <Alert type="info" showIcon title="Проверка обнаружила соответствующую запись"
            description="Текущее состояние подтверждено чтением. Ответ исходной команды недоступен." />
        )}
        {result?.kind === 'ok' && (
          <Alert
            type={result.data.outcome === 'conflict' ? 'warning' : 'success'}
            showIcon
            title={outcomeLabels[result.data.outcome]}
            description={result.data.issues?.join(', ') || undefined}
          />
        )}
        {result?.kind === 'stale' && (
          <Alert type="warning" showIcon title="Данные изменились"
            description="Черновик сохранён. Перед исправлением перечитайте и заново подтвердите основания." />
        )}
        {result?.kind === 'error' && (
          <Alert type="error" showIcon title="Запись отклонена"
            description={rejection[result.code] ?? 'Проверьте выбранную операцию и её входные данные.'}
            action={<small>{result.code}</small>} />
        )}
        {result?.kind === 'uncertain' && (
          <Alert type="warning" showIcon title="Исход записи неизвестен"
            description={notLocated
              ? 'Чтение не подтвердило запись. Команда могла ещё не завершиться.'
              : 'Проверьте сохранённое состояние перед следующим действием.'}
            action={<small>{result.code}</small>} />
        )}
      </Flex>
    ),
  }
}

export function EditorGuard({ dirty, pending, uncertain }: {
  dirty: boolean
  pending: boolean
  uncertain: boolean
}) {
  const blocker = useBlocker(({ currentLocation, nextLocation }) =>
    (dirty || pending || uncertain) && currentLocation.pathname !== nextLocation.pathname)
  useBeforeUnload((event) => {
    if (dirty || pending || uncertain) {
      event.preventDefault()
      event.returnValue = ''
    }
  })
  return (
    <Modal
      open={blocker.state === 'blocked'}
      title={pending ? 'Команда выполняется' : uncertain ? 'Исход записи неизвестен' : 'Завершить редактирование?'}
      onCancel={() => blocker.reset?.()}
      footer={
        <Flex justify="end" gap="small">
          <Button autoFocus onClick={() => blocker.reset?.()}>Остаться</Button>
          {!pending && (
            <Button danger onClick={() => {
              if (uncertain) invalidateReads()
              blocker.proceed?.()
            }}>
              {uncertain ? 'Выйти с неизвестным результатом' : dirty ? 'Отказаться от черновика' : 'Перейти'}
            </Button>
          )}
        </Flex>
      }
    >
      {pending
        ? 'Дождитесь ответа или возможности проверить сохранённое состояние.'
        : uncertain
          ? 'Выход не отменяет команду. При следующем открытии проверьте состояние записи.'
          : dirty ? 'При выходе введённые данные будут удалены.' : 'Команда завершена.'}
    </Modal>
  )
}

export function EndEditor({ dirty, pending, uncertain, end, refresh }: {
  dirty: boolean
  pending: boolean
  uncertain: boolean
  end: () => void
  refresh: () => void
}) {
  const [prompt, setPrompt] = useState(false)
  const confirmLabel = uncertain ? 'Выйти с неизвестным результатом' : dirty ? 'Отказаться от черновика' : 'Перейти'
  return (
    <>
      <Button disabled={pending} onClick={() => dirty || uncertain ? setPrompt(true) : end()}>
        Закрыть форму
      </Button>
      <Modal
        open={prompt}
        title={uncertain ? 'Исход записи неизвестен' : 'Закрыть форму?'}
        okText={confirmLabel}
        cancelText="Остаться"
        onCancel={() => setPrompt(false)}
        onOk={() => {
          if (uncertain) {
            invalidateReads()
            refresh()
          }
          end()
        }}
      >
        {uncertain
          ? 'Выход не отменяет команду. Проверьте состояние записи при следующем открытии.'
          : 'При закрытии формы черновик будет удалён.'}
      </Modal>
    </>
  )
}
