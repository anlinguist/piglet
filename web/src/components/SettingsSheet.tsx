// Settings for the open space: its name, people (roles, invites, removal), banks and accounts
// (who sees what), Piglet's memory, leaving or deleting the space, and your account.
// iOS-style grouped lists. In a demo there's no bank or people management (the server refuses
// it): Invite offers a link to try Piglet, and leave/delete become reset/delete the demo.
import { useEffect, useRef, useState } from 'react'
import { flushSync } from 'react-dom'
import { AlertTriangle, Brain, Building2, ChevronDown, CreditCard, RefreshCw, FileText, Landmark, ListChecks, LogOut, Mail, Pencil, Plus, Shield, TrendingUp, UserPlus } from 'lucide-react'
import { Avatar } from '@/components/Avatar'
import { cn } from '@/lib/utils'
import { PigletLogo } from '@/components/PigletLogo'
import { NotificationSettings } from '@/components/settings/Notifications'
import { PasskeySettings } from '@/components/settings/Passkeys'
import { Group, Icon, Row, Switch } from '@/components/settings/Grouped'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { alertError, PRIVACY_URL, TERMS_URL,
  disconnect, exchangeToken, linkToken, patchAccount, reconnectToken, reconnected, removalPreview,
  removeMember, renameSpace, revokeInvite, setRole, signOut,
  refreshConnection, type Account, type LinkKind, type Connection, type Me, type Member,
} from '@/lib/api'
import { fmtMoney, relTime } from '@/lib/money'
import { runLink } from '@/lib/plaid'
import { Collapse } from '@/components/ui/collapse'
import { DeleteAccountSheet } from '@/components/settings/DeleteAccountSheet'
import { DeleteSpaceSheet } from '@/components/settings/DeleteSpaceSheet'
import { InviteSheet } from '@/components/settings/InviteSheet'
import { MemorySheet } from '@/components/MemorySheet'
import { confirmDeleteDemo, confirmResetDemo, DemoInviteSheet, isDemo } from '@/components/demo/Demo'

function balanceText(a: Account): string {
  if (a.current_minor == null) return ''
  const owed = a.type === 'credit' || a.type === 'loan'
  if (owed) return `${fmtMoney(a.current_minor, a.currency)} owed`
  // Checking and savings: what's available (pending deposits and charges included), like the bank
  // shows it, with the posted balance beside it when they differ.
  if (a.available_minor != null && a.available_minor !== a.current_minor) {
    return `${fmtMoney(a.available_minor, a.currency)} available · ${fmtMoney(a.current_minor, a.currency)} posted`
  }
  return fmtMoney(a.current_minor, a.currency)
}

/** "Remove Sam?" / "Leave Home?" with what goes with them, then do it. */
async function confirmRemoval(me: Me, m: Member): Promise<boolean> {
  const self = m.id === me.user.id
  const { banks, private_threads } = await removalPreview(m.id)
  const lost = [
    banks.length ? `${self ? 'Your' : `${m.display_name}'s`} banks here (${banks.join(', ')}) will be disconnected and their data deleted.` : '',
    private_threads ? `${self ? 'Your' : 'Their'} ${private_threads} private conversation${private_threads === 1 ? '' : 's'} here will be deleted.` : '',
    `Messages in shared conversations stay.`,
  ].filter(Boolean).join('\n\n')
  return window.confirm(`${self ? `Leave ${me.space.name}?` : `Remove ${m.display_name} from ${me.space.name}?`}\n\n${lost}`)
}

