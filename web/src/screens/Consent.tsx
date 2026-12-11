// Before anything is collected: what Piglet does with your data, and agreeing to the privacy
// policy (privacy.py). Shown after sign-in until you agree, and again if the policy changes.
import { useState } from 'react'
import { Building2, EyeOff, Sparkles, Trash2 } from 'lucide-react'
import { PigletLogo } from '@/components/PigletLogo'
import { Button } from '@/components/ui/button'
import { acceptPrivacy, alertError, PRIVACY_URL, signOut, TERMS_URL, type Account0 } from '@/lib/api'

const POINTS = [
  { icon: Building2, text: 'Piglet reads the balances and transactions of the banks you connect through Plaid. It never sees your bank password and can’t move money.' },
  { icon: EyeOff, text: 'You choose which accounts the people in your space see. Private accounts and private chats stay yours.' },
  { icon: Sparkles, text: 'To answer you, Piglet sends your question and the data it looks up to Anthropic’s AI model, which doesn’t train on it. Your data is never sold or used for ads.' },
  { icon: Trash2, text: 'Disconnect a bank, leave a space or delete your account at any time, and that data is deleted.' },
]

export function Consent({ account, onDone }: { account: Account0; onDone: () => void }) {
  const [agreed, setAgreed] = useState(false)
  const [busy, setBusy] = useState(false)
  const renewed = account.spaces.length > 0 // already using Piglet: the policy changed

  const go = async () => {
    setBusy(true)
    try { await acceptPrivacy(account.privacy.version); onDone() } catch (e) { alertError(e) } finally { setBusy(false) }
  }

  return (
    <div className="flex flex-1 flex-col overflow-y-auto px-4 pb-[max(16px,env(safe-area-inset-bottom))] pt-[max(24px,env(safe-area-inset-top))]">
      <div className="settings mx-auto flex w-full max-w-md flex-col gap-6">
        <div className="flex flex-col items-center gap-3 pt-6 text-center">
          <PigletLogo size={72} />
          <h1 className="font-display text-3xl text-(--brand)">{renewed ? 'Our terms and privacy policy changed' : 'Your data, your call'}</h1>
          <p className="max-w-sm text-[0.8824rem] text-(--text-secondary)">
            {renewed ? 'Please read and agree to the updated terms and policy to keep using Piglet.' : 'Before you start, here’s what Piglet does with your information.'}
          </p>
        </div>
        <ul className="flex flex-col gap-4">
          {POINTS.map(({ icon: I, text }) => (
            <li key={text} className="flex gap-3 text-[0.8824rem] text-(--text-secondary)">
              <span className="flex h-[1lh] shrink-0 items-center">{/* centered on the first line */}
                <span className="flex size-8 items-center justify-center rounded-xl bg-(--accent-subtle) text-(--accent)"><I className="size-4" /></span>
              </span>
              <span>{text}</span>
            </li>
          ))}
        </ul>
        <label className="flex items-start gap-3 rounded-(--radius) bg-(--bg-inset) p-3 text-[0.8824rem]">
          <input type="checkbox" className="mt-0.5 size-5 shrink-0 accent-(--accent)" checked={agreed}
            onChange={(e) => setAgreed(e.target.checked)} />
          <span>I’ve read and agree to the{' '}
            <a href={TERMS_URL} target="_blank" rel="noopener" className="text-(--accent) underline">Terms of Service</a> and the{' '}
            <a href={PRIVACY_URL} target="_blank" rel="noopener" className="text-(--accent) underline">Privacy Policy</a>,
            and I consent to Piglet collecting, using and storing my data as it describes.</span>
        </label>
        <Button variant="approve" className="h-11 w-full" disabled={!agreed || busy} onClick={() => void go()}>
          {busy ? 'Saving…' : 'Agree and continue'}
        </Button>
        <button className="self-center text-[0.7647rem] text-(--text-muted) underline"
          onClick={() => void signOut().finally(() => onDone())}>
          Not now, sign out ({account.user.email})
        </button>
      </div>
    </div>
  )
}
