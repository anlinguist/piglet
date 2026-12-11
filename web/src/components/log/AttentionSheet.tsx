// What home's attention line opens when something needs you: each thing, with its actions right
// there. A proposal is its conversation's own card (the server's summary, Accept / Not now), a
// "Which piggy bank?" is the purchase and its pigs, and a bank of yours that needs you has
// Reconnect (the same Link update flow as Settings). Home owns the data, so the line's count and
// this list are the same items; one that's handled stays a moment to show it went through, folds
// away, and the sheet closes after the last.
import { useEffect, useId, useRef, useState } from 'react'
import { AlertTriangle, ChevronRight, Lock, MessageCircle, PiggyBank, Users, X } from 'lucide-react'
import { useSheetDrag } from '@/hooks/useSheetDrag'
import { alertError, decideProposal, reconnected, reconnectToken, type AttentionProposal, type Connection,
  type LogEntry, type PiggyBankRow, type ProposalStatus, type SortOption, type ToSort } from '@/lib/api'
import { runLink } from '@/lib/plaid'
import { fmtMoney } from '@/lib/money'
import { ToSortCard } from './SortSheet'
import { Button } from '@/components/ui/button'
import { Collapse } from '@/components/ui/collapse'
import { SheetBody } from '@/components/ui/sheet-body'
import { ProposalCard } from '@/components/chat/ProposalCard'
import { SortButtons, type SortAnswer } from './SortButtons'
import { FindInGmail } from './FindInGmail'

/** A "Which piggy bank?" log entry's question (proactive.py writes it). */
export type SortQuestion = {
  transaction_id: string; options: SortOption[]; suggested: string | null
  merchant?: string; amount_minor?: number; date?: string
}
export type AttentionItem =
  | { key: string; kind: 'reconnect'; connection: Connection }
  | { key: string; kind: 'proposal'; item: AttentionProposal }
  | { key: string; kind: 'sort'; entry: LogEntry; sort: SortQuestion }
  /** a purchase waiting to be sorted that no "Which piggy bank?" in view asks about (its question
   *  is further back in the log, or none was posted): sorted right here, like a question */
  | { key: string; kind: 'purchase'; purchase: ToSort }

const LINGER_MS = 700  // a handled item shows its outcome this long before folding away
const FOLD_MS = 260    // Collapse's duration, plus a frame

export function attentionTitle(n: number) {
  return n === 0 ? 'All done' : `${n} ${n === 1 ? 'thing needs' : 'things need'} you`
}

