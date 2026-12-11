// "Getting started": a sheet that opens by itself the first time a newcomer opens a real space,
// with their first steps, each checked off by the server from what's actually there
// (spaces.getting_started) and tappable to where it's done. The server sends only the steps that
// apply to that person, so someone joining a set-up space gets theirs. Closing it is for good;
// Settings reopens it while it still applies (their first 14 days, steps left). Never in a demo.
import { Bell, Check, ChevronRight, Landmark, PiggyBank, UserPlus } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { StackedSheet } from '@/components/ui/stacked-sheet'
import type { GettingStarted as Steps, GettingStartedStep } from '@/lib/api'
import { cn } from '@/lib/utils'

const STEPS: { key: GettingStartedStep; icon: typeof Bell; todo: string; done: string }[] = [
  { key: 'bank', icon: Landmark, todo: 'Connect your banks (you choose what’s shared)', done: 'Your bank is connected' },
  { key: 'piggy_banks', icon: PiggyBank, todo: 'Set up piggy banks with Piglet', done: 'Piggy banks set up' },
  { key: 'invited', icon: UserPlus, todo: 'Invite someone you share money with', done: 'Someone’s invited' },
  { key: 'notifications', icon: Bell, todo: 'Turn on notifications', done: 'Notifications on' },
]

export function GettingStartedSheet({ space, steps, onStep, onClose, canInvite }: {
  space: string
  steps: Steps
  onStep: (step: GettingStartedStep) => void
  onClose: () => void
  /** members who aren't owners can't invite: the step shows, but there's nothing to tap */
  canInvite: boolean
}) {
  const shown = STEPS.filter((s) => s.key in steps.steps)
  const done = shown.filter((s) => steps.steps[s.key]).length
  return (
    <StackedSheet title={`Welcome to ${space}`} onClose={onClose} className="p-4 pb-[max(16px,env(safe-area-inset-bottom))]">
      <p className="mb-3 px-1 text-[0.8235rem] text-(--text-secondary)">
        A few things to get you going ({done} of {shown.length} done). You can come back to this from Settings.
      </p>
      <ul className="mb-4 flex flex-col gap-1">
        {shown.map(({ key, icon: Icon, todo, done: doneText }) => {
          const ok = !!steps.steps[key]
          const tappable = !ok && (key !== 'invited' || canInvite)
          return (
            <li key={key}>
              <button disabled={!tappable} onClick={() => onStep(key)}
                className={cn('flex w-full items-center gap-3 rounded-(--radius) border border-border px-3 py-2.5 text-left transition-colors',
                  tappable ? 'bg-(--bg-surface) active:bg-(--bg-inset)' : 'bg-transparent')}>
                <span className={cn('flex size-8 shrink-0 items-center justify-center rounded-full',
                  ok ? 'bg-(--accent) text-(--btn-approve-text)' : 'bg-(--accent-subtle) text-(--accent)')}>
                  {ok ? <Check className="size-4" strokeWidth={3} /> : <Icon className="size-4" />}
                </span>
                <span className={cn('min-w-0 flex-1 text-[0.8824rem]', ok ? 'text-muted-foreground line-through decoration-1' : 'text-foreground')}>
                  {ok ? doneText : todo}
                </span>
                {tappable && <ChevronRight className="size-4 shrink-0 text-muted-foreground" />}
              </button>
            </li>
          )
        })}
      </ul>
      <Button variant="secondary" className="h-10 w-full" onClick={onClose}>
        {done === shown.length ? 'All set' : 'Not now'}
      </Button>
    </StackedSheet>
  )
}
