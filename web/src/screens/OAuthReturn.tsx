// /app/oauth: a bank with its own sign-in page (OAuth) sends people back here. Plaid Link is
// reopened with the same link token and the page's URL, it finishes, and then the bank is
// linked (or reconnected) exactly as it would have been in Settings.
import { useEffect, useRef, useState } from 'react'
import { PigletLogo } from '@/components/PigletLogo'
import { Button } from '@/components/ui/button'
import { exchangeToken, reconnected, setSpace } from '@/lib/api'
import { runLink, takePendingLink } from '@/lib/plaid'

type Phase = { kind: 'working' } | { kind: 'done'; text: string } | { kind: 'failed'; text: string }

export function OAuthReturn({ onDone }: { onDone: (spaceId?: string) => void }) {
  const [phase, setPhase] = useState<Phase>({ kind: 'working' })
  const space = useRef<string | undefined>(undefined)
  const started = useRef(false)

  useEffect(() => {
    if (started.current) return // StrictMode runs effects twice; the pending link is single use
    started.current = true
    const pending = takePendingLink()
    if (!pending) {
      setPhase({ kind: 'failed', text: 'That bank sign-in expired or was opened somewhere else. Connect the bank again from Settings.' })
      return
    }
    space.current = pending.spaceId
    setSpace(pending.spaceId)
    void (async () => {
      try {
        const res = await runLink(pending.token, { receivedRedirectUri: window.location.href })
        if (!res) { onDone(pending.spaceId); return } // closed Link: nothing to do
        if (pending.connectionId) {
          await reconnected(pending.connectionId)
          setPhase({ kind: 'done', text: `${res.institution ?? 'Your bank'} is reconnected.` })
        } else {
          await exchangeToken(res.publicToken, res.hints, pending.kind ?? 'banks')
          setPhase({ kind: 'done', text: `Connected ${res.institution ?? 'your bank'}. Its accounts are shared with your space; you can make any of them private in Settings.` })
        }
      } catch (e) {
        setPhase({ kind: 'failed', text: (e as Error).message })
      }
    })()
  }, [onDone])

  return (
    <div className="flex flex-1 flex-col items-center justify-center gap-5 p-6 text-center">
      <PigletLogo size={64} thinking={phase.kind === 'working'} />
      {phase.kind === 'working' && <p className="text-(--text-secondary)">Finishing with your bank…</p>}
      {phase.kind !== 'working' && (
        <>
          <p className={`max-w-sm ${phase.kind === 'failed' ? 'text-(--danger)' : 'text-(--text-secondary)'}`}>{phase.text}</p>
          <Button variant="primary" className="h-11 px-6" onClick={() => onDone(space.current)}>Continue</Button>
        </>
      )}
    </div>
  )
}