export function AttentionSheet({ items, spaceId, pigs, currency, who, onDecided, onSorted, onReconnected,
  onOpenThread, onPurchaseSorted, onToast, onStale, onClose, onDismissed, closing }: {
  /** what needs you now; an item leaving this list folds away */
  items: AttentionItem[]
  spaceId: string
  pigs: Record<string, PiggyBankRow>
  currency: string
  who: (userId: string | null | undefined) => string
  onDecided: (proposalId: string, accepted: boolean) => void
  onSorted: (entryId: string, answer: SortAnswer) => void
  onReconnected: () => void
  onOpenThread: (threadId: string) => void
  /** a purchase was sorted here: the piggy banks (and what's left to sort) should refresh */
  onPurchaseSorted: () => void
  onToast: (msg: string) => void
  /** deciding failed (someone else may have already): fetch the list again */
  onStale: () => void
  onClose: () => void; onDismissed: () => void; closing: boolean
}) {
  const drag = useSheetDrag(onDismissed)
  const titleId = useId()
  // What's drawn: the current items, plus ones just handled while they show it and fold away.
  const [shown, setShown] = useState(items)
  const [folding, setFolding] = useState<Set<string>>(new Set())
  const [decided, setDecided] = useState<Record<string, ProposalStatus>>({})
  useEffect(() => {
    setShown((prev) => {
      const fresh = new Map(items.map((i) => [i.key, i]))
      return [...prev.map((i) => fresh.get(i.key) ?? i), ...items.filter((i) => !prev.some((p) => p.key === i.key))]
    })
  }, [items])
  const itemsRef = useRef(items)
  itemsRef.current = items
  const current = new Set(items.map((i) => i.key))
  const leaving = new Set(shown.filter((i) => !current.has(i.key)).map((i) => i.key))
  const leavingKey = [...leaving].sort().join(' ')
  // Leaving: linger, fold, then drop (each once). The sheet closes once nothing is left to show.
  const timers = useRef(new Map<string, ReturnType<typeof setTimeout>>())
  useEffect(() => {
    for (const k of leaving) {
      if (timers.current.has(k)) continue
      timers.current.set(k, setTimeout(() => {
        setFolding((f) => new Set(f).add(k))
        timers.current.set(k, setTimeout(() => {
          timers.current.delete(k)
          setFolding((f) => { const n = new Set(f); n.delete(k); return n })
          // back in the list meanwhile (a refetch raced the change): it stays
          setShown((s) => s.filter((i) => i.key !== k || itemsRef.current.some((x) => x.key === k)))
        }, FOLD_MS))
      }, LINGER_MS))
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [leavingKey])
  useEffect(() => () => timers.current.forEach(clearTimeout), [])
  const emptied = useRef(false)
  useEffect(() => {
    if (shown.length === 0 && !emptied.current) { emptied.current = true; onClose() }
  }, [shown.length, onClose])

  // Focus moves into the sheet and back to the attention line when it closes; Escape closes it.
  useEffect(() => {
    const before = document.activeElement as HTMLElement | null
    drag.ref.current?.focus({ preventScroll: true })
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', esc)
    return () => {
      window.removeEventListener('keydown', esc)
      if (before?.isConnected) before.focus({ preventScroll: true })
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const [busy, setBusy] = useState<string | null>(null)
  const reconnect = async (c: Connection) => {
    setBusy(c.id)
    try {
      const { link_token } = await reconnectToken(c.id)
      const res = await runLink(link_token, { context: { spaceId, connectionId: c.id } })
      if (!res) return
      await reconnected(c.id)
      onToast(`${c.institution_name} reconnected`)
      onReconnected()
    } catch (e) { alertError(e) } finally { setBusy(null) }
  }

  return (
    <div className={`modal-overlay ${closing ? 'modal-overlay--exit' : ''}`} onClick={onClose}>
      <div {...drag} className={`modal outline-none ${closing ? 'modal--exit' : ''}`} onClick={(e) => e.stopPropagation()}
        role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={-1}>
        <div className="sheet-handle" />
        <div className="modal-header">
          <h2 id={titleId} className="modal-title" aria-live="polite">{attentionTitle(items.length)}</h2>
          <button className="modal-close" aria-label="Close" onClick={onClose}><X className="size-4" /></button>
        </div>
        <SheetBody bodyClassName="settings" className="p-4 pb-[max(16px,env(safe-area-inset-bottom))]">
          <ul className="flex flex-col">
            {shown.map((it) => (
              <li key={it.key}>
                <Collapse open={!folding.has(it.key)}>
                  {/* handled (here or by someone else): showing how, no longer for acting on */}
                  <div className="pb-4" inert={leaving.has(it.key)}>
                    {it.kind === 'reconnect' && (
                      <Reconnect c={it.connection} busy={busy === it.connection.id} done={leaving.has(it.key)}
                        disabled={busy !== null} onReconnect={() => void reconnect(it.connection)} />
                    )}
                    {it.kind === 'proposal' && (
                      <Proposal p={it.item} status={decided[it.item.proposal.proposalId]} who={who}
                        onOpen={() => onOpenThread(it.item.threadId)}
                        onDecide={async (ok) => {
                          const r = await decideProposal(it.item.proposal.proposalId, ok).catch((e) => { onStale(); throw e })
                          setDecided((d) => ({ ...d, [it.item.proposal.proposalId]: r.proposal.status }))
                          onDecided(it.item.proposal.proposalId, ok)
                        }} />
                    )}
                    {it.kind === 'purchase' && (
                      <section aria-label={`Which piggy bank was ${it.purchase.merchant}?`}>
                        <Label icon={PiggyBank}>Which piggy bank?</Label>
                        <ToSortCard p={it.purchase} pigs={pigs} onSorted={onPurchaseSorted} />
                      </section>
                    )}
                    {it.kind === 'sort' && (
                      <Sort entry={it.entry} sort={it.sort} pigs={pigs} currency={currency}
                        onSorted={(a) => onSorted(it.entry.id, a)} />
                    )}
                  </div>
                </Collapse>
              </li>
            ))}
          </ul>
        </SheetBody>
      </div>
    </div>
  )
}

function Label({ icon: Icon, children }: { icon: typeof PiggyBank; children: React.ReactNode }) {
  return (
    <p className="mb-1.5 flex items-center gap-1.5 px-1 text-[0.6471rem] font-semibold uppercase tracking-wider text-muted-foreground">
      <Icon className="size-3 shrink-0" aria-hidden />{children}
    </p>
  )
}

function Proposal({ p, status, who, onOpen, onDecide }: {
  p: AttentionProposal; status?: ProposalStatus
  who: (userId: string | null | undefined) => string
  onOpen: () => void; onDecide: (accept: boolean) => Promise<void>
}) {
  const title = p.threadTitle || 'New conversation'
  return (
    <section aria-label={`Piglet's suggestion in ${title}`}>
      <div className="mb-1.5 flex items-center gap-2 px-1">
        <span className="flex min-w-0 flex-1 items-center gap-1.5 text-[0.7059rem] text-muted-foreground">
          <MessageCircle className="size-3 shrink-0" aria-hidden />
          <span className="truncate">In <span className="text-foreground">{title}</span></span>
          {p.shared ? <Users className="size-2.5 shrink-0" aria-label="Shared" /> : <Lock className="size-2.5 shrink-0" aria-label="Just you" />}
        </span>
        <button onClick={onOpen}
          className="flex shrink-0 items-center gap-0.5 rounded-full px-1.5 py-0.5 text-[0.7059rem] text-(--accent) focus-visible:outline-2 focus-visible:outline-(--accent)">
          Open conversation<ChevronRight className="size-3.5" aria-hidden />
        </button>
      </div>
      {/* The thread's own card: the server-written summary (or its server-built details). */}
      <ProposalCard item={{ kind: 'proposal', id: p.proposal.proposalId, summary: p.proposal.summary,
        status: status ?? p.proposal.status, decidedBy: p.proposal.decidedBy, result: p.proposal.result,
        details: p.proposal.details, forUserId: p.proposal.forUserId }} who={who} onDecide={onDecide} />
    </section>
  )
}

function Sort({ entry, sort, pigs, currency, onSorted }: {
  entry: LogEntry; sort: SortQuestion; pigs: Record<string, PiggyBankRow>; currency: string
  onSorted: (a: SortAnswer) => void
}) {
  const amount = sort.amount_minor
  const day = sort.date ? new Date(`${sort.date}T12:00:00`).toLocaleDateString([], { month: 'short', day: 'numeric' }) : null
  return (
    <section aria-label="Which piggy bank?">
      <Label icon={PiggyBank}>Which piggy bank?</Label>
      <div className="rounded-xl border border-border bg-(--bg-surface) px-4 py-3 shadow-sm">
        <div className="mb-2 flex items-baseline justify-between gap-3">
          <span className="min-w-0">
            <span className="block truncate text-[0.8824rem]">{sort.merchant ?? 'A purchase'}</span>
            {day && <span className="block text-[0.7059rem] text-muted-foreground">{day}{amount != null && amount > 0 ? ' · Refund' : ''}</span>}
          </span>
          {amount != null && (
            <span className="shrink-0 text-[0.8824rem] font-semibold tabular-nums">{fmtMoney(Math.abs(amount), currency)}</span>
          )}
        </div>
        {sort.merchant && amount != null && sort.date && (
          <div className="-mt-1 mb-2"><FindInGmail merchant={sort.merchant} amountMinor={amount} date={sort.date} /></div>
        )}
        <SortButtons key={entry.id} txnId={sort.transaction_id} options={sort.options} suggested={sort.suggested}
          pigs={pigs} currency={currency} onSorted={onSorted} />
      </div>
    </section>
  )
}

function Reconnect({ c, busy, done, disabled, onReconnect }: {
  c: Connection; busy: boolean; done: boolean; disabled: boolean; onReconnect: () => void
}) {
  const why = c.status === 'reauth_required' ? 'Needs you to sign in again' : c.status_detail || 'Connection problem'
  return (
    <section aria-label={`${c.institution_name} needs reconnecting`}>
      <Label icon={AlertTriangle}>Bank needs you</Label>
      <div className="flex items-center gap-3 rounded-xl border border-(--warning)/30 bg-(--warning-subtle) px-4 py-3">
        <span className="min-w-0 flex-1">
          <span className="block truncate text-[0.8824rem] text-foreground">{c.institution_name}</span>
          <span className="block text-[0.7059rem] text-(--warning)">{done ? 'Reconnected' : why}</span>
        </span>
        {!done && (
          <Button variant="approve" className="shrink-0" loading={busy} disabled={disabled} onClick={onReconnect}>Reconnect</Button>
        )}
      </div>
    </section>
  )
}
