/**
 * Turn streams and live updates.
 *
 * A Piglet reply runs server-side as a "turn". Anyone who can read the thread can follow it:
 * ``attachTurn`` reads its NDJSON events from index ``from``. ``openLive`` is the per-user
 * Server-Sent Events channel for
 * everything else in the open space: new messages from other people, turns starting, log
 * entries, decisions.
 */
import { spacePath, type DisplayCard } from './api'

export type StreamEvent =
  | { type: 'text-delta'; text: string }
  | { type: 'tool-call-start'; toolCallId: string; toolName: string; params: Record<string, unknown> }
  | { type: 'tool-call-result'; toolCallId: string; toolName: string; result: unknown }
  | { type: 'tool-call-error'; toolCallId: string; toolName: string; error: string }
  | { type: 'proposal'; proposalId: string; summary: string; status: 'pending'; details?: import('./api').ProposalDetails; forUserId?: string | null }
  | { type: 'display'; toolCallId: string; card: DisplayCard }
  | { type: 'usage'; promptTokens: number; completionTokens: number; totalTokens: number }
  | { type: 'result'; response: TurnResult }

export type TurnResult =
  | { status: 'done'; messageId: string | null; message: string; steps: number }
  | { status: 'error'; messageId?: string | null; error: string; steps: number; disconnected?: boolean }

const STREAM_TIMEOUT_MS = 60_000 // the server heartbeats every 15s

function errorResult(error: string, disconnected = false): StreamEvent {
  return { type: 'result', response: { status: 'error', error, steps: 0, disconnected } }
}

async function* readNdjson(response: Response): AsyncGenerator<StreamEvent> {
  if (!response.body) { yield errorResult('No response body'); return }
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  try {
    while (true) {
      let timer: ReturnType<typeof setTimeout> | undefined
      const { done, value } = await Promise.race([
        reader.read(),
        new Promise<never>((_, reject) => {
          timer = setTimeout(() => reject(new Error('STREAM_DISCONNECTED')), STREAM_TIMEOUT_MS)
        }),
      ]).finally(() => clearTimeout(timer))
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const lines = buffer.split('\n')
      buffer = lines.pop() ?? ''
      for (const line of lines) {
        const trimmed = line.trim()
        if (!trimmed) continue // heartbeat
        try { yield JSON.parse(trimmed) as StreamEvent } catch { /* skip malformed line */ }
      }
    }
    if (buffer.trim()) {
      try { yield JSON.parse(buffer.trim()) as StreamEvent } catch { /* ignore */ }
    }
  } catch {
    await reader.cancel().catch(() => {})
    // Phones drop streams when the app is backgrounded; the turn keeps running server-side.
    yield errorResult('Connection lost', true)
  } finally {
    reader.releaseLock()
  }
}

/** Follow a running (or recently finished) turn from event index ``from``. */
export async function* attachTurn(turnId: string, from: number, signal?: AbortSignal): AsyncGenerator<StreamEvent> {
  let response: Response
  try {
    response = await fetch(`/app${spacePath()}/turns/${encodeURIComponent(turnId)}/events?from=${from}`,
      { credentials: 'same-origin', signal })
  } catch {
    yield errorResult('Connection lost', true)
    return
  }
  if (response.status === 404) return // finished and expired: the saved message has it
  if (!response.ok) { yield errorResult(`HTTP ${response.status}`); return }
  yield* readNdjson(response)
}

export type LiveEvent =
  | { type: 'message'; threadId: string; message: import('./api').Message }
  | { type: 'turn-started'; threadId: string; turnId: string }
  | { type: 'turn-finished'; threadId: string; turnId: string; messageId: string | null }
  | { type: 'log'; entry: import('./api').LogEntry }
  | { type: 'thread-deleted'; threadId: string }
  | { type: 'budget' }  // a purchase was sorted into a piggy bank, or a bank synced
  | { type: 'space' }  // someone joined, left or changed role, or the space was renamed
  | { type: 'proposal'; threadId: string; proposal: { id: string; status: import('./api').ProposalStatus; decided_by: string | null } }

/** Subscribe to live updates. Reconnects on its own (EventSource does); returns a closer. */
export function openLive(onEvent: (e: LiveEvent) => void, onReconnect?: () => void): () => void {
  let es: EventSource | null = null
  let closed = false
  let wasOpen = false
  const connect = () => {
    if (closed) return
    es = new EventSource(`/app${spacePath()}/events`, { withCredentials: true })
    es.onopen = () => { if (wasOpen) onReconnect?.(); wasOpen = true }
    es.onmessage = (m) => { try { onEvent(JSON.parse(m.data) as LiveEvent) } catch { /* ignore */ } }
    es.onerror = () => {
      // Closed by the server or the network: EventSource retries unless readyState is CLOSED.
      if (es && es.readyState === EventSource.CLOSED) { es = null; setTimeout(connect, 3000) }
    }
  }
  connect()
  return () => { closed = true; es?.close() }
}
