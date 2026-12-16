/**
 * Rulezet v2 — Server → Cache tab (templates/v2/admin/settings.html). The classic page keeps admin/cachePanel.js.
 * Actions first: one row per cached area (app/features/admin/cache/cache_areas.py) with Rebuild / Empty,
 * one rule by its id, everything at once; how it works is folded at the bottom.
 * Routes: GET /admin/cache/status (+ areas), POST /admin/cache/action {action, area, rule_id}.
 */
import { create_message } from '/static/js/toaster.js'

const { ref, computed, onMounted } = Vue

// the row's tile: icon and colour per area (cache_areas.py keys)
const LOOK = {
    rules: ['fa-solid fa-file-code', '#1d4ed8'], home: ['fa-solid fa-house', '#0d9488'], attack: ['fa-solid fa-chess-board', '#dc2626'],
    coverage: ['fa-solid fa-layer-group', '#7c3aed'], insights: ['fa-solid fa-chart-simple', '#0891b2'], cve: ['fa-solid fa-bug', '#ea580c'],
    leaderboard: ['fa-solid fa-trophy', '#ca8a04'], tags: ['fa-solid fa-tags', '#db2777'], suricata: ['fa-solid fa-rss', '#16a34a'],
}
const STORAGE = { RedisCache: 'Redis', FileSystemCache: 'Files on disk', SimpleCache: 'Process memory', NullCache: 'None' }

