// Piglet's one screen, for the open space. It opens on home: this month's piggy banks, big, and
// little else (the quiet "to sort" and Subscriptions & bills rows, one attention line when
// something needs you, which opens a sheet of those things to handle in place, and the
// composer). Focusing the composer turns home into the space's log in one motion (lib/fly.ts: the pigs lift away and the log
// rises in; there are no pigs in the log): Piglet's summaries and heads-ups plus a card for every
// conversation. Typing there starts a new conversation (shared or just you). "Done", Escape, or
// closing the keyboard with nothing typed goes back home. Without a bank there's no home; the
// log (and its "Connect a bank") is all there is. Conversations open in place over whichever of
// the two you were on, and the header goes back to it.
// On the log, the header title opens the space switcher. In a space of one, the shared/private
// wording is hidden since there's nobody else to hide from. A real space's log starts with a
// "Getting started" card until its steps are done; a demo has a "Demo" chip in the header.
// Someone who joined a space by invite sees its log from when they joined; anything older waits
// behind "Earlier in {space}".
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { flushSync } from 'react-dom'
import { ChevronDown, ChevronLeft, ChevronUp, Info, Lock, Sparkles, Users, X } from 'lucide-react'
import { Avatar } from '@/components/Avatar'
import { PigletLogo } from '@/components/PigletLogo'
import { type SettingsSection, SettingsPanels } from '@/components/SettingsSheet'
import { ThreadsSheet } from '@/components/ThreadsSheet'
import { SpacesSheet } from '@/components/spaces/SpacesSheet'
import { DemoSheet, isDemo } from '@/components/demo/Demo'
import { GettingStartedSheet } from '@/components/log/GettingStarted'
import { InviteSheet } from '@/components/settings/InviteSheet'
import { NotificationSettings } from '@/components/settings/Notifications'
import { StackedSheet } from '@/components/ui/stacked-sheet'
import { Composer } from '@/components/chat/Composer'
import { EmptyHero } from '@/components/chat/EmptyHero'
import { MessageBubble, ThreadLinks } from '@/components/chat/MessageBubble'
import { MessageMenu, type MenuTarget } from '@/components/chat/MessageMenu'
import { DisplayCard } from '@/components/chat/DisplayCard'
import { ProposalCard } from '@/components/chat/ProposalCard'
import { ThreadPeek } from '@/components/chat/ThreadPeek'
import { ToolCallCard, ToolCallGroup } from '@/components/chat/ToolCallCard'
import { PiggyHome, PiggyHomeEmpty, type PigChoice } from '@/components/log/PiggyBanks'
import { PiggyBankSheet } from '@/components/log/PiggyBankSheet'
import { GoalSheet } from '@/components/log/GoalSheet'
import { SortSheet } from '@/components/log/SortSheet'
import { AttentionSheet, type AttentionItem, type SortQuestion } from '@/components/log/AttentionSheet'
import type { SortAnswer } from '@/components/log/SortButtons'
import { RecapScreen } from '@/components/log/RecapScreen'
import { SubscriptionsSheet, type Recurring } from '@/components/log/SubscriptionsSheet'
import { MoneySheet } from '@/components/log/MoneySheet'
import { DayDivider, PigletEntry, ThreadCard } from '@/components/log/LogCards'
import { Button } from '@/components/ui/button'
import { useDesktop } from '@/hooks/useDesktop'
import { useEdgeSwipe } from '@/hooks/useEdgeSwipe'
import { useLongPress } from '@/hooks/useLongPress'
import { useSheetDrag } from '@/hooks/useSheetDrag'
import { useThread, type ChatItem, type ChatMessage, type ProposalItem, type ToolCall } from '@/hooks/useThread'
import { alertError, type Attachment, createThread, deleteThread, dismissGettingStarted, getAttention, getLog, getToSort, getPiggyBanks, getRecurring, getForecast, type Forecast, savePigOrder, listThreads, type AttentionProposal, type GettingStartedStep, type LogEntry, type Me, type PiggyBankRow, type PiggyBanks as PiggyStatus, type PiggyView, type Thread, updateThread, type ToSort } from '@/lib/api'
import { hapticTap } from '@/lib/haptics'
import { thisMonth } from '@/lib/money'
import { openLive } from '@/lib/stream'
import { fly, pigSnapshots, reducedMotion } from '@/lib/fly'
import { SheetBody } from '@/components/ui/sheet-body'

const LOG_SUGGESTIONS = {
  shared: ['How did we do on spending last month?', 'What subscriptions are we paying for?',
    'Set up piggy banks based on what we usually spend.'],
  solo: ['How did I do on spending last month?', 'What subscriptions am I paying for?',
    'Set up piggy banks based on what I usually spend.'],
}
const THREAD_SUGGESTIONS = ['What did we spend on dining this month?', 'Any unusual charges lately?', 'How much did we save last month?']

// 'log' is the base view, which is home or the log (Mode); a conversation or draft opens over it.
type View = { kind: 'log' } | { kind: 'thread'; id: string } | { kind: 'draft'; seed: LogEntry | null }
type Mode = 'home' | 'log'
type Sheet = 'settings' | 'threads' | 'spaces' | 'pig' | 'sort' | 'subscriptions' | 'money' | 'demo' | 'attention'
type Row =
  | { kind: 'message'; item: ChatMessage; label: string | null; mine: boolean; picture?: string }
  | { kind: 'tool'; item: ToolCall }
  | { kind: 'group'; items: ToolCall[] }
  | { kind: 'proposal'; item: Extract<ChatItem, { kind: 'proposal' }> }
  | { kind: 'display'; item: Extract<ChatItem, { kind: 'display' }> }

const NO_ITEMS: ChatItem[] = []

/** A "Which piggy bank?" nobody has answered yet. */
const openSort = (e: LogEntry) => {
  if (e.label !== 'sort_purchase') return false
  const sort = e.payload?.sort as { answer?: unknown; canceled?: boolean } | undefined
  return !!sort && !sort.answer && !sort.canceled
}
/** Where this device keeps the newest log entry it has shown you in a space ("3 new updates"). */
/** Piggy banks in the order of ``ids`` (any not in it keep their place after those). */
const inOrder = (pigs: PiggyBankRow[], ids: string[]) => {
  const at = new Map(ids.map((id, i) => [id, i]))
  return [...pigs].sort((a, b) => (at.get(a.id) ?? ids.length) - (at.get(b.id) ?? ids.length))
}
const seenKey = (space: string) => `piglet:log-seen:${space}`
const pigViewKey = (space: string) => `piglet:pig-view:${space}`
const pigSavedKey = (space: string) => `piglet:pig-views-saved:${space}`

