import { expect, it, vi } from 'vitest'
import { UnifiedTurnClient } from '@/features/chat/transport/UnifiedTurnClient'
import type { ServerEvent } from '@/contracts/generated/turn-protocol'

const fixture = vi.hoisted(() => ({ receive: (_event: ServerEvent) => {}, send: vi.fn() }))
vi.mock('@/features/chat/transport/TurnRuntimeClient', () => ({
  TurnRuntimeClient: class {
    constructor(options: { onEvent: (event: ServerEvent) => void }) { fixture.receive = options.onEvent }
    send = fixture.send
  },
}))

it('sends the browser time zone on a direct start or regenerate and preserves a replay snapshot', () => {
  const client = new UnifiedTurnClient(() => {})
  const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone
  client.send({ type: 'start_turn', content: 'hello' })
  expect(fixture.send).toHaveBeenLastCalledWith(expect.objectContaining({ timezone }))
  client.send({ type: 'regenerate', session_id: 'chat' })
  expect(fixture.send).toHaveBeenLastCalledWith(expect.objectContaining({ overrides: { timezone } }))
  client.send({ type: 'regenerate', session_id: 'chat', overrides: { replay_snapshot: true } })
  expect(fixture.send).toHaveBeenLastCalledWith(expect.objectContaining({ overrides: { replay_snapshot: true } }))
})

it('surfaces a rejected start as a terminal error instead of leaving the composer streaming', () => {
  const onEvent = vi.fn()
  new UnifiedTurnClient(onEvent)
  fixture.receive({ type: 'protocol_error', protocol_version: '2.0', error_code: 'start_turn_rejected', message: 'The conversation workspace changed. Reload the conversation.', retryable: true, session_id: 'chat', turn_id: '' })
  expect(onEvent).toHaveBeenCalledWith(expect.objectContaining({
    type: 'error', content: 'The conversation workspace changed. Reload the conversation.', session_id: 'chat',
    metadata: expect.objectContaining({ turn_terminal: true, status: 'failed', reason: 'start_turn_rejected' }),
  }))
})

it('surfaces a replay failure without declaring the backend turn finished', () => {
  const onEvent = vi.fn()
  new UnifiedTurnClient(onEvent)
  fixture.receive({ type: 'protocol_error', protocol_version: '2.0', error_code: 'subscription_failed', message: 'Retry subscription', retryable: true, session_id: 'chat', turn_id: 'turn' })
  expect(onEvent).toHaveBeenCalledWith(expect.objectContaining({ type: 'error', metadata: expect.objectContaining({ turn_terminal: false }) }))
})

it.each([
  'invalid_command',
  'invalid_json',
  'unsupported_protocol_version',
  'unknown_message_type',
])('treats a command-level %s as non-terminal for a live turn', (errorCode) => {
  const onEvent = vi.fn()
  new UnifiedTurnClient(onEvent)
  fixture.receive({
    type: 'protocol_error',
    protocol_version: '2.0',
    error_code: errorCode,
    message: 'Command was not understood',
    retryable: false,
    session_id: 'chat',
    turn_id: 'turn',
  })
  expect(onEvent).toHaveBeenCalledWith(
    expect.objectContaining({
      type: 'error',
      metadata: expect.objectContaining({
        reason: errorCode,
        turn_terminal: false,
      }),
    }),
  )
  expect(onEvent.mock.calls[0][0].metadata.status).toBeUndefined()
})
