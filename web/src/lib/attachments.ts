// Composer attachments: photos are downscaled here first (which also turns an iPhone's HEIC
// photo into a JPEG Claude can read), then uploaded raw. The server checks everything again.
import { uploadAttachment, type Attachment } from '@/lib/api'

const MAX_EDGE = 1600
export const MAX_FILES = 4
/** Photos (the iPhone picker also offers the camera and Files), PDFs, and CSV or text exports. */
export const ACCEPT = 'image/*,application/pdf,.pdf,.csv,.tsv,.txt,.md,.json,.ofx,.qfx,text/csv,text/plain'

export const isImageFile = (f: File) => f.type.startsWith('image/') || /\.(heic|heif)$/i.test(f.name)

async function downscale(file: File): Promise<Blob> {
  if (file.type === 'image/gif') return file // keep animation
  let bitmap: ImageBitmap
  try { bitmap = await createImageBitmap(file) } catch { return file }
  const scale = Math.min(1, MAX_EDGE / Math.max(bitmap.width, bitmap.height))
  const canvas = document.createElement('canvas')
  canvas.width = Math.round(bitmap.width * scale)
  canvas.height = Math.round(bitmap.height * scale)
  canvas.getContext('2d')!.drawImage(bitmap, 0, 0, canvas.width, canvas.height)
  bitmap.close()
  // Screenshots stay crisp as PNG when small; photos become JPEG.
  const png = file.type === 'image/png' && file.size < 1_500_000
  const out = await new Promise<Blob | null>((r) => canvas.toBlob(r, png ? 'image/png' : 'image/jpeg', 0.85))
  return out ?? file
}

export async function prepareAndUpload(file: File): Promise<Attachment> {
  const image = isImageFile(file)
  const body = image ? await downscale(file) : file
  let name = file.name || (image ? 'Photo.jpg' : 'File')
  if (image && body !== file) name = name.replace(/\.(heic|heif|png|jpe?g|webp)$/i, '') + (body.type === 'image/png' ? '.png' : '.jpg')
  return uploadAttachment(body, name)
}

export function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`
}

/** "PDF · 2 pages · 340 KB", "CSV · 4 KB": what a file chip says under its name. */
export function describeFile(a: Pick<Attachment, 'kind' | 'mime' | 'name' | 'size' | 'pages'>): string {
  const ext = a.name.includes('.') ? a.name.split('.').pop()!.toUpperCase() : ''
  const type = a.kind === 'pdf' ? 'PDF' : a.kind === 'image' ? 'Photo' : ext && ext.length <= 4 ? ext : 'Text'
  const pages = a.pages ? `${a.pages} page${a.pages === 1 ? '' : 's'}` : null
  return [type, pages, formatFileSize(a.size)].filter(Boolean).join(' · ')
}
