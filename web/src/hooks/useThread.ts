/**
 * useThread: one conversation's items, live.
 *
 * Text
 * deltas append to the open Piglet message, a tool call closes it so cards land in order.
 * Differences for a shared space thread:
 *   - Anyone's message can start a Piglet turn, so turns are discovered from the send
 *     response *or* a live ``turn-started`` event, and followed by id.
 *   - Other people's messages arrive as live ``message`` events.
 *   - When a turn finishes, the saved messages replace the streamed items (one source of truth).
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  cancelTurn, decideProposal, getMessages, jumpIn, postMessage,
  type Attachment, type DisplayCard, type Message, type ProposalDetails, type ProposalStatus, type Thread,
} from '@/lib/api'
import { attachTurn, type LiveEvent, type StreamEvent } from '@/lib/stream'

export type ChatMessage = {
  kind: 'message'; id: string; role: 'user' | 'piglet'; authorUserId: string | null
  text: string; ts?: number; error?: boolean; pending?: boolean
  /** files sent with it (people's messages only) */
  attachments?: Attachment[]
}
const fileIds = (m: { attachments?: Attachment[] }) => (m.attachments ?? []).map((a) => a.id).join(',')
export type ToolCall = {
  kind: 'tool'; id: string; toolName: string; params: Record<string, unknown>
  status: 'executing' | 'done' | 'error'; result?: unknown; error?: string
}
export type ProposalItem = {
  kind: 'proposal'; id: string; summary: string; status: ProposalStatus; decidedBy?: string | null; result?: string | null
  details?: ProposalDetails
  /** only this person can decide it (a view change); everyone else sees it without buttons */
  forUserId?: string | null
}
export type DisplayItem = { kind: 'display'; id: string; card: DisplayCard }
export type ChatItem = ChatMessage | ToolCall | ProposalItem | DisplayItem
export type Status = 'loading' | 'idle' | 'streaming'

let seq = 0
const uid = (p: string) => `${p}-${Date.now().toString(36)}-${(seq++).toString(36)}`

export function messagesToItems(messages: Message[]): ChatItem[] {
  const items: ChatItem[] = []
  for (const m of messages) {
    if (m.authorKind === 'user') {
      items.push({ kind: 'message', id: m.id, role: 'user', authorUserId: m.authorUserId, text: m.text, ts: m.createdAt,
        attachments: m.attachments?.length ? m.attachments : undefined })
      continue
    }
    if (!m.parts.length && m.text) {
      items.push({ kind: 'message', id: m.id, role: 'piglet', authorUserId: null, text: m.text, ts: m.createdAt })
      continue
    }
    m.parts.forEach((p, i) => {
      if (p.type === 'text') {
        items.push({ kind: 'message', id: `${m.id}-${i}`, role: 'piglet', authorUserId: null, text: p.text, ts: m.createdAt })
      } else if (p.type === 'tool_call') {
        items.push({ kind: 'tool', id: p.toolCallId, toolName: p.toolName, params: p.params ?? {},
          status: p.error ? 'error' : 'done', result: p.result, error: p.error })
      } else if (p.type === 'proposal') {
        items.push({ kind: 'proposal', id: p.proposalId, summary: p.summary, status: p.status,
          decidedBy: p.decidedBy, result: p.result, details: p.details, forUserId: p.forUserId })
      } else if (p.type === 'display') {
        items.push({ kind: 'display', id: p.toolCallId, card: p.card })
      }
    })
  }
  return items
}

