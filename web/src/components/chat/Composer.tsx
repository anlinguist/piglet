// The composer: auto-growing textarea, round send button that turns into a stop button, and
// attachments (a paperclip, drag and drop, pasted photos, files uploaded as
// they're added; photos and PDFs show thumbnails, other files a chip). When a message will start
// a new conversation, a toggle picks who it's with (shared with the space, or just you).
import { useCallback, useEffect, useRef, useState } from 'react'
import { Lock, Paperclip, Users } from 'lucide-react'
import { ImageViewer, PendingTile, type PendingFile } from '@/components/chat/Attachments'
import { attachmentUrl, deleteAttachment, type Attachment } from '@/lib/api'
import { ACCEPT, MAX_FILES, isImageFile, prepareAndUpload } from '@/lib/attachments'
import { cn } from '@/lib/utils'

let n = 0

// On phones the keyboard's return key makes a new line (lists, bullets) and the round button
// sends; with a hardware keyboard Enter sends and Shift+Enter makes a new line.
const TOUCH = typeof window !== 'undefined' && window.matchMedia?.('(pointer: coarse)').matches
const LIST_ITEM = /^(\s*)([-*•]|(\d+)[.)])\s+(.*)$/

/** Text after a new line at the cursor: a list keeps going with the next marker, and a new
 *  line on an empty item ends the list. Null when the line isn't a list item. */
function continueList(value: string, at: number): { value: string; cursor: number } | null {
  const start = value.lastIndexOf('\n', at - 1) + 1
  const m = LIST_ITEM.exec(value.slice(start, at))
  if (!m) return null
  const [, indent, marker, num, rest] = m
  if (!rest!.trim()) return { value: value.slice(0, start) + value.slice(at), cursor: start }
  const next = num ? `${Number(num) + 1}${marker!.slice(-1)}` : marker
  const insert = `\n${indent}${next} `
  return { value: value.slice(0, at) + insert + value.slice(at), cursor: at + insert.length }
}

