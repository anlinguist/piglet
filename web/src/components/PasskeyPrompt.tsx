// The step-up sheet: when an action needs a recent passkey check (the server answered
// "passkey_required"), sendJSON asks this sheet, which runs Face ID (or sets a passkey up
// the first time) and resolves so the action is retried. Mounted once in App.
import { useCallback, useEffect, useRef, useState } from 'react'
import { Fingerprint, ShieldCheck, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { PasskeyRequired, setStepUpHandler, StepUpCancelled } from '@/lib/api'
import { ceremonyError, passkeysSupported, prepare, run, type Prepared } from '@/lib/passkey'
import { SheetBody } from '@/components/ui/sheet-body'

type Pending = { hasPasskey: boolean; resolve: () => void; reject: (e: Error) => void }

export function PasskeyPrompt() {
  const [pending, setPending] = useState<Pending | null>(null)
  const [prepared, setPrepared] = useState<Prepared | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const current = useRef<Pending | null>(null)

  useEffect(() => {
    setStepUpHandler((hasPasskey) => new Promise<void>((resolve, reject) => {
      current.current?.reject(new StepUpCancelled())
      const p = { hasPasskey, resolve, reject }
      current.current = p
      setError(null)
      setPending(p)
    }))
    return () => setStepUpHandler(null)
  }, [])

  // Fetch options as soon as the sheet opens, so the tap goes straight to Face ID.
  const load = useCallback(async (hasPasskey: boolean) => {
    setPrepared(null)
    try {
      setPrepared(await prepare(hasPasskey ? 'auth' : 'register'))
    } catch (e) {
      // e.g. a passkey was added elsewhere since: confirm with it instead of adding another.
      if (e instanceof PasskeyRequired && e.hasPasskey && !hasPasskey) return load(true)
      setError((e as Error).message)
    }
  }, [])
  useEffect(() => { if (pending) void load(pending.hasPasskey) }, [pending, load])

  const close = (ok: boolean) => {
    const p = current.current
    current.current = null
    setPending(null)
    if (ok) p?.resolve()
    else p?.reject(new StepUpCancelled())
  }

  const go = async () => {
    if (!prepared) return
    setBusy(true); setError(null)
    try {
      await run(prepared)
      close(true)
    } catch (e) {
      setError(ceremonyError(e))
      void load(prepared.kind === 'auth') // challenges are single-use: get a fresh one
    } finally {
      setBusy(false)
    }
  }

  if (!pending) return null
  const setup = prepared ? prepared.kind === 'register' : !pending.hasPasskey
  const supported = passkeysSupported()
  return (
    <div className="modal-overlay passkey-overlay" onClick={() => close(false)}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <div className="sheet-handle" />
        <div className="modal-header">
          <h2 className="modal-title">{setup ? 'Protect your banks' : 'Confirm it’s you'}</h2>
          <button className="modal-close" aria-label="Cancel" onClick={() => close(false)}><X className="size-4" /></button>
        </div>
        <SheetBody className="flex flex-col items-center gap-4 p-5 pb-[max(20px,env(safe-area-inset-bottom))] text-center">
          <span className="flex size-14 items-center justify-center rounded-2xl bg-(--accent-subtle) text-(--accent)">
            {setup ? <ShieldCheck className="size-7" /> : <Fingerprint className="size-7" />}
          </span>
          <p className="max-w-sm text-[0.8824rem] text-(--text-secondary)">
            {!supported ? 'This browser can’t use passkeys. Open Piglet from your Home Screen on your phone, or in Safari or Chrome.'
              : setup ? 'Piglet asks for Face ID before connecting a bank and other sensitive changes. Set up a passkey once; it’s saved in your iCloud Keychain (or your device’s password manager).'
              : 'Use Face ID (or your device’s passkey) to continue.'}
          </p>
          {error && <p className="text-[0.7647rem] text-(--danger)">{error}</p>}
          <Button variant="approve" className="h-11 w-full max-w-sm" disabled={!supported || !prepared || busy} onClick={() => void go()}>
            {busy ? 'Checking…' : setup ? 'Set up passkey' : 'Continue with Face ID'}
          </Button>
          <button className="text-[0.7647rem] text-(--text-muted)" onClick={() => close(false)}>Not now</button>
        </SheetBody>
      </div>
    </div>
  )
}
