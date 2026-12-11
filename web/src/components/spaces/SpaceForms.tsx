// Pieces shared by first-run setup and the space switcher: invites waiting for you (join or
// decline) and the "new space" form.
import { useState } from 'react'
import { Mail, Plus } from 'lucide-react'
import { Group, Icon, Row } from '@/components/settings/Grouped'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { alertError, acceptInvite, createSpace, declineInvite, type InviteForMe } from '@/lib/api'

export function InviteList({ invites, onJoined, onDeclined }: {
  invites: InviteForMe[]; onJoined: (spaceId: string) => void; onDeclined: () => void
}) {
  const [busy, setBusy] = useState<string | null>(null)
  if (invites.length === 0) return null
  const act = async (id: string, fn: () => Promise<void>) => {
    setBusy(id)
    try { await fn() } catch (e) { alertError(e) } finally { setBusy(null) }
  }
  return (
    <Group label="Invitations">
      {invites.map((i) => (
        <Row key={i.id} icon={<Icon><Mail /></Icon>} title={i.space_name}
          subtitle={`${i.invited_by} invited you`}
          trailing={
            <span className="flex shrink-0 gap-1.5">
              <Button variant="ghost" disabled={busy === i.id}
                onClick={() => void act(i.id, async () => { await declineInvite(i.id); onDeclined() })}>Decline</Button>
              <Button variant="approve" disabled={busy === i.id}
                onClick={() => void act(i.id, async () => onJoined((await acceptInvite(i.id)).space_id))}>Join</Button>
            </span>
          } />
      ))}
    </Group>
  )
}

export function NewSpaceForm({ suggested, onCreated, label = 'New space', footer }: {
  suggested: string; onCreated: (spaceId: string) => void; label?: string; footer?: React.ReactNode
}) {
  const [name, setName] = useState(suggested)
  const [busy, setBusy] = useState(false)
  return (
    <Group label={label} footer={footer}>
      <form className="flex items-center gap-2 px-4 py-3" onSubmit={(e) => {
        e.preventDefault()
        if (!name.trim()) return
        setBusy(true)
        createSpace(name.trim()).then((r) => onCreated(r.space_id), (err) => window.alert((err as Error).message))
          .finally(() => setBusy(false))
      }}>
        <Plus className="size-4 shrink-0 text-(--accent)" />
        <Input className="h-9 text-base" placeholder="Name it (you can change it later)" value={name} maxLength={60}
          onChange={(e) => setName(e.target.value)} aria-label="Space name" autoComplete="off" data-1p-ignore />
        <Button type="submit" variant="approve" disabled={busy || !name.trim()}>Create</Button>
      </form>
    </Group>
  )
}

export const suggestedName = (user: { given_name: string; display_name: string }) =>
  `${user.given_name || user.display_name.split(' ')[0] || 'My'}'s space`
