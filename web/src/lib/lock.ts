// The app lock (passkeys.py). The server refuses data to a session that hasn't had a passkey
// check in the last minute, and every request while the app is open keeps it unlocked. Here:
// - a request that comes back "locked" waits for the lock screen, then retries (nothing is lost,
//   say, finishing a bank connection);
// - while the app is on screen it pings so reading without tapping doesn't lock it;
// - when it's hidden, a cover goes up (so the app switcher's snapshot shows no money), and coming
//   back after more than a minute shows the lock screen straight away.

export const LOCK_SECONDS = 60
const PING_MS = 25_000

export type LockState = { locked: false; covered: boolean } | { locked: true; hasPasskey: boolean }

let state: LockState = { locked: false, covered: false }
// Whether the server enforces the lock (me.passkeys.required). It doesn't with
// PASSKEYS_REQUIRED=false or in dev without Google, and then only its own 403 "locked" locks.
let enforced = false
export const setLockEnforced = (on: boolean) => { enforced = on }
let unlocked: Promise<void> | null = null
let resolveUnlocked: (() => void) | null = null
const listeners = new Set<(s: LockState) => void>()

const set = (s: LockState) => { state = s; listeners.forEach((l) => l(s)) }
export const lockState = () => state
export function onLockChange(l: (s: LockState) => void): () => void {
  listeners.add(l)
  return () => { listeners.delete(l) }
}

/** Show the lock screen; resolves when someone unlocks it. */
export function lock(hasPasskey: boolean): Promise<void> {
  if (!state.locked || state.hasPasskey !== hasPasskey) set({ locked: true, hasPasskey })
  if (!unlocked) unlocked = new Promise((r) => { resolveUnlocked = r })
  return unlocked
}

/** The lock screen's passkey check passed. */
export function unlock(): void {
  set({ locked: false, covered: false })
  resolveUnlocked?.()
  unlocked = null; resolveUnlocked = null
}

let started = false
/** Start the keep-alive and the background cover (once, from App). */
export function startLock(ping: () => Promise<unknown>): void {
  if (started) return
  started = true
  let hiddenAt: number | null = null
  setInterval(() => {
    if (document.visibilityState === 'visible' && !state.locked) void ping().catch(() => {})
  }, PING_MS)
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') {
      hiddenAt = Date.now()
      if (!state.locked) set({ locked: false, covered: true })
      return
    }
    const away = hiddenAt === null ? 0 : Date.now() - hiddenAt
    hiddenAt = null
    if (state.locked) return
    if (enforced && away > LOCK_SECONDS * 1000) {
      void lock(true) // the server agrees by now; this just skips a flash of the app
    } else {
      set({ locked: false, covered: false })
      void ping().catch(() => {}) // and finds out if it locked anyway (say, another tab)
    }
  })
}
