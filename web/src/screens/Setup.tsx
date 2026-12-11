// First run: you're signed in but not in a space yet. What Piglet is, in a few lines, then the
// ways in: invites waiting for you, the demo, and starting a space (for people who can). Nothing
// is joined or made without a tap.
import { useState } from 'react'
import { FlaskConical, Landmark, PiggyBank, Sparkles } from 'lucide-react'
import { PigletLogo } from '@/components/PigletLogo'
import { Group, Icon, Row } from '@/components/settings/Grouped'
import { InviteList, NewSpaceForm, suggestedName } from '@/components/spaces/SpaceForms'
import { alertError, openDemo, signOut, type Account0 } from '@/lib/api'

const POINTS = [
  { icon: <Landmark />, title: 'Connect your banks through Plaid',
    text: 'Each person chooses which accounts are shared and which stay private.' },
  { icon: <PiggyBank />, title: 'Piggy banks are the budget',
    text: 'A monthly amount for groceries, eating out, whatever you choose.' },
  { icon: <Sparkles />, title: 'Ask Piglet anything',
    text: 'About spending, bills or the budget. It reads; it never moves money.' },
]

export function Setup({ account, onDone }: { account: Account0; onDone: (spaceId?: string) => void }) {
  const invited = account.invites.length > 0
  const canCreate = account.account.can_create_space
  const [opening, setOpening] = useState(false)
  const tryDemo = async () => {
    setOpening(true)
    try { onDone((await openDemo()).space_id) } catch (e) { alertError(e); setOpening(false) }
  }
  return (
    <div className="flex flex-1 flex-col overflow-y-auto px-4 pb-[max(16px,env(safe-area-inset-bottom))] pt-[max(24px,env(safe-area-inset-top))]">
      <div className="settings mx-auto flex w-full max-w-md flex-col gap-6">
        <div className="flex flex-col items-center gap-3 pt-6 text-center">
          <PigletLogo size={72} />
          <h1 className="font-display text-3xl text-(--brand)">
            Welcome{account.user.given_name ? `, ${account.user.given_name}` : ''}
          </h1>
          <p className="max-w-sm text-[0.8824rem] text-(--text-secondary)">
            Piglet keeps track of money you share. It works inside a <strong>space</strong>: you and the people you
            share money with (a partner, family, roommates), or just you.
          </p>
        </div>
        <Group>
          {POINTS.map((p) => <Row key={p.title} icon={<Icon>{p.icon}</Icon>} title={p.title} subtitle={p.text} />)}
        </Group>
        <InviteList invites={account.invites} onJoined={(id) => onDone(id)} onDeclined={() => onDone()} />
        {account.demo.enabled && (
          <Group label={invited ? 'Or look around first' : undefined}
            footer="Sample banks and a pretend partner, just for you. Nothing real is connected.">
            <Row icon={<Icon><FlaskConical /></Icon>} title={opening ? 'Opening the demo…' : 'Try the demo'}
              disabled={opening} onClick={() => void tryDemo()} />
          </Group>
        )}
        {canCreate ? (
          <NewSpaceForm suggested={suggestedName(account.user)} onCreated={(id) => onDone(id)}
            label={invited || account.demo.enabled ? 'Or start your own space' : 'Start a space'}
            footer="You can invite people after you've set it up, and you can be in more than one space." />
        ) : (
          <p className="px-4 text-center text-[0.7647rem] leading-snug text-(--text-muted)">
            Real spaces are invite-only for now. {account.demo.enabled ? 'You can try the demo, or ask' : 'Ask'} someone
            to invite you.
          </p>
        )}
        <button className="self-center text-[0.7647rem] text-(--text-muted) underline"
          onClick={() => void signOut().finally(() => onDone())}>
          Sign out ({account.user.email})
        </button>
      </div>
    </div>
  )
}
