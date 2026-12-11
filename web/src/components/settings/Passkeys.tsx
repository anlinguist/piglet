// Your passkeys: the Face ID check Piglet asks for before connecting banks and other
// sensitive changes (passkeys.py). Adding another or removing one needs a check first,
// which the step-up sheet handles; creating one then needs its own tap (Safari's rule).
import { useEffect, useState } from 'react'
import { Cloud, KeyRound, Plus, Trash2 } from 'lucide-react'
import { Group, Icon, Row } from '@/components/settings/Grouped'
import { alertError, getPasskeys, removePasskey, sendJSON, type Passkey } from '@/lib/api'
import { ceremonyError, PASSKEYS_CHANGED, passkeysSupported, run, type Prepared } from '@/lib/passkey'
import { relTime } from '@/lib/money'

export function PasskeySettings({ onToast }: { onToast: (msg: string) => void }) {
  const [keys, setKeys] = useState<Passkey[] | null>(null)
  const [ready, setReady] = useState<Prepared | null>(null) // options fetched; next tap creates it
  const [busy, setBusy] = useState(false)
  const load = () => void getPasskeys().then((r) => setKeys(r.passkeys), () => setKeys([]))
  useEffect(() => {
    load()
    // A passkey set up from the Face ID sheet (e.g. during Connect a bank) shows up here too.
    window.addEventListener(PASSKEYS_CHANGED, load)
    return () => window.removeEventListener(PASSKEYS_CHANGED, load)
  }, [])

  const start = async () => {
    setBusy(true)
    try {
      // May open the step-up sheet first (adding another passkey needs your current one).
      const r = await sendJSON<{ options: Record<string, unknown> }>('POST', '/api/passkeys/register/options')
      setReady({ kind: 'register', options: r.options })
    } catch (e) { alertError(e) } finally { setBusy(false) }
  }
  const create = async () => {
    if (!ready) return
    setBusy(true)
    try {
      await run(ready)
      onToast('Passkey added')
    } catch (e) { window.alert(ceremonyError(e)) } finally { setReady(null); setBusy(false) }
  }
  const remove = async (k: Passkey) => {
    if (!window.confirm(`Remove the passkey “${k.name}”? You can add it again later.`)) return
    setBusy(true)
    try { await removePasskey(k.id); onToast('Passkey removed'); load() } catch (e) { alertError(e) } finally { setBusy(false) }
  }

  if (!passkeysSupported()) return null
  return (
    <Group label="Passkeys">
      {(keys ?? []).map((k) => (
        <Row key={k.id} icon={<Icon><KeyRound /></Icon>} title={k.name}
          subtitle={<span className="inline-flex items-center gap-1">
            {k.synced && <Cloud className="size-3" aria-label="Synced" />}
            {k.lastUsedAt ? `Used ${relTime(k.lastUsedAt).toLowerCase()}` : `Added ${relTime(k.createdAt).toLowerCase()}`}
          </span>}
          trailing={<button aria-label={`Remove ${k.name}`} disabled={busy} onClick={() => void remove(k)}
            className="rounded p-1.5 text-(--text-muted) hover:bg-(--bg-inset)"><Trash2 className="size-4" /></button>} />
      ))}
      {ready ? (
        <Row icon={<Icon><Plus /></Icon>} title={<span className="text-(--accent)">Tap to create the passkey</span>}
          disabled={busy} onClick={() => void create()} trailing={<span />} />
      ) : (
        <Row icon={<Icon><Plus /></Icon>} title={<span className="text-(--accent)">{keys?.length ? 'Add another passkey' : 'Set up a passkey'}</span>}
          disabled={busy || keys === null} onClick={() => void start()} trailing={<span />} />
      )}
    </Group>
  )
}
