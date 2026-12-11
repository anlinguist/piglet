// Long-press on a conversation card in the space log: an iMessage-style peek at how the
// conversation opened (tap it to open), with Open and Archive underneath.
// Piglet archives instead of deleting (a shared conversation belongs
// to everyone in it).
import { useEffect, useState } from 'react'
import { Archive, ExternalLink, Lock, Trash2, Users } from 'lucide-react'
import { getFirstMessages, type Message, type Thread } from '@/lib/api'

const PREVIEW_CHARS = 600

export function ThreadPeek({ thread, seedText, who, onOpen, onArchive, onDelete, onClose }: {
  thread: Thread
  /** the log entry this conversation was started from, if any */
  seedText: string | null
  who: (userId: string | null | undefined) => string
  onOpen: () => void
  onArchive: () => Promise<void>
  /** set when you may delete it (yours, or shared and you own the space) */
  onDelete?: () => Promise<void>
  onClose: () => void
}) {
  const [messages, setMessages] = useState<Message[] | null>(null)
  const [failed, setFailed] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [archiving, setArchiving] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [deleting, setDeleting] = useState(false)

  useEffect(() => {
    getFirstMessages(thread.id).then((r) => setMessages(r.messages), () => setFailed(true))
  }, [thread.id])
  // Release the page-wide selection lock that the long-press set.
  useEffect(() => () => {
    window.setTimeout(() => document.documentElement.classList.remove('msg-menu-open'), 50)
  }, [])

  const first = messages?.find((m) => m.authorKind === 'user')
  const reply = messages?.find((m) => m.authorKind === 'piglet' && m.text.trim())
  const started = new Date(thread.createdAt * 1000).toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' })

  return (
    <>
      <div className="msg-menu-backdrop" onClick={onClose} onContextMenu={(e) => { e.preventDefault(); onClose() }} />
      <div className="thread-peek" onClick={onClose}>
        <button className="thread-peek-card" onClick={(e) => { e.stopPropagation(); onOpen() }}>
          <span className="flex items-center gap-2 border-b border-(--border) px-3.5 py-2.5">
            {thread.shared ? <Users className="size-4 shrink-0 text-(--accent)" /> : <Lock className="size-4 shrink-0 text-(--accent)" />}
            <span className="min-w-0 flex-1 truncate text-[0.8235rem] font-medium text-foreground">{thread.title || 'New conversation'}</span>
            <span className="shrink-0 text-[0.6471rem] text-muted-foreground">{started}</span>
          </span>
          <span className="chat-text block max-h-[46vh] space-y-2.5 overflow-hidden px-3.5 py-3 text-left">
            {!messages && !failed && <span className="thinking-dots flex gap-[3px]"><span /><span /><span /></span>}
            {failed && <span className="text-[0.7647rem] text-muted-foreground">Couldn't load this conversation.</span>}
            {seedText && (
              <span className="block rounded-lg border border-dashed border-border px-2.5 py-1.5 text-[0.7059rem] leading-snug text-muted-foreground">
                From the log: {clip(seedText, 160)}
              </span>
            )}
            {first && (
              <span className="ml-auto block w-fit max-w-[88%]">
                {thread.shared && (
                  <span className="mb-0.5 block pr-1 text-right text-[0.5882rem] font-semibold uppercase tracking-widest text-muted-foreground">
                    {who(first.authorUserId)}
                  </span>
                )}
                <span className="block whitespace-pre-wrap rounded-xl rounded-tr-sm border border-black/10 bg-[var(--msg-user-bg)] px-3 py-2 text-[0.8235rem] leading-relaxed text-[var(--msg-user-text)]">
                  {clip(first.text || (first.attachments?.length ? `📎 ${first.attachments.map((a) => a.name).join(', ')}` : ''), PREVIEW_CHARS)}
                </span>
              </span>
            )}
            {reply && (
              <span className="block max-w-[92%] whitespace-pre-wrap rounded-xl rounded-tl-sm border border-border bg-background px-3 py-2 text-[0.7647rem] leading-relaxed text-foreground/85">
                {clip(reply.text, PREVIEW_CHARS)}
              </span>
            )}
            {messages && !first && !failed && <span className="text-[0.7647rem] text-muted-foreground">No messages yet.</span>}
          </span>
          <span className="block border-t border-(--border) py-1.5 text-center text-[0.6471rem] text-muted-foreground">Tap to open</span>
        </button>
        <div role="menu" className="msg-menu thread-peek-menu" onClick={(e) => e.stopPropagation()}>
          <button role="menuitem" onClick={onOpen}
            className="flex w-full items-center justify-between gap-6 px-4 py-2.5 text-left text-[0.8824rem] text-(--text) active:bg-(--bg-inset)">
            Open conversation<ExternalLink className="size-4 text-(--text-secondary)" />
          </button>
          <button role="menuitem" disabled={archiving}
            onClick={async () => {
              if (!confirming) { setConfirming(true); return }
              setArchiving(true)
              try { await onArchive() } finally { setArchiving(false) }
            }}
            className="flex w-full items-center justify-between gap-6 px-4 py-2.5 text-left text-[0.8824rem] text-(--danger) active:bg-(--bg-inset) disabled:opacity-50">
            {archiving ? 'Archiving…' : confirming ? (thread.shared ? 'Archive for everyone?' : 'Tap again to archive') : 'Archive'}
            <Archive className="size-4" />
          </button>
          {onDelete && (
            <button role="menuitem" disabled={deleting}
              onClick={async () => {
                if (!confirmDelete) { setConfirmDelete(true); return }
                setDeleting(true)
                try { await onDelete() } finally { setDeleting(false) }
              }}
              className="flex w-full items-center justify-between gap-6 px-4 py-2.5 text-left text-[0.8824rem] text-(--danger) active:bg-(--bg-inset) disabled:opacity-50">
              {deleting ? 'Deleting…' : confirmDelete ? (thread.shared ? 'Delete for everyone? Can’t undo' : 'Tap again to delete') : 'Delete'}
              <Trash2 className="size-4" />
            </button>
          )}
        </div>
      </div>
    </>
  )
}

function clip(s: string, n: number): string {
  return s.length > n ? `${s.slice(0, n).trimEnd()}…` : s
}
