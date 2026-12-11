// Deleting a space (owners): what goes with it, then slide to delete. The server asks for Face ID
// (step_up) before it deletes anything, so the passkey sheet opens over this one.
import { useState } from 'react'
import { deleteSpace, StepUpCancelled, type Me } from '@/lib/api'
import { SlideToConfirm } from '@/components/ui/slide-to-confirm'
import { StackedSheet } from '@/components/ui/stacked-sheet'

export function DeleteSpaceSheet({ me, onClose, onDeleted }: { me: Me; onClose: () => void; onDeleted: () => void }) {
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [attempt, setAttempt] = useState(0)  // remounts the slider after a cancelled or failed try
  const go = async () => {
    setBusy(true); setError(null)
    try {
      await deleteSpace()
      onDeleted()
    } catch (e) {
      if (!(e instanceof StepUpCancelled)) setError((e as Error).message)
      setBusy(false); setAttempt((n) => n + 1)
    }
  }
  const others = me.members.length - 1
  const banks = [...new Set(me.connections.map((c) => c.institution_name))]
  return (
    <StackedSheet title={`Delete ${me.space.name}`} onClose={onClose} locked={busy}
      className="flex flex-col gap-4 p-5 pb-[max(20px,env(safe-area-inset-bottom))] text-[0.8824rem]">
      <p className="text-foreground">
        This can’t be undone.{others > 0 && ` It’s deleted for everyone in it, including the ${others === 1 ? 'other person' : `${others} other people`}.`}
      </p>
      <ul className="flex flex-col gap-1.5 rounded-xl bg-(--bg-inset) px-3 py-2.5 text-(--text-secondary)">
        {banks.length > 0 && <li>Its banks ({banks.join(', ')}) are disconnected and their data deleted.</li>}
        <li>Its conversations, piggy banks, automations and what Piglet remembers here are erased.</li>
      </ul>
      <SlideToConfirm key={attempt} label="Slide to delete" busyLabel="Deleting…" busy={busy} onConfirm={() => void go()} />
      {error && <p className="text-[0.7647rem] text-(--danger)">{error}</p>}
    </StackedSheet>
  )
}