function MemberRow({ me, m, onChanged }: { me: Me; m: Member; onChanged: () => void }) {
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const self = m.id === me.user.id
  const owner = me.space.role === 'owner'
  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true)
    try { await fn(); onChanged() } catch (e) { alertError(e) } finally { setBusy(false) }
  }
  const canManage = owner && !self && !isDemo(me)
  return (
    <>
      <Row icon={<Avatar name={m.display_name} picture={m.picture} />}
        title={self ? `${m.display_name} (you)` : m.display_name}
        subtitle={m.stand_in ? 'Pretend partner · can’t see anything' : m.role === 'owner' ? 'Owner' : 'Member'}
        onClick={canManage ? () => setOpen((o) => !o) : undefined}
        trailing={canManage ? <ChevronDown className={cn('size-4 text-(--text-muted) transition-transform duration-250', open && 'rotate-180')} /> : <span />} />
      <Collapse open={open}>
        <div className="flex flex-col items-start gap-2.5 bg-(--bg-inset)/40 px-4 py-3 text-[0.8235rem]">
          <span className="text-[0.7059rem] text-(--text-muted)">{m.email}</span>
          <button className="text-(--accent)" disabled={busy}
            onClick={() => void act(() => setRole(m.id, m.role === 'owner' ? 'member' : 'owner'))}>
            {m.role === 'owner' ? 'Make a member' : 'Make an owner'}
          </button>
          <span className="text-[0.7059rem] text-(--text-muted)">Owners can invite and remove people, rename the space and delete it.</span>
          <button className="text-(--danger)" disabled={busy}
            onClick={() => void act(async () => { if (await confirmRemoval(me, m)) await removeMember(m.id) })}>
            Remove from {me.space.name}
          </button>
        </div>
      </Collapse>
    </>
  )
}

function AccountRow({ a, onChanged }: { a: Account; onChanged: () => void }) {
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const patch = async (p: Parameters<typeof patchAccount>[1]) => {
    setBusy(true)
    try { await patchAccount(a.id, p); onChanged() } catch (e) { alertError(e) } finally { setBusy(false) }
  }
  const icon = a.type === 'credit' ? <CreditCard /> : a.type === 'loan' ? <Landmark /> : <Building2 />
  return (
    <>
      <Row icon={<Icon tone={a.visibility === 'private' ? 'muted' : 'accent'}>{icon}</Icon>}
        title={`${a.name}${a.mask ? ` ••${a.mask}` : ''}`}
        subtitle={`${balanceText(a)}${a.visibility === 'private' ? ' · Only you' : a.mine ? ' · Shared' : ` · ${a.linked_by}`}`}
        onClick={a.mine ? () => setOpen((o) => !o) : undefined}
        trailing={a.mine ? <ChevronDown className={cn('size-4 text-(--text-muted) transition-transform duration-250', open && 'rotate-180')} /> : <span />} />
      <Collapse open={open}>
        <div className="flex flex-col gap-3 bg-(--bg-inset)/40 px-4 py-3 text-[0.8235rem]">
          <label className="flex items-center justify-between gap-3">
            <span><span className="block">Share with the space</span>
              <span className="text-[0.7059rem] text-(--text-muted)">{a.visibility === 'shared'
                ? 'Everyone in this space can see it.'
                : 'Only you can see it, and Piglet only in your private chats.'}</span></span>
            <Switch label="Share with the space" checked={a.visibility === 'shared'} disabled={busy}
              onChange={(v) => void patch({ visibility: v ? 'shared' : 'private' })} />
          </label>
          <label className="flex items-center justify-between gap-3">
            <span><span className="block">Count in piggy banks</span>
              <span className="text-[0.7059rem] text-(--text-muted)">{a.include_in_budget
                ? 'Its spending draws down the piggy banks.'
                : 'Left out of piggy banks, e.g. business or reimbursed spending.'}</span></span>
            <Switch label="Count in piggy banks" checked={!!a.include_in_budget} disabled={busy}
              onChange={(v) => void patch({ include_in_budget: v })} />
          </label>
          <button className="self-start text-[0.7647rem] text-(--danger)" disabled={busy}
            onClick={() => void patch({ hidden: true })}>Hide this account everywhere</button>
        </div>
      </Collapse>
    </>
  )
}

function statusBadge(c: Connection) {
  if (c.status === 'ok' && !c.new_accounts_available) return null
  const text = c.status === 'reauth_required' ? 'Needs you to sign in again'
    : c.status === 'error' ? (c.status_detail || 'Connection problem') : 'New accounts available'
  return <span className="inline-flex items-center gap-1 text-(--warning)"><AlertTriangle className="size-3" />{text}</span>
}

export type SettingsSection = 'space' | 'you' | 'about'

