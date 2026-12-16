/**
 * BlogAdminTools.js — what admins do from the v2 blog list (v2/blog/list_blog.html), instead of the classic
 * /blog/admin/ list: BlogWriteMenu ("Write a post": blank, from a vulnerability, from a Rulezet release) and
 * BlogPostMenu (⋮ on a post: edit, make public / private, delete). Rendered for admins only; every route they
 * call (/blog/admin/…) checks it again. Styles: css/v2/blog/blog_list.css (bl2-adm-*).
 */
import { create_message } from '/static/js/toaster.js'
import VulnerabilityInput from '/static/js/vulnerability/vulnerabilityInput.js'
import { formatLook } from '/static/js/rule/formatChip.js'

const { ref, reactive, watch, nextTick, onMounted, onBeforeUnmount } = Vue
const csrf = () => document.getElementById('csrf_token')?.value || ''

async function post(url, body) {
    const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf() }, body: body ? JSON.stringify(body) : undefined })
    const data = await r.json().catch(() => ({}))
    return { ok: r.ok && data.success !== false, data }
}

/** A popup opened by a button, fixed under it (cards clip what overflows them), closed by a click elsewhere, Esc or a scroll. */
function usePopup() {
    const open = ref(false), btn = ref(null), pop = ref(null), style = ref({})
    async function toggle() {
        open.value = !open.value
        if (!open.value) return
        await nextTick()
        const r = btn.value.getBoundingClientRect(), w = pop.value.offsetWidth, h = pop.value.offsetHeight
        const below = r.bottom + 6 + h <= window.innerHeight
        style.value = { left: Math.max(8, Math.min(r.right - w, window.innerWidth - w - 8)) + 'px', top: (below ? r.bottom + 6 : Math.max(8, r.top - h - 6)) + 'px' }
        pop.value.querySelector('a, button')?.focus({ preventScroll: true })
    }
    const close = () => { open.value = false }
    const outside = e => { if (open.value && !btn.value?.contains(e.target) && !pop.value?.contains(e.target)) close() }
    const key = e => { if (open.value && e.key === 'Escape') { close(); btn.value?.focus() } }
    onMounted(() => { document.addEventListener('click', outside); document.addEventListener('keydown', key); window.addEventListener('scroll', close, { passive: true }) })
    onBeforeUnmount(() => { document.removeEventListener('click', outside); document.removeEventListener('keydown', key); window.removeEventListener('scroll', close) })
    return { open, btn, pop, style, toggle, close }
}

const Dialog = {
    name: 'BlogDialog',
    props: { title: String, sub: String, icon: String, danger: Boolean },
    emits: ['close'],
    setup(props, { emit }) {
        const key = e => { if (e.key === 'Escape') emit('close') }
        onMounted(() => document.addEventListener('keydown', key))
        onBeforeUnmount(() => document.removeEventListener('keydown', key))
    },
    template: `
<teleport to="body">
    <div class="bl2-adm-overlay" @mousedown.self="$emit('close')">
        <section class="bl2-adm-dialog" role="dialog" aria-modal="true" :aria-label="title">
            <header><span class="bl2-adm-ico" :class="{ 'is-danger': danger }"><i :class="icon"></i></span>
                <div><h2>{{ title }}</h2><p>{{ sub }}</p></div>
                <button type="button" class="bl2-adm-x" @click="$emit('close')" aria-label="Close"><i class="fa-solid fa-xmark"></i></button></header>
            <div class="bl2-adm-body"><slot></slot></div>
            <footer><slot name="actions"></slot></footer>
        </section>
    </div>
</teleport>`,
}

