// The demo space (demo.py on the server): one person's sample space with made-up banks and a
// pretend partner. Here: the "Demo" chip's sheet (what it is, reset, delete, start your own),
// what Invite turns into in a demo (a link to try Piglet, since nobody can join a demo), and the
// reset and delete actions Settings shares.
import { useState } from 'react'
import { flushSync } from 'react-dom'
import { Check, Link2, Plus, RotateCcw, Trash2, X } from 'lucide-react'
import { Group, Icon, Row } from '@/components/settings/Grouped'
import { NewSpaceSheet } from '@/components/spaces/NewSpaceSheet'
import { suggestedName } from '@/components/spaces/SpaceForms'
import { Button } from '@/components/ui/button'
import { SheetBody } from '@/components/ui/sheet-body'
import { StackedSheet } from '@/components/ui/stacked-sheet'
import { useSheetDrag } from '@/hooks/useSheetDrag'
import { alertError, deleteSpace, resetDemo, type Me } from '@/lib/api'

export const isDemo = (me: Me) => me.space.kind === 'demo'
/** The pretend partner's name, from the space (the server's stand-in member). */
export const partnerName = (me: Me) => me.members.find((m) => m.stand_in)?.display_name ?? 'your partner'

/** Start over with fresh sample data: a new space id, which the caller switches to. */
export async function confirmResetDemo(onSwitch: (spaceId: string) => void): Promise<void> {
  if (!window.confirm('Reset the demo? Everything you changed here is erased and it starts over with fresh sample data.')) return
  try { onSwitch((await resetDemo()).space_id) } catch (e) { alertError(e) }
}

/** Delete it (no passkey check: it's made-up data). The app then opens another space or first-run setup. */
export async function confirmDeleteDemo(onDeleted: () => void): Promise<void> {
  if (!window.confirm('Delete the demo? You can start a new one any time.')) return
  try { await deleteSpace(); onDeleted() } catch (e) { alertError(e) }
}

/** Share a link to Piglet (the share sheet, else copy it). Resolves "copied" when it fell back to copying. */
export async function shareTryPiglet(): Promise<'shared' | 'copied' | 'cancelled'> {
  const url = `${window.location.origin}/app/`
  if (navigator.share) {
    try {
      await navigator.share({ title: 'Piglet', text: 'Try Piglet with me', url })
      return 'shared'
    } catch (e) {
      if ((e as Error).name === 'AbortError') return 'cancelled'
      // Anything else (not allowed here, say): copy it instead.
    }
  }
  try {
    await navigator.clipboard.writeText(url)
  } catch {
    window.prompt('Copy this link:', url)
  }
  return 'copied'
}

/** "Invite them to try Piglet": the share sheet, or copy with a short "Copied" on the button. */
function ShareButton({ className }: { className?: string }) {
  const [copied, setCopied] = useState(false)
  const go = async () => {
    if ((await shareTryPiglet()) === 'copied') {
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    }
  }
  return (
    <Button variant="approve" className={className} onClick={() => void go()}>
      {copied ? <><Check className="mr-1.5 size-4" />Copied</> : <><Link2 className="mr-1.5 size-4" />Invite them to try Piglet</>}
    </Button>
  )
}

/** Invite, in a demo: nobody can join a demo, so offer a link to try Piglet instead. */
export function DemoInviteSheet({ me, onClose }: { me: Me; onClose: () => void }) {
  return (
    <StackedSheet title="Invite someone" onClose={onClose}
      className="flex flex-col gap-3 p-5 pb-[max(20px,env(safe-area-inset-bottom))] text-[0.8824rem]">
      <p className="text-foreground">
        The demo is just for you. {partnerName(me)} is pretend, and nobody else can join it.
      </p>
      <p className="text-(--text-secondary)">
        Send them a link instead: they can sign in and try their own demo.
        {me.account.can_create_space && ' To share real accounts, start your own space and invite them there.'}
      </p>
      <ShareButton className="mt-1 h-10" />
    </StackedSheet>
  )
}

/** The "Demo" chip's sheet: what the demo is, and what you can do with it. */
export function DemoSheet({ me, onSwitch, onDeleted, onClose, onDismissed, closing }: {
  me: Me; onSwitch: (spaceId: string) => void; onDeleted: () => void
  onClose: () => void; onDismissed: () => void; closing: boolean
}) {
  const [creating, setCreating] = useState(false)
  const drag = useSheetDrag(onDismissed)
  const partner = partnerName(me)
  return (
    <div className={`modal-overlay ${closing ? 'modal-overlay--exit' : ''}`} onClick={onClose}>
      <div className={`modal ${closing ? 'modal--exit' : ''}`} onClick={(e) => e.stopPropagation()} {...drag}>
        <div className="sheet-handle" />
        <div className="modal-header">
          <h2 className="modal-title">This is a demo</h2>
          <button className="modal-close" aria-label="Close" onClick={onClose}><X className="size-4" /></button>
        </div>
        <SheetBody className="p-4 pb-[max(16px,env(safe-area-inset-bottom))]">
          <div className="settings flex flex-col gap-6">
            <div className="flex flex-col gap-2 px-1 text-[0.8824rem] leading-snug">
              <p className="text-foreground">
                Everything here is sample data: the banks, the purchases and {partner}, your pretend partner.
                It’s private to you. {partner} isn’t real and can’t see anything.
              </p>
              <p className="text-(--text-secondary)">
                Try anything: ask Piglet, sort purchases, accept its suggestions. Nothing touches real money.
              </p>
            </div>
            <Group footer={me.account.can_create_space ? undefined
              : 'Real spaces are invite-only for now. Ask someone to invite you, or share Piglet with them.'}>
              <Row icon={<Icon><RotateCcw /></Icon>} title="Reset demo" subtitle="Start over with fresh sample data"
                onClick={() => void confirmResetDemo(onSwitch)} />
              <Row icon={<Icon tone="danger"><Trash2 /></Icon>} title="Delete demo" danger
                onClick={() => void confirmDeleteDemo(onDeleted)} />
              {me.account.can_create_space && (
                // Mounted inside the tap (flushSync) so the field's autoFocus opens the keyboard on iOS.
                <Row icon={<Icon><Plus /></Icon>} title="Start your own space"
                  subtitle="With your real banks, and the people you share money with"
                  onClick={() => flushSync(() => setCreating(true))} />
              )}
            </Group>
          </div>
        </SheetBody>
        {creating && <NewSpaceSheet example={suggestedName(me.user)} onClose={() => setCreating(false)} onCreated={onSwitch} />}
      </div>
    </div>
  )
}
