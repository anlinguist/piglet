// A change Piglet proposed (piggy banks, a rule, a recategorization). The summary is written by the
// server from the validated change, never by the model. Anyone in the thread can decide,
// once; the card updates live for everyone. A change to how one person views the piggy banks
// (``forUserId``) is theirs alone: everyone else sees it, with a note and no buttons.
import { useState } from 'react'
import { Check, Sparkles, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import type { ProposalItem } from '@/hooks/useThread'
import { PiggyChange } from '@/components/log/PiggyChange'

export function ProposalCard({ item, who, onDecide }: {
  item: ProposalItem
  who: (userId: string | null | undefined) => string
  onDecide: (accept: boolean) => Promise<void>
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const decide = async (accept: boolean) => {
    setBusy(true); setError(null)
    try { await onDecide(accept) } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  const done = item.status !== 'pending'
  // Set aside when someone wrote again before deciding: quiet, not a "declined".
  const passed = item.status === 'declined' && item.result === 'superseded'
  const owner = item.forUserId ? who(item.forUserId) : null
  const notMine = owner != null && owner !== 'you'
  return (
    <div className="w-full rounded-xl border border-(--accent)/40 bg-(--bg-surface) p-3 shadow-sm">
      <div className="flex items-start gap-2">
        <Sparkles className="mt-0.5 size-4 shrink-0 text-(--accent)" />
        <div className="min-w-0 flex-1">
          <p className="text-[0.5882rem] font-semibold uppercase tracking-widest text-muted-foreground">Piglet suggests</p>
          {!item.details && (
            <p className="whitespace-pre-line font-(family-name:--font) text-sm font-medium leading-snug tracking-normal">{item.summary}</p>
          )}
        </div>
        {done && passed && (
          <span className="ml-auto inline-flex shrink-0 items-center rounded-full bg-(--bg-inset) px-2 py-0.5 text-[0.5882rem] font-semibold uppercase tracking-wider text-muted-foreground">Skipped</span>
        )}
        {done && !passed && (
          <span className={`ml-auto inline-flex shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-[0.5882rem] font-semibold uppercase tracking-wider ${
            item.status === 'accepted' ? 'bg-(--success-subtle) text-(--success)' : 'bg-(--danger-subtle) text-(--danger)'}`}>
            {item.status === 'accepted' ? <><Check className="size-3" /> Done</> : item.status === 'declined' ? <><X className="size-3" /> Declined</> : 'Failed'}
          </span>
        )}
      </div>
      {item.details && <div className="mt-2.5"><PiggyChange details={item.details} /></div>}
      {passed && (
        <p className={`mt-1.5 text-xs text-(--text-muted) ${item.details ? '' : 'pl-6'}`}>Skipped when {who(item.decidedBy)} wrote again</p>
      )}
      {done && !passed && item.decidedBy && (
        <p className={`mt-1.5 text-xs text-(--text-muted) ${item.details ? '' : 'pl-6'}`}>
          {item.status === 'accepted' ? 'Accepted' : item.status === 'declined' ? 'Declined' : 'Tried'} by {who(item.decidedBy)}
          {item.result ? ` · ${item.result}` : ''}
        </p>
      )}
      {!done && notMine && (
        <p className="mt-2 pl-6 text-xs text-(--text-muted)">
          For {owner === 'someone' ? 'someone else' : owner} to decide. It only changes how they see the piggy banks.
        </p>
      )}
      {!done && !notMine && (
        <div className="mt-3 flex gap-2">
          <Button variant="reject" className="flex-1" disabled={busy} onClick={() => void decide(false)}>Not now</Button>
          <Button variant="approve" className="flex-1" disabled={busy} onClick={() => void decide(true)}>Accept</Button>
        </div>
      )}
      {error && <p className="mt-2 text-xs text-(--danger)">{error}</p>}
    </div>
  )
}
