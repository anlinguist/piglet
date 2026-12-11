// The conversation list: the log
// pinned on top, then conversations newest first. Private ones carry a lock. Anyone can archive;
// deleting is for your own conversations, or any shared one if you're an owner of the space.
import { useState } from 'react'
import { Archive, Lock, MessageSquarePlus, Pin, Users, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { useSheetDrag } from '@/hooks/useSheetDrag'
import type { Thread } from '@/lib/api'
import { relTime } from '@/lib/money'

export function ThreadsSheet({ threads, activeId, starter, onLog, onSelect, onNew, onArchive, canDelete, onDelete, onClose, onDismissed, closing }: {
  threads: Thread[]; activeId: string | null; starter: (t: Thread) => string
  onLog: () => void; onSelect: (id: string) => void; onNew: () => void; onArchive: (id: string) => void
  canDelete: (t: Thread) => boolean; onDelete: (id: string) => void
  onClose: () => void; onDismissed: () => void; closing: boolean
}) {
  const [target, setTarget] = useState<Thread | null>(null)
  const [deleting, setDeleting] = useState(false)  // the dialog's second step: confirm deleting
  const drag = useSheetDrag(onDismissed)
  return (
    <div className={`modal-overlay ${closing ? 'modal-overlay--exit' : ''}`} onClick={onClose}>
      <div className={`modal ${closing ? 'modal--exit' : ''}`} onClick={(e) => e.stopPropagation()} {...drag}>
        <div className="sheet-handle" />
        <div className="modal-header">
          <h2 className="modal-title">Conversations</h2>
          <div className="flex shrink-0 items-center gap-1">
            <button className="modal-close" aria-label="New conversation" title="New conversation" onClick={onNew}>
              <MessageSquarePlus className="size-4" />
            </button>
            <button className="modal-close" aria-label="Close" onClick={onClose}><X className="size-4" /></button>
          </div>
        </div>
        <div className="modal-body min-h-0 flex-1 overflow-y-auto pb-[max(12px,env(safe-area-inset-bottom))]">
          <div role="button" tabIndex={0} onClick={onLog}
            onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onLog() } }}
            className={`flex w-full cursor-pointer items-start gap-2 border-b border-border/40 px-4 py-3 text-left hover:bg-muted/50 ${activeId === null ? 'bg-muted' : ''}`}>
            <Pin className="mt-0.5 size-3.5 shrink-0 text-(--accent)" />
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm font-medium">Log</p>
              <p className="mt-0.5 text-xs text-muted-foreground">Summaries, heads-ups, and every conversation</p>
            </div>
          </div>
          {threads.map((t) => (
            <div key={t.id} role="button" tabIndex={0} onClick={() => onSelect(t.id)}
              onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onSelect(t.id) } }}
              className={`group flex w-full cursor-pointer items-start gap-2 border-b border-border/40 px-4 py-3 text-left transition-colors hover:bg-muted/50 ${activeId === t.id ? 'bg-muted' : ''}`}>
              {t.shared ? <Users className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" /> : <Lock className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" />}
              <div className="min-w-0 flex-1">
                <p className="truncate text-sm font-medium">{t.title || 'New conversation'}</p>
                <p className="mt-0.5 text-xs text-muted-foreground">
                  {t.shared ? 'Shared' : 'Just you'} · {starter(t)} · {relTime(t.updatedAt)}
                </p>
              </div>
              <button onClick={(e) => { e.stopPropagation(); setDeleting(false); setTarget(t) }}
                className="mt-0.5 shrink-0 rounded p-1 text-muted-foreground transition-colors hover:bg-muted"
                title="Archive" aria-label="Archive conversation">
                <Archive className="size-3.5" />
              </button>
            </div>
          ))}
        </div>
        {target && (
          <div className="fixed inset-0 z-50 flex items-center justify-center">
            <div className="absolute inset-0 bg-black/50" onClick={() => setTarget(null)} />
            <div className="relative z-10 mx-4 w-full max-w-sm rounded-lg border bg-background p-5 shadow-lg">
              {deleting ? (<>
                <h3 className="text-sm font-semibold text-foreground">Delete conversation?</h3>
                <p className="mt-1.5 text-sm text-muted-foreground">
                  <span className="font-medium text-foreground">{target.title || 'New conversation'}</span> and its messages
                  are deleted{target.shared ? ' for everyone in this space' : ''}. This can’t be undone. Changes you
                  accepted in it stay.
                </p>
                <div className="mt-4 flex justify-end gap-2">
                  <Button variant="ghost" onClick={() => setTarget(null)}>Cancel</Button>
                  <Button variant="destructive" onClick={() => { onDelete(target.id); setTarget(null) }}>Delete</Button>
                </div>
              </>) : (<>
                <h3 className="text-sm font-semibold text-foreground">Archive conversation?</h3>
                <p className="mt-1.5 text-sm text-muted-foreground">
                  <span className="font-medium text-foreground">{target.title || 'New conversation'}</span> moves out of the list
                  {target.shared ? ' for everyone in this space' : ''}.
                </p>
                <div className="mt-4 flex items-center justify-end gap-2">
                  {canDelete(target) && (
                    <button className="mr-auto text-sm text-(--danger)" onClick={() => setDeleting(true)}>Delete instead</button>
                  )}
                  <Button variant="ghost" onClick={() => setTarget(null)}>Cancel</Button>
                  <Button variant="destructive" onClick={() => { onArchive(target.id); setTarget(null) }}>Archive</Button>
                </div>
              </>)}
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
