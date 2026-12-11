// Passkey ceremonies (WebAuthn via @simplewebauthn/browser). The server makes the options
// and verifies the result (passkeys.py); this only carries them to the authenticator.
//
// Safari wants WebAuthn to start from a tap, so callers fetch options first (prepare) and
// call run() straight from the button's click handler.
import { browserSupportsWebAuthn, startAuthentication, startRegistration } from '@simplewebauthn/browser'
import { finishPasskey, passkeyOptions } from '@/lib/api'

export type Ceremony = 'register' | 'auth'
export type Prepared = { kind: Ceremony; options: Record<string, unknown> }

export const passkeysSupported = () => browserSupportsWebAuthn()

/** Fired after a passkey is added or used, so lists elsewhere (Settings) refresh. */
export const PASSKEYS_CHANGED = 'piglet:passkeys-changed'
const changed = () => window.dispatchEvent(new Event(PASSKEYS_CHANGED))

export async function prepare(kind: Ceremony): Promise<Prepared> {
  return { kind, options: (await passkeyOptions(kind)).options }
}

/** A label for the passkey list, e.g. "iPhone" or "Mac". */
export function deviceName(): string {
  const ua = navigator.userAgent
  return /iPhone/.test(ua) ? 'iPhone' : /iPad/.test(ua) ? 'iPad' : /Android/.test(ua) ? 'Android'
    : /Mac/.test(ua) ? 'Mac' : /Windows/.test(ua) ? 'Windows' : 'Passkey'
}

/** Run a prepared ceremony; resolves once the server has verified it. */
export async function run(p: Prepared): Promise<void> {
  if (p.kind === 'register') {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const credential = await startRegistration({ optionsJSON: p.options as any })
    await finishPasskey('register', credential, deviceName())
    changed()
  } else {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const credential = await startAuthentication({ optionsJSON: p.options as any })
    await finishPasskey('auth', credential)
    changed() // "last used" moved
  }
}

/** Friendly text for a failed ceremony (the OS sheet was closed, timed out, …). */
export function ceremonyError(e: unknown): string {
  const name = (e as { name?: string })?.name
  if (name === 'NotAllowedError' || name === 'AbortError') return 'Face ID was cancelled or timed out. Try again.'
  if (name === 'InvalidStateError') return 'This device already has a Piglet passkey.'
  return (e as Error)?.message || 'That didn’t work. Try again.'
}