export const BlogPostMenu = {
    name: 'BlogPostMenu',
    components: { 'blog-dialog': Dialog },
    props: { post: { type: Object, required: true } },
    emits: ['deleted'],
    setup(props, { emit }) {
        const popup = usePopup(), busy = ref(false), asking = ref(false)
        async function toggleAccess() {
            busy.value = true
            try {
                const { ok, data } = await post(`/blog/admin/toggle_access/${props.post.uuid}`)
                if (ok) { props.post.is_public = data.is_public; create_message(data.is_public ? 'The post is public.' : 'The post is private.', 'success-subtle') }
                else create_message(data.message || 'The post could not be changed.', 'danger-subtle')
            } catch (e) { create_message('Network error.', 'danger-subtle') }
            busy.value = false
            popup.close()
        }
        async function remove() {
            busy.value = true
            try {
                const { ok, data } = await post(`/blog/admin/delete/${props.post.uuid}`)
                if (ok) { asking.value = false; create_message(data.message || 'Post deleted.', 'success-subtle'); emit('deleted', props.post) }
                else create_message(data.message || 'The post could not be deleted.', 'danger-subtle')
            } catch (e) { create_message('Network error.', 'danger-subtle') }
            busy.value = false
        }
        return { ...popup, busy, asking, toggleAccess, remove }
    },
    template: `
<span class="bl2-adm" @click.stop>
    <button ref="btn" type="button" class="bl2-adm-btn" @click="toggle" :aria-expanded="open" aria-label="Manage this post" title="Manage this post"><i class="fa-solid fa-ellipsis-vertical"></i></button>
    <teleport to="body">
        <div v-if="open" ref="pop" class="bl2-adm-pop" :style="style" role="menu">
            <a :href="'/blog/admin/edit/' + post.uuid" role="menuitem"><i class="fa-solid fa-pen"></i>Edit</a>
            <button v-if="!post.is_draft" type="button" role="menuitem" :disabled="busy" @click="toggleAccess"><i :class="post.is_public ? 'fa-solid fa-lock' : 'fa-solid fa-globe'"></i>{{ post.is_public ? 'Make private' : 'Make public' }}</button>
            <button type="button" role="menuitem" class="is-danger" @click="close(); asking = true"><i class="fa-solid fa-trash"></i>Delete</button>
        </div>
    </teleport>
    <blog-dialog v-if="asking" title="Delete this post?" :sub="post.title" icon="fa-solid fa-trash" danger @close="asking = false">
        <p class="bl2-adm-note">The post is deleted for good: it cannot be restored.</p>
        <template #actions>
            <button type="button" class="imp-btn" @click="asking = false">Cancel</button>
            <button type="button" class="imp-btn bl2-adm-del" :disabled="busy" @click="remove"><i class="fa-solid fa-trash"></i>{{ busy ? 'Deleting…' : 'Delete' }}</button>
        </template>
    </blog-dialog>
</span>`,
}

