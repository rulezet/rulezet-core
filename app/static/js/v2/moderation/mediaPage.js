/**
 * mediaPage.js — the v2 Media page (v2/admin/media.html): folders on the left, files on the right, for any number of
 * files — /admin/media/sources.json gives the folders and their counts, /admin/media/files.json one page of one folder
 * (its sub-folders included), with small previews. "Used n times" comes after the page is shown (usage.json).
 * A click opens MediaPanel.js. Files can be ticked to delete several, and dropped on a folder of the site images.
 */
import { V2Dialog } from '/static/js/v2/components/popup.js'
import { useList, listComponents } from '/static/js/v2/components/listPage.js'
import { num, call } from '/static/js/v2/people/peopleParts.js'
import MediaPanel from '/static/js/v2/moderation/MediaPanel.js'
import { size, fileIcon, scope, isLibrary, sendFile } from '/static/js/v2/moderation/mediaParts.js'
import { create_message } from '/static/js/toaster.js'

const { createApp, ref, reactive, computed, watch, onMounted } = Vue
const IMAGES = '.png,.jpg,.jpeg,.gif,.webp,.svg,.ico,.bmp'

export function mountMedia(el) {
    createApp({
        delimiters: ['[[', ']]'],
        components: { ...listComponents, 'media-panel': MediaPanel, 'v2-dialog': V2Dialog },
        setup() {
            const u = new URLSearchParams(location.search)
            const sources = ref(null)
            const at = reactive({ source: /^(lib|up):\w+$/.test(u.get('source') || '') ? u.get('source') : 'lib:images', folder: u.get('folder') || '' })
            const list = useList({
                url: '/admin/media/files.json', perPage: 48, keep: ['source', 'folder', 'file'],
                extra: () => ({ source: at.source, folder: at.folder }),
                filters: [{ key: 'only', label: 'Show', options: [{ value: 'unused', label: 'Used nowhere' }, { value: 'changed', label: 'Changed on this instance' }] }],
                sorts: [{ value: 'name', label: 'Name' }, { value: 'newest', label: 'Newest' }, { value: 'biggest', label: 'Heaviest' }],
            })
            const lib = computed(() => isLibrary(at.source))
            const current = computed(() => (sources.value || []).find(s => s.key === at.source))
            const groups = computed(() => [{ name: 'Site images', items: (sources.value || []).filter(s => s.kind === 'library') }, { name: 'Uploads', items: (sources.value || []).filter(s => s.kind === 'uploads') }])
            const setUrl = (k, v) => { const x = new URL(location); if (v) x.searchParams.set(k, v); else x.searchParams.delete(k); history.replaceState(null, '', x) }

            // ── folders ──
            const unfolded = reactive(new Set())
            const unfold = k => { if (unfolded.has(k)) unfolded.delete(k); else unfolded.add(k) }
            const hasChildren = (s, f) => s.folders.some(x => x.path.startsWith(f.path + '/'))
            const visible = s => s.folders.filter(f => unfolded.has(s.key) && f.path.split('/').slice(0, -1).every((_, i, a) => unfolded.has(s.key + '/' + a.slice(0, i + 1).join('/'))))
            const browsing = ref(false)                  // phone: the folders are opened by a button
            function reveal() { unfolded.add(at.source); const p = at.folder.split('/').filter(Boolean); for (let i = 1; i < p.length; i++) unfolded.add(at.source + '/' + p.slice(0, i).join('/')) }
            function go(source, folder = '') {
                const other = source !== at.source
                at.source = source; at.folder = folder
                if (other && list.f.only === 'changed' && !isLibrary(source)) list.f.only = ''
                setUrl('source', source === 'lib:images' ? '' : source); setUrl('folder', folder)
                reveal(); ticked.clear(); browsing.value = false
                list.again()
            }
            const trail = computed(() => {
                const parts = at.folder.split('/').filter(Boolean), names = Object.fromEntries((current.value?.folders || []).map(f => [f.path, f.name]))
                return parts.map((p, i) => { const path = parts.slice(0, i + 1).join('/'); return { path, name: names[path] || p } })
            })
            async function loadSources() { const d = await call('/admin/media/sources.json'); if (d) sources.value = d.sources }
            function changed() { loadSources(); list.load(true) }

            // how many places use each image, once the page is on the screen
            const usage = reactive({})
            watch(() => list.items, async items => {
                for (const id of [...ticked]) if (!items.some(f => f.rel === id)) ticked.delete(id)
                if (!lib.value || !items.length) return
                const source = at.source, d = await call('/admin/media/usage.json', { source, rels: items.map(f => f.rel) })
                if (d) for (const [rel, n] of Object.entries(d.usage)) usage[source + '/' + rel] = n
            })
            const used = f => usage[at.source + '/' + f.rel]

            // ── one file ──
            const file = ref('')
            function open(f, e) { if (e && e.target.closest('input, label')) return; file.value = f.rel; setUrl('file', f.rel) }
            function close() { file.value = ''; setUrl('file', '') }
            function renamed(rel) { file.value = rel; setUrl('file', rel) }

            // ── several ──
            const ticked = reactive(new Set()), working = ref(false)
            const tick = f => { if (ticked.has(f.rel)) ticked.delete(f.rel); else ticked.add(f.rel) }
            const all = computed(() => list.items.length > 0 && list.items.every(f => ticked.has(f.rel)))
            function tickAll() { const on = !all.value; for (const f of list.items) if (on) ticked.add(f.rel); else ticked.delete(f.rel) }
            async function removeTicked() {
                const files = list.items.filter(f => ticked.has(f.rel))
                const inUse = files.filter(f => lib.value ? used(f) : f.owner).length
                if (!(await window.rzConfirm(`Delete ${files.length} file${files.length === 1 ? '' : 's'}?\n\n${inUse ? `${inUse} of them ${inUse === 1 ? 'is' : 'are'} still used: what shows ${inUse === 1 ? 'it' : 'them'} loses its image.` : 'Nothing uses them.'}`))) return
                working.value = true
                let n = 0
                for (const f of files) if (await call(`/admin/media/${lib.value ? 'library' : 'upload'}/delete`, { ...scope(at.source), rel: f.rel })) n++
                working.value = false
                ticked.clear()
                if (n) create_message(`${n} file${n === 1 ? '' : 's'} deleted.`, 'success-subtle')
                changed()
            }

            // ── add images to the site's library ──
            const adding = ref(false), over = ref(false), queue = ref([]), sending = ref(false)
            const form = reactive({ folder: '', fresh: '' })
            const folders = computed(() => current.value ? current.value.folders : [])
            function ask(files = []) { Object.assign(form, { folder: at.folder, fresh: '' }); queue.value = [...files]; adding.value = true }
            function drop(e) { over.value = false; if (lib.value && e.dataTransfer?.files.length) ask(e.dataTransfer.files) }
            async function add() {
                const isNew = form.folder === '__new__', folder = isNew ? form.fresh.trim().replace(/^\/+|\/+$/g, '') : form.folder
                if (isNew && !folder) { create_message('Name the new folder.', 'warning-subtle'); return }
                sending.value = true
                let n = 0
                for (const f of queue.value) if (await sendFile('/admin/media/library/upload', { ...scope(at.source), folder, new_folder: isNew ? '1' : '0' }, f)) n++
                sending.value = false
                if (!n) return
                create_message(`${n} image${n === 1 ? '' : 's'} added.`, 'success-subtle')
                adding.value = false
                await loadSources()
                go(at.source, folder)
            }

            // ── originals deleted on this instance ──
            const gone = ref(null)
            async function showGone() { gone.value = []; const d = await call('/admin/media/library.json?refs=0&root=' + scope(at.source).root); gone.value = d ? d.deleted : [] }
            async function bringBack(rel) {
                if (!await call('/admin/media/library/restore', { ...scope(at.source), rel })) return
                create_message('Restored.', 'success-subtle')
                gone.value = gone.value.filter(x => x !== rel)
                if (!gone.value.length) gone.value = null
                changed()
            }

            onMounted(async () => {
                reveal()
                loadSources()
                await list.load()
                if (u.get('file')) file.value = u.get('file')
            })
            return {
                list, at, lib, sources, current, groups, unfolded, unfold, hasChildren, visible, browsing, go, trail, changed, used, file, open, close, renamed,
                ticked, tick, all, tickAll, removeTicked, working, adding, over, queue, sending, form, folders, ask, drop, add, gone, showGone, bringBack, size, fileIcon, num, IMAGES,
            }
        },
    }).mount(el)
}
