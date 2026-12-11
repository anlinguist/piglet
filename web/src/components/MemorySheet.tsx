// What Piglet remembers that you can see: space memories, plus your private ones. Opens over Settings.
import { useEffect, useState } from 'react'
import { Lock, Trash2 } from 'lucide-react'
import { forgetMemory, getMemories, type Memory } from '@/lib/api'
import { StackedSheet } from '@/components/ui/stacked-sheet'

export function MemorySheet({ onClose }: { onClose: () => void }) {
  const [items, setItems] = useState<Memory[] | null>(null)
  useEffect(() => { void getMemories().then((r) => setItems(r.memories), () => setItems([])) }, [])
  return (
    <StackedSheet title="What Piglet remembers" onClose={onClose} className="p-4 pb-[max(16px,env(safe-area-inset-bottom))]">
      {items === null ? <p className="text-sm text-muted-foreground">Loading…</p>
        : items.length === 0 ? <p className="text-sm text-muted-foreground">Nothing yet. Tell Piglet about goals or plans and it'll keep them in mind.</p>
        : (
          <ul className="settings-group overflow-hidden rounded-xl border border-(--border) bg-(--bg-surface)">
            {items.map((m) => (
              <li key={m.id} className="flex items-start gap-3 px-4 py-3 text-[0.8824rem]">
                {!m.shared && <Lock className="mt-0.5 size-3.5 shrink-0 text-(--text-muted)" aria-label="Only you" />}
                <span className="min-w-0 flex-1">{m.text}</span>
                <button aria-label="Forget" className="shrink-0 rounded p-1 text-(--text-muted) hover:bg-(--bg-inset)"
                  onClick={() => void forgetMemory(m.id).then(() => setItems((cur) => cur?.filter((x) => x.id !== m.id) ?? null))}>
                  <Trash2 className="size-3.5" />
                </button>
              </li>
            ))}
          </ul>
        )}
      <p className="mt-3 text-[0.7647rem] text-(--text-muted)">Memories from shared chats are visible to the space. Ones with a lock came from your private chats.</p>
    </StackedSheet>
  )
}
