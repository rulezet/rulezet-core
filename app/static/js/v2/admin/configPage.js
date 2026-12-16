/**
 * Rulezet v2 — Configuration (templates/v2/admin/app_settings.html): every setting of app/config/, a search (names,
 * descriptions and values), each setting's form (js/v2/admin/ValueEditor.js) or its JSON, its history, back to the
 * file value, the merge with an updated file. Same routes as the classic page (admin/app_settings.html):
 *   GET /admin/configuration/data?only=settings · POST /admin/configuration/<key> {value} · …/reset · …/history ·
 *   …/restore/<id> · …/accept_merge
 * Page: every on / off setting at the top (switched right there), then the categories on the left, folded — opening one
 * shows all its settings on the right, one card each (CfSetting); a click on a setting scrolls to its card. A search or
 * a filter opens the categories that match.
 * The address keeps the category (?cat=), the setting (?key=) and the search (?q=; the old ?q=cache.enabled still works).
 */
import VeNode, { duration } from '/static/js/v2/admin/ValueEditor.js'
import { create_message } from '/static/js/toaster.js'

const { createApp, ref, reactive, computed, watch, nextTick, onMounted, onBeforeUnmount } = Vue
const clone = v => v === undefined ? undefined : JSON.parse(JSON.stringify(v))
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b)
const csrf = () => document.getElementById('csrf_token')?.value || ''
const post = (url, body) => fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf() }, body: JSON.stringify(body || {}) })
    .then(r => r.json().catch(() => ({ success: false, message: 'Unexpected answer (' + r.status + ').' })))
const ACTIONS = { saved: 'Saved', reset: 'Back to the file', restored: 'Restored', merged: 'Merge kept' }
const when = iso => { try { return new Date(iso).toLocaleString() } catch { return iso } }

