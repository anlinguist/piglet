// Deleting your account: what happens in each space, then slide to delete. The server still asks
// for Face ID (step_up) before it deletes anything, so the passkey sheet opens over this one.
import { useEffect, useState } from 'react'
import { TriangleAlert } from 'lucide-react'
import { accountDeletionPlan, deleteAccount, StepUpCancelled, type DeletionStep } from '@/lib/api'
import { SlideToConfirm } from '@/components/ui/slide-to-confirm'
import { StackedSheet } from '@/components/ui/stacked-sheet'

export function DeleteAccountSheet({ onClose, onDeleted }: { onClose: () => void; onDeleted: () => void }) {
  const [plan, setPlan] = useState<DeletionStep[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [attempt, setAttempt] = useState(0)  // remounts the slider after a cancelled or failed try
  useEffect(() => { accountDeletionPlan().then((r) => setPlan(r.spaces), (e: Error) => setError(e.message)) }, [])

  const blocked = plan?.filter((s) => s.action === 'blocked').map((s) => s.name) ?? []
  const go = async () => {
    setBusy(true); setError(null)
    try {
      await deleteAccount()
      onDeleted()
    } catch (e) {
      if (!(e instanceof StepUpCancelled)) setError((e as Error).message)
      setBusy(false); setAttempt((n) => n + 1)
    }
  }

  return (
    <StackedSheet title="Delete your account" onClose={onClose} locked={busy}
      className="flex flex-col gap-4 p-5 pb-[max(20px,env(safe-area-inset-bottom))] text-[0.8824rem]">
      {!plan && !error && <p className="text-muted-foreground">Loading…</p>}
      {plan && blocked.length > 0 && (
        <p className="flex gap-2.5 rounded-xl bg-(--danger-subtle) p-3 text-(--danger)">
          <TriangleAlert className="mt-0.5 size-4 shrink-0" />
          <span>You’re the only owner of {blocked.join(', ')}, and other people are in it. Make someone else an
            owner (or delete the space) first, then come back.</span>
        </p>
      )}
      {plan && !blocked.length && (
        <>
          <p className="text-foreground">This can’t be undone. Here’s what happens to {plan.length === 1 ? 'your space' : 'each of your spaces'}:</p>
          <ul className="flex flex-col gap-2">
            {plan.map((s) => (
              <li key={s.id} className="rounded-xl bg-(--bg-inset) px-3 py-2.5">
                <span className="font-medium text-foreground">{s.name}</span>
                <span className="block text-(--text-secondary)">
                  {s.action === 'delete' ? 'You’re the only one in it, so it’s deleted too, with everything in it.'
                    : `You leave it; the others keep it.${s.banks.length ? ` Your banks there (${s.banks.join(', ')}) are disconnected and their data deleted.` : ''}`}
                </span>
              </li>
            ))}
          </ul>
          <p className="text-(--text-secondary)">Your private conversations, memories, passkeys and profile are
            deleted. Messages you wrote in shared conversations stay, from “Former member”.</p>
          <SlideToConfirm key={attempt} label="Slide to delete" busyLabel="Deleting…" busy={busy} onConfirm={() => void go()} />
        </>
      )}
      {error && <p className="text-[0.7647rem] text-(--danger)">{error}</p>}
    </StackedSheet>
  )
}
