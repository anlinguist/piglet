// Notifications (per device) and what Piglet alerts this space
// about. Alerts land in the log either way; notifications are how they reach your phone.
import { useEffect, useState } from 'react'
import { Bell, Receipt } from 'lucide-react'
import { Group, Icon, Row, Switch } from '@/components/settings/Grouped'
import { setLargeTxnThreshold, type Me } from '@/lib/api'
import { fmtMoney } from '@/lib/money'
import { disablePush, enablePush, isStandalone, pushSupported, sendTestPush, thisDeviceSubscribed } from '@/lib/push'

const THRESHOLDS = [100_00, 250_00, 500_00, 1000_00, 2500_00, 0]

/** ``part``: "device" (turning notifications on for this phone: every space) or "space" (what
 *  this space alerts about, set by its owners). */
export function NotificationSettings({ me, onChange, part }: { me: Me; onChange: () => void; part: 'device' | 'space' }) {
  const [msg, setMsg] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [here, setHere] = useState<boolean | null>(null) // this device subscribed?
  useEffect(() => { void thisDeviceSubscribed().then(setHere) }, [me.push.subscriptions])

  const run = async (fn: () => Promise<void>) => {
    setBusy(true)
    try { await fn() } catch (e) { setMsg((e as Error).message) } finally { setBusy(false) }
  }
  const turnOn = () => run(async () => {
    if (!me.push.public_key) return
    const n = await enablePush(me.push.public_key)
    setHere(true)
    setMsg(n > 1 ? `On for ${n} devices.` : null)
    onChange()
  })
  const turnOff = () => run(async () => { await disablePush(); setHere(false); setMsg(null); onChange() })
  const test = () => run(async () => {
    const r = await sendTestPush()
    setMsg(r.results.length
      ? (r.results.every((x) => x.status && x.status < 300) ? 'Test sent. It should arrive in a few seconds.'
        : r.results.map((x) => `${x.host}: ${x.status ?? 'error'}${x.removed ? ' (removed)' : ''}`).join(', '))
      : 'No devices have notifications on.')
  })

  const n = me.push.subscriptions
  const status = !me.push.available ? 'Not set up on this server.'
    : !pushSupported() ? (isStandalone() ? 'Not supported on this device.' : 'Open Piglet from your Home Screen to turn these on.')
    : here ? `On for this device${n > 1 ? ` and ${n - 1} other` : ''}`
    : n ? `Off here, on for ${n} other device${n === 1 ? '' : 's'}` : 'Off'
  const canToggle = me.push.available && pushSupported() && here !== null
  const owner = me.space.role === 'owner'
  const large = me.space.large_txn_minor
  const amount = (minor: number) => fmtMoney(minor, me.space.currency, { whole: true })

  if (part === 'device') {
    return (
      <Group label="Notifications" footer={msg ?? undefined}>
        <Row icon={<Icon><Bell /></Icon>} title="Notifications on this device" subtitle={status}
          trailing={canToggle ? (
            <Switch label="Notifications on this device" checked={!!here} disabled={busy}
              onChange={(v) => void (v ? turnOn() : turnOff())} />
          ) : null} />
        {me.push.available && pushSupported() && n > 0 && (
          <Row title={<span className="text-(--accent)">Send a test notification</span>} disabled={busy}
            onClick={() => void test()} trailing={<span />} />
        )}
      </Group>
    )
  }
  return (
    <Group label="Alerts">
      <Row icon={<Icon><Receipt /></Icon>} title="Large charges"
        subtitle={large ? `Alert at ${amount(large)} or more` : 'Off'}
        trailing={owner ? (
          <select aria-label="Large charge alert threshold" disabled={busy} value={large}
            className="rounded-md border border-border bg-background px-2 py-1 text-base text-foreground"
            onChange={(e) => { const v = Number(e.target.value); void run(async () => { await setLargeTxnThreshold(v); onChange() }) }}>
            {THRESHOLDS.map((t) => <option key={t} value={t}>{t ? amount(t) : 'Off'}</option>)}
          </select>
        ) : <span />} />
    </Group>
  )
}