// ── one setting: its form or JSON, history, file value, merge, save ──
const CfSetting = {
    name: 'CfSetting',
    delimiters: ['[[', ']]'],
    components: { VeNode },
    props: { s: { type: Object, required: true }, focus: Boolean },
    emits: ['dirty', 'changed'],
    setup(props, { emit }) {
        const draft = ref(null), mode = ref('form'), jsonText = ref(''), jsonError = ref(''), busy = ref(false)
        const history = ref(null), showHistory = ref(false), seen = ref(null)
        function reset() {
            draft.value = { v: clone(props.s.value) }
            jsonText.value = JSON.stringify(props.s.value, null, 2); jsonError.value = ''
            history.value = null; showHistory.value = false; seen.value = null
        }
        reset()
        // the server's value changed (this card saved, reset, restored, or a switch): start again from it
        watch(() => JSON.stringify([props.s.value, props.s.overridden, props.s.file_changed]), reset)
        const dirty = computed(() => {
            if (mode.value === 'json') { try { return !same(JSON.parse(jsonText.value), props.s.value) } catch { return true } }
            return !same(draft.value && draft.value.v, props.s.value)
        })
        watch(dirty, d => emit('dirty', props.s.key, d), { immediate: true })
        function setMode(m) {
            if (m === mode.value) return
            if (m === 'json') { jsonText.value = JSON.stringify(draft.value.v, null, 2); jsonError.value = '' }
            else {
                try { draft.value = { v: JSON.parse(jsonText.value) }; jsonError.value = '' }
                catch (e) { jsonError.value = 'Not valid JSON: ' + e.message; return }
            }
            mode.value = m
        }
        const url = path => '/admin/configuration/' + encodeURIComponent(props.s.key) + (path || '')
        async function save() {
            let value
            if (mode.value === 'json') {
                try { value = JSON.parse(jsonText.value) } catch (e) { jsonError.value = 'Not valid JSON: ' + e.message; return }
            } else value = draft.value.v
            busy.value = true
            try {
                const d = await post(url(), { value })
                create_message(d.message || (d.success ? 'Saved.' : 'Not saved.'), d.success ? 'success-subtle' : 'danger-subtle')
                if (d.success) emit('changed')
                else if (mode.value === 'json') jsonError.value = d.message
            } finally { busy.value = false }
        }
        async function act(path, ok) {
            busy.value = true
            try {
                const d = await post(url(path))
                create_message(d.message || ok, d.success ? 'success-subtle' : 'danger-subtle')
                if (d.success) emit('changed')
            } finally { busy.value = false }
        }
        const resetIt = () => act('/reset', 'Back to the file value.')
        const keepMerge = () => act('/accept_merge', 'Merge kept.')
        const restore = h => act('/restore/' + h.id, 'Version restored.')
        async function toggleHistory() {
            showHistory.value = !showHistory.value
            if (showHistory.value && !history.value) history.value = (await fetch(url('/history')).then(r => r.json())).history || []
        }
        return { draft, mode, jsonText, jsonError, busy, history, showHistory, seen, dirty, setMode, save, cancel: reset,
                 resetIt, keepMerge, restore, toggleHistory, ACTIONS, when }
    },
    template: `
<article class="cf-card" :class="{ 'is-focus': focus, 'is-dirty': dirty }" :id="'cf-' + s.key">
    <header class="cf-head">
        <div class="cf-head-text">
            <h3>[[ s.label ]]</h3>
            <p v-if="s.description">[[ s.description ]]</p>
            <div class="cf-meta"><code>[[ s.key ]]</code>
                <span class="v2-pill" :class="s.overridden ? 'is-seen' : 'is-off'">[[ s.overridden ? 'Changed here' : 'File value' ]]</span>
                <span v-if="s.public" class="v2-pill is-off" :title="'Readable by the front end at /api/config/settings/' + s.key"><i class="fa-solid fa-globe"></i>Public</span></div>
        </div>
        <div class="cf-head-tools">
            <div class="cf-mode" role="group" aria-label="Edit as">
                <button type="button" :class="{ 'is-on': mode === 'form' }" @click="setMode('form')"><i class="fa-solid fa-table-list"></i>Form</button>
                <button type="button" :class="{ 'is-on': mode === 'json' }" @click="setMode('json')"><i class="fa-solid fa-code"></i>JSON</button></div>
            <button type="button" class="imp-btn pp-btn-s" :class="{ 'is-on': showHistory }" @click="toggleHistory"><i class="fa-solid fa-clock-rotate-left"></i>History</button>
            <button v-if="s.overridden" type="button" class="imp-btn pp-btn-s" :disabled="busy" @click="resetIt" title="Use the value of the file again"><i class="fa-solid fa-rotate-left"></i>File value</button>
        </div>
    </header>

    <div v-if="s.error" class="cf-banner is-bad"><i class="fa-solid fa-triangle-exclamation"></i><div><b>This file cannot be read</b><p>[[ s.error ]]</p></div></div>
    <div v-else-if="s.file_changed" class="cf-banner"><i class="fa-solid fa-code-merge"></i>
        <div><b>The file changed with an update</b><p>The value in use is your change merged with the new file. Keep the merge, or drop your change and use the file.</p></div>
        <button type="button" class="imp-btn pp-btn-s imp-btn--main" :disabled="busy" @click="keepMerge">Keep the merge</button>
        <button type="button" class="imp-btn pp-btn-s" :disabled="busy" @click="resetIt">Use the file</button></div>

    <div v-if="showHistory" class="cf-history">
        <p v-if="!history" class="cf-none">Loading…</p>
        <p v-else-if="!history.length" class="cf-none">Never changed from this page: the value is the file's.</p>
        <ol v-else>
            <li v-for="h in history" :key="h.id">
                <span class="cf-h-what"><b>[[ ACTIONS[h.action] || h.action ]]</b> · [[ h.user || 'someone' ]] · [[ when(h.created_at) ]]</span>
                <span class="cf-h-tools"><button type="button" class="cf-link" @click="seen = seen === h.id ? null : h.id">[[ seen === h.id ? 'Hide' : 'See' ]]</button>
                    <button type="button" class="imp-btn pp-btn-s" :disabled="busy" @click="restore(h)">Restore</button></span>
                <pre v-if="seen === h.id" class="cf-pre">[[ h.action === 'reset' ? 'The file value' : JSON.stringify(h.value, null, 2) ]]</pre>
            </li>
        </ol>
    </div>

    <div class="cf-form" v-if="!s.error">
        <ve-node v-if="mode === 'form'" :holder="draft" k="v" :form="s.form" :shape="s.default" :setting-key="s.key"></ve-node>
        <template v-else>
            <textarea v-model="jsonText" class="cf-json" spellcheck="false" aria-label="The value as JSON"></textarea>
            <p v-if="jsonError" class="cf-err"><i class="fa-solid fa-circle-xmark"></i>[[ jsonError ]]</p>
        </template>
    </div>

    <div class="cf-savebar" :class="{ 'is-on': dirty }">
        <span><i class="fa-solid fa-pen"></i>Unsaved changes</span>
        <button type="button" class="imp-btn pp-btn-s" :disabled="busy" @click="cancel">Cancel</button>
        <button type="button" class="imp-btn pp-btn-s imp-btn--main" :disabled="busy" @click="save"><i class="fa-solid" :class="busy ? 'fa-spinner fa-spin' : 'fa-check'"></i>Save</button>
    </div>
</article>`,
}

