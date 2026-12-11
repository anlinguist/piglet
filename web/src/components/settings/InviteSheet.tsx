// Inviting someone to the space: a small sheet over Settings with the keyboard already up. The
// caller mounts it with flushSync inside the tap, so autoFocus lands within the gesture and iOS
// opens the keyboard.
import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { StackedSheet } from '@/components/ui/stacked-sheet'
import { invite } from '@/lib/api'

export function InviteSheet({ space, sharedCount, onClose, onInvited }: {
  space: string
  /** accounts you share here, which the person will see */
  sharedCount: number
  onClose: () => void
  onInvited: (email: string, emailed: boolean) => void
}) {
  const [email, setEmail] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const send = async (e: React.FormEvent) => {
    e.preventDefault()
    const to = email.trim()
    if (!to || busy) return
    setBusy(true); setError(null)
    try {
      const { emailed } = await invite(to)
      onInvited(to, emailed)
    } catch (err) {
      setError((err as Error).message)
      setBusy(false)
    }
  }
  return (
    <StackedSheet title={`Invite to ${space}`} onClose={onClose} locked={busy} className="p-4 pb-[max(16px,env(safe-area-inset-bottom))]">
      <form className="flex items-center gap-2" onSubmit={(e) => void send(e)}>
        <Input autoFocus className="h-10 text-base" type="email" inputMode="email" autoComplete="email"
          autoCapitalize="none" enterKeyHint="send" placeholder="Their email" aria-label="Email"
          value={email} onChange={(e) => setEmail(e.target.value)} />
        <Button type="submit" variant="approve" className="h-10" disabled={busy || !email.trim()}>
          {busy ? 'Inviting…' : 'Invite'}
        </Button>
      </form>
      {error && <p className="mt-2 px-1 text-[0.7647rem] text-(--danger)">{error}</p>}
      {sharedCount > 0 && (
        <p className="mt-2.5 px-1 text-[0.7647rem] text-muted-foreground">
          They’ll see the {sharedCount} account{sharedCount === 1 ? '' : 's'} you share here.
        </p>
      )}
    </StackedSheet>
  )
}
