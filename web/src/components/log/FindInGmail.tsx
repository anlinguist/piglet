// "Find in Gmail" for a purchase: emails about it from the day it was made (its authorized
// date), so whoever's sorting it can see what was bought. Amazon gets its "Ordered: …" emails
// (they often don't show the amount charged); anywhere else, emails mentioning the merchant. Gmail's app can't
// be opened to a search by link, so on iPhone the search is copied and the app opened, to paste
// into its search bar; "Safari" (or a computer) opens Gmail on the web with the search run.
// Nothing is sent anywhere until it's tapped.
import { useState } from 'react'
import { Mail } from 'lucide-react'
import { isIOS } from '@/lib/push'

let account = ''
/** The Google account people sign in with (App sets it), so the web link opens the right inbox. */
export const setGmailAccount = (email: string) => { account = email }

const isAmazon = (merchant: string) => /amazon|amzn/i.test(merchant)

/** "SQ *CORNER SALON #12" -> "CORNER SALON": card processors' prefixes and store numbers don't
 *  appear in receipts. */
function cleanMerchant(merchant: string): string {
  return merchant.replace(/^(sq|tst|sp|py|pp|paypal|ic|dd|doordash|in)\s*\*\s*/i, '')
    .replace(/[#*]\s*\d+.*$/, '').replace(/\s+\d{3,}.*$/, '').replace(/["\\]/g, '').trim()
}

function query(merchant: string, date: string): string {
  const day = (offset: number) => {
    const d = new Date(`${date}T12:00:00`)
    d.setDate(d.getDate() + offset)
    return `${d.getFullYear()}/${String(d.getMonth() + 1).padStart(2, '0')}/${String(d.getDate()).padStart(2, '0')}`
  }
  // That day only (before: is exclusive).
  const when = `after:${day(0)} before:${day(1)}`
  return isAmazon(merchant) ? `from:amazon.com ordered ${when}` : `"${cleanMerchant(merchant)}" ${when}`
}

export function FindInGmail({ merchant, date }: {
  merchant: string | null | undefined; amountMinor?: number; date: string
}) {
  const [copied, setCopied] = useState(false)
  if (!merchant || !cleanMerchant(merchant)) return null
  const q = query(merchant, date)
  const web = `https://mail.google.com/mail/${account ? `?authuser=${encodeURIComponent(account)}` : 'u/0/'}#search/${encodeURIComponent(q)}`
  const openApp = async () => {
    try { await navigator.clipboard.writeText(q) } catch { window.open(web, '_blank', 'noopener'); return }
    setCopied(true)
    setTimeout(() => { window.location.href = 'googlegmail://' }, 600)  // long enough to read "Copied"
  }
  if (!isIOS()) {
    return (
      <a href={web} target="_blank" rel="noopener noreferrer"
        className="inline-flex items-center gap-1 text-[0.7059rem] text-(--accent)">
        <Mail className="size-3.5" /> Find the receipt in Gmail
      </a>
    )
  }
  return (
    <span className="inline-flex flex-wrap items-center gap-x-2 gap-y-1 text-[0.7059rem]">
      <button onClick={() => void openApp()} className="inline-flex items-center gap-1 text-(--accent)">
        <Mail className="size-3.5" /> {copied ? 'Search copied. Paste it in Gmail’s search bar' : 'Find the receipt in Gmail'}
      </button>
      {!copied && <a href={web} target="_blank" rel="noopener noreferrer" className="text-muted-foreground underline">Safari</a>}
    </span>
  )
}
