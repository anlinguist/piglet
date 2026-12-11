// The space switcher, opened from the header: every space you're in, invitations waiting
// for you, the demo (or "Try the demo"), and "New space" for people who can make one. Each space
// is separate: its own banks, piggy banks and conversations.
import { useState } from 'react'
import { flushSync } from 'react-dom'
import { Check, FlaskConical, Plus, Users, X } from 'lucide-react'
import { Group, Icon, Row } from '@/components/settings/Grouped'
import { InviteList, suggestedName } from '@/components/spaces/SpaceForms'
import { NewSpaceSheet } from '@/components/spaces/NewSpaceSheet'
import { useSheetDrag } from '@/hooks/useSheetDrag'
import { alertError, openDemo, type Me } from '@/lib/api'
import { SheetBody } from '@/components/ui/sheet-body'

export function SpacesSheet({ me, onSwitch, onChanged, onClose, onDismissed, closing }: {
  me: Me; onSwitch: (spaceId: string) => void; onChanged: () => void
  onClose: () => void; onDismissed: () => void; closing: boolean
}) {
  const [creating, setCreating] = useState(false)
  const [opening, setOpening] = useState(false)
  const drag = useSheetDrag(onDismissed)
  const real = me.spaces.filter((s) => s.kind !== 'demo')
  const demo = me.spaces.find((s) => s.kind === 'demo')
  const tryDemo = async () => {
    setOpening(true)
    try { onSwitch((await openDemo()).space_id) } catch (e) { alertError(e); setOpening(false) }
  }
  return (
    <div className={`modal-overlay ${closing ? 'modal-overlay--exit' : ''}`} onClick={onClose}>
      <div className={`modal ${closing ? 'modal--exit' : ''}`} onClick={(e) => e.stopPropagation()} {...drag}>
        <div className="sheet-handle" />
        <div className="modal-header">
          <h2 className="modal-title">Spaces</h2>
          <button className="modal-close" aria-label="Close" onClick={onClose}><X className="size-4" /></button>
        </div>
        <SheetBody className="p-4 pb-[max(16px,env(safe-area-inset-bottom))]">
          <div className="settings flex flex-col gap-6">
            <Group footer="Banks, piggy banks and conversations never cross between spaces.">
              {real.map((s) => (
                <Row key={s.id} icon={<Icon tone={s.id === me.space.id ? 'accent' : 'muted'}><Users /></Icon>}
                  title={s.name}
                  subtitle={`${s.members === 1 ? 'Just you' : `${s.members} people`}${s.role === 'owner' ? ' · owner' : ''}`}
                  trailing={s.id === me.space.id ? <Check className="size-4 shrink-0 text-(--accent)" /> : undefined}
                  onClick={s.id === me.space.id ? onClose : () => onSwitch(s.id)} />
              ))}
              {demo ? (
                <Row icon={<Icon tone={demo.id === me.space.id ? 'accent' : 'muted'}><FlaskConical /></Icon>}
                  title={demo.id === me.space.id ? 'Demo' : 'Open demo'} subtitle="Sample data, just for you"
                  trailing={demo.id === me.space.id ? <Check className="size-4 shrink-0 text-(--accent)" /> : undefined}
                  onClick={demo.id === me.space.id ? onClose : () => onSwitch(demo.id)} />
              ) : me.demo.enabled && (
                <Row icon={<Icon tone="muted"><FlaskConical /></Icon>} title="Try the demo"
                  subtitle="Sample data and a pretend partner, just for you" disabled={opening} onClick={() => void tryDemo()} />
              )}
              {/* Mounted inside the tap (flushSync) so the field's autoFocus opens the keyboard on iOS. */}
              {me.account.can_create_space && (
                <Row icon={<Icon><Plus /></Icon>} title="New space" onClick={() => flushSync(() => setCreating(true))} />
              )}
            </Group>
            <InviteList invites={me.invites} onJoined={onSwitch} onDeclined={onChanged} />
          </div>
        </SheetBody>
        {creating && <NewSpaceSheet example={suggestedName(me.user)} onClose={() => setCreating(false)} onCreated={onSwitch} />}
      </div>
    </div>
  )
}
