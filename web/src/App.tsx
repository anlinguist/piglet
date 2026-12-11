import { useCallback, useEffect, useState } from 'react'
import { AuthError, getAccount, getSpace, keepAlive, relock, setSpace, type Account0, type Me } from './lib/api'
import { setLockEnforced, startLock } from './lib/lock'
import { LockScreen } from './components/LockScreen'
import { setGmailAccount } from './components/log/FindInGmail'
import { isIOS, isStandalone, relinkPush } from './lib/push'
import { Home } from './screens/Home'
import { InstallPrompt } from './screens/InstallPrompt'
import { Consent } from './screens/Consent'
import { OAuthReturn } from './screens/OAuthReturn'
import { Setup } from './screens/Setup'
import { SignIn } from './screens/SignIn'
import { PasskeyPrompt } from './components/PasskeyPrompt'
import { PigletLogo } from './components/PigletLogo'

type State =
  | { kind: 'loading' }
  | { kind: 'install' }
  | { kind: 'signin'; error: string | null }
  | { kind: 'oauth' }
  | { kind: 'consent'; account: Account0 }
  | { kind: 'setup'; account: Account0 }
  | { kind: 'home'; me: Me }
  | { kind: 'error'; message: string }

const SPACE_ID = /^sp_[0-9A-Z]{26}$/

// Opening the app fresh locks it before anything loads (lib/lock.ts), however recently it was used.
let opened: Promise<unknown> | null = null

/** Which space to open: a ?space= link, else the last one you used, else your first. */
function pickSpace(account: Account0, wanted: string | null): string {
  const ids = account.spaces.map((s) => s.id)
  for (const id of [wanted, account.last_space_id]) if (id && ids.includes(id)) return id
  return ids[0]!
}

export function App() {
  const [state, setState] = useState<State>({ kind: 'loading' })
  const [skipInstall, setSkipInstall] = useState(false)

  const load = useCallback(async (spaceId?: string) => {
    const params = new URLSearchParams(window.location.search)
    const authError = params.get('auth_error')
    const linked = params.get('space')
    if (authError || linked) {
      params.delete('auth_error'); params.delete('space')
      const rest = params.toString()
      window.history.replaceState(null, '', `/app/${rest ? `?${rest}` : ''}`)
    }
    // Back from a bank's own sign-in page: finish Plaid Link first (screens/OAuthReturn.tsx).
    if (window.location.pathname === '/app/oauth') {
      setState({ kind: 'oauth' })
      return
    }
    // The installed Home Screen app keeps its own cookies, so on iOS sign in there.
    if (isIOS() && !isStandalone() && !skipInstall) {
      setState({ kind: 'install' })
      return
    }
    try {
      opened ??= relock().catch(() => {}) // signed out: nothing to lock
      await opened
      const account = await getAccount()
      setGmailAccount(account.user.email)
      setLockEnforced(account.passkeys.required)
      if (account.push.available) void relinkPush()
      if (!account.privacy.accepted) {
        setState({ kind: 'consent', account })
        return
      }
      if (account.spaces.length === 0) {
        setState({ kind: 'setup', account })
        return
      }
      const id = pickSpace(account, spaceId ?? (linked && SPACE_ID.test(linked) ? linked : null))
      setSpace(id)
      const space = await getSpace(id)
      setState({ kind: 'home', me: { ...account, ...space } })
    } catch (e) {
      if (e instanceof AuthError) setState({ kind: 'signin', error: authError })
      else setState({ kind: 'error', message: (e as Error).message })
    }
  }, [skipInstall])

  useEffect(() => { void load() }, [load])
  useEffect(() => startLock(keepAlive), [])

  const finishOAuth = useCallback((spaceId?: string) => {
    window.history.replaceState(null, '', '/app/')
    void load(spaceId)
  }, [load])

  return (
    <div className="app-shell">
      <PasskeyPrompt />
      <LockScreen />
      {state.kind === 'loading' && (
        <div className="flex flex-1 items-center justify-center"><PigletLogo size={48} thinking /></div>
      )}
      {state.kind === 'install' && <InstallPrompt onSkip={() => setSkipInstall(true)} />}
      {state.kind === 'signin' && <SignIn error={state.error} />}
      {state.kind === 'oauth' && <OAuthReturn onDone={finishOAuth} />}
      {state.kind === 'consent' && <Consent account={state.account} onDone={() => void load()} />}
      {state.kind === 'setup' && <Setup account={state.account} onDone={(id) => void load(id)} />}
      {state.kind === 'home' && (
        <Home key={state.me.space.id} me={state.me} onChange={() => void load(state.me.space.id)}
          onSwitch={(id) => void load(id)} />
      )}
      {state.kind === 'error' && (
        <div className="flex flex-1 flex-col items-center justify-center gap-3 p-6 text-center">
          <PigletLogo size={40} />
          <p className="text-(--text-secondary)">Something went wrong: {state.message}</p>
          <button className="underline" onClick={() => void load()}>Try again</button>
        </div>
      )}
    </div>
  )
}
