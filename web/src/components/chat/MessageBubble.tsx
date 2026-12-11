// One message. react-markdown without
// rehype-raw: raw HTML in model output is not rendered. In shared threads, other people's
// messages sit on the left under their name, like a group chat.
import { createContext, memo, useContext } from 'react'
import { Lock, Users } from 'lucide-react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { Avatar } from '@/components/Avatar'
import { AttachmentList } from '@/components/chat/Attachments'
import { PigletLogo } from '@/components/PigletLogo'
import type { Thread } from '@/lib/api'
import { relTime } from '@/lib/money'
import { cn } from '@/lib/utils'
import type { ChatMessage } from '@/hooks/useThread'

const REMARK_PLUGINS = [remarkGfm]
const THREAD_LINK = /^\/app\/\?thread=(th_[0-9A-Z]{26})$/

/** The conversations this person can open, and their names: Home provides them so a link to a
 *  conversation draws as a card from the server's thread list, not from the reply's link text. */
export const ThreadLinks = createContext<{ byId: Record<string, Thread>; who: (id: string | null | undefined) => string }>({
  byId: {}, who: () => 'someone',
})

/** A link's path if it stays inside this app (same origin, under /app/), else null. */
export function inAppHref(href: string | undefined): string | null {
  if (!href) return null
  try {
    const url = new URL(href, window.location.origin)
    if (url.origin !== window.location.origin || !url.pathname.startsWith('/app/')) return null
    return url.pathname + url.search + url.hash
  } catch {
    return null
  }
}

/** Links in Markdown that the model (or anyone) wrote. Only links inside the app are links: one to
 *  another conversation (find_conversations) is a card in place that opens it in the app (Home
 *  listens for the event). Any other URL is plain text, so a link planted through a transaction memo
 *  or a message can't carry data off or lead to a look-alike page. */
function Link({ href: raw, children }: React.AnchorHTMLAttributes<HTMLAnchorElement>) {
  const { byId, who } = useContext(ThreadLinks)
  const href = inAppHref(raw)
  if (href === null) return <span>{children}</span>
  const id = THREAD_LINK.exec(href)?.[1]
  if (id) {
    const open = (e: React.MouseEvent) => {
      e.preventDefault()
      window.dispatchEvent(new CustomEvent('piglet:open-thread', { detail: id }))
    }
    const thread = byId[id]
    // Archived (not in the list): a plain link, still opens it.
    if (!thread) return <a href={href} className="text-(--accent) underline underline-offset-2" onClick={open}>{children}</a>
    // Spans in an <a>: valid inside the paragraph or list item the link sits in.
    return (
      <a href={href} onClick={open}
        className="not-prose my-1.5 flex w-full items-center gap-2.5 rounded-xl border border-border bg-(--bg-surface) px-3 py-2 text-left no-underline transition-colors hover:bg-(--bg-inset)">
        {thread.shared ? <Users className="size-4 shrink-0 text-(--accent)" /> : <Lock className="size-4 shrink-0 text-(--accent)" />}
        <span className="min-w-0 flex-1">
          <span className="block text-[0.5882rem] font-semibold uppercase tracking-widest text-(--accent)">
            {thread.shared ? 'Conversation' : 'Private conversation'} · {who(thread.createdBy)}
          </span>
          <span className="chat-text block truncate text-[0.8824rem] text-foreground">{thread.title || 'New conversation'}</span>
        </span>
        <span className="shrink-0 text-[0.6471rem] text-muted-foreground">{relTime(thread.updatedAt)}</span>
      </a>
    )
  }
  return <a href={href}>{children}</a>
}
/** Use for every Markdown render (chat and log), so links follow the rule above. */
export const MARKDOWN_COMPONENTS = { a: Link }

export const MessageBubble = memo(function MessageBubble({ message, mine, label, picture, pressProps }: {
  message: ChatMessage
  /** your own message: right-aligned in your color */
  mine: boolean
  /** speaker label shown above (null = same speaker as the previous bubble) */
  label: string | null
  /** the speaker's Google photo, shown beside their name (falls back to an initial); Piglet gets its mark */
  picture?: string
  pressProps?: React.HTMLAttributes<HTMLDivElement>
}) {
  const human = message.role === 'user'
  const files = message.attachments ?? []
  return (
    <div className={cn('relative flex w-full min-w-0 flex-col gap-1', mine ? 'items-end' : 'items-start')}>
      {label && (
        <span className={cn('flex items-center gap-1.5 px-1 text-[0.6471rem] font-semibold uppercase tracking-widest text-muted-foreground', mine ? 'pr-2' : 'pl-1')}>
          {!human && !message.error && <PigletMark />}
          {human && picture !== undefined && !mine && <Avatar name={label} picture={picture} size={18} />}
          {label}
          {human && picture !== undefined && mine && <Avatar name={label} picture={picture} size={18} />}
        </span>
      )}
      {files.length > 0 && <AttachmentList files={files} mine={mine} />}
      {(message.text || !files.length) && <div data-msg-id={message.id} {...pressProps} className={cn(
        'msg-press chat-text relative min-w-0 max-w-[85%] overflow-hidden break-words rounded-xl px-3.5 py-2.5 text-[1rem] leading-[1.45] shadow-sm',
        mine
          ? 'rounded-tr-sm border border-black/10 bg-[var(--msg-user-bg)] text-[var(--msg-user-text)]'
          : message.error
            ? 'rounded-tl-sm border border-(--danger)/30 bg-(--danger-subtle) text-(--danger)'
            : human
              ? 'rounded-tl-sm border border-border bg-(--bg-elevated) text-foreground'
              : 'rounded-tl-sm border border-border bg-background text-foreground',
        message.pending && 'opacity-70',
      )}>
        {human || message.error ? (
          <p className="m-0 whitespace-pre-wrap">{message.text}</p>
        ) : (
          <div className="prose prose-sm text-[1em]! max-w-none overflow-x-auto text-foreground prose-p:my-1.5 prose-p:leading-[1.45] prose-ol:pl-[2.1em] prose-ul:pl-[1.4em] prose-pre:my-2 prose-pre:border prose-pre:border-border prose-pre:bg-secondary/50 prose-table:text-[0.7647rem] prose-headings:text-foreground prose-strong:text-foreground">
            <Markdown remarkPlugins={REMARK_PLUGINS} components={MARKDOWN_COMPONENTS}>{message.text}</Markdown>
          </div>
        )}
      </div>}
    </div>
  )
})

/** Piglet's avatar beside its label: the app icon, small and round. */
export function PigletMark() {
  return (
    <span className="logo-tile flex size-[18px] shrink-0 items-center justify-center rounded-full bg-(--brand)">
      <PigletLogo size={14} />
    </span>
  )
}