export function Composer({ disabled, streaming, onSend, onStop, placeholder, draft, audience, onAudience, onFocus, onBlur, onEscape, still }: {
  disabled: boolean
  streaming: boolean
  onSend: (text: string, files: Attachment[]) => void
  onStop: () => void
  placeholder: string
  /** prefill from elsewhere ("Ask about this"); bump n to apply again */
  draft?: { text: string; n: number } | null
  /** set when sending starts a new conversation */
  audience?: 'shared' | 'private'
  onAudience?: (a: 'shared' | 'private') => void
  /** the field gained focus (Home: from the piggy banks into the log) */
  onFocus?: () => void
  /** the field lost focus; ``empty``: nothing typed (Home: back to the piggy banks) */
  onBlur?: (e: React.FocusEvent<HTMLTextAreaElement>, empty: boolean) => void
  /** Escape in the field (Home: back to the piggy banks) */
  onEscape?: () => void
  /** a non-interactive copy (drawn under a conversation for the swipe back): no file picker */
  still?: boolean
}) {
  const [input, setInput] = useState('')
  const [files, setFiles] = useState<PendingFile[]>([])
  const [notice, setNotice] = useState<string | null>(null)
  const [dragging, setDragging] = useState(false)
  const [viewing, setViewing] = useState<number | null>(null)
  const ref = useRef<HTMLTextAreaElement>(null)
  const picker = useRef<HTMLInputElement>(null)
  const dragDepth = useRef(0)
  const filesRef = useRef<PendingFile[]>([])
  useEffect(() => { filesRef.current = files }, [files])
  useEffect(() => () => filesRef.current.forEach((f) => f.preview && URL.revokeObjectURL(f.preview)), [])

  const addFiles = useCallback((list: File[]) => {
    if (!list.length) return
    setNotice(null)
    const room = MAX_FILES - filesRef.current.length
    if (list.length > room) setNotice(`Up to ${MAX_FILES} files per message.`)
    const take = list.slice(0, Math.max(0, room))
    const added: PendingFile[] = take.map((file) => {
      const image = isImageFile(file)
      const pdf = !image && (file.type === 'application/pdf' || /\.pdf$/i.test(file.name))
      return {
        localId: `f${n++}`, name: file.name || (image ? 'Photo' : 'File'), size: file.size,
        kind: image ? 'image' : pdf ? 'pdf' : 'text', preview: image ? URL.createObjectURL(file) : undefined,
        status: 'uploading',
      }
    })
    filesRef.current = [...filesRef.current, ...added]
    setFiles((prev) => [...prev, ...added])
    // Upload outside the state updater (React dev mode runs updaters twice).
    added.forEach((p, i) => {
      prepareAndUpload(take[i]!).then(
        (meta) => setFiles((cur) => {
          if (!cur.some((f) => f.localId === p.localId)) { void deleteAttachment(meta.id).catch(() => {}); return cur } // removed meanwhile
          return cur.map((f) => (f.localId === p.localId ? { ...f, status: 'ready', meta, name: meta.name, kind: meta.kind } : f))
        }),
        (err: Error) => setFiles((cur) => cur.map((f) => (f.localId === p.localId ? { ...f, status: 'error', error: err.message } : f))),
      )
    })
  }, [])

  const remove = (id: string) => setFiles((cur) => {
    const f = cur.find((x) => x.localId === id)
    if (f?.preview) URL.revokeObjectURL(f.preview)
    if (f?.meta) void deleteAttachment(f.meta.id).catch(() => {}) // else the sweep takes it within the hour
    return cur.filter((x) => x.localId !== id)
  })

  const resize = useCallback(() => {
    const ta = ref.current
    if (!ta) return
    ta.style.height = 'auto'
    if (!ta.value) return
    const cs = getComputedStyle(ta)
    const line = parseFloat(cs.lineHeight) || 22
    const pad = (parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.paddingBottom) || 0)
    ta.style.height = `${Math.min(ta.scrollHeight, line * 8 + pad)}px`
  }, [])
  useEffect(resize, [input, resize])
  useEffect(() => {
    if (!draft) return
    setInput(draft.text)
    requestAnimationFrame(() => {
      const ta = ref.current
      if (ta) { ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length) }
    })
  }, [draft?.n]) // eslint-disable-line react-hooks/exhaustive-deps

  const uploading = files.some((f) => f.status === 'uploading')
  const ready = files.filter((f) => f.status === 'ready' && f.meta).map((f) => f.meta!)
  const canSend = !disabled && !uploading && (input.trim().length > 0 || ready.length > 0)
  const submit = () => {
    if (!canSend) return
    onSend(input, ready)
    setInput('')
    files.forEach((f) => f.preview && URL.revokeObjectURL(f.preview))
    setFiles([])
    setNotice(null)
  }
  const shown = files.filter((f) => f.kind === 'image' && f.status === 'ready' && f.meta)
  const error = notice ?? files.find((f) => f.error)?.error

  return (
    <div className={cn('composer-bar relative z-40 shrink-0 border-t border-(--border) bg-(--bg-surface) px-3 pb-[max(8px,env(safe-area-inset-bottom))] pt-2',
      dragging && 'bg-(--accent-subtle)')}
      onDragEnter={(e) => { if (!still && e.dataTransfer.types.includes('Files')) { dragDepth.current++; setDragging(true) } }}
      onDragLeave={() => { dragDepth.current = Math.max(0, dragDepth.current - 1); if (!dragDepth.current) setDragging(false) }}
      onDragOver={(e) => { if (!still && e.dataTransfer.types.includes('Files')) e.preventDefault() }}
      onDrop={(e) => { if (still) return; e.preventDefault(); dragDepth.current = 0; setDragging(false); addFiles(Array.from(e.dataTransfer.files)) }}>
      {dragging && (
        <div className="pointer-events-none absolute inset-0 z-30 flex items-center justify-center gap-2 border-2 border-dashed border-(--accent) text-sm font-semibold text-(--accent)">
          <Paperclip className="size-5" /> Drop files to attach
        </div>
      )}
      {files.length > 0 && (
        <div className="mb-2 flex gap-2 overflow-x-auto pb-0.5 pl-1" aria-label="Attached files">
          {files.map((f) => (
            <PendingTile key={f.localId} file={f} onRemove={() => remove(f.localId)}
              onOpen={f.kind === 'image' ? () => setViewing(shown.indexOf(f))
                : f.kind === 'pdf' && f.meta ? () => window.open(attachmentUrl(f.meta!.id), '_blank', 'noopener') : undefined} />
          ))}
        </div>
      )}
      {error && <p className="mb-1.5 pl-1 text-[0.6471rem] text-(--danger)" role="alert">{error}</p>}
      {viewing !== null && shown[viewing] && (
        <ImageViewer images={shown.map((f) => f.meta!)} index={viewing} onIndex={setViewing} onClose={() => setViewing(null)} />
      )}
      {audience && onAudience && (
        <div className="mb-1.5 flex items-center gap-1.5 pl-1 text-[0.6471rem] text-muted-foreground">
          <span>New conversation:</span>
          {(['shared', 'private'] as const).map((a) => (
            <button key={a} type="button" onClick={() => onAudience(a)} aria-pressed={audience === a}
              className={cn('inline-flex items-center gap-1 rounded-full border px-2 py-0.5 transition-colors',
                audience === a ? 'border-(--accent) bg-(--accent-subtle) text-(--accent)' : 'border-border text-muted-foreground')}>
              {a === 'shared' ? <Users className="size-3" /> : <Lock className="size-3" />}
              {a === 'shared' ? 'Shared' : 'Just me'}
            </button>
          ))}
        </div>
      )}
      {/* The bar is the field: no box inside it. */}
      <div style={{ ['--row' as string]: 'max(36px, 1.375rem + 10px)' }}
        className="flex items-end gap-1.5 py-0.5">
        <button type="button" aria-label="Attach a photo or file" onClick={() => picker.current?.click()}
          style={{ marginBottom: 'calc((var(--row) - 36px) / 2)' }} disabled={still || disabled || files.length >= MAX_FILES}
          className="flex size-9 shrink-0 items-center justify-center rounded-full text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground disabled:opacity-40">
          <Paperclip className="size-[19px]" />
        </button>
        {/* The iPhone's picker offers Photo Library, Take Photo and Choose File for these types. */}
        {!still && <input ref={picker} type="file" className="hidden" multiple accept={ACCEPT} tabIndex={-1} aria-hidden
          onChange={(e) => { addFiles(Array.from(e.target.files ?? [])); e.target.value = '' }} />}
        <textarea
          ref={ref}
          rows={1}
          value={input}
          enterKeyHint={TOUCH ? 'enter' : 'send'}
          onChange={(e) => setInput(e.target.value)}
          onPaste={(e) => {
            const pasted = Array.from(e.clipboardData.files)
            if (pasted.length && !still) { e.preventDefault(); addFiles(pasted) }
          }}
          onFocus={onFocus}
          onBlur={onBlur && ((e) => onBlur(e, !e.currentTarget.value.trim() && !filesRef.current.length))}
          onKeyDown={(e) => {
            if (e.key === 'Escape' && onEscape) { e.preventDefault(); onEscape(); return }
            if (e.key !== 'Enter' || e.nativeEvent.isComposing) return
            if (!TOUCH && !e.shiftKey) { e.preventDefault(); submit(); return }
            const ta = e.currentTarget
            if (ta.selectionStart !== ta.selectionEnd) return
            const next = continueList(ta.value, ta.selectionStart)
            if (!next) return
            e.preventDefault()
            setInput(next.value)
            requestAnimationFrame(() => ref.current?.setSelectionRange(next.cursor, next.cursor))
          }}
          placeholder={placeholder}
          aria-label={placeholder}
          className="chat-text max-h-[calc(1.375em*8+36px)] min-h-(--row) flex-1 resize-none border-none bg-transparent p-0 py-[max(5px,calc((36px-1.375rem)/2))] text-base leading-[1.375] text-foreground placeholder:text-muted-foreground/60 focus:outline-none focus:ring-0"
          style={{ overflowY: 'auto' }}
        />
        {streaming ? (
          <button type="button" aria-label="Stop" onClick={onStop} style={{ marginBottom: 'calc((var(--row) - 36px) / 2)' }}
            className="flex size-9 shrink-0 cursor-pointer items-center justify-center rounded-full border-none bg-destructive text-white shadow-sm transition-all hover:opacity-90 active:scale-95">
            <svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="2" ry="2" /></svg>
          </button>
        ) : (
          <button type="button" aria-label="Send" onClick={submit} disabled={!canSend} style={{ marginBottom: 'calc((var(--row) - 36px) / 2)' }}
            className={cn('flex size-9 shrink-0 items-center justify-center rounded-full border-none shadow-sm transition-all',
              canSend
                ? 'cursor-pointer bg-[var(--btn-approve-bg)] text-[var(--btn-approve-text)] hover:scale-105 hover:opacity-90 active:scale-95'
                : 'cursor-not-allowed bg-[var(--bg-elevated)] text-muted-foreground shadow-none')}>
            <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round"><path d="M12 19V5" /><path d="m5 12 7-7 7 7" /></svg>
          </button>
        )}
      </div>
    </div>
  )
}
