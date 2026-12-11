// Files in conversations: tiles for photos and PDFs (a PDF shows its first page, rendered by the
// server), chips for CSV and text files, and a full-screen viewer for photos. A PDF opens in the
// browser's own viewer (a new tab; on iPhone, the in-app Safari sheet). Text files download.
import { useCallback, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { ChevronLeft, ChevronRight, Download, FileText, X } from 'lucide-react'
import { attachmentUrl, type Attachment } from '@/lib/api'
import { describeFile } from '@/lib/attachments'
import { cn } from '@/lib/utils'

/** A message's files, above its text (or alone). Photos open the viewer; PDFs open in the browser. */
const ORDER = { image: 0, pdf: 1, text: 2 } as const

export function AttachmentList({ files: given, mine }: { files: Attachment[]; mine: boolean }) {
  const [open, setOpen] = useState<number | null>(null)
  // Photos together, then PDFs, then the rest.
  const files = [...given].sort((a, b) => ORDER[a.kind] - ORDER[b.kind])
  const images = files.filter((f) => f.kind === 'image')
  const single = images.length === 1
  return (
    <div className={cn('flex max-w-[85%] flex-wrap gap-1.5', mine ? 'justify-end' : 'justify-start')}>
      {files.map((f) => {
        if (f.kind === 'image') {
          const i = images.indexOf(f)
          // One photo shows at its own shape; several sit as squares.
          const ratio = f.width && f.height ? f.width / f.height : 1
          return (
            <button key={f.id} type="button" onClick={() => setOpen(i)} aria-label={`Open photo ${f.name}`}
              className="att-tile overflow-hidden rounded-xl border border-border bg-(--bg-inset)"
              style={single ? { width: `min(15rem, ${Math.round(ratio * 16)}rem)`, aspectRatio: `${Math.max(0.6, Math.min(ratio, 2))}` }
                : { width: '7rem', height: '7rem' }}>
              <img src={attachmentUrl(f.id)} alt="" loading="lazy" decoding="async" className="size-full object-cover" />
            </button>
          )
        }
        if (f.kind === 'pdf') return <PdfTile key={f.id} file={f} />
        return <FileChip key={f.id} file={f} />
      })}
      {open !== null && images[open] && (
        <ImageViewer images={images} index={open} onIndex={setOpen} onClose={() => setOpen(null)} />
      )}
    </div>
  )
}

function PdfTile({ file }: { file: Attachment }) {
  return (
    <a href={attachmentUrl(file.id)} target="_blank" rel="noopener" aria-label={`Open PDF ${file.name}, ${describeFile(file)}`}
      className="att-tile chat-text flex w-[8.5rem] flex-col overflow-hidden rounded-xl border border-border bg-(--bg-surface) no-underline">
      <span className="relative block aspect-[3/4] w-full overflow-hidden border-b border-border bg-white">
        {file.thumb
          ? <img src={attachmentUrl(file.id, true)} alt="" loading="lazy" decoding="async" className="size-full object-cover object-top" />
          : <FileText className="absolute inset-0 m-auto size-8 text-muted-foreground" />}
        <span className="absolute bottom-1.5 right-1.5 rounded bg-(--accent) px-1.5 py-px text-[0.5294rem] font-semibold tracking-wider text-white">PDF</span>
      </span>
      <span className="block px-2 py-1.5 text-left">
        <span className="block truncate text-[0.7059rem] font-medium text-foreground">{file.name}</span>
        <span className="block truncate text-[0.5882rem] text-muted-foreground">{describeFile(file)}</span>
      </span>
    </a>
  )
}

function FileChip({ file }: { file: Attachment }) {
  return (
    <a href={attachmentUrl(file.id)} download={file.name} aria-label={`Download ${file.name}, ${describeFile(file)}`}
      className="att-tile chat-text flex max-w-[16rem] items-center gap-2.5 rounded-xl border border-border bg-(--bg-surface) py-2 pl-2.5 pr-3 no-underline">
      <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-(--accent-subtle) text-(--accent)">
        <FileText className="size-[18px]" />
      </span>
      <span className="min-w-0 flex-1 text-left">
        <span className="block truncate text-[0.7647rem] font-medium text-foreground">{file.name}</span>
        <span className="block truncate text-[0.6471rem] text-muted-foreground">{describeFile(file)}</span>
      </span>
      <Download className="size-4 shrink-0 text-muted-foreground" aria-hidden />
    </a>
  )
}

/** Full-screen photos: tap the photo to see it at full size (and pan), arrows or swipe for the
 *  next one, Escape or the close button to go back. Focus moves in and returns after. */
export function ImageViewer({ images, index, onIndex, onClose }: {
  images: Pick<Attachment, 'id' | 'name'>[]
  index: number
  onIndex: (i: number) => void
  onClose: () => void
}) {
  const [zoomed, setZoomed] = useState(false)
  const closeRef = useRef<HTMLButtonElement>(null)
  const dialog = useRef<HTMLDivElement>(null)
  const touch = useRef<{ x: number; y: number } | null>(null)
  const img = images[index]!
  const many = images.length > 1
  const go = useCallback((d: number) => {
    if (!many) return
    setZoomed(false)
    onIndex((index + d + images.length) % images.length)
  }, [index, images.length, many, onIndex])

  useEffect(() => {
    const before = document.activeElement as HTMLElement | null
    closeRef.current?.focus()
    return () => before?.focus?.()
  }, [])
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { e.preventDefault(); onClose() }
      else if (e.key === 'ArrowRight') go(1)
      else if (e.key === 'ArrowLeft') go(-1)
      else if (e.key === 'Tab') { // keep focus inside the viewer
        const els = dialog.current?.querySelectorAll<HTMLElement>('button, a[href]')
        if (!els?.length) return
        const first = els[0]!, last = els[els.length - 1]!
        if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus() }
        else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus() }
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [go, onClose])

  return createPortal(
    <div ref={dialog} role="dialog" aria-modal="true" aria-label={`Photo: ${img.name}`} className="att-viewer"
      onClick={(e) => e.stopPropagation()}
      onTouchStart={(e) => { e.stopPropagation(); const t = e.touches[0]!; touch.current = { x: t.clientX, y: t.clientY } }}
      onTouchMove={(e) => e.stopPropagation()}
      onTouchEnd={(e) => {
        e.stopPropagation()
        const s = touch.current; touch.current = null
        if (!s || zoomed) return
        const t = e.changedTouches[0]!
        const dx = t.clientX - s.x, dy = t.clientY - s.y
        if (Math.abs(dx) > 60 && Math.abs(dx) > Math.abs(dy)) go(dx < 0 ? 1 : -1)
        else if (dy > 90 && Math.abs(dy) > Math.abs(dx)) onClose() // swipe down to close
      }}>
      <div className="att-viewer-bar">
        <button ref={closeRef} type="button" className="att-viewer-btn" aria-label="Close" onClick={onClose}><X className="size-5" /></button>
        <span className="min-w-0 flex-1 truncate text-center text-[0.8235rem] font-medium">
          {img.name}{many && <span className="ml-1.5 opacity-60">{index + 1} of {images.length}</span>}
        </span>
        <a className="att-viewer-btn" href={attachmentUrl(img.id)} download={img.name} aria-label={`Save ${img.name}`}><Download className="size-5" /></a>
      </div>
      <div className={cn('att-viewer-stage', zoomed && 'is-zoomed')} onClick={(e) => { if (e.target === e.currentTarget) onClose() }}>
        <img key={img.id} src={attachmentUrl(img.id)} alt={img.name} onClick={() => setZoomed((z) => !z)}
          className={cn('att-viewer-img', zoomed && 'is-zoomed')} />
      </div>
      {many && (
        <>
          <button type="button" className="att-viewer-btn att-viewer-prev" aria-label="Previous photo" onClick={() => go(-1)}><ChevronLeft className="size-6" /></button>
          <button type="button" className="att-viewer-btn att-viewer-next" aria-label="Next photo" onClick={() => go(1)}><ChevronRight className="size-6" /></button>
        </>
      )}
      <p className="sr-only" aria-live="polite">{zoomed ? 'Full size. Tap to fit.' : ''}</p>
    </div>,
    document.body,
  )
}