export function useThread(threadId: string | null) {
  const [thread, setThread] = useState<Thread | null>(null)
  const [saved, setSaved] = useState<ChatItem[]>([])
  const [live, setLive] = useState<ChatItem[]>([])
  const [status, setStatus] = useState<Status>('loading')
  const [error, setError] = useState<string | null>(null)
  const turn = useRef<{ id: string; seen: number } | null>(null)
  const following = useRef(false)
  const openMsg = useRef<string | null>(null)
  const current = useRef(threadId)
  current.current = threadId

  const load = useCallback(async () => {
    if (!threadId) return null
    try {
      const page = await getMessages(threadId)
      if (current.current !== threadId) return null
      setThread(page.thread)
      setSaved(messagesToItems(page.messages))
      setError(null)
      return page.thread
    } catch (e) {
      setError((e as Error).message)
      return null
    }
  }, [threadId])

  const apply = useCallback((e: StreamEvent) => {
    switch (e.type) {
      case 'text-delta': {
        const id = openMsg.current
        if (id) {
          setLive((prev) => prev.map((it) => (it.id === id && it.kind === 'message' ? { ...it, text: it.text + e.text } : it)))
        } else {
          const nid = uid('a')
          openMsg.current = nid
          setLive((prev) => [...prev, { kind: 'message', id: nid, role: 'piglet', authorUserId: null, text: e.text }])
        }
        break
      }
      case 'tool-call-start':
        openMsg.current = null
        setLive((prev) => [...prev, { kind: 'tool', id: e.toolCallId, toolName: e.toolName, params: e.params ?? {}, status: 'executing' }])
        break
      case 'tool-call-result':
        setLive((prev) => prev.map((it) => (it.id === e.toolCallId && it.kind === 'tool' ? { ...it, status: 'done', result: e.result } : it)))
        break
      case 'tool-call-error':
        setLive((prev) => prev.map((it) => (it.id === e.toolCallId && it.kind === 'tool' ? { ...it, status: 'error', error: e.error } : it)))
        break
      case 'proposal':
        openMsg.current = null
        setLive((prev) => [...prev, { kind: 'proposal', id: e.proposalId, summary: e.summary, status: 'pending', details: e.details, forUserId: e.forUserId }])
        break
      case 'display':
        // The card replaces its tool row (same id), like the saved message does.
        openMsg.current = null
        setLive((prev) => {
          const card: DisplayItem = { kind: 'display', id: e.toolCallId, card: e.card }
          return prev.some((it) => it.id === e.toolCallId)
            ? prev.map((it) => (it.id === e.toolCallId ? card : it)) : [...prev, card]
        })
        break
      case 'result':
        openMsg.current = null
        if (e.response.status === 'error' && !e.response.disconnected) {
          setLive((prev) => [...prev, { kind: 'message', id: uid('e'), role: 'piglet', authorUserId: null,
            text: e.response.status === 'error' ? e.response.error : '', error: true }])
        }
        break
      default:
        break
    }
  }, [])

  /** Follow a turn to the end (re-attaching if the phone drops the stream), then reload. */
  const follow = useCallback(async (turnId: string) => {
    if (following.current && turn.current?.id === turnId) return
    turn.current = { id: turnId, seen: 0 }
    following.current = true
    openMsg.current = null
    setLive((prev) => prev.filter((it) => it.kind === 'message' && it.role === 'user'))
    setStatus('streaming')
    let hadError = false
    try {
      for (let attempt = 0; attempt < 4; attempt++) {
        let dropped = false
        for await (const e of attachTurn(turnId, turn.current.seen)) {
          if (e.type === 'result' && e.response.status === 'error' && e.response.disconnected) { dropped = true; break }
          turn.current.seen += 1
          if (e.type === 'result' && e.response.status === 'error') hadError = true
          apply(e)
        }
        if (!dropped) break
        if (document.visibilityState !== 'visible') return // re-attach when the app comes back
        await new Promise((r) => setTimeout(r, 1500 * (attempt + 1)))
      }
    } finally {
      following.current = false
    }
    turn.current = null
    await load()
    if (!hadError) setLive([])
    else setLive((prev) => prev.filter((it) => it.kind === 'message' && it.error))
    setStatus('idle')
  }, [apply, load])

  useEffect(() => {
    if (!threadId) return
    setSaved([]); setLive([]); setThread(null); setStatus('loading')
    turn.current = null; openMsg.current = null
    void (async () => {
      const t = await load()
      setStatus('idle')
      if (t?.activeTurnId) void follow(t.activeTurnId)
    })()
  }, [threadId]) // eslint-disable-line react-hooks/exhaustive-deps

  // Back from the background: re-attach to a reply still running, or catch up on messages.
  useEffect(() => {
    const onVisible = () => {
      if (document.visibilityState !== 'visible' || following.current) return
      if (turn.current) void follow(turn.current.id)
      else void load()
    }
    document.addEventListener('visibilitychange', onVisible)
    return () => document.removeEventListener('visibilitychange', onVisible)
  }, [follow, load])

  const onLive = useCallback((e: LiveEvent) => {
    if (!threadId || !('threadId' in e) || e.threadId !== threadId) return
    if (e.type === 'turn-started') void follow(e.turnId)
    else if (e.type === 'message' && !following.current) {
      // Someone else's message, or ours arriving before postMessage returns (then it replaces
      // the pending copy). Piglet's land via turn-finished.
      setSaved((prev) => {
        if (prev.some((it) => it.id === e.message.id)) return prev
        const [msg] = messagesToItems([e.message])
        const text = msg?.kind === 'message' ? msg.text : null
        const files = msg?.kind === 'message' ? fileIds(msg) : ''
        const mine = prev.findIndex((it) => it.kind === 'message' && it.pending && it.text === text && fileIds(it) === files)
        return mine >= 0 ? prev.map((it, i) => i === mine ? msg! : it) : [...prev, msg!]
      })
    } else if (e.type === 'proposal') {
      setSaved((prev) => prev.map((it) => it.kind === 'proposal' && it.id === e.proposal.id
        ? { ...it, status: e.proposal.status, decidedBy: e.proposal.decided_by } : it))
    }
  }, [threadId, follow])

  const send = useCallback(async (text: string, opts: { jumpIn?: boolean } = {}, files: Attachment[] = []) => {
    const body = text.trim()
    if ((!body && !files.length) || !threadId) return null
    const local: ChatMessage = { kind: 'message', id: uid('u'), role: 'user', authorUserId: null, text: body, pending: true,
      attachments: files.length ? files : undefined }
    setSaved((prev) => [...prev, local])
    try {
      const r = await postMessage(threadId, body, opts.jumpIn, files.map((f) => f.id))
      const saved = messagesToItems([r.message])[0]!
      // The live event may have already swapped it in; keep one copy either way.
      setSaved((prev) => prev.some((it) => it.id === saved.id)
        ? prev.filter((it) => it.id !== local.id)
        : prev.map((it) => it.id === local.id ? saved : it))
      if (r.reply.turnId) void follow(r.reply.turnId)
      return r.reply
    } catch (e) {
      setSaved((prev) => prev.map((it) => it.id === local.id ? { ...local, pending: false, error: true } : it))
      setError((e as Error).message)
      return null
    }
  }, [threadId, follow])

  const askPiglet = useCallback(async () => {
    if (!threadId) return
    const r = await jumpIn(threadId)
    if (r.reply.turnId) void follow(r.reply.turnId)
  }, [threadId, follow])

  const stop = useCallback(async () => {
    if (turn.current) await cancelTurn(turn.current.id).catch(() => {})
  }, [])

  const decide = useCallback(async (proposalId: string, accept: boolean) => {
    const r = await decideProposal(proposalId, accept)
    const update = (it: ChatItem) => it.kind === 'proposal' && it.id === proposalId ? { ...it, status: r.proposal.status } : it
    setSaved((prev) => prev.map(update))
    setLive((prev) => prev.map(update))
  }, [])

  // Stable between renders: Home scrolls to the bottom when this changes, so a new array on
  // every render (opening a menu, a toast, typing) would yank the feed down.
  const items = useMemo(() => [...saved, ...live], [saved, live])
  return { thread, items, status, error, send, stop, decide, askPiglet, onLive, reload: load, follow }
}