export function mountConfig(selector) {
    createApp({
        delimiters: ['[[', ']]'],
        components: { CfSetting },
        setup() {
            const settings = ref(null), q = ref(''), filter = ref('all'), busy = ref(false), phoneForm = ref(false)
            const view = ref(null)            // { cat: 'Rules' } — every setting of a category — or { key: 'cache.enabled' } — one
            const focusKey = ref(null)
            const dirtyKeys = reactive({})
            const anyDirty = () => Object.keys(dirtyKeys).some(k => dirtyKeys[k])
            const setDirty = (k, d) => { dirtyKeys[k] = d }

            // ── list ──
            const hay = s => (s._hay ||= [s.label, s.key, s.category, s.description, JSON.stringify(s.value)].join('\n').toLowerCase())
            const matches = s => {
                const t = q.value.trim().toLowerCase()
                if (filter.value === 'changed' && !s.overridden) return false
                if (filter.value === 'review' && !s.file_changed && !s.error) return false
                return !t || t.split(/\s+/).every(w => hay(s).includes(w))
            }
            const shown = computed(() => (settings.value || []).filter(matches))
            const isSwitch = s => typeof s.value === 'boolean' && !s.error
            const switches = computed(() => (settings.value || []).filter(isSwitch).sort((a, b) => a.label.localeCompare(b.label)))
            // a category's settings, split in sub-groups when several keys share a family (tour.page.* in Tutorial)
            function subGroups(items) {
                const fam = s => s.key.split('.').slice(0, 2).join('.')
                const n = {}
                for (const s of items) if (s.key.split('.').length > 2) n[fam(s)] = (n[fam(s)] || 0) + 1
                const big = Object.keys(n).filter(f => n[f] >= 4 && n[f] < items.length)
                const rest = items.filter(s => !big.includes(fam(s)))
                return [{ name: '', items: rest }, ...big.map(f => ({ name: f + '.*', items: items.filter(s => fam(s) === f) }))].filter(g => g.items.length)
            }
            const groups = computed(() => {
                const out = []
                for (const s of shown.value) {
                    if (isSwitch(s)) continue
                    let g = out.find(x => x.name === s.category)
                    if (!g) out.push(g = { name: s.category, items: [] })
                    g.items.push(s)
                }
                for (const g of out) {
                    g.changed = g.items.filter(s => s.overridden).length
                    g.review = g.items.some(s => s.file_changed || s.error)
                    g.subs = subGroups(g.items)
                }
                return out.sort((a, b) => a.name.localeCompare(b.name))
            })
            const counts = computed(() => {
                const all = settings.value || []
                return { all: all.length, changed: all.filter(s => s.overridden).length, review: all.filter(s => s.file_changed || s.error).length }
            })
            function matchedIn(s) {
                const t = q.value.trim().toLowerCase()
                if (!t) return ''
                if ([s.label, s.key, s.description].join(' ').toLowerCase().includes(t)) return ''
                return JSON.stringify(s.value).toLowerCase().includes(t) ? 'in its value' : ''
            }
            const opened = reactive({})
            const narrowed = computed(() => !!q.value.trim() || filter.value !== 'all')
            const isOpen = g => narrowed.value || !!opened[g.name]

            // ── what the right side shows ──
            const viewItems = computed(() => {
                const all = settings.value || []
                if (!view.value) return []
                if (view.value.key) return all.filter(s => s.key === view.value.key)
                const items = all.filter(s => s.category === view.value.cat && !isSwitch(s))
                // a sub-group family (tour.page.*) after the rest, like the list
                return subGroups(items).flatMap(g => g.items)
            })
            const viewTitle = computed(() => view.value && (view.value.cat || (viewItems.value[0] || {}).category || ''))
            function setView(v, focus) {
                const same_ = view.value && ((v.cat && v.cat === view.value.cat) || (v.key && v.key === view.value.key))
                if (!same_ && anyDirty()) { create_message('Save or cancel your changes first.', 'warning-subtle'); return false }
                view.value = v
                if (!same_) for (const k of Object.keys(dirtyKeys)) delete dirtyKeys[k]
                focusKey.value = focus || null
                phoneForm.value = true
                const url = new URL(location.href)
                url.searchParams.delete('cat'); url.searchParams.delete('key')
                if (focus) url.searchParams.set('key', focus); else if (v.cat) url.searchParams.set('cat', v.cat); else url.searchParams.set('key', v.key)
                window.history.replaceState(null, '', url)
                if (focus) nextTick(() => document.getElementById('cf-' + focus)?.scrollIntoView({ behavior: 'smooth', block: 'start' }))
                else if (!same_) nextTick(() => { const m = document.querySelector('.cf-main'); if (m && m.getBoundingClientRect().top < 0) m.scrollIntoView({ block: 'start' }) })
                return true
            }
            function openCat(g) {
                if (narrowed.value) { setView({ cat: g.name }); return }
                const isShown = view.value && view.value.cat === g.name
                if (opened[g.name] && isShown) { opened[g.name] = false; return }
                if (setView({ cat: g.name })) opened[g.name] = true
            }
            function pick(s) {
                if (isSwitch(s)) { setView({ key: s.key }); return }
                if (setView({ cat: s.category }, s.key)) opened[s.category] = true
            }
            const back = () => { phoneForm.value = false }

            async function reload() {
                const d = await fetch('/admin/configuration/data?only=settings').then(r => r.json())
                settings.value = d.settings || []
            }
            // an on / off setting switched from the list: saved at once
            async function flip(s) {
                busy.value = true
                try {
                    const d = await post('/admin/configuration/' + encodeURIComponent(s.key), { value: !s.value })
                    create_message(d.success ? s.label + ': ' + (!s.value ? 'on' : 'off') + '.' : (d.message || 'Not saved.'), d.success ? 'success-subtle' : 'danger-subtle')
                    if (d.success) await reload()
                } finally { busy.value = false }
            }
            function glance(s) {
                const v = s.value
                if (typeof v === 'boolean') return v ? 'On' : 'Off'
                if (typeof v === 'number') return /seconds?$/.test(s.key) ? duration(v) : String(v)
                if (typeof v === 'string') return v.length > 28 ? v.slice(0, 28) + '…' : v
                if (Array.isArray(v)) return v.length + (v.length === 1 ? ' item' : ' items')
                if (v && typeof v === 'object') { const n = Object.keys(v).length; return n + (n === 1 ? ' entry' : ' entries') }
                return '—'
            }

            watch(q, t => { const url = new URL(location.href); t ? url.searchParams.set('q', t) : url.searchParams.delete('q'); window.history.replaceState(null, '', url) })
            const leave = e => { if (anyDirty()) { e.preventDefault(); e.returnValue = '' } }
            onMounted(async () => {
                window.addEventListener('beforeunload', leave)
                const params = new URLSearchParams(location.search)
                await reload()
                const want = params.get('key'), qs = params.get('q') || '', cat = params.get('cat')
                const exact = settings.value.find(s => s.key === want) || settings.value.find(s => s.key === qs.replace(/\.$/, ''))
                if (qs && (!exact || qs.endsWith('.'))) q.value = qs
                if (exact) pick(exact)
                else if (cat && groups.value.find(g => g.name === cat)) openCat(groups.value.find(g => g.name === cat))
                else if (groups.value.length) openCat(groups.value[0])
                phoneForm.value = !!(want || cat || (qs && exact))
            })
            onBeforeUnmount(() => window.removeEventListener('beforeunload', leave))

            return { settings, q, filter, busy, phoneForm, shown, view, focusKey, viewItems, viewTitle, switches, groups, counts,
                     matchedIn, isOpen, openCat, pick, back, flip, glance, setDirty, reload }
        },
    }).mount(selector)
}