export function SettingsPanels({ me, onChange, onToast, onSwitch, start, onGettingStarted, section }: {
  me: Me; onChange: () => void; onToast: (m: string) => void
  /** open another space (resetting the demo makes a new one) */
  onSwitch?: (spaceId: string) => void
  /** opened to do one thing straight away (Getting started's "Connect a bank") */
  start?: 'connect'
  /** reopens Getting started (only passed while it still applies) */
  onGettingStarted?: () => void
  /** desktop: just this part (the modal lists the three on its left); phones show them all */
  section?: SettingsSection
}) {
  const demo = isDemo(me)
  const [busy, setBusy] = useState(false)
  const [inviting, setInviting] = useState(false)
  const [naming, setNaming] = useState<string | null>(null)
  const solo = me.members.length === 1
  const sharedCount = me.accounts.filter((a) => a.mine && a.visibility === 'shared').length
  const [shareStep, setShareStep] = useState<string | null>(null) // connection id just linked
  const [spaceOpenState, setSpaceOpen] = useState(true)
  const [youOpenState, setYouOpen] = useState(true)
  // One part at a time on desktop, always open (its name is in the modal's list already).
  const spaceOpen = section ? true : spaceOpenState
  const youOpen = section ? true : youOpenState
  const shows = (part: SettingsSection) => !section || section === part
  const [deleting, setDeleting] = useState(false)
  const [remembering, setRemembering] = useState(false)
  const [deletingSpace, setDeletingSpace] = useState(false)

  const wrap = async (fn: () => Promise<unknown>) => {
    setBusy(true)
    try { await fn() } catch (e) { alertError(e) } finally { setBusy(false) }
  }

  const connectBank = (kind: LinkKind = 'banks') => wrap(async () => {
    const { link_token } = await linkToken(kind)
    const res = await runLink(link_token, { context: { spaceId: me.space.id, kind } })
    if (!res) return
    const { connection_id } = await exchangeToken(res.publicToken, res.hints, kind)
    onToast(`Connected ${res.institution ?? (kind === 'investments' ? 'your investments' : 'your bank')}`)
    setShareStep(connection_id)
    // Accounts arrive with the first sync (a few seconds); refresh until they show up.
    for (let i = 0; i < 8; i++) { await new Promise((r) => setTimeout(r, 2000)); onChange() }
  })

  // Getting started's "Connect a bank": the same flow as the row below, started once on open.
  const started = useRef(false)  // once, even when React runs the effect twice in development
  useEffect(() => {
    if (start === 'connect' && !demo && !started.current) { started.current = true; void connectBank() }
  }, [])

  const reconnect = (c: Connection) => wrap(async () => {
    const { link_token } = await reconnectToken(c.id)
    const res = await runLink(link_token, { context: { spaceId: me.space.id, connectionId: c.id } })
    if (!res) return
    await reconnected(c.id)
    onToast(c.card_details_missing && c.status === 'ok' && !c.new_accounts_available
      ? `${c.institution_name} card details are on their way: statements, minimums and due dates`
      : `${c.institution_name} reconnected`)
    onChange()
  })

  const byConn = (cid: string) => me.accounts.filter((a) => a.connection_id === cid)
  const owner = me.space.role === 'owner'
  const justLinked = shareStep ? byConn(shareStep) : []
  const self = me.members.find((m) => m.id === me.user.id)!

  return (
    <div className="settings flex flex-col gap-6">
      {/* Everything that belongs to this space, in one box; what's yours everywhere comes after it. */}
      {shows('space') && (
      <div className="flex flex-col gap-5 rounded-2xl border border-(--accent)/25 bg-(--accent-subtle) p-3 pt-3.5">
      {naming === null ? (
        <div className="flex items-center gap-1 px-1">
          <button className="flex min-w-0 flex-1 items-center gap-2.5 text-left" aria-expanded={spaceOpen}
            onClick={() => setSpaceOpen((v) => !v)}>
            <span className="logo-tile flex size-9 shrink-0 items-center justify-center rounded-[10px] bg-(--brand)"><PigletLogo size={26} /></span>
            <span className="min-w-0 flex-1">
              <span className="block truncate font-display text-lg leading-tight text-(--brand)">{me.space.name}</span>
              <span className="block text-[0.6471rem] text-muted-foreground">{solo ? 'Just you' : `${me.members.length} people`}</span>
            </span>
            {!section && <ChevronDown className={cn('size-4 shrink-0 text-muted-foreground transition-transform duration-250', spaceOpen && 'rotate-180')} />}
          </button>
          {owner && (
            <button className="rounded-full p-2 text-(--text-muted)" aria-label="Rename the space" onClick={() => setNaming(me.space.name)}>
              <Pencil className="size-3.5" />
            </button>
          )}
        </div>
      ) : (
        <form className="flex items-center gap-2 px-1" onSubmit={(e) => {
          e.preventDefault()
          void wrap(async () => { await renameSpace(naming); setNaming(null); onChange() })
        }}>
          <Input className="h-9 text-base" value={naming} maxLength={60} autoFocus aria-label="Space name"
            onChange={(e) => setNaming(e.target.value)} />
          <Button type="button" variant="ghost" onClick={() => setNaming(null)}>Cancel</Button>
          <Button type="submit" variant="approve" disabled={busy || !naming.trim()}>Save</Button>
        </form>
      )}

      <Collapse open={spaceOpen} className="-mt-5">
      <div className="flex flex-col gap-5 pt-5">
      <Group label="People" footer={owner && sharedCount && !demo ? `People you invite will see the ${sharedCount} account${sharedCount === 1 ? '' : 's'} you share here.` : undefined}>
        {me.members.map((m) => <MemberRow key={m.id} me={me} m={m} onChanged={onChange} />)}
        {me.pending_invites.map((i) => (
          <Row key={i.id} icon={<Icon tone="muted"><Mail /></Icon>} title={<span className="block truncate">{i.email}</span>}
            subtitle="Invited, hasn't joined yet"
            trailing={<Button variant="ghost" className="shrink-0 border-(--danger) font-semibold text-(--danger) hover:bg-(--danger)/10 hover:text-(--danger)" disabled={busy}
              onClick={() => void wrap(async () => { await revokeInvite(i.id); onChange() })}>Revoke</Button>} />
        ))}
        {owner && (
          // Mounted inside the tap (flushSync) so the field's autoFocus opens the keyboard on iOS.
          <Row icon={<Icon><UserPlus /></Icon>} title="Invite someone" onClick={() => flushSync(() => setInviting(true))} />
        )}
      </Group>

      {shareStep && justLinked.length > 0 && !solo && (
        <Group label="Who sees the new accounts?" footer="Shared accounts show up for everyone in the space and in shared chats. You can change this any time.">
          {justLinked.map((a) => <AccountRow key={a.id} a={a} onChanged={onChange} />)}
          <Row title={<span className="text-(--accent)">Done</span>} center onClick={() => setShareStep(null)} />
        </Group>
      )}

      {me.connections.length > 0 && (
        <Group label="Banks">
          {me.connections.map((c) => (
            <BankRow key={c.id} c={c} accounts={byConn(c.id)} busy={busy} onChange={onChange} demo={demo}
              onReconnect={() => void reconnect(c)}
              onCheck={() => void wrap(async () => {
                const r = await refreshConnection(c.id)
                onToast(r.asked ? `Updated, and asked ${c.institution_name} for anything new. It shows up in a minute or two if there is.`
                  : `Updated from what ${c.institution_name} last sent. It was asked for anything new within the hour.`)
                onChange()
              })}
              onDisconnect={() => {
                if (!window.confirm(`Disconnect ${c.institution_name}? Its accounts, balances and transactions are deleted from Piglet for everyone in this space.`)) return
                void wrap(async () => { await disconnect(c.id); onChange() })
              }} />
          ))}
        </Group>
      )}

      {me.hidden_accounts.length > 0 && (
        <Group label="Hidden accounts">
          {me.hidden_accounts.map((a) => (
            <Row key={a.id} icon={<Icon tone="muted"><Building2 /></Icon>} title={`${a.name}${a.mask ? ` ••${a.mask}` : ''}`}
              trailing={<button className="text-[0.7647rem] text-(--accent)" disabled={busy}
                onClick={() => void wrap(async () => { await patchAccount(a.id, { hidden: false }); onChange() })}>Unhide</button>} />
          ))}
        </Group>
      )}

      {!demo && (
        <Group>
          <Row icon={<Icon><Plus /></Icon>} title="Connect a bank" disabled={busy} onClick={() => void connectBank()} />
          <Row icon={<Icon><TrendingUp /></Icon>} title="Connect investments"
            subtitle="Brokerage and retirement accounts" disabled={busy} onClick={() => void connectBank('investments')} />
        </Group>
      )}

      <NotificationSettings me={me} onChange={onChange} part="space" />

      <Group>
        {onGettingStarted && <Row icon={<Icon><ListChecks /></Icon>} title="Getting started" onClick={onGettingStarted} />}
        <Row icon={<Icon><Brain /></Icon>} title="What Piglet remembers" onClick={() => setRemembering(true)} />
      </Group>

      {demo ? (
        <Group footer="The demo is sample data, just for you.">
          {onSwitch && <Row title="Reset demo" center onClick={() => void confirmResetDemo(onSwitch)} />}
          <Row title="Delete demo" danger center onClick={() => void confirmDeleteDemo(onChange)} />
        </Group>
      ) : (
      <Group>
        {!(owner && solo) && (
          <Row title={`Leave ${me.space.name}`} danger center disabled={busy}
            onClick={() => void wrap(async () => { if (await confirmRemoval(me, self)) { await removeMember(me.user.id); onChange() } })} />
        )}
        {owner && (
          <Row title={`Delete ${me.space.name}`} danger center disabled={busy} onClick={() => setDeletingSpace(true)} />
        )}
      </Group>
      )}

      </div>
      </Collapse>
      </div>
      )}

      {/* Yours in every space: the same kind of box, under your name. */}
      {shows('you') && (
      <div className="flex flex-col gap-5 rounded-2xl border border-border bg-(--bg-surface)/60 p-3 pt-3.5">
        <button className="flex items-center gap-2.5 px-1 text-left" aria-expanded={youOpen} onClick={() => setYouOpen((v) => !v)}>
          <Avatar name={me.user.display_name} picture={me.user.picture} size={36} />
          <span className="min-w-0 flex-1">
            <span className="block truncate font-display text-lg leading-tight text-foreground">{me.user.display_name}</span>
            <span className="block truncate text-[0.6471rem] text-muted-foreground">{me.user.email} · every space</span>
          </span>
          {!section && <ChevronDown className={cn('size-4 shrink-0 text-muted-foreground transition-transform duration-250', youOpen && 'rotate-180')} />}
        </button>
        <Collapse open={youOpen} className="-mt-5">
          <div className="flex flex-col gap-5 pt-5">
            <NotificationSettings me={me} onChange={onChange} part="device" />
            {me.passkeys.required && <PasskeySettings onToast={onToast} />}
            <Group>
              <Row title={<span className="inline-flex items-center gap-1.5"><LogOut className="size-4" /> Sign out</span>}
                danger center onClick={() => void signOut().finally(onChange)} />
              <Row title="Delete my account" danger center disabled={busy} onClick={() => setDeleting(true)} />
            </Group>
          </div>
        </Collapse>
      </div>
      )}

      {inviting && demo && <DemoInviteSheet me={me} onClose={() => setInviting(false)} />}
      {inviting && !demo && (
        <InviteSheet space={me.space.name} sharedCount={sharedCount} onClose={() => setInviting(false)}
          onInvited={(email, emailed) => {
            setInviting(false)
            onToast(emailed ? `Emailed an invite to ${email}` : `Invited ${email}. Let them know to sign in.`)
            onChange()
          }} />
      )}
      {remembering && <MemorySheet onClose={() => setRemembering(false)} />}
      {deletingSpace && <DeleteSpaceSheet me={me} onClose={() => setDeletingSpace(false)} onDeleted={onChange} />}
      {deleting && <DeleteAccountSheet onClose={() => setDeleting(false)} onDeleted={onChange} />}

      {shows('about') && (
        <Group label="About">
          <Row icon={<Icon><FileText /></Icon>} title="Terms of Service" onClick={() => window.open(TERMS_URL, '_blank', 'noopener')} />
          <Row icon={<Icon><Shield /></Icon>} title="Privacy Policy" onClick={() => window.open(PRIVACY_URL, '_blank', 'noopener')} />
        </Group>
      )}
    </div>
  )
}


