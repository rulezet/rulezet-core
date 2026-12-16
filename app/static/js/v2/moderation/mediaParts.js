/** mediaParts.js — shared by the v2 Media page and its side panel: requests with a file, sizes, icons. */
import { create_message } from '/static/js/toaster.js'

export function size(n) {
    if (n < 1024) return `${n} B`
    if (n < 1048576) return `${Math.round(n / 1024)} KB`
    if (n < 1073741824) return `${(n / 1048576).toFixed(1)} MB`
    return `${(n / 1073741824).toFixed(1)} GB`
}
export function fileIcon(ext) {
    if (ext === '.pdf') return 'fa-file-pdf'
    if (['.docx', '.odt'].includes(ext)) return 'fa-file-word'
    if (['.xlsx', '.ods', '.csv'].includes(ext)) return 'fa-file-excel'
    if (['.pptx', '.odp'].includes(ext)) return 'fa-file-powerpoint'
    if (['.zip', '.tar', '.gz'].includes(ext)) return 'fa-file-zipper'
    return 'fa-file'
}
/** 'lib:images' → { root: 'images' } · 'up:avatars' → { category: 'avatars' }: what the routes of media_core expect */
export function scope(source) {
    const [kind, key] = source.split(':')
    return kind === 'lib' ? { root: key } : { category: key }
}
export const isLibrary = source => source.startsWith('lib:')

/** POST a form with a file: its answer, or null after a toast with the reason. */
export async function sendFile(url, fields, file) {
    const body = new FormData()
    for (const [k, v] of Object.entries(fields)) body.append(k, v)
    body.append('file', file)
    try {
        const r = await fetch(url, { method: 'POST', headers: { 'X-CSRFToken': document.getElementById('csrf_token')?.value || '' }, body })
        const d = await r.json()
        if (d.success) return d
        create_message(`${file.name}: ${d.message || 'refused.'}`, 'danger-subtle')
    } catch (e) { create_message(`${file.name} could not be sent.`, 'danger-subtle') }
    return null
}
