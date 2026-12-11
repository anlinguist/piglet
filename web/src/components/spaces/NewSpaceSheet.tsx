// Creating another space, from the switcher: a small sheet over it with the keyboard already up
// (mounted with flushSync inside the tap, so autoFocus opens it on iOS).
import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { StackedSheet } from '@/components/ui/stacked-sheet'
import { createSpace } from '@/lib/api'

export function NewSpaceSheet({ example, onClose, onCreated }: {
  /** e.g. "Sam's space", shown as a hint */
  example: string
  onClose: () => void
  onCreated: (spaceId: string) => void
}) {
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const create = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!name.trim() || busy) return
    setBusy(true); setError(null)
    try {
      onCreated((await createSpace(name.trim())).space_id)
    } catch (err) {
      setError((err as Error).message)
      setBusy(false)
    }
  }
  return (
    <StackedSheet title="New space" onClose={onClose} locked={busy} className="p-4 pb-[max(16px,env(safe-area-inset-bottom))]">
      <form className="flex items-center gap-2" onSubmit={(e) => void create(e)}>
        {/* autoComplete off and no "name" hint, or iOS offers to fill in a contact. */}
        <Input autoFocus className="h-10 text-base" placeholder="Name it" aria-label="Space name" maxLength={60}
          autoComplete="off" autoCorrect="off" enterKeyHint="done" data-1p-ignore
          value={name} onChange={(e) => setName(e.target.value)} />
        <Button type="submit" variant="approve" className="h-10" disabled={busy || !name.trim()}>
          {busy ? 'Creating…' : 'Create'}
        </Button>
      </form>
      {error && <p className="mt-2 px-1 text-[0.7647rem] text-(--danger)">{error}</p>}
      <p className="mt-2.5 px-1 text-[0.7647rem] text-muted-foreground">
        Like “{example}”, “Family” or a business. It gets its own banks, piggy banks and conversations, and you can rename it later.
      </p>
    </StackedSheet>
  )
}