/** One bank, collapsed to a line (name, how many accounts, when it last updated); tap for its
 *  accounts and what can be done with it. */
function BankRow({ c, accounts, busy, onChange, onReconnect, onCheck, onDisconnect, demo }: {
  c: Connection; accounts: Account[]; busy: boolean; onChange: () => void
  /** a demo's made-up bank: nothing to reconnect, check or disconnect */
  demo: boolean
  onReconnect: () => void; onCheck: () => void; onDisconnect: () => void
}) {
  const [open, setOpen] = useState(false)
  const badge = statusBadge(c)
  return (
    <div className="border-b border-border/40 last:border-0">
      <button className="flex w-full items-center gap-3 px-4 py-3 text-left" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
        <Icon tone={badge ? 'muted' : undefined}><Landmark /></Icon>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-[0.8824rem]">{c.institution_name}</span>
          <span className={cn('block truncate text-[0.7059rem]', badge ? 'text-(--danger)' : 'text-muted-foreground')}>
            {badge || `${accounts.length} account${accounts.length === 1 ? '' : 's'} · ${c.mine ? 'linked by you' : `linked by ${c.linked_by}`}`}
          </span>
        </span>
        <ChevronDown className={cn('size-4 shrink-0 text-muted-foreground transition-transform duration-250', open && 'rotate-180')} />
      </button>
      <Collapse open={open}>
        {/* Its accounts, stepped in under it, then what can be done with the bank as a whole. */}
        <div className="border-t border-border/40 pl-3">
          {accounts.map((a) => <AccountRow key={a.id} a={a} onChanged={onChange} />)}
          {accounts.length === 0 && <Row title={<span className="text-(--text-muted)">No accounts yet</span>} />}
        </div>
        {!demo && (
          <div className="flex flex-col gap-3 border-t border-border/40 px-4 py-3">
            {c.mine && (c.status === 'reauth_required' || c.new_accounts_available) ? (
              <Button variant="approve" className="h-9 w-full" disabled={busy} onClick={onReconnect}>
                {c.new_accounts_available ? 'Add new accounts' : 'Sign in again'}
              </Button>
            ) : c.mine && c.card_details_missing && c.status === 'ok' && (
              // Linked before card details were asked for. Same bank, nothing deleted: Plaid asks once.
              <div className="flex items-center gap-3 rounded-xl bg-(--accent-subtle) px-3 py-2.5">
                <span className="min-w-0 flex-1 text-[0.7059rem] leading-snug text-muted-foreground">
                  Statements, minimums and due dates aren’t connected yet.
                </span>
                <button className="shrink-0 rounded-full bg-(--accent) px-3 py-1.5 text-[0.7647rem] font-medium text-(--bg) disabled:opacity-50"
                  disabled={busy} onClick={onReconnect}>Add card details</button>
              </div>
            )}
            <div className="flex items-center gap-3">
              <span className="min-w-0 flex-1 text-[0.7059rem] leading-snug text-muted-foreground">
                {[c.last_synced_at && `Updated ${relTime(c.last_synced_at)}`,
                  c.refreshed_at && `checked ${relTime(c.refreshed_at)}${c.refreshed_by ? ` by ${c.refreshed_by}` : ''}`]
                  .filter(Boolean).join(' · ') || 'Not updated yet'}
              </span>
              {c.status === 'ok' && (
                <button className="flex shrink-0 items-center gap-1.5 rounded-full border border-border px-3 py-1.5 text-[0.7647rem] text-(--accent) disabled:opacity-50"
                  disabled={busy} onClick={onCheck}><RefreshCw className="size-3" aria-hidden />Check now</button>
              )}
            </div>
            {c.mine && (
              <button className="self-start text-[0.7647rem] text-(--danger) disabled:opacity-50" disabled={busy}
                onClick={onDisconnect}>Disconnect {c.institution_name}</button>
            )}
          </div>
        )}
      </Collapse>
    </div>
  )
}
