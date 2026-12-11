// Money arrives from the API in minor units (cents), negative = money out.

export function fmtMoney(minor: number | null | undefined, currency = 'USD', opts: { sign?: boolean; whole?: boolean } = {}): string {
  if (minor == null) return '—'
  const zeroDecimal = currency === 'JPY' || currency === 'KRW'
  const value = zeroDecimal ? minor : minor / 100
  const s = new Intl.NumberFormat(undefined, {
    style: 'currency', currency,
    minimumFractionDigits: opts.whole || zeroDecimal ? 0 : 2,
    maximumFractionDigits: opts.whole || zeroDecimal ? 0 : 2,
  }).format(Math.abs(value))
  if (value < 0) return `−${s}`
  return opts.sign && value > 0 ? `+${s}` : s
}

export function thisMonth(d = new Date()): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
}

export function relTime(ts: number): string {
  const diff = Date.now() - ts * 1000
  const min = Math.floor(diff / 60_000)
  const hr = Math.floor(diff / 3_600_000)
  const days = Math.floor(diff / 86_400_000)
  if (min < 1) return 'Just now'
  if (min < 60) return `${min}m ago`
  if (hr < 24) return `${hr}h ago`
  if (days < 7) return `${days}d ago`
  return new Date(ts * 1000).toLocaleDateString([], { month: 'short', day: 'numeric' })
}
