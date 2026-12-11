// Space log items: Piglet's summaries and alerts, notes about accepted changes, and a
// card for each conversation (with who's in it).
import { useState } from 'react'
import { BellRing, Check, ChevronDown, Lock, NotebookPen, PiggyBank, Repeat, Sparkles, Users } from 'lucide-react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import type { DisplayCard as Card, LogEntry, PiggyBankRow, ProposalDetails, SortOption, Thread } from '@/lib/api'
import { PiggyChange } from './PiggyChange'
import { DisplayCard } from '@/components/chat/DisplayCard'
import { MARKDOWN_COMPONENTS } from '@/components/chat/MessageBubble'
import { FindInGmail } from './FindInGmail'
import { SortButtons, type SortAnswer } from './SortButtons'
import { fmtMoney, relTime } from '@/lib/money'
import { cn } from '@/lib/utils'
import { Collapse } from '@/components/ui/collapse'

const REMARK = [remarkGfm]
const ALERT_TITLES: Record<string, string> = {
  budget_threshold: 'Piggy bank', sort_purchase: 'Which piggy bank?', large_txn: 'Large charge', reconnect: 'Bank needs you', recurring_change: 'Recurring charge',
}

/** "Today", "Yesterday", "Mon, Oct 13" (with the year when it isn't this one), between days in the log. */
export function DayDivider({ unix }: { unix: number }) {
  const d = new Date(unix * 1000)
  const days = Math.round((new Date().setHours(0, 0, 0, 0) - new Date(d).setHours(0, 0, 0, 0)) / 86_400_000)
  const label = days === 0 ? 'Today' : days === 1 ? 'Yesterday'
    : d.toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric', ...(d.getFullYear() !== new Date().getFullYear() && { year: 'numeric' }) })
  return (
    <div className="flex items-center gap-3 pt-1 font-(family-name:--font) text-[0.6471rem] font-semibold tracking-normal text-muted-foreground">
      <span className="h-px flex-1 bg-border" />{label}<span className="h-px flex-1 bg-border" />
    </div>
  )
}

/** The time an entry was written; the day is the divider above it (Home). */
const timeOf = (unix: number) => new Date(unix * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })

/** The small label above an entry: kind, "only you", and the time. */
function Meta({ title, entry }: { title: string; entry: LogEntry }) {
  return (
    <div className="flex items-center gap-1.5 font-(family-name:--font) text-[0.6471rem] tracking-normal">
      <span className="font-semibold uppercase tracking-wide text-(--accent)">{title}</span>
      {!entry.shared && (
        <span className="inline-flex items-center gap-0.5 text-muted-foreground"><Lock className="size-3" />only you</span>
      )}
      <span className="text-muted-foreground">· {timeOf(entry.createdAt)}</span>
    </div>
  )
}

/** Every entry: an icon, then its label and content. No box unless it holds something to act on. */
function Shell({ icon: Icon, entry, pressProps, onTap, children }: {
  icon: typeof BellRing; entry: LogEntry; pressProps?: React.HTMLAttributes<HTMLDivElement>
  /** tapping the entry (not a button or link in it), e.g. to ask about it */
  onTap?: () => void
  children: React.ReactNode
}) {
  const tap = onTap && ((e: React.MouseEvent) => {
    // Buttons and links inside do their own thing; a long-press opened the menu instead.
    if ((e.target as HTMLElement).closest('button, a') || document.documentElement.classList.contains('msg-menu-open')) return
    onTap()
  })
  return (
    <div data-entry-id={entry.id} {...pressProps} onClick={tap}
      className={cn('msg-press flex gap-2.5', onTap && 'cursor-pointer')}>
      <span className="mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-lg bg-(--accent-subtle) text-(--accent)">
        <Icon className="size-3.5" />
      </span>
      <div className="min-w-0 flex-1">{children}</div>
    </div>
  )
}

/** "Alex set up 5 piggy banks": an accepted change in one line (tap it for the card). */
function changeLine(card: ProposalDetails, by: string): string {
  if (card.kind === 'piggy_move') {
    return `${by} moved ${fmtMoney(card.amount_minor, card.currency, { whole: card.amount_minor % 100 === 0 })} from ${card.from} to ${card.to}`
  }
  if (card.kind === 'remove_piggy_bank') return `${by} removed ${card.name}`
  if (card.kind === 'adjustments') {
    const n = card.items.length
    return n === 1 ? `${by} accepted a change to ${card.items[0]!.name}` : `${by} accepted ${n} changes to goals`
  }
  const n = card.items.length
  if (card.items.every((i) => i.new)) return n === 1 ? `${by} added ${card.items[0]!.name}` : `${by} set up ${n} piggy banks`
  return n === 1 ? `${by} changed ${card.items[0]!.name}` : `${by} changed ${n} piggy banks`
}

