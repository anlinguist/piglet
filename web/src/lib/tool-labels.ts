// Friendly labels for Piglet's tool calls (raw params/results stay behind the expand toggle).

function day(s: unknown): string {
  if (typeof s !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(s)) return ''
  return new Date(`${s}T12:00:00`).toLocaleDateString([], { month: 'short', day: 'numeric' })
}

function range(p: Record<string, unknown>): string {
  const a = day(p.date_from), b = day(p.date_to)
  return a && b ? ` (${a} – ${b})` : a ? ` (from ${a})` : b ? ` (to ${b})` : ''
}

export function toolLabel(name: string, p: Record<string, unknown>): string {
  switch (name) {
    case 'accounts': return 'Checked your accounts'
    case 'transactions': return (typeof p.query === 'string' && p.query ? `Searched transactions for “${p.query}”` : 'Looked through transactions') + range(p)
    case 'show_transactions': return 'Pulling up transactions'
    case 'show_spending': return 'Charting spending'
    case 'recurring': return 'Checked subscriptions and bills'
    case 'show_recurring': return 'Listing subscriptions and bills'
    case 'spending': return `Added up spending by ${p.group_by ?? 'category'}${range(p)}`
    case 'cash_flow': return `Worked out income and spending${range(p)}`
    case 'piggy_banks': return `Checked the piggy banks${typeof p.month === 'string' ? ` for ${p.month}` : ''}`
    case 'categories': return 'Looked at your categories'
    case 'goals': return 'Checked your goals'
    case 'remember': return 'Saved a note to memory'
    case 'read_file': return 'Opened the file again'
    default: return name.replace(/_/g, ' ')
  }
}

export const TOOL_GROUP_RUNNING = 'Looking at your accounts…'
export const toolGroupDone = (n: number) => `Checked ${n} things`
