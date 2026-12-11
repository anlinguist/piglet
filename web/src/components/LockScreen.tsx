// The app lock's screen (lib/lock.ts, passkeys.py): opaque over everything, so nothing about
// your money shows until a passkey check passes. Also the plain cover shown while the app is in
// the background, so the app switcher's snapshot is just the pig.
import { useCallback, useEffect, useState } from 'react'
import { Lock } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { PigletLogo } from '@/components/PigletLogo'
import { PasskeyRequired, signOut } from '@/lib/api'
import { lockState, onLockChange, unlock, type LockState } from '@/lib/lock'
import { ceremonyError, passkeysSupported, prepare, run, type Ceremony, type Prepared } from '@/lib/passkey'

export function LockScreen() {
  const [s, setS] = useState<LockState>(lockState())
  useEffect(() => onLockChange(setS), [])
  if (s.locked) return <Locked hasPasskey={s.hasPasskey} />
  if (s.covered) return <div className="lock-screen" aria-hidden><PigletLogo size={72} className="text-(--brand)" /></div>
  return null
}

const RECOVER_KEY = 'piglet:recover-passkey'

/** The pig with a padlock on its corner: locked, at a glance. */
function LockedPig() {
  return (
    <span className="relative inline-block">
      <PigletLogo size={72} className="text-(--brand)" />
      <span aria-hidden className="absolute -bottom-1 -right-2 flex size-8 items-center justify-center rounded-full border-[3px] border-(--bg) bg-(--brand) text-(--bg)">
        <Lock className="size-4" strokeWidth={2.5} />
      </span>
    </span>
  )
}

function Locked({ hasPasskey }: { hasPasskey: boolean }) {
  const [prepared, setPrepared] = useState<Prepared | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [help, setHelp] = useState(false)

  // Came back from "Sign in with Google" for a lost passkey: go straight to setting one up here
  // (a fresh Google sign-in is what allows adding a passkey without the old one).
  const [recovering] = useState(() => {
    try { const v = sessionStorage.getItem(RECOVER_KEY) === '1'; sessionStorage.removeItem(RECOVER_KEY); return v } catch { return false }
  })
  // Safari wants Face ID to start from a tap: fetch the options first, so the tap goes straight to it.
  const load = useCallback(async (kind: Ceremony) => {
    setPrepared(null)
    try {
      setPrepared(await prepare(kind))
    } catch (e) {
      setError(e instanceof PasskeyRequired && kind === 'register'
        ? 'To add a passkey here, sign in with Google again first.' : (e as Error).message)
      if (kind === 'register' && hasPasskey) void load('auth')
    }
  }, [hasPasskey])
  useEffect(() => { void load(hasPasskey && !recovering ? 'auth' : 'register') }, [hasPasskey, recovering, load])

  const go = async () => {
    if (!prepared) return
    setBusy(true); setError(null)
    try {
      await run(prepared)
      unlock()
    } catch (e) {
      setError(ceremonyError(e))
      void load(prepared.kind) // challenges are single-use
    } finally {
      setBusy(false)
    }
  }
  const signInAgain = async (recover = false) => {
    if (recover) { try { sessionStorage.setItem(RECOVER_KEY, '1') } catch { /* then it just unlocks as usual */ } }
    await signOut().catch(() => {})
    window.location.href = '/app/'
  }

  const setup = prepared ? prepared.kind === 'register' : !hasPasskey
  const supported = passkeysSupported()
  return (
    <div className="lock-screen" role="dialog" aria-modal aria-label="Piglet is locked">
      <LockedPig />
      <h1 className="mt-4 font-display text-2xl text-(--brand)">
        {setup ? (recovering ? 'Set up Face ID on this device' : 'Lock Piglet with Face ID') : 'Piglet is locked'}
      </h1>
      {(!supported || setup) && (
        <p className="mt-2 max-w-xs text-[0.8235rem] text-(--text-secondary)">
          {!supported ? 'This browser can’t use passkeys. Open Piglet from your Home Screen, or in Safari or Chrome.'
            : 'Piglet asks for Face ID when you open it, so no one else can see your money on your phone. Set up a passkey once; it’s saved in your iCloud Keychain.'}
        </p>
      )}
      {error && <p className="mt-3 max-w-xs text-[0.7647rem] text-(--danger)">{error}</p>}
      <Button variant="approve" className="mt-6 h-11 w-full max-w-xs" disabled={!supported || !prepared || busy} onClick={() => void go()}>
        {busy ? 'Checking…' : setup ? 'Set up Face ID' : 'Unlock with Face ID'}
      </Button>
      {hasPasskey && !setup && (help ? (
        <div className="mt-5 max-w-xs text-[0.7647rem] text-(--text-muted)">
          <p>Lost your passkey, or on a new device? Sign in with Google again and set up Face ID here.</p>
          <button className="mt-3 text-(--accent)" onClick={() => void signInAgain(true)}>Sign in with Google</button>
        </div>
      ) : (
        <button className="mt-5 text-[0.7647rem] text-(--text-muted)" onClick={() => setHelp(true)}>Can’t use your passkey?</button>
      ))}
      {hasPasskey && setup && (
        <button className="mt-5 text-[0.7647rem] text-(--text-muted)" onClick={() => { setError(null); void load('auth') }}>Use my passkey instead</button>
      )}
      {!hasPasskey && (
        <button className="mt-5 text-[0.7647rem] text-(--text-muted)" onClick={() => void signInAgain()}>Sign out</button>
      )}
    </div>
  )
}