export function PigletEntry({ entry, onAsk, onRecap, pressProps, pigs }: {
  entry: LogEntry; onAsk: () => void; pressProps?: React.HTMLAttributes<HTMLDivElement>
  /** a monthly recap entry: open the full-screen recap for this month */
  onRecap?: (month: string) => void
  /** this month's piggy banks, so "Which piggy bank?" can draw its options as pigs */
  pigs?: Record<string, PiggyBankRow>
}) {
  const [open, setOpen] = useState(false)
  // An accepted piggy bank change: one line, and the same card as its proposal when tapped.
  const card = entry.kind === 'piglet_note' ? entry.payload?.card as ProposalDetails | undefined : undefined
  // "Which piggy bank?": buttons to sort the purchase, or who sorted it where.
  const sort = entry.label === 'sort_purchase' ? entry.payload?.sort as {
    transaction_id: string; options: SortOption[]; suggested: string | null; answer?: SortAnswer
    merchant?: string; amount_minor?: number; date?: string; canceled?: boolean } | undefined : undefined
  const recapMonth = entry.label === 'monthly_recap' ? entry.payload?.recap as string | undefined : undefined
  const kind = entry.kind === 'alert' ? { icon: BellRing, title: ALERT_TITLES[entry.label ?? ''] ?? 'Heads up' }
    : recapMonth ? { icon: PiggyBank, title: 'Monthly recap' }
    : entry.label === 'automation' ? { icon: Repeat, title: String(entry.payload?.title ?? 'Automation') }
    : entry.kind === 'summary' ? { icon: Sparkles, title: entry.label === 'weekly' ? 'Weekly summary' : 'Summary' }
    : card ? { icon: PiggyBank, title: card.kind === 'adjustments' ? 'Goals' : 'Piggy banks' }
    : { icon: NotebookPen, title: 'Note' }

  if (card) {
    return (
      <Shell icon={kind.icon} entry={entry} pressProps={pressProps}>
        <Meta title={kind.title} entry={entry} />
        <button className="chat-text mt-0.5 flex w-full items-center gap-1 text-left text-[0.9412rem] text-foreground"
          aria-expanded={open} onClick={() => setOpen((v) => !v)}>
          <span className="min-w-0 flex-1">{changeLine(card, String(entry.payload?.accepted_by ?? 'Someone'))}</span>
          <ChevronDown className={cn('size-4 shrink-0 text-muted-foreground transition-transform duration-250', open && 'rotate-180')} />
        </button>
        <Collapse open={open}>
          <div className="mt-2 rounded-xl border border-border bg-background p-3"><PiggyChange details={card} hideOrderNote /></div>
        </Collapse>
      </Shell>
    )
  }

  // A welcome (the demo's, or joining a space by invite: who's here, what's shared, its piggy
  // banks): the whole note, open, as Markdown.
  if (entry.label === 'demo_welcome' || entry.label === 'welcome') {
    return (
      <Shell icon={Sparkles} entry={entry} pressProps={pressProps}>
        <Meta title="Welcome" entry={entry} />
        <div className="chat-text mt-1.5 rounded-xl border border-(--accent)/25 bg-(--accent-subtle) px-3.5 py-2.5 text-[0.8824rem] leading-[1.45]">
          <div className="prose prose-sm text-[1em]! max-w-none text-foreground prose-p:my-1 prose-strong:text-foreground prose-ul:my-1 prose-ul:pl-[1.2em] prose-li:my-0.5">
            <Markdown remarkPlugins={REMARK} components={MARKDOWN_COMPONENTS}>{entry.text}</Markdown>
          </div>
        </div>
      </Shell>
    )
  }

  // Any other note ("Alex accepted: …" without a card, or an older one): its first line, and the
  // rest as a list when tapped. Older notes used "•" lines, which Markdown would run together.
  if (entry.kind === 'piglet_note') {
    const [head = '', ...more] = entry.text.split('\n')
    const rest = more.join('\n').trim().replace(/^[•·]\s*/gm, '- ')
    return (
      <Shell icon={kind.icon} entry={entry} pressProps={pressProps}>
        <Meta title={kind.title} entry={entry} />
        <button className="chat-text mt-0.5 flex w-full items-center gap-1 text-left text-[0.9412rem] text-foreground"
          aria-expanded={open} disabled={!rest} onClick={() => setOpen((v) => !v)}>
          <span className="min-w-0 flex-1">{head.replace(/:\s*$/, '')}</span>
          {rest && <ChevronDown className={cn('size-4 shrink-0 text-muted-foreground transition-transform duration-250', open && 'rotate-180')} />}
        </button>
        {rest && (
          <Collapse open={open}>
            <div className="chat-text prose prose-sm mt-1 max-w-none text-[0.8824rem] text-(--text-secondary) prose-ul:my-1 prose-ul:pl-[1.2em] prose-li:my-0.5">
              <Markdown remarkPlugins={REMARK} components={MARKDOWN_COMPONENTS}>{rest}</Markdown>
            </div>
          </Collapse>
        )}
      </Shell>
    )
  }

  // Sorted already: one quiet line.
  if (sort?.answer) {
    const what = sort.merchant && sort.amount_minor != null
      ? `${fmtMoney(Math.abs(sort.amount_minor), 'USD')} at ${sort.merchant}` : 'A purchase'
    return (
      <Shell icon={Check} entry={entry} pressProps={pressProps}>
        <Meta title="Sorted" entry={entry} />
        <p className="chat-text mt-0.5 text-[0.9412rem] text-foreground">
          {what} <span className="text-muted-foreground">→</span> {sort.answer.name}
          {sort.answer.by && <span className="text-muted-foreground"> · {sort.answer.by}</span>}
        </p>
      </Shell>
    )
  }

  const displays = (entry.parts ?? []).filter((p): p is Extract<typeof p, { type: 'display' }> => p.type === 'display')
  const asking = !!sort && !sort.canceled  // waiting for someone to pick a piggy bank: a box with the buttons
  return (
    <Shell icon={kind.icon} entry={entry} pressProps={pressProps}
      onTap={asking ? undefined : recapMonth && onRecap ? () => onRecap(recapMonth) : onAsk}>
      <Meta title={kind.title} entry={entry} />
      <div className={cn('chat-text mt-0.5 text-[0.9412rem] leading-[1.45]',
        asking && 'mt-1.5 rounded-xl border border-border bg-background px-3.5 py-2.5 shadow-sm')}>
        <div className="prose prose-sm text-[1em]! max-w-none text-foreground prose-p:my-1 prose-strong:text-foreground">
          <Markdown remarkPlugins={REMARK} components={MARKDOWN_COMPONENTS}>{entry.text}</Markdown>
        </div>
        {sort?.canceled && (
          <p className="mt-1 text-[0.7647rem] text-muted-foreground">Canceled before it posted, so there’s nothing to sort.</p>
        )}
        {asking && (
          <div className="mt-2">
            {sort.merchant && sort.amount_minor != null && sort.date && (
              <div className="mb-2"><FindInGmail merchant={sort.merchant} amountMinor={sort.amount_minor} date={sort.date} /></div>
            )}
            <SortButtons key="open" txnId={sort.transaction_id} options={sort.options} suggested={sort.suggested} pigs={pigs} />
          </div>
        )}
      </div>
      {/* Tables and charts a summary showed (server-built, like in a conversation). */}
      {displays.map((p) => (
        <div key={p.toolCallId} className="mt-2 [&>div]:max-w-full"><DisplayCard card={p.card as Card} /></div>
      ))}
      {recapMonth && onRecap && (
        <span className="mt-1.5 inline-flex items-center gap-1 rounded-full border border-(--accent)/40 bg-(--accent-subtle) px-2.5 py-1 font-(family-name:--font) text-[0.6471rem] tracking-normal text-(--accent)">
          <PiggyBank className="size-3" /> See the recap
        </span>
      )}
    </Shell>
  )
}