export function Home({ me, onChange, onSwitch }: { me: Me; onChange: () => void; onSwitch: (spaceId: string) => void }) {
  // Home or the log. Links into the app land on the log: ?view=log (Piglet's notifications) and
  // a conversation's ?thread= (whose back button then goes to the log).
  const [mode, setMode] = useState<Mode>(() => {
    const q = new URLSearchParams(window.location.search)
    const log = q.get('view') === 'log' || !!q.get('thread') || !!q.get('recap')
    if (q.has('view')) {
      q.delete('view')
      window.history.replaceState(null, '', `/app/${q.size ? `?${q}` : ''}`)
    }
    return log ? 'log' : 'home'
  })
  // Deep link: /app/?recap=YYYY-MM (the monthly recap's notification opens it).
  const [recap, setRecap] = useState<string | null>(() => {
    const m = new URLSearchParams(window.location.search).get('recap')
    if (m) window.history.replaceState(null, '', '/app/')
    return m && /^\d{4}-\d{2}$/.test(m) ? m : null
  })
  // Deep link: /app/?thread=<id> (notifications open a conversation this way).
  const [view, setView] = useState<View>(() => {
    const id = new URLSearchParams(window.location.search).get('thread')
    if (id) window.history.replaceState(null, '', '/app/')
    return id && /^th_[0-9A-Z]{26}$/.test(id) ? { kind: 'thread', id } : { kind: 'log' }
  })
  const [threads, setThreads] = useState<Thread[]>([])
  // Proposals you can decide (server-built: conversation.attention_proposals), for home's attention line and sheet.
  const [attn, setAttn] = useState<AttentionProposal[]>([])
  const fetchAttention = useCallback(() => void getAttention().then((r) => setAttn(r.proposals), () => {}), [])
  const [log, setLog] = useState<LogEntry[] | null>(null)
  const logRef = useRef(log)
  logRef.current = log
  const [logMore, setLogMore] = useState(false)         // older entries than the oldest loaded exist
  const [logEarlier, setLogEarlier] = useState(false)   // some predate your joining (the server says)
  const [showEarlier, setShowEarlier] = useState(false) // "Earlier in …" tapped: for this visit
  const [earlierBusy, setEarlierBusy] = useState(false)
  const [pigs, setPigs] = useState<PiggyStatus | null>(null)
  // How you view the piggy banks on this device: Month, or the other way (Week; Mine once you've
  // set views up with Piglet). Unchosen, it's Mine if you have views, else Month. Kept in
  // localStorage (try/catch: without it, it's just not remembered), along with whether you had views
  // last time, so the first load asks for the right thing.
  const [pigChoice, setPigChoice] = useState<PigChoice | null>(() => {
    try { const v = window.localStorage.getItem(pigViewKey(me.space.id)); return v === 'alt' || v === 'month' ? v : null } catch { return null }
  })
  const [pigsSaved, setPigsSaved] = useState(() => {
    try { return window.localStorage.getItem(pigSavedKey(me.space.id)) === '1' } catch { return false }
  })
  const choice: PigChoice = pigChoice ?? (pigsSaved ? 'alt' : 'month')
  const pigView: PiggyView = choice === 'month' ? 'month' : pigsSaved ? 'mine' : 'week'
  const pigViewRef = useRef(pigView)
  pigViewRef.current = pigView
  // An order you just dragged into, until the server has it: a reload meanwhile keeps showing it.
  const pendingOrder = useRef<string[] | null>(null)
  const takePigs = useCallback((r: PiggyStatus) => {
    const order = pendingOrder.current
    setPigs(order ? { ...r, piggy_banks: inOrder(r.piggy_banks, order) } : r)
    const saved = !!r.view?.saved
    setPigsSaved(saved)
    try { window.localStorage.setItem(pigSavedKey(me.space.id), saved ? '1' : '0') } catch { /* not kept: fine */ }
  }, [me.space.id])
  // Ask for this month as you view it; a response for a view you've since switched away from is dropped.
  // The purchases waiting to be sorted, for "things need you" (home only shows their count).
  const [toSort, setToSort] = useState<ToSort[]>([])
  const toSortCount = pigs?.to_sort?.count ?? 0
  useEffect(() => {
    if (!toSortCount) { setToSort([]); return }
    void getToSort(thisMonth()).then((r) => setToSort(r.purchases), () => {})
  }, [toSortCount])
  const loadPigs = useCallback(() => {
    const asked = pigViewRef.current
    return getPiggyBanks(thisMonth(), asked).then((r) => { if (asked === pigViewRef.current) takePigs(r) }, () => {})
  }, [takePigs])
  const choosePigs = (c: PigChoice) => {
    setPigChoice(c)
    try { window.localStorage.setItem(pigViewKey(me.space.id), c) } catch { /* not kept: fine */ }
  }
  // A new choice, or finding out you now have views (or no longer do), loads the piggy banks again.
  const firstPigView = useRef(true)
  useEffect(() => {
    if (firstPigView.current) { firstPigView.current = false; return }
    void loadPigs()
  }, [pigView, loadPigs])
  // Your own order (long-press and drag on home, or the pig sheet's Move buttons): shown at once,
  // saved, and put back with a note if saving fails.
  const reorderPigs = useCallback((ids: string[]) => {
    pendingOrder.current = ids
    setPigs((cur) => cur && { ...cur, piggy_banks: inOrder(cur.piggy_banks, ids) })
    savePigOrder(ids).then(() => {
      if (pendingOrder.current === ids) pendingOrder.current = null
    }, () => {
      if (pendingOrder.current !== ids) return
      pendingOrder.current = null
      showToastRef.current('Couldn’t save that order. Try again.')
      void loadPigs()
    })
  }, [loadPigs])
  const [recurring, setRecurring] = useState<Recurring | null>(null)
  const [forecast, setForecast] = useState<Forecast | null>(null)
  const pigById = useMemo(() => Object.fromEntries((pigs?.piggy_banks ?? []).map((p) => [p.id, p])), [pigs])
  const [audience, setAudience] = useState<'shared' | 'private'>('shared')
  const [sheet, setSheet] = useState<Sheet | null>(null)
  const [pig, setPig] = useState<PiggyBankRow | null>(null)
  const [closing, setClosing] = useState(false)
  const [busy, setBusy] = useState(false)
  const [draft, setDraft] = useState<{ text: string; n: number } | null>(null)
  const [toast, setToast] = useState<{ msg: string; n: number } | null>(null)
  const showToast = useCallback((msg: string) => setToast((t) => ({ msg, n: (t?.n ?? 0) + 1 })), [])
  const showToastRef = useRef(showToast)
  const feed = useRef<HTMLDivElement | null>(null)
  const atBottom = useRef(true)
  // The keyboard opening (iOS shrinks the visual viewport, so the app's frame and this feed get
  // shorter after the log has already jumped to its newest) would leave the newest messages under
  // it: when the feed gets shorter while the reader was at the bottom, it stays at the bottom.
  const feedSize = useRef<ResizeObserver | null>(null)
  const setFeed = useCallback((el: HTMLDivElement | null) => {
    feedSize.current?.disconnect()
    feed.current = el
    if (!el || typeof ResizeObserver === 'undefined') return
    let height = el.clientHeight
    feedSize.current = new ResizeObserver(() => {
      const now = el.clientHeight
      if (now < height && atBottom.current) el.scrollTop = el.scrollHeight
      height = now
    })
    feedSize.current.observe(el)
  }, [])
  // Earlier entries going in above keep the reader's place: the distance from the bottom to restore,
  // and whether the log just grew at the top (so sticking to the newest leaves it alone).
  const keepPlace = useRef<number | null>(null)
  const prepended = useRef(false)

  const solo = me.members.length === 1
  const noBanks = me.connections.length === 0
  const demo = isDemo(me)
  // Without a bank there's nothing for home to show: the log (with "Connect a bank") is all there is.
  const desktop = useDesktop()
  const base: Mode = noBanks ? 'log' : mode
  const baseRef = useRef(base)
  baseRef.current = base
  // Getting started (real spaces): opens by itself once, for a newcomer who hasn't closed it;
  // closing it is for good (the server records it), and Settings reopens it.
  // A step takes them where it's done and the sheet comes back when they're back on the log
  // with nothing else open (with fresh steps); only "Not now", X or a swipe closes it for good.
  const gs = me.getting_started
  const [gsOpen, setGsOpen] = useState(() => !!gs && !gs.done && !gs.dismissed)
  const gsClosed = useRef(!!gs?.dismissed)
  const [gsAway, setGsAway] = useState(false)
  const [settingsStart, setSettingsStart] = useState<'connect' | undefined>()
  const [settingsTab, setSettingsTab] = useState<SettingsSection>('space')  // desktop: which part of Settings
  const [inviting, setInviting] = useState(false)
  const [notifying, setNotifying] = useState(false)
  const threadId = view.kind === 'thread' ? view.id : null
  const t = useThread(threadId)
  const names = useMemo(() => Object.fromEntries(me.members.map((m) => [m.id, m.display_name])), [me.members])
  const pictures = useMemo(() => Object.fromEntries(me.members.map((m) => [m.id, m.picture])), [me.members])
  const who = useCallback((id: string | null | undefined) => (id === me.user.id ? 'you' : (id && names[id]) || 'someone'), [me.user.id, names])
  const byId = useMemo(() => Object.fromEntries(threads.map((x) => [x.id, x])), [threads])
  const threadLinks = useMemo(() => ({ byId, who }), [byId, who])
  const starter = useCallback((x: Thread) => (x.createdBy === me.user.id ? 'you' : names[x.createdBy] ?? 'someone'), [me.user.id, names])

  const refresh = useCallback(async () => {
    const [th, lg, bd, rc, at, fc] = await Promise.allSettled([listThreads(), getLog(), getPiggyBanks(thisMonth(), pigViewRef.current), getRecurring(), getAttention(), getForecast()])
    if (fc.status === 'fulfilled') setForecast(fc.value.forecast)
    if (th.status === 'fulfilled') setThreads(th.value.threads)
    if (at.status === 'fulfilled') setAttn(at.value.proposals)
    if (lg.status === 'fulfilled') {
      // The newest page, keeping older pages already loaded through "Earlier" when it reaches them.
      const page = [...lg.value.entries].reverse()
      const cur = logRef.current ?? []
      const first = page[0]?.id
      const kept = first && cur.length && cur[cur.length - 1]!.id >= first ? cur.filter((e) => e.id < first) : []
      setLog([...kept, ...page])
      if (!kept.length) setLogMore(lg.value.more)
      setLogEarlier(lg.value.earlier)
    }
    if (bd.status === 'fulfilled') takePigs(bd.value)
    if (rc.status === 'fulfilled') setRecurring(rc.value)
  }, [takePigs])
  useEffect(() => { void refresh() }, [refresh])

  // A link in one of Piglet's replies to another conversation (MessageBubble) opens it here.
  useEffect(() => {
    const go = (e: Event) => setView({ kind: 'thread', id: (e as CustomEvent<string>).detail })
    window.addEventListener('piglet:open-thread', go)
    return () => window.removeEventListener('piglet:open-thread', go)
  }, [])

  // Live updates: route thread events to the open conversation; keep the log and list fresh.
  const onLiveRef = useRef(t.onLive)
  onLiveRef.current = t.onLive
  const onChangeRef = useRef(onChange)
  const gsPigsRef = useRef(false)
  gsPigsRef.current = !!gs && gs.steps.piggy_banks === false
  const viewRef = useRef(view)
  viewRef.current = view
  onChangeRef.current = onChange
  useEffect(() => openLive((e) => {
    onLiveRef.current(e)
    // A new entry is appended; an updated one (a "Which piggy bank?" someone answered) is replaced.
    if (e.type === 'log') setLog((cur) => !cur ? cur : cur.some((x) => x.id === e.entry.id)
      ? cur.map((x) => (x.id === e.entry.id ? e.entry : x)) : [...cur, e.entry])
    if (e.type === 'message' || e.type === 'turn-finished' || e.type === 'proposal') {
      void listThreads().then((r) => setThreads(r.threads), () => {})
      fetchAttention()
    }
    if (e.type === 'proposal' || e.type === 'log' || e.type === 'budget') void loadPigs()
    // A bank synced or a purchase moved: the forecast and the subscriptions may have changed too.
    if (e.type === 'budget') { void getForecast().then((r) => setForecast(r.forecast), () => {}); void getRecurring().then(setRecurring, () => {}) }
    // Someone deleted a conversation: drop it, and leave it if it's the one open here.
    if (e.type === 'thread-deleted') {
      if (viewRef.current.kind === 'thread' && viewRef.current.id === e.threadId) setView({ kind: 'log' })
      void refresh()
    }
    if (e.type === 'space') onChangeRef.current()
    // A piggy bank proposal accepted: tick off Getting started's step (the server works it out).
    if (e.type === 'proposal' && gsPigsRef.current) onChangeRef.current()
  }, () => void refresh()), [refresh, fetchAttention, loadPigs])

  // Stick to the newest messages unless the reader scrolled up.
  const items = view.kind === 'thread' ? t.items : NO_ITEMS
  // Long-press (or right-click) a message or log entry: Copy, Select text, Share.
  const [menu, setMenu] = useState<MenuTarget | null>(null)
  const [peek, setPeek] = useState<string | null>(null)
  const press = useLongPress((el) => {
    if (el.dataset.threadId) { hapticTap(); setPeek(el.dataset.threadId); return }
    const entry = el.dataset.entryId ? log?.find((e) => e.id === el.dataset.entryId) : undefined
    if (entry) {
      hapticTap()
      setMenu({ text: entry.text, el, mine: false,
        onAsk: entry.kind === 'piglet_note' ? undefined : () => setView({ kind: 'draft', seed: entry }) })
      return
    }
    const item = items.find((it): it is ChatMessage => it.kind === 'message' && it.id === el.dataset.msgId)
    if (!item || item.error || item.pending) return
    hapticTap()
    setMenu({ text: item.text, el, mine: item.role === 'user' && (item.authorUserId == null || item.authorUserId === me.user.id) })
  })
  // Stick to the newest messages. Long jumps are instant: iOS can leave a smooth-scrolled
  // feed unpainted (blank) until touched.
  useEffect(() => {
    const el = feed.current
    if (!el) return
    if (prepended.current) { prepended.current = false; return }
    const gap = el.scrollHeight - el.scrollTop - el.clientHeight
    if (atBottom.current || t.status !== 'streaming') {
      el.scrollTo({ top: el.scrollHeight, behavior: t.status === 'streaming' || gap > el.clientHeight ? 'instant' : 'smooth' })
    }
  }, [items, log, view, t.status])
  // The log or a conversation opens at its newest messages, placed before paint (again
  // once a conversation's messages have loaded).
  const loaded = view.kind === 'thread' && t.status !== 'loading'
  useLayoutEffect(() => {
    atBottom.current = true
    const el = feed.current
    if (el) el.scrollTop = el.scrollHeight
  }, [view, loaded, base])

  const open = (s: Sheet) => { setClosing(false); setSheet(s); if (s === 'settings') setSettingsTab('space') }
  // Escape closes whatever sheet or modal is on top (each closes on a click of its own backdrop).
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      // ⌘K (Ctrl+K), or / outside a text field: straight to the composer.
      const typing = e.target instanceof HTMLElement && e.target.closest('input, textarea, select, [contenteditable]')
      if (((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') || (e.key === '/' && !typing && !e.metaKey && !e.ctrlKey)) {
        if (document.querySelector('.modal-overlay')) return
        const box = document.querySelector<HTMLTextAreaElement>('.desk-log textarea, textarea')
        if (box) { e.preventDefault(); box.focus() }
        return
      }
      if (e.key !== 'Escape' || e.defaultPrevented) return
      const all = document.querySelectorAll<HTMLElement>('.modal-overlay')
      const top = all[all.length - 1]
      // Desktop, with no sheet up: a conversation goes back to the log, and the log closes.
      if (!top) { deskEscRef.current?.() && e.preventDefault(); return }
      e.preventDefault()
      top.click()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])
  const close = () => { setClosing(true); setTimeout(() => { setSheet(null); setClosing(false); setSettingsStart(undefined) }, 200) }
  const dismissNow = useCallback(() => { setSheet(null); setClosing(false); setSettingsStart(undefined) }, [])
  const settingsDrag = useSheetDrag(dismissNow)
  const goLog = () => { setView({ kind: 'log' }); void refresh() }
  const deskEscRef = useRef<(() => boolean) | null>(null)
  // Home ↔ log: one motion (lib/fly.ts), measured around a synchronous switch so the pigs know
  // where they were and where they've landed. The log opens at its newest (the layout effect above).
  const switchMode = useCallback((next: Mode) => {
    if (baseRef.current === next) return
    const root = screen.current
    const from = root && !reducedMotion() ? pigSnapshots(root) : null
    flushSync(() => setMode(next))
    if (root && from) fly(root, from)
  }, [])
  const goHome = () => {
    (document.activeElement as HTMLElement | null)?.blur?.()
    switchMode('home')
  }
  // Leaving the composer with nothing typed goes home, but only when nothing on the page took the
  // focus or the tap (closing the iOS keyboard, tabbing out of the window): tapping a card, a
  // button or the audience toggle in the log leaves you in the log.
  const lastPointer = useRef(0)
  const composerBlur = (e: React.FocusEvent<HTMLTextAreaElement>, empty: boolean) => {
    if (!empty || e.relatedTarget || performance.now() - lastPointer.current < 600) return
    setTimeout(() => {
      if (viewRef.current.kind !== 'log' || document.activeElement?.tagName === 'TEXTAREA') return
      if (document.querySelector('.modal-overlay, .msg-menu, .thread-peek')) return
      switchMode('home')
    }, 50)
  }
  const openThread = (id: string) => setView({ kind: 'thread', id })
  const archive = async (id: string) => {
    try { await updateThread(id, { archived: true }); if (threadId === id) goLog(); await refresh() } catch (e) { alertError(e) }
  }
  const remove = async (id: string) => {
    try { await deleteThread(id); if (threadId === id) goLog(); await refresh() } catch (e) { alertError(e) }
  }
  // Your own conversations, or any shared one if you own the space (the server checks again).
  const canDelete = (t: Thread) => !t.shared || t.createdBy === me.user.id || me.space.role === 'owner'

  // A message typed in the log (or a draft) starts a new conversation.
  async function startConversation(text: string, seed: LogEntry | null, files: Attachment[] = []) {
    setBusy(true)
    try {
      const shared = seed && !seed.shared ? false : solo || audience === 'shared'
      const r = await createThread({ shared, text, seedLogEntryId: seed?.id, attachments: files.map((f) => f.id) })
      setThreads((cur) => [r.thread, ...cur])
      // The thread view loads and follows Piglet's reply itself (via the thread's activeTurnId).
      setView({ kind: 'thread', id: r.thread.id })
    } catch (e) {
      alertError(e)
    } finally {
      setBusy(false)
    }
  }
  const decide = (id: string) => async (ok: boolean) => {
    await t.decide(id, ok)
    if (ok) void loadPigs()
  }
  const askAbout = (text: string) => {
    setView({ kind: 'draft', seed: null })
    setDraft((d) => ({ text, n: (d?.n ?? 0) + 1 }))
  }
  // Getting started: each step goes where it's done.
  const gsStep = (step: GettingStartedStep) => {
    setGsOpen(false)
    setGsAway(true)
    if (step === 'bank') { setSettingsStart('connect'); open('settings') }
    // Prefilled, not sent: they can change it first.
    else if (step === 'piggy_banks') askAbout(`Help me set up piggy banks from ${solo ? 'my' : 'our'} spending`)
    // Mounted inside the tap (flushSync) so the field's autoFocus opens the keyboard on iOS.
    else if (step === 'invited') flushSync(() => setInviting(true))
    else setNotifying(true)
  }
  useEffect(() => {
    if (!gsAway || sheet !== null || inviting || notifying || view.kind !== 'log') return
    setGsAway(false)
    onChange()  // fresh steps: the one they just did is checked off
    if (!gsClosed.current) setGsOpen(true)
  }, [gsAway, sheet, inviting, notifying, view.kind, onChange])
  const gsClose = () => {
    setGsOpen(false)
    if (gsClosed.current) return
    gsClosed.current = true
    dismissGettingStarted().catch(alertError)
  }

  const rows = useMemo<Row[]>(() => {
    const out: Row[] = []
    let last: string | null = null
    // A decided proposal sits after the rest of Piglet's reply (where it was docked while
    // pending), so it lands just before the next person's message.
    let held: ProposalItem[] = []
    // Labels go on text only: tool calls, cards and proposals between messages don't change who
    // spoke last, so Piglet's text after "Checked 2 things" still gets its label.
    const flush = () => { for (const p of held) out.push({ kind: 'proposal', item: p }); held = [] }
    for (let i = 0; i < items.length; i++) {
      const it = items[i]!
      if (it.kind === 'message' && it.role === 'user') flush()
      if (it.kind === 'tool') {
        const run: ToolCall[] = []
        while (i < items.length && items[i]!.kind === 'tool') run.push(items[i++] as ToolCall)
        i--
        out.push(run.length > 1 ? { kind: 'group', items: run } : { kind: 'tool', item: run[0]! })
        continue
      }
      // A proposal waiting for a decision sits above the composer (the dock), not in the feed.
      if (it.kind === 'proposal' && it.status === 'pending') continue
      if (it.kind === 'proposal') { held.push(it); continue }
      if (it.kind === 'display') { out.push({ kind: 'display', item: it }); continue }
      const speaker = it.role === 'piglet' ? 'piglet' : it.authorUserId ?? me.user.id
      const mine = it.role === 'user' && (it.authorUserId == null || it.authorUserId === me.user.id)
      const label = speaker === last ? null : it.role === 'piglet' ? 'Piglet' : mine ? 'You' : names[speaker] ?? 'Member'
      // People get their photo beside their name (Piglet gets its mark in MessageBubble).
      const picture = label && it.role === 'user' ? (mine ? me.user.picture : pictures[speaker] ?? '') : undefined
      out.push({ kind: 'message', item: it, label, mine, picture })
      last = speaker
    }
    flush()
    return out
  }, [items, me.user.id, me.user.picture, names, pictures])

  // The dock: proposals waiting for someone to decide.
  const pending = useMemo(() => items.filter((it): it is ProposalItem => it.kind === 'proposal' && it.status === 'pending'), [items])

  const current = view.kind === 'thread' ? t.thread ?? byId[view.id] ?? null : null
  const lastItem = items[items.length - 1]
  const canAskPiglet = !!current?.shared && t.status === 'idle' && lastItem?.kind === 'message' && lastItem.role === 'user'
  const thinking = t.status === 'streaming' && !(lastItem?.kind === 'message' && lastItem.role === 'piglet')
  const draftSeed = view.kind === 'draft' ? view.seed : null
  const startsNew = view.kind !== 'thread'
  const forcedPrivate = !!draftSeed && !draftSeed.shared

  const title = view.kind === 'log' ? me.space.name : view.kind === 'draft' ? 'New conversation' : current?.title || 'New conversation'
  const subtitle = view.kind === 'log' ? (solo ? 'Just you' : `${me.members.length} people`)
    : solo ? 'You and Piglet'
    : view.kind === 'draft' ? (forcedPrivate || audience === 'private' ? 'Just you and Piglet' : 'Shared with everyone here')
    : current ? (current.shared ? 'Shared with everyone here' : 'Just you and Piglet') : ''

  const logSubtitle = solo ? 'Just you' : `${me.members.length} people`
  const backLabel = base === 'home' ? 'Back to home' : 'Back to the log'
  const renderHeader = (isLog: boolean, under = false) => (
    <header className="flex shrink-0 items-center gap-2 border-b border-(--border) px-3 pb-2.5 pt-[max(10px,env(safe-area-inset-top))]">
      {!isLog && (
        <Button variant="ghost" size="icon" aria-label={backLabel} onClick={slideBack}>
          <ChevronLeft className="size-5" />
        </Button>
      )}
      <button className="flex min-w-0 flex-1 items-center gap-2.5 rounded-xl text-left focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-(--accent)"
        aria-label={isLog ? 'Switch space' : backLabel}
        onClick={isLog ? () => open('spaces') : slideBack}>
        <span className="logo-tile flex size-[38px] shrink-0 items-center justify-center rounded-[11px] bg-(--brand) shadow-sm">
          <PigletLogo size={30} thinking={!under && t.status === 'streaming'} />
        </span>
        <span className="min-w-0">
          <span className="flex items-center gap-1 font-display text-lg leading-tight text-(--brand)">
            <span className="truncate">{isLog ? me.space.name : title}</span>
            {isLog && <ChevronDown className="size-4 shrink-0 opacity-70" />}
            {isLog && me.invites.length > 0 && <span className="size-2 shrink-0 rounded-full bg-(--accent)" aria-label="Invitation waiting" />}
          </span>
          <span className="flex items-center gap-1 truncate text-[0.6471rem] leading-tight text-muted-foreground">
            {!isLog && !solo && (subtitle.startsWith('Just') ? <Lock className="size-2.5" /> : <Users className="size-2.5" />)}
            {isLog ? logSubtitle : subtitle}
          </span>
        </span>
      </button>
      {isLog && demo && (
        <button onClick={() => open('demo')} aria-label="About the demo"
          className="shrink-0 rounded-full border border-(--accent)/40 bg-(--accent-subtle) px-2.5 py-1 font-(family-name:--font) text-[0.6471rem] font-semibold uppercase tracking-wide text-(--accent)">
          Demo
        </button>
      )}
      {/* The log, back to home: "Done", as iOS closes a mode. */}
      {isLog && !noBanks && base === 'log' && !desktop && (
        <button onClick={goHome} aria-label="Done, back to the piggy banks"
          className="mode-done shrink-0 rounded-full px-2.5 py-1.5 font-(family-name:--font) text-[0.8235rem] font-semibold tracking-normal text-(--accent) transition-colors hover:bg-(--accent-subtle) focus-visible:outline-2 focus-visible:outline-(--accent)">
          Done
        </button>
      )}
      <button className="rounded-full focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-(--accent)" aria-label="Settings" onClick={() => open('settings')}>
        <Avatar name={me.user.display_name} picture={me.user.picture} />
      </button>
    </header>
  )
  const renderLogTop = () => (
    <>
      {me.connections.some((c) => c.mine && c.status !== 'ok') && (
        <button onClick={() => open('settings')}
          className="mx-4 mt-3 rounded-(--radius) border border-(--warning)/30 bg-(--warning-subtle) px-3 py-2 text-left text-xs text-(--warning)">
          A bank connection needs attention. Tap to reconnect.
        </button>
      )}
      {/* No piggy banks here: home has them, and the log is for reading and asking. */}
    </>
  )
  // Home: every piggy bank, big (or, with none yet, the empty pig and "Set up piggy banks"), and
  // the attention line just above the composer when something needs you. ``live``: false for
  // the copy drawn under a conversation for the edge swipe.
  const onHome = view.kind === 'log' && base === 'home'
  const renderHome = (live = true) => (
    // The attention line floats over the bottom of home (the pigs scroll under it, with room at the
    // end so the last row can scroll clear of it), above everything else on the screen.
    <div className="relative flex min-h-0 flex-1 flex-col">
      {!pigs ? <div className="flex-1" /> : pigs.piggy_banks.length ? (
        <div className={`home-scroll min-h-0 flex-1 overflow-x-hidden ${live ? 'overflow-y-auto' : 'overflow-hidden'} ${attention ? 'pb-14' : ''}`}>
          <PiggyHome status={pigs} recurring={recurring} onOpen={(p) => { setPig(p); open('pig') }}
            onSort={() => open('sort')} onSubscriptions={() => open('subscriptions')} forecast={forecast} onMoney={() => open('money')}
            onRebalance={live ? (p) => {
              // Prefilled, not sent (like Getting started's piggy bank step); your own pool is talked about privately.
              if (p.key === 'mine') setAudience('private')
              askAbout('Help me rebalance my goals')
            } : undefined}
            choice={choice} onChoose={choosePigs} onReorder={live ? reorderPigs : undefined} />
        </div>
      ) : (
        <PiggyHomeEmpty starts={pigs.starts} onLog={() => switchMode('log')}
          onSetUp={() => askAbout(`Help me set up piggy banks from ${solo ? 'my' : 'our'} spending`)} />
      )}
      <div className="home-attn pointer-events-none absolute inset-x-0 bottom-2.5 z-10 flex justify-center px-4" aria-live={live ? 'polite' : undefined}>
        {attention && (
          <button onClick={attentionGo} aria-label={attention}
            className="attention-line pointer-events-auto flex max-w-full items-center gap-2 rounded-full border border-border bg-(--bg-surface) py-1.5 pl-3 pr-2.5 font-(family-name:--font) text-[0.7647rem] tracking-normal text-foreground shadow-[0_6px_20px_-6px_rgba(0,0,0,0.35)] transition-transform active:scale-[0.97] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-(--accent)">
            <span className="size-2 shrink-0 rounded-full bg-(--accent)" aria-hidden />
            <span className="truncate">{attention}</span>
            <ChevronUp className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
          </button>
        )}
      </div>
    </div>
  )
  const logEmpty = !log || log.length > 0 ? null : noBanks ? (
    <div className="chat-empty flex flex-1 flex-col items-center justify-center gap-4 px-8 text-center">
      <PigletLogo size={72} className="opacity-40" />
      <p className="font-display text-2xl leading-tight text-(--brand)">Connect a bank to start</p>
      <p className="text-[0.7647rem] text-muted-foreground">Piglet reads balances and transactions. It never moves money.</p>
      <Button variant="approve" className="h-10 px-5" onClick={() => open('settings')}>Connect a bank</Button>
    </div>
  ) : (
    <div className="chat-empty flex flex-1 flex-col items-center justify-center px-6 text-center">
      <EmptyHero gap={20} suggestions={LOG_SUGGESTIONS[solo ? 'solo' : 'shared'].map((s) => (
        <button key={s} disabled={!me.agent.available || busy}
          className="w-full cursor-pointer rounded-(--radius) border border-border bg-background px-3.5 py-2.5 text-left text-[0.7647rem] text-foreground/80 transition-all hover:bg-secondary disabled:opacity-50"
          onClick={() => void startConversation(s, null)}>{s}</button>
      ))}>
        <PigletLogo size={64} className="mb-3 opacity-40" />
        <p className="font-display text-2xl leading-tight text-(--brand)">Ask Piglet anything</p>
      </EmptyHero>
    </div>
  )
  // Archived conversations drop out of the log (Piglet can still find them).
  const shownLog = useMemo(() => (log ?? []).filter((e) => e.kind !== 'thread_card' || (e.threadId && byId[e.threadId])), [log, byId])
  // Joined by invite: the log starts when you joined, and what came before waits behind "Earlier in
  // {space}" (less noise, not privacy: it's all yours to read). Tapping shows it for this visit, and
  // after that the button loads older pages while there are any. Never for whoever made the space.
  const joinedAt = me.space.joined_at
  const folded = joinedAt != null && !showEarlier
  const visibleLog = useMemo(() => (folded ? shownLog.filter((e) => e.createdAt >= joinedAt) : shownLog), [folded, joinedAt, shownLog])
  const hiddenLoaded = folded && visibleLog.length < shownLog.length
  const earlierButton = joinedAt != null && (folded ? hiddenLoaded || (logEarlier && logMore) : logMore)

  // What home's attention line counts. "Need you": proposals you can decide, "Which piggy bank?"
  // questions nobody has answered, and your banks that need reconnecting. "New": log entries
  // newer than the newest this device has shown you here (your own conversations aside). That
  // mark lives in localStorage; without it (private browsing) it starts at the newest entry now.
  const [seen, setSeen] = useState<number | null>(() => {
    try { const v = Number(window.localStorage.getItem(seenKey(me.space.id))); return v > 0 ? v : null } catch { return null }
  })
  const newest = visibleLog.length ? visibleLog[visibleLog.length - 1]!.createdAt : 0
  const reading = base === 'log' && view.kind === 'log'
  useEffect(() => {
    if (!log || !newest || (seen != null && (!reading || newest <= seen))) return
    setSeen(newest)
    try { window.localStorage.setItem(seenKey(me.space.id), String(newest)) } catch { /* not kept: fine */ }
  }, [log, newest, reading, seen, me.space.id])
  // The things that need you, once: the line counts them and the sheet lists them. Your banks to
  // reconnect first, then proposals (newest first), then "Which piggy bank?" (oldest first).
  const needsYou = useMemo<AttentionItem[]>(() => [
    ...me.connections.filter((c) => c.mine && c.status !== 'ok')
      .map((c): AttentionItem => ({ key: `bank:${c.id}`, kind: 'reconnect', connection: c })),
    ...attn.map((p): AttentionItem => ({ key: `prop:${p.proposal.proposalId}`, kind: 'proposal', item: p })),
    ...visibleLog.filter(openSort).map((e): AttentionItem => ({ key: `sort:${e.id}`, kind: 'sort', entry: e,
      sort: e.payload!.sort as SortQuestion })),
    // Every purchase waiting to be sorted needs you, whether or not its question is in view (older
    // than the loaded log, folded under "Earlier", or never asked): the ones no question covers
    // are sorted right in the sheet too.
    ...(() => {
      const asked = new Set(visibleLog.filter(openSort).map((e) => (e.payload!.sort as SortQuestion).transaction_id))
      return toSort.filter((p) => !asked.has(p.id))
        .map((p): AttentionItem => ({ key: `txn:${p.id}`, kind: 'purchase', purchase: p }))
    })(),
  ], [me.connections, attn, visibleLog, toSort])
  const attention = useMemo(() => {
    const needs = needsYou.length
    const fresh = seen == null ? 0 : visibleLog.filter((e) => e.createdAt > seen && !openSort(e)
      && !(e.kind === 'thread_card' && e.payload?.created_by === me.user.id)
      && e.payload?.accepted_by_id !== me.user.id).length
    return [needs && `${needs} ${needs === 1 ? 'thing needs' : 'things need'} you`,
      fresh && `${fresh} new ${fresh === 1 ? 'update' : 'updates'}`].filter(Boolean).join(' · ')
  }, [needsYou, visibleLog, me.user.id, seen])
  // Tapping the line opens the attention sheet when something needs you (each thing with its
  // actions); with only new updates, it opens the log at the newest entries.
  const attentionGo = () => {
    if (needsYou.length) return open('attention')
    switchMode('log')
  }
  // Handled in the sheet: drop it here at once (the line's count follows); live events agree later.
  const attnDecided = (proposalId: string, accepted: boolean) => {
    setAttn((cur) => cur.filter((p) => p.proposal.proposalId !== proposalId))
    void listThreads().then((r) => setThreads(r.threads), () => {})
    if (accepted) void loadPigs()
  }
  const attnSorted = (entryId: string, answer: SortAnswer) => {
    setLog((cur) => cur?.map((e) => (e.id === entryId && e.payload
      ? { ...e, payload: { ...e.payload, sort: { ...(e.payload.sort as object), answer } } } : e)) ?? cur)
    void loadPigs()
  }
  useLayoutEffect(() => {
    const el = feed.current
    if (keepPlace.current == null || !el) return
    el.scrollTop = el.scrollHeight - keepPlace.current
    keepPlace.current = null
  }, [visibleLog])
  const showEarlierEntries = async () => {
    const place = () => { const el = feed.current; keepPlace.current = el ? el.scrollHeight - el.scrollTop : null }
    setShowEarlier(true)
    if (hiddenLoaded) { place(); return }
    const oldest = log?.[0]?.id
    if (!logMore || !oldest || earlierBusy) return
    setEarlierBusy(true)
    try {
      const r = await getLog(oldest)
      place()
      prepended.current = true
      setLog((cur) => (cur ? [...[...r.entries].reverse().filter((e) => !cur[0] || e.id < cur[0].id), ...cur] : cur))
      setLogMore(r.more)
    } catch (e) {
      alertError(e)
    } finally {
      setEarlierBusy(false)
    }
  }
  const renderEarlier = () => earlierButton && (
    <div key="earlier" className="flex justify-center">
      <button onClick={() => void showEarlierEntries()} disabled={earlierBusy}
        className="inline-flex max-w-full items-center gap-1.5 rounded-full border border-border bg-(--bg-surface) px-3 py-1.5 font-(family-name:--font) text-[0.7059rem] tracking-normal text-muted-foreground transition-colors hover:bg-(--bg-inset) disabled:opacity-60">
        <ChevronUp className="size-3.5 shrink-0" /><span className="truncate">Earlier in {me.space.name}</span>
      </button>
    </div>
  )
  const renderLogItems = (pressProps?: typeof press) => [renderEarlier(), ...visibleLog.flatMap((e, i, all) => {
    const item = e.kind === 'thread_card' ? (
      <ThreadCard key={e.id} thread={e.threadId ? byId[e.threadId] : undefined}
        starter={who(e.payload?.created_by as string | undefined)} onOpen={() => e.threadId && openThread(e.threadId)} pressProps={pressProps} />
    ) : (
      <PigletEntry key={e.id} entry={e} pressProps={pressProps} pigs={pigById} onRecap={setRecap}
        onAsk={() => setView({ kind: 'draft', seed: e })} />
    )
    // A divider wherever the day changes ("Today", "Yesterday", "Mon, Oct 13"); entries show the time.
    const day = new Date(e.createdAt * 1000).toDateString()
    const prev = i > 0 ? new Date(all[i - 1]!.createdAt * 1000).toDateString() : null
    return day === prev ? [item] : [<DayDivider key={`day-${day}`} unix={e.createdAt} />, item]
  })]

  // Swipe from the left edge back to the log (not while a sheet or menu is up).
  const screen = useRef<HTMLDivElement>(null)
  const under = useRef<HTMLDivElement>(null)
  const underFeed = useRef<HTMLDivElement>(null)
  const swipe = useEdgeSwipe(screen, under, { enabled: !desktop && view.kind !== 'log' && !sheet && !menu && !peek, onBack: goLog })
  const slideIn = swipe.slideIn
  // Desktop: back in the column just goes back (no slide over a hidden log).
  const slideBack = desktop ? goLog : swipe.slideBack
  // Opening a conversation (or a new draft) from the log slides it in over the log.
  const inConvo = view.kind !== 'log'
  const wasInConvo = useRef(inConvo)
  useLayoutEffect(() => {
    if (inConvo && !wasInConvo.current && !desktop) slideIn()
    wasInConvo.current = inConvo
  }, [inConvo, slideIn, desktop])
  // The log underneath sits at its newest entries, where the real log opens.
  useLayoutEffect(() => {
    const el = underFeed.current
    if (el) el.scrollTop = el.scrollHeight
  }, [view, log])

  // Desktop: the log modal is open on the log, in a conversation or a draft (or always, with no bank).
  const logOpen = desktop && (base === 'log' || view.kind !== 'log')
  const deskLog = useRef<HTMLElement | null>(null)
  const setDeskLog = useCallback((el: HTMLElement | null) => { deskLog.current = el; screen.current = el as HTMLDivElement | null }, [])
  const [shutting, setShutting] = useState(false)
  // It grows up out of the composer: clipped from the composer's height up to its full size.
  const wasOpen = useRef(logOpen)
  useLayoutEffect(() => {
    const el = deskLog.current
    if (logOpen && !wasOpen.current && el && !noBanks && !reducedMotion()) {
      const bar = el.querySelector<HTMLElement>('.composer-bar')
      const top = Math.max(0, el.offsetHeight - (bar?.offsetHeight ?? 64))
      el.animate([{ clipPath: `inset(${top}px 0 0 0 round var(--radius-xl))` }, { clipPath: 'inset(0 0 0 0 round var(--radius-xl))' }],
        { duration: 320, easing: 'cubic-bezier(.2,.8,.2,1)' })
    }
    wasOpen.current = logOpen
  }, [logOpen, noBanks])
  // Closing shrinks it back into the composer, then home.
  const deskClose = () => {
    if (noBanks || shutting) return
    const el = deskLog.current
    const done = () => { flushSync(() => { setShutting(false); setView({ kind: 'log' }); setMode('home') }) }
    ;(document.activeElement as HTMLElement | null)?.blur?.()
    if (!el || reducedMotion()) return done()
    const bar = el.querySelector<HTMLElement>('.composer-bar')
    const top = Math.max(0, el.offsetHeight - (bar?.offsetHeight ?? 64))
    setShutting(true)
    el.animate([{ clipPath: 'inset(0 0 0 0 round var(--radius-xl))' }, { clipPath: `inset(${top}px 0 0 0 round var(--radius-xl))` }],
      { duration: 220, easing: 'cubic-bezier(.4,0,.6,1)' }).onfinish = done
  }
  // Back from a conversation: to the log, still open.
  const deskBack = () => { setMode('log'); goLog() }
  deskEscRef.current = desktop ? () => {
    if (view.kind !== 'log') { deskBack(); return true }
    if (logOpen && !noBanks) { deskClose(); return true }
    return false
  } : null

  // What's in the log column: the log, a draft or a conversation, its waiting proposals; then the composer.
  const columnBody = (
    <>
      {view.kind === 'log' && base === 'log' && renderLogTop()}

      {view.kind === 'log' && base === 'home' ? renderHome() : view.kind === 'log' && logEmpty ? logEmpty : view.kind === 'thread' && t.status === 'loading' && items.length === 0 ? (
        // Opening a conversation: Piglet waddles while its messages load.
        <div className="chat-loading flex flex-1 items-center justify-center" role="status" aria-label="Loading conversation">
          <PigletLogo size={64} thinking className="text-(--brand) opacity-60" />
        </div>
      ) : view.kind === 'draft' ? (
        <div className="flex min-h-0 flex-1 flex-col overflow-y-auto px-4 py-4">
          <div className="mx-auto flex w-full max-w-2xl flex-1 flex-col">
            {draftSeed && (
              <div className="rounded-xl border border-dashed border-border p-2">
                <p className="mb-1 pl-1 text-[0.5882rem] font-semibold uppercase tracking-widest text-muted-foreground">From the log</p>
                <PigletEntry entry={draftSeed} onAsk={() => {}} />
              </div>
            )}
            <div className="chat-empty flex flex-1 flex-col items-center justify-center py-6 text-center">
              <EmptyHero suggestions={draftSeed ? undefined : THREAD_SUGGESTIONS.map((q) => (
                <button key={q} disabled={!me.agent.available || busy}
                  className="w-full cursor-pointer rounded-(--radius) border border-border bg-background px-3.5 py-2.5 text-left text-[0.7647rem] text-foreground/80 transition-all hover:bg-secondary disabled:opacity-50"
                  onClick={() => void startConversation(q, null)}>{q}</button>
              ))}>
                {!draftSeed && <PigletLogo size={64} className="mb-3 opacity-40" />}
                <p className="mb-2 font-display text-xl leading-tight text-(--brand)">
                  {draftSeed ? 'What would you like to ask about this?' : 'What’s on your mind?'}
                </p>
              </EmptyHero>
            </div>
          </div>
        </div>
      ) : (
        <div ref={setFeed} className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden px-4"
          onScroll={(e) => {
            const el = e.currentTarget
            atBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80
          }}>
          <div className="mx-auto max-w-2xl space-y-4 py-4" data-mode-enter={view.kind === 'log' ? '' : undefined}>
            {view.kind === 'log' && renderLogItems(press)}
            {view.kind === 'thread' && t.error && items.length === 0 && (
              <p className="text-center text-sm text-muted-foreground">{t.error}</p>
            )}
            <ThreadLinks.Provider value={threadLinks}>
              {view.kind === 'thread' && rows.map((r) => {
                if (r.kind === 'tool') return <ToolCallCard key={r.item.id} toolCall={r.item} />
                if (r.kind === 'group') return <ToolCallGroup key={`g-${r.items[0]!.id}`} toolCalls={r.items} />
                if (r.kind === 'display') return <DisplayCard key={r.item.id} card={r.item.card} />
                if (r.kind === 'proposal') return <ProposalCard key={r.item.id} item={r.item} who={who} onDecide={decide(r.item.id)} />
                return <MessageBubble key={r.item.id} message={r.item} mine={r.mine} label={r.label} picture={r.picture} pressProps={press} />
              })}
            </ThreadLinks.Provider>
            {thinking && (
              <div className="flex items-center gap-2 pl-1 text-sm text-muted-foreground">
                <div className="thinking-dots flex items-center gap-[3px]"><span /><span /><span /></div>
              </div>
            )}
            {canAskPiglet && (
              <button onClick={() => void t.askPiglet()}
                className="ml-1 inline-flex items-center gap-1.5 rounded-full border border-(--accent)/40 bg-(--accent-subtle) px-3 py-1.5 text-[0.7059rem] text-(--accent)">
                <Sparkles className="size-3.5" /> Piglet, jump in
              </button>
            )}
          </div>
        </div>
      )}

      {view.kind === 'thread' && pending.length > 0 && (
        <div className="max-h-[50dvh] shrink-0 overflow-y-auto border-t border-border px-4 pt-2">
          <div className="mx-auto flex max-w-2xl flex-col gap-2">
            {pending.map((p) => <ProposalCard key={p.id} item={p} who={who} onDecide={decide(p.id)} />)}
          </div>
        </div>
      )}
    </>
  )
  const composer = (
      <Composer
        disabled={!me.agent.available && startsNew ? true : busy || (view.kind === 'thread' && (t.status === 'loading' || !!current?.archived))}
        streaming={view.kind === 'thread' && t.status === 'streaming'}
        onStop={() => void t.stop()}
        onSend={(text, files) => void (startsNew ? startConversation(text, draftSeed, files) : t.send(text, {}, files))}
        draft={draft}
        audience={startsNew && !forcedPrivate && !solo && !onHome ? audience : undefined}
        onAudience={setAudience}
        placeholder={!me.agent.available ? 'Piglet isn’t configured yet'
          : view.kind === 'thread' ? (current?.shared && !solo ? 'Message everyone… (@piglet to ask)' : 'Ask Piglet…')
          : onHome ? 'Ask Piglet…' : 'Start a conversation…'}
        onFocus={onHome ? () => switchMode('log') : undefined}
        onBlur={view.kind === 'log' && base === 'log' && !noBanks && !desktop ? composerBlur : undefined}
        onEscape={view.kind === 'log' && base === 'log' && !noBanks && !desktop ? goHome : undefined}
      />
  )
  const column = <>{columnBody}{composer}</>
  // Sheets, menus and toasts, over everything.
  const overlays = (
    <>
      {peek && byId[peek] && (
        <ThreadPeek thread={byId[peek]!} who={who} onClose={() => setPeek(null)}
          seedText={(byId[peek]!.seedLogEntryId && log?.find((e) => e.id === byId[peek]!.seedLogEntryId)?.text) || null}
          onOpen={() => { setPeek(null); openThread(peek) }}
          onArchive={async () => { await archive(peek); setPeek(null) }}
          onDelete={canDelete(byId[peek]!) ? async () => { await remove(peek); setPeek(null) } : undefined} />
      )}
      {menu && <MessageMenu target={menu} onClose={() => setMenu(null)} onToast={showToast} />}
      {toast && <div key={toast.n} className="piglet-toast" role="status">{toast.msg}</div>}

      {/* Nothing opens this now (Piglet finds and links conversations); kept in case it comes back. */}
      {sheet === 'threads' && (
        <ThreadsSheet threads={threads} activeId={threadId} starter={starter} closing={closing} onDismissed={dismissNow}
          onLog={() => { goLog(); close() }}
          onSelect={(id) => { openThread(id); close() }}
          onNew={() => { setView({ kind: 'draft', seed: null }); close() }}
          onArchive={archive} canDelete={canDelete} onDelete={(id) => void remove(id)}
          onClose={close} />
      )}
      {sheet === 'pig' && pig && pigs && pig.goal && (
        <GoalSheet pig={pig} pigs={pigs.piggy_banks} view={pigView} closing={closing} onClose={close} onDismissed={dismissNow}
          onChanged={() => void loadPigs()}
          onAsk={() => {
            dismissNow()
            if (pig.goal?.private) setAudience('private') // a private goal is talked about privately
            askAbout(`How are we doing on the ${pig.name} goal?`)
          }} />
      )}
      {sheet === 'pig' && pig && pigs && !pig.goal && (
        <PiggyBankSheet pig={pig} pigs={pigs.piggy_banks} month={pigs.month} view={pigView} currency={pigs.currency} closing={closing} onClose={close} onDismissed={dismissNow}
          onChanged={() => void loadPigs()}
          onAsk={() => { dismissNow(); askAbout(`How are we doing on the ${pig.name} piggy bank this month?`) }} />
      )}
      {recap && <RecapScreen month={recap} onClose={() => setRecap(null)} />}
      {sheet === 'money' && (
        <MoneySheet income={pigs?.income ?? null} forecast={forecast} solo={solo} closing={closing} onClose={close}
          onDismissed={dismissNow} onAsk={(q) => { dismissNow(); askAbout(q) }} />
      )}
      {sheet === 'subscriptions' && (
        <SubscriptionsSheet initial={recurring} onLoaded={setRecurring} onToast={showToast} closing={closing} onClose={close} onDismissed={dismissNow} />
      )}
      {sheet === 'attention' && (
        <AttentionSheet items={needsYou} spaceId={me.space.id} pigs={pigById} currency={pigs?.currency ?? 'USD'} who={who}
          onDecided={attnDecided} onSorted={attnSorted} onReconnected={onChange} onStale={fetchAttention}
          onOpenThread={(id) => { dismissNow(); openThread(id) }} onPurchaseSorted={() => { void loadPigs(); void getToSort(thisMonth()).then((r) => setToSort(r.purchases), () => {}) }} onToast={showToast}
          closing={closing} onClose={close} onDismissed={dismissNow} />
      )}
      {sheet === 'sort' && pigs && (
        <SortSheet month={pigs.month} pigs={pigById} closing={closing} onClose={close} onDismissed={dismissNow}
          onChanged={() => void loadPigs()} />
      )}
      {sheet === 'spaces' && (
        <SpacesSheet me={me} closing={closing} onClose={close} onDismissed={dismissNow} onChanged={onChange}
          onSwitch={(id) => { dismissNow(); onSwitch(id) }} />
      )}
      {sheet === 'demo' && (
        <DemoSheet me={me} closing={closing} onClose={close} onDismissed={dismissNow}
          onSwitch={(id) => { dismissNow(); onSwitch(id) }} onDeleted={() => { dismissNow(); onChange() }} />
      )}
      {inviting && (
        <InviteSheet space={me.space.name} sharedCount={me.accounts.filter((a) => a.mine && a.visibility === 'shared').length}
          onClose={() => setInviting(false)}
          onInvited={(email, emailed) => {
            setInviting(false)
            showToast(emailed ? `Emailed an invite to ${email}` : `Invited ${email}. Let them know to sign in.`)
            onChange()
          }} />
      )}
      {gsOpen && gs && (
        <GettingStartedSheet space={me.space.name} steps={gs} onStep={gsStep} onClose={gsClose} canInvite={me.space.role === 'owner'} />
      )}
      {notifying && (
        <StackedSheet title="Notifications" onClose={() => setNotifying(false)} className="p-4 pb-[max(16px,env(safe-area-inset-bottom))]">
          <p className="mb-4 px-1 text-[0.8235rem] text-(--text-secondary)">
            Piglet lets you know about budget limits, large charges, new subscriptions and replies in your conversations.
          </p>
          <NotificationSettings me={me} onChange={onChange} part="device" />
        </StackedSheet>
      )}
      {sheet === 'settings' && desktop && (
        // Desktop: a wide modal listing the three parts on its left, one shown at a time.
        <div className={`modal-overlay ${closing ? 'modal-overlay--exit' : ''}`} onClick={close}>
          <div className={`modal modal--wide ${closing ? 'modal--exit' : ''}`} onClick={(e) => e.stopPropagation()}
            style={{ height: 'min(660px, calc(100dvh - 64px))' }}>
            <div className="modal-header">
              <h2 className="modal-title">Settings</h2>
              <button className="modal-close" aria-label="Close" onClick={close}><X className="size-4" /></button>
            </div>
            <div className="grid min-h-0 flex-1 grid-cols-[220px_minmax(0,1fr)] grid-rows-[minmax(0,1fr)]">
              <nav className="settings flex flex-col gap-0.5 border-r border-border p-2.5" aria-label="Settings">
                {([['space', me.space.name, 'This space'], ['you', me.user.display_name, 'You, in every space'], ['about', 'About', 'Terms and privacy']] as const).map(([key, name, sub]) => (
                  <button key={key} onClick={() => setSettingsTab(key)} aria-current={settingsTab === key ? 'page' : undefined}
                    className={`flex items-center gap-2.5 rounded-xl px-2.5 py-2 text-left transition-colors ${settingsTab === key ? 'bg-(--accent-subtle) text-(--accent)' : 'hover:bg-(--bg-inset)'}`}>
                    {key === 'space' ? <span className="logo-tile flex size-7 shrink-0 items-center justify-center rounded-[8px] bg-(--brand)"><PigletLogo size={20} /></span>
                      : key === 'you' ? <Avatar name={me.user.display_name} picture={me.user.picture} size={28} />
                      : <span className="flex size-7 shrink-0 items-center justify-center rounded-[8px] bg-(--bg-inset) text-muted-foreground"><Info className="size-3.5" /></span>}
                    <span className="min-w-0"><span className="block truncate text-[0.8235rem] font-medium">{name}</span>
                      <span className="block truncate text-[0.6471rem] text-muted-foreground">{sub}</span></span>
                  </button>
                ))}
              </nav>
              {/* A plain scrolling area: the modal's height is set, so it doesn't follow its content. */}
              <div className="modal-body min-h-0 overflow-y-auto p-5">
                <SettingsPanels me={me} onChange={onChange} onToast={showToast} onSwitch={(id) => { dismissNow(); onSwitch(id) }}
                  section={settingsTab} start={settingsStart}
                  onGettingStarted={gs && !gs.done ? () => { dismissNow(); setGsOpen(true) } : undefined} />
              </div>
            </div>
          </div>
        </div>
      )}
      {sheet === 'settings' && !desktop && (
        <div className={`modal-overlay ${closing ? 'modal-overlay--exit' : ''}`} onClick={close}>
          <div className={`modal ${closing ? 'modal--exit' : ''}`} onClick={(e) => e.stopPropagation()} {...settingsDrag}>
            <div className="sheet-handle" />
            <div className="modal-header">
              <h2 className="modal-title">Settings</h2>
              <button className="modal-close" aria-label="Close" onClick={close}><X className="size-4" /></button>
            </div>
            <SheetBody className="p-4 pb-[max(16px,env(safe-area-inset-bottom))]">
              <SettingsPanels me={me} onChange={onChange} onToast={showToast} onSwitch={(id) => { dismissNow(); onSwitch(id) }}
                start={settingsStart} onGettingStarted={gs && !gs.done ? () => { dismissNow(); setGsOpen(true) } : undefined} />
            </SheetBody>
          </div>
        </div>
      )}
    </>
  )

  // Desktop: home takes the whole width with the composer floating at its foot; the log (or a
  // conversation) grows up out of the composer as a modal over it, the composer staying where it
  // is. Without a bank the log is all there is, so it stays open with nothing behind it. Sheets
  // open as centered modals (styles/piglet.css).
  if (desktop) return (
    <div className="relative flex min-h-0 flex-1 flex-col overflow-hidden">
      {renderHeader(true)}
      <div className="relative flex min-h-0 flex-1 flex-col">
        {!noBanks && <div className="desk-home flex min-h-0 flex-1 flex-col" inert={logOpen || undefined}>{renderHome()}</div>}
        {logOpen && !noBanks && <div className={`desk-dim ${shutting ? 'desk-dim--exit' : ''}`} onClick={deskClose} aria-hidden />}
        <section ref={setDeskLog} aria-label={logOpen ? (view.kind === 'log' ? 'Updates' : title) : undefined}
          role={logOpen && !noBanks ? 'dialog' : undefined}
          className={`desk-log ${logOpen ? 'desk-log--open' : ''} ${noBanks ? 'desk-log--alone' : ''}`}
          onPointerDownCapture={() => { lastPointer.current = performance.now() }}>
          {logOpen && (
            <>
              <div className="flex h-14 shrink-0 items-center gap-1.5 border-b border-border pl-3 pr-2.5">
                {view.kind !== 'log' && (
                  <button onClick={deskBack} className="shrink-0 rounded-full px-2 py-1 text-[0.7647rem] font-semibold text-(--accent) transition-colors hover:bg-(--accent-subtle)">
                    <ChevronLeft className="-ml-1 inline size-4 align-[-3px]" />Updates
                  </button>
                )}
                <div className={`min-w-0 flex-1 ${view.kind === 'log' ? 'pl-2' : 'pl-1'}`}>
                  <p className="truncate font-display text-[1.1rem] leading-tight text-(--brand)">{view.kind === 'log' ? 'Updates' : title}</p>
                  <p className="flex items-center gap-1 truncate text-[0.6471rem] leading-tight text-muted-foreground">
                    {view.kind !== 'log' && !solo && (subtitle.startsWith('Just') ? <Lock className="size-2.5" /> : <Users className="size-2.5" />)}
                    {view.kind === 'log' ? 'From Piglet, and your conversations' : subtitle}
                  </p>
                </div>
                {view.kind === 'log' && (
                  <Button variant="ghost" size="sm" className="text-(--accent)" onClick={() => setView({ kind: 'draft', seed: null })}>New</Button>
                )}
                {!noBanks && (
                  <button className="modal-close" aria-label="Close" onClick={deskClose}><X className="size-4" /></button>
                )}
              </div>
              {columnBody}
            </>
          )}
          {composer}
        </section>
      </div>
      {overlays}
    </div>
  )

  return (
    <div className="relative flex min-h-0 flex-1 flex-col overflow-hidden">
      {/* The log, drawn under a conversation so the edge swipe reveals it (useEdgeSwipe). */}
      {view.kind !== 'log' && (
        <div ref={under} inert aria-hidden className="absolute inset-0 flex flex-col bg-background" style={{ visibility: 'hidden' }}>
          {renderHeader(true, true)}
          {base === 'home' ? renderHome(false) : (
            <>
              {renderLogTop()}
              {logEmpty ?? (
                <div ref={underFeed} className="min-h-0 flex-1 overflow-hidden px-4">
                  <div className="mx-auto max-w-2xl space-y-4 py-4">{renderLogItems()}</div>
                </div>
              )}
            </>
          )}
          <Composer disabled still streaming={false} onStop={() => {}} onSend={() => {}}
            audience={!solo && base === 'log' ? audience : undefined} onAudience={() => {}}
            placeholder={base === 'home' ? 'Ask Piglet…' : 'Start a conversation…'} />
        </div>
      )}
    <div ref={screen} className="relative flex min-h-0 flex-1 flex-col bg-background"
      onPointerDownCapture={() => { lastPointer.current = performance.now() }}>
      {renderHeader(view.kind === 'log')}

      {column}
    </div>

      {overlays}
    </div>
  )
}