export const BlogWriteMenu = {
    name: 'BlogWriteMenu',
    components: { 'blog-dialog': Dialog, 'vulnerability-input': VulnerabilityInput },
    setup() {
        const popup = usePopup()
        const dialog = ref('')            // '' | 'cve' | 'release'
        const busy = ref(false)
        function ask(what) { popup.close(); dialog.value = what; if (what === 'cve' && !formats.value.length) loadFormats() }

        // ── from a vulnerability: CVEs, formats, what to attach, what it would find ──
        const cve = reactive({ ids: [], formats: [], rules: true, bundles: true })
        const formats = ref([]), found = ref(null), looking = ref(false)
        let timer = null, seq = 0
        async function loadFormats() {
            try { formats.value = ((await (await fetch('/rule/get_rules_formats')).json()).formats || []).map(f => f.name) } catch (e) { /* every format is used */ }
        }
        function toggleFormat(f) { const i = cve.formats.indexOf(f); if (i >= 0) cve.formats.splice(i, 1); else cve.formats.push(f) }
        async function preview() {
            const my = ++seq
            if (!cve.ids.length) { found.value = null; looking.value = false; return }
            looking.value = true
            try {
                const r = await fetch('/blog/admin/cve_rule_search?' + new URLSearchParams({ cve_ids: cve.ids.join(','), formats: cve.formats.join(',') }))
                const d = await r.json()
                if (my === seq) found.value = { rules: d.rules || [], bundles: d.bundles || [] }
            } catch (e) { if (my === seq) found.value = null }
            if (my === seq) looking.value = false
        }
        watch(() => [cve.ids.join(','), cve.formats.join(',')], () => { clearTimeout(timer); timer = setTimeout(preview, 400) })
        async function createFromCve() {
            busy.value = true
            try {
                const { ok, data } = await post('/blog/admin/create_from_cve', { cve_ids: cve.ids, formats: cve.formats, include_rules: cve.rules, include_bundles: cve.bundles })
                if (ok && data.success) { location.href = `/blog/admin/edit/${data.post_uuid}?generating=${data.job_uuid}`; return }
                create_message(data.message || 'The post could not be created.', 'danger-subtle')
            } catch (e) { create_message('Network error.', 'danger-subtle') }
            busy.value = false
        }

        // ── from a Rulezet release on GitHub ──
        const version = ref(''), release = ref(null), checking = ref(false)
        let rTimer = null, rSeq = 0
        async function lookup(v) {
            const my = ++rSeq
            checking.value = true
            let d = null
            try { d = await (await fetch('/blog/admin/release_info?version=' + encodeURIComponent(v))).json() } catch (e) { /* shown as not found */ }
            if (my !== rSeq) return
            checking.value = false
            release.value = d && d.success && d.exists ? { exists: true, version: d.version || v, title: d.title || '', tag: d.tag_name || '' } : { exists: false }
            if (v === 'latest' && release.value.exists) version.value = release.value.version
        }
        function onVersion() { clearTimeout(rTimer); rSeq++; checking.value = false; release.value = null; const v = version.value.trim(); if (v) rTimer = setTimeout(() => lookup(v), 400) }
        async function createFromRelease() {
            busy.value = true
            try {
                const { ok, data } = await post('/blog/admin/create_from_release', { version: version.value.trim() })
                if (ok && data.success) { location.href = '/blog/admin/edit/' + data.post_uuid; return }
                create_message(data.message || 'The post could not be created.', 'danger-subtle')
            } catch (e) { create_message('Network error.', 'danger-subtle') }
            busy.value = false
        }
        return { ...popup, dialog, busy, ask, cve, formats, toggleFormat, found, looking, createFromCve, version, release, checking, lookup, onVersion, createFromRelease, formatLook }
    },
    template: `
<span class="bl2-adm">
    <button ref="btn" type="button" class="imp-btn imp-btn--main" @click="toggle" :aria-expanded="open"><i class="fa-solid fa-pen-nib"></i>Write a post<i class="fa-solid fa-chevron-down bl2-adm-chev"></i></button>
    <teleport to="body">
        <div v-if="open" ref="pop" class="bl2-adm-pop bl2-adm-pop--wide" :style="style" role="menu">
            <a href="/blog/admin/create" role="menuitem"><i class="fa-solid fa-file"></i><span>Blank post<small>Start from an empty page</small></span></a>
            <button type="button" role="menuitem" @click="ask('cve')"><i class="fa-solid fa-bug"></i><span>From a vulnerability<small>Written from the CVE data, with its rules</small></span></button>
            <button type="button" role="menuitem" @click="ask('release')"><i class="fa-solid fa-rocket"></i><span>From a Rulezet release<small>Title and notes of the GitHub release</small></span></button>
        </div>
    </teleport>

    <blog-dialog v-if="dialog === 'cve'" title="Post from a vulnerability" sub="A draft written from the CVE data (Vulnerability-Lookup), to review before it is published." icon="fa-solid fa-bug" @close="dialog = ''">
        <vulnerability-input v-model="cve.ids" :target-id="null" target-type="rule" inline placeholder="CVE-2024-3094, then Enter" label="Vulnerabilities"></vulnerability-input>
        <h3>Rule formats <small>none chosen = all of them</small></h3>
        <div class="bl2-adm-formats">
            <button v-for="f in formats" :key="f" type="button" :class="{ 'is-on': cve.formats.includes(f) }" :aria-pressed="cve.formats.includes(f)" @click="toggleFormat(f)">
                <img v-if="formatLook(f).logo" :src="formatLook(f).logo" alt="">{{ formatLook(f).title || f }}</button>
        </div>
        <h3>Attach to the post</h3>
        <label class="bl2-adm-check"><input type="checkbox" v-model="cve.rules">The matching rules<b v-if="found && !looking">{{ found.rules.length }}</b></label>
        <label class="bl2-adm-check"><input type="checkbox" v-model="cve.bundles">The matching bundles<b v-if="found && !looking">{{ found.bundles.length }}</b></label>
        <p v-if="looking" class="bl2-adm-note">Looking for rules and bundles…</p>
        <ul v-else-if="found && cve.rules && found.rules.length" class="bl2-adm-found">
            <li v-for="r in found.rules.slice(0, 5)" :key="r.id"><b>{{ r.format }}</b>{{ r.title }}</li>
            <li v-if="found.rules.length > 5" class="bl2-adm-note">and {{ found.rules.length - 5 }} more</li>
        </ul>
        <p v-else-if="found && !found.rules.length && !found.bundles.length" class="bl2-adm-note">No rule or bundle here for these vulnerabilities.</p>
        <template #actions>
            <button type="button" class="imp-btn" @click="dialog = ''">Cancel</button>
            <button type="button" class="imp-btn imp-btn--main" :disabled="!cve.ids.length || busy" @click="createFromCve"><i class="fa-solid fa-wand-magic-sparkles"></i>{{ busy ? 'Creating…' : 'Create the draft' }}</button>
        </template>
    </blog-dialog>

    <blog-dialog v-if="dialog === 'release'" title="Post from a Rulezet release" sub="The title, notes and link of the GitHub release, as a draft to review." icon="fa-solid fa-rocket" @close="dialog = ''">
        <h3>Version</h3>
        <div class="bl2-adm-version">
            <input type="text" v-model="version" @input="onVersion" placeholder="1.7.2" aria-label="Version of the release">
            <button type="button" class="imp-btn" :disabled="checking" @click="lookup('latest')"><i class="fa-solid fa-clock-rotate-left"></i>Latest release</button>
        </div>
        <p v-if="checking" class="bl2-adm-note">Looking on GitHub…</p>
        <p v-else-if="release && release.exists" class="bl2-adm-ok"><i class="fa-solid fa-circle-check"></i>{{ release.title }} <small>tag {{ release.tag }}</small></p>
        <p v-else-if="release" class="bl2-adm-note"><i class="fa-solid fa-circle-exclamation"></i> No GitHub release found for this version.</p>
        <template #actions>
            <button type="button" class="imp-btn" @click="dialog = ''">Cancel</button>
            <button type="button" class="imp-btn imp-btn--main" :disabled="!release || !release.exists || busy" @click="createFromRelease"><i class="fa-solid fa-wand-magic-sparkles"></i>{{ busy ? 'Creating…' : 'Create the draft' }}</button>
        </template>
    </blog-dialog>
</span>`,
}