export function ThreadCard({ thread, starter, onOpen, pressProps }: {
  thread: Thread | undefined; starter: string; onOpen: () => void
  /** long-press / right-click for the peek */
  pressProps?: React.HTMLAttributes<HTMLDivElement>
}) {
  const title = thread ? thread.title || 'New conversation' : 'Archived conversation'
  // A div, not a button: iOS only selects text (the long-press haptic) outside buttons.
  return (
    <div role="button" tabIndex={0} aria-disabled={!thread} data-thread-id={thread?.id}
      onClick={() => { if (thread) onOpen() }}
      onKeyDown={(e) => { if (thread && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); onOpen() } }}
      {...(thread ? pressProps : {})}
      className="msg-press flex w-full cursor-pointer items-center gap-2.5 rounded-xl border border-border bg-(--bg-surface) px-3 py-2 text-left transition-colors hover:bg-(--bg-inset) aria-disabled:opacity-50">
      {thread && !thread.shared ? <Lock className="size-4 shrink-0 text-(--accent)" /> : <Users className="size-4 shrink-0 text-(--accent)" />}
      <span className="min-w-0 flex-1">
        <span className="block font-(family-name:--font) text-[0.6471rem] font-semibold uppercase tracking-wide text-(--accent)">
          {thread && !thread.shared ? 'Private conversation' : 'Conversation'} · {starter}
        </span>
        <span className="chat-text block truncate text-[0.8824rem] text-foreground">{title}</span>
      </span>
      {thread && (thread.pendingProposals ?? 0) > 0 ? (
        <span className="shrink-0 rounded-full bg-(--accent-subtle) px-2 py-0.5 font-(family-name:--font) text-[0.6471rem] font-semibold tracking-normal text-(--accent)">
          {thread.pendingProposals === 1 ? '1 to decide' : `${thread.pendingProposals} to decide`}
        </span>
      ) : thread && <span className="shrink-0 font-(family-name:--font) text-[0.6471rem] tracking-normal text-muted-foreground">{relTime(thread.updatedAt)}</span>}
    </div>
  )
}
