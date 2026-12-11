// Plaid Link. The script must load from Plaid's CDN (never bundled); the server's CSP allows
// exactly that script, its iframe, and Plaid's API hosts.

type Handler = { open: () => void; destroy: () => void }
type PlaidGlobal = {
  create: (cfg: {
    token: string
    receivedRedirectUri?: string
    onSuccess: (publicToken: string, metadata: LinkMetadata) => void
    onExit: (err: { display_message?: string | null; error_message?: string } | null) => void
  }) => Handler
}
type LinkMetadata = {
  institution?: { name?: string; institution_id?: string } | null
  accounts?: { name?: string; mask?: string | null }[]
}
/** What the server's duplicate check needs from Link (names and masks, never numbers). */
export type LinkHints = { institution_id: string | null; accounts: { name: string; mask: string | null }[] }
declare global { interface Window { Plaid?: PlaidGlobal } }

const SRC = 'https://cdn.plaid.com/link/v2/stable/link-initialize.js'
let loading: Promise<PlaidGlobal> | null = null

function loadPlaid(): Promise<PlaidGlobal> {
  if (window.Plaid) return Promise.resolve(window.Plaid)
  loading ??= new Promise<PlaidGlobal>((resolve, reject) => {
    const s = document.createElement('script')
    s.src = SRC
    s.async = true
    s.onload = () => (window.Plaid ? resolve(window.Plaid) : reject(new Error('Plaid Link failed to load')))
    s.onerror = () => { loading = null; reject(new Error("Couldn't load Plaid Link. Check your connection.")) }
    document.head.appendChild(s)
  })
  return loading
}

export type LinkResult = { publicToken: string; institution: string | null; hints: LinkHints }

// Banks with their own sign-in page (OAuth) leave the app and come back to /app/oauth, which
// reopens Link with the same token (screens/OAuthReturn.tsx). This remembers what was going on.
// localStorage, not sessionStorage: an installed iPhone app may come back in a fresh page.
export type PendingLink = { token: string; spaceId: string; connectionId?: string; kind?: 'banks' | 'investments'; at: number }
const PENDING = 'piglet:link-pending'
const PENDING_TTL = 30 * 60 * 1000 // link tokens last 30 minutes

function remember(p: PendingLink | null) {
  try {
    if (p) localStorage.setItem(PENDING, JSON.stringify(p))
    else localStorage.removeItem(PENDING)
  } catch { /* storage unavailable: OAuth banks just can't resume */ }
}

/** The Link session an OAuth bank returned from, if it's recent (and forget it). */
export function takePendingLink(): PendingLink | null {
  try {
    const raw = localStorage.getItem(PENDING)
    localStorage.removeItem(PENDING)
    const p = raw ? (JSON.parse(raw) as PendingLink) : null
    return p && typeof p.token === 'string' && Date.now() - p.at < PENDING_TTL ? p : null
  } catch { return null }
}

/** Open Link with a link token. Resolves with the public token, or null if the person closed it.
 * ``context`` (a new link or a reconnect) is kept in case the bank's sign-in leaves the app;
 * ``receivedRedirectUri`` resumes Link after it comes back. */
export async function runLink(token: string, opts: {
  context?: { spaceId: string; connectionId?: string; kind?: 'banks' | 'investments' }; receivedRedirectUri?: string
} = {}): Promise<LinkResult | null> {
  const Plaid = await loadPlaid()
  if (opts.context) remember({ token, ...opts.context, at: Date.now() })
  return new Promise((resolve, reject) => {
    const handler = Plaid.create({
      token,
      ...(opts.receivedRedirectUri ? { receivedRedirectUri: opts.receivedRedirectUri } : {}),
      onSuccess: (publicToken, metadata) => {
        remember(null)
        handler.destroy()
        resolve({
          publicToken,
          institution: metadata.institution?.name ?? null,
          hints: {
            institution_id: metadata.institution?.institution_id ?? null,
            accounts: (metadata.accounts ?? []).filter((a) => a.name).map((a) => ({ name: a.name!, mask: a.mask ?? null })),
          },
        })
      },
      onExit: (err) => {
        remember(null)
        handler.destroy()
        if (err) reject(new Error(err.display_message || err.error_message || 'The bank connection was interrupted.'))
        else resolve(null)
      },
    })
    handler.open()
  })
}