/** Composer tiles for files waiting to be sent: a photo's local preview, a PDF's first page once
 *  it's uploaded, a chip for anything else; each with a remove button. */
export type PendingFile = {
  localId: string; name: string; size: number; kind: 'image' | 'pdf' | 'text'; preview?: string
  status: 'uploading' | 'ready' | 'error'; meta?: Attachment; error?: string
}

export function PendingTile({ file, onRemove, onOpen }: { file: PendingFile; onRemove: () => void; onOpen?: () => void }) {
  const remove = (
    <button type="button" aria-label={`Remove ${file.name}`} onClick={onRemove}
      className="absolute right-1 top-1 z-10 flex size-[22px] items-center justify-center rounded-full bg-black/65 text-white">
      <X className="size-3" />
    </button>
  )
  const busy = file.status === 'uploading' && (
    <span className="absolute inset-0 flex items-center justify-center bg-white/40" role="status" aria-label={`Uploading ${file.name}`}>
      <span className="thinking-dots flex gap-[3px]"><span /><span /><span /></span>
    </span>
  )
  const failed = file.status === 'error' && (
    <span className="absolute inset-x-0 bottom-0 bg-(--danger) px-1 py-px text-center text-[0.5294rem] font-medium text-white">Failed</span>
  )
  const thumb = file.kind === 'image' ? file.preview
    : file.kind === 'pdf' && file.meta?.thumb ? attachmentUrl(file.meta.id, true) : undefined
  if (file.kind !== 'text') {
    const body = thumb
      ? <img src={thumb} alt="" className={cn('size-full object-cover', file.kind === 'pdf' && 'object-top')} />
      : <FileText className="absolute inset-0 m-auto size-6 text-muted-foreground" />
    return (
      <div className="relative size-16 shrink-0 overflow-hidden rounded-lg border border-border bg-white" title={file.error ?? file.name}>
        {onOpen && file.status === 'ready'
          ? <button type="button" className="block size-full" aria-label={`Preview ${file.name}`} onClick={onOpen}>{body}</button>
          : body}
        {file.kind === 'pdf' && <span className="absolute bottom-1 left-1 rounded bg-(--accent) px-1 text-[0.4706rem] font-semibold tracking-wider text-white">PDF</span>}
        {busy}{failed}{remove}
      </div>
    )
  }
  return (
    <div className={cn('chat-text relative flex h-16 w-[10.5rem] shrink-0 items-center gap-2 rounded-lg border bg-(--bg-surface) py-1.5 pl-2 pr-7',
      file.status === 'error' ? 'border-(--danger)/50' : 'border-border')} title={file.error ?? file.name}>
      <span className="flex size-8 shrink-0 items-center justify-center rounded-md bg-(--accent-subtle) text-(--accent)"><FileText className="size-4" /></span>
      <span className="min-w-0 flex-1">
        <span className="block truncate text-[0.7059rem] font-medium text-foreground">{file.name}</span>
        <span className="block truncate text-[0.5882rem] text-muted-foreground">
          {file.status === 'uploading' ? 'Uploading…' : file.status === 'error' ? 'Failed' : describeFile(file.meta ?? { kind: 'text', mime: '', name: file.name, size: file.size, pages: null })}
        </span>
      </span>
      {remove}
    </div>
  )
}