export default {
    name: 'ServerCache',
    delimiters: ['[[', ']]'],
    setup() {
        const status = ref(null), areas = ref([]), working = ref(''), ruleId = ref(''), confirmClear = ref(false)

        const reloading = ref(false), updatedAt = ref('')
        async function reload() {
            reloading.value = true
            const started = Date.now()
            await load()
            await new Promise(r => setTimeout(r, Math.max(0, 700 - (Date.now() - started))))   // long enough to be seen
            reloading.value = false
        }
        async function load() {
            try {
                const r = await fetch('/admin/cache/status')
                if (r.ok) { const d = await r.json(); status.value = d; areas.value = d.areas || []; updatedAt.value = new Date().toLocaleTimeString() }
            } catch { create_message('Could not read the cache state.', 'danger-subtle') }
        }
        async function run(action, extra, tag) {
            working.value = tag || action
            try {
                const res = await fetch('/admin/cache/action', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': document.getElementById('csrf_token')?.value || '' },
                    body: JSON.stringify({ action, ...(extra || {}) }),
                })
                const d = await res.json().catch(() => ({}))
                create_message(d.message || 'Something went wrong', d.success ? 'success-subtle' : 'danger-subtle')
                if (d.status) status.value = { ...d.status, areas: areas.value }
                if (d.job) window.dispatchEvent(new Event('rz:job-created'))
                if (d.success && action === 'refresh_rule') ruleId.value = ''
            } catch { create_message('Something went wrong', 'danger-subtle') }
            finally { working.value = ''; confirmClear.value = false }
        }
        const area = (a, what) => run(what + '_area', { area: a.key }, what + ':' + a.key)
        onMounted(load)

        const on = computed(() => !!(status.value && status.value.settings['cache.enabled']))
        const storage = computed(() => {
            const b = (status.value && status.value.backend) || {}
            return { name: STORAGE[b.type] || b.type || '—', ok: b.ok !== false, shared: !!b.shared, detail: b.detail }
        })
        const ratio = computed(() => {
            const s = status.value && status.value.stats.page
            const t = s ? s.hit + s.miss : 0
            return t ? Math.round(100 * s.hit / t) : null
        })
        const look = a => LOOK[a.key] || ['fa-solid fa-box', '#64748b']
        return { reload, reloading, updatedAt, look, status, areas, working, ruleId, confirmClear, load, run, area, on, storage, ratio, host: location.origin }
    },
    template: `
<!-- same building blocks as the other Server tabs: v2 section titles, figure cells, key / value rows, a folded part -->
<section class="srv-sec">
    <header class="v2-sec"><h2>Cache</h2>
        <span class="v2-sec__note srv-cache-main">
            <span v-if="updatedAt" :class="{ 'srv-updated': true, 'is-flash': !reloading }" :key="updatedAt">read at [[ updatedAt ]]</span> ·
            <button type="button" class="srv-link" :disabled="reloading" @click="reload">[[ reloading ? 'Refreshing…' : 'Refresh' ]]</button>
            <button v-if="!confirmClear" type="button" class="imp-btn pp-btn-s pp-del" :disabled="!!working || !status" @click="confirmClear = true"><i class="fa-solid fa-trash"></i>Empty everything</button>
            <span v-else class="srv-confirm">Empty every cache?
                <button type="button" class="imp-btn pp-btn-s imp-btn--danger" :disabled="!!working" @click="run('clear_all')"><i class="fa-solid" :class="working === 'clear_all' ? 'fa-spinner fa-spin' : 'fa-check'"></i>Yes, empty</button>
                <button type="button" class="imp-btn pp-btn-s" @click="confirmClear = false">Cancel</button></span>
        </span></header>
    <div class="srv-cells" :class="{ 'is-loading': reloading }">
        <template v-if="!status"><div v-for="n in 3" :key="n" class="srv-cell"><span class="v2-sk" style="width:40%"></span><span class="v2-sk" style="width:75%;height:16px"></span></div></template>
        <template v-else>
            <a class="srv-cell srv-cell--link" href="/admin/configuration?q=cache.enabled" title="Turn it on or off in Configuration"><span>State <i class="fa-solid fa-arrow-right"></i></span><b :class="on ? 'srv-ok' : 'srv-bad'">[[ on ? 'On' : 'Off' ]]</b>
                <small>[[ on ? 'Pages and answers are kept' : 'Every page is built at each visit' ]]</small></a>
            <div class="srv-cell"><span>Kept in</span><b>[[ storage.name ]]</b>
                <small :class="{ 'srv-bad': !storage.ok }">[[ !storage.ok ? 'Unreachable' : storage.shared ? 'Shared by the site, the API and the jobs' : 'One copy per process' ]]</small></div>
            <div class="srv-cell srv-cell--bar"><span>Pages from the copy</span>
                <template v-if="ratio !== null"><b>[[ ratio ]] %</b><i class="srv-bar"><i :style="{ width: ratio + '%' }"></i></i>
                    <small>[[ status.stats.page.hit ]] of [[ status.stats.page.hit + status.stats.page.miss ]] visits not signed in</small></template>
                <template v-else><b>—</b><small>No visit counted yet</small></template></div>
        </template>
    </div>
</section>

<section v-if="status" class="srv-sec">
    <header class="v2-sec"><h2>Each cache</h2><span class="v2-sec__note">[[ areas.length ]] kinds</span></header>
    <details class="srv-more"><summary>Rebuild or empty only one</summary>
        <dl class="srv-rows srv-panel">
            <div><dt><i class="srv-area-icon fa-solid fa-file-lines" style="color:#1d4ed8"></i>One rule</dt>
                <dd><span class="srv-sub srv-grow">When a rule page shows old content: its page and parts only</span>
                    <form class="srv-inline-form srv-area-actions" @submit.prevent="ruleId && run('refresh_rule', { rule_id: ruleId })">
                        <input v-model="ruleId" type="number" min="1" placeholder="Rule id" aria-label="Rule id">
                        <button type="submit" class="imp-btn pp-btn-s" :disabled="!!working || !ruleId"><i class="fa-solid" :class="working === 'refresh_rule' ? 'fa-spinner fa-spin' : 'fa-arrows-rotate'"></i>Refresh</button>
                    </form></dd></div>
            <div v-for="a in areas" :key="a.key">
                <dt><i class="srv-area-icon" :class="look(a)[0]" :style="{ color: look(a)[1] }"></i>[[ a.label ]]</dt>
                <dd><span class="srv-sub srv-grow">[[ a.what ]] · kept [[ a.kept ]][[ a.store === 'process' ? ' · per process' : '' ]]</span>
                    <span class="srv-area-actions">
                        <button v-if="a.can_rebuild" type="button" class="imp-btn pp-btn-s" :disabled="!!working" @click="area(a, 'rebuild')"
                                :title="a.key === 'rules' ? 'Empty, then build the 200 most voted rule pages again (a job)' : 'Empty, then build it again now'">
                            <i class="fa-solid" :class="working === 'rebuild:' + a.key ? 'fa-spinner fa-spin' : 'fa-arrows-rotate'"></i>Rebuild</button>
                        <button type="button" class="imp-btn pp-btn-s pp-del" :disabled="!!working" @click="area(a, 'empty')" title="Forget the copy: the next visit builds it again">
                            <i class="fa-solid" :class="working === 'empty:' + a.key ? 'fa-spinner fa-spin' : 'fa-eraser'"></i>Empty</button></span></dd>
            </div>
        </dl>
    </details>
    <details class="srv-more"><summary>How the cache works</summary>
        <div class="srv-panel srv-howto">
            <p>Rulezet keeps a copy of the pages and answers it has already built, to answer faster. A rule's copy is replaced as soon as anything about it changes
                (edit, vote, comment, tag, import), and every update of Rulezet starts with an empty cache. <b>Rebuild</b> empties a copy and builds it again now;
                <b>Empty</b> only forgets it — the next visit builds it, a little slower. "Kept" is the longest a copy lives.</p>
            <p>“Per process” copies live in each process's memory: Empty reaches the process that answers you, the others drop theirs within the time shown.</p>
            <p>Workflow template <b>Cache maintenance</b>: every night, refreshes the rule pages and builds the 200 most voted again. <a href="/admin/tasks/">Open Workflows</a></p>
            <p>nginx keeps pages and public API answers 60 s for visitors not signed in (header <code>X-Cache-Status</code>). Check:
                <code>curl -sI [[ host ]]/rule/detail_rule/1 | grep -i x-cache</code> twice gives <code>MISS</code> then <code>HIT</code>.</p>
            <p v-if="ratio !== null"><button type="button" class="srv-link" :disabled="!!working" @click="run('reset_stats')">Reset the counters</button> · code version <code>[[ status.code_version ]]</code></p>
        </div>
    </details>
</section>`,
}
