/**
 * MispLibrary.js — "Add from MISP" (v2 Admin › Tags): the taxonomies and galaxies this instance does not have yet, in one
 * list (/tags/misp_library). Add one, everything of a kind (a job), or only some entries of a galaxy, chosen under its
 * row. "Get the latest from MISP" pulls the two repositories and brings the tags already here up to date (a job).
 */
import { useList, listComponents } from '/static/js/v2/components/listPage.js'
import JobLine from '/static/js/v2/components/JobLine.js'
import { call, num } from '/static/js/v2/people/peopleParts.js'
import { create_message } from '/static/js/toaster.js'
import { shortText } from '/static/js/v2/rulebase/shortText.js'

const { ref, reactive, computed, onMounted } = Vue
const s = n => n === 1 ? '' : 's'
const KINDS = [{ value: 'taxonomy', label: 'Taxonomies' }, { value: 'galaxy', label: 'Galaxies' }]
const SHOWN = 200                 // entries of a galaxy drawn at once (some have thousands: search them)

export default {
    name: 'MispLibrary',
    components: { ...listComponents, 'job-line': JobLine },
    setup() {
        const list = useList({
            url: '/tags/misp_library', viewKey: 'rz-misp-view', idKey: 'uuid', keep: ['tab'],
            filters: [{ key: 'kind', quick: true, options: KINDS }], sorts: [{ value: 'name:asc', label: 'Name' }, { value: 'count:desc', label: 'Most tags' }],
            read: d => { for (const o of list.quick[0].options) o.count = d.counts[o.value]; return { items: d.items, total: d.total, pages: d.total_pages } },
        })
        const columns = [{ key: 'name', label: 'Name', main: true, sort: 'name' }, { key: 'kind', label: 'Kind', cls: 'is-small' }, { key: 'count', label: 'Tags', cls: 'is-num', sort: 'count' }]
        const missing = computed(() => list.data && !list.data.available)
        const busy = ref(''), job = ref('')
        async function add(x) {
            busy.value = x.uuid
            const d = x.kind === 'taxonomy' ? await call('/tags/add_tags_misp?uuid=' + encodeURIComponent(x.uuid)) : await call('/tags/add_tags_galaxy', { uuid: x.uuid })
            busy.value = ''
            if (d) { create_message(`${x.name} added.`, 'success-subtle'); open.value = null; list.load(true) }
        }
        async function start(url) { busy.value = 'job'; const d = await call(url, {}); busy.value = ''; if (d) job.value = d.job.uuid }
        async function addAll() {
            const kind = list.f.kind, n = list.data.counts[kind], name = kind === 'taxonomy' ? 'taxonom' + (n === 1 ? 'y' : 'ies') : 'galax' + (n === 1 ? 'y' : 'ies')
            if (!(await window.rzConfirm(`Add ${num(n)} ${name}?\n\nAll the ones not here yet, with every tag they hold.`))) return
            start('/tags/admin/import_all_' + (kind === 'taxonomy' ? 'taxonomies' : 'galaxies'))
        }

        // ── only some entries of a galaxy ──
        const open = ref(null), entries = ref(null), q = ref(''), picked = reactive(new Set())
        async function choose(x) {
            if (x.kind !== 'galaxy') return
            if (open.value === x.uuid) { open.value = null; return }
            open.value = x.uuid; entries.value = null; q.value = ''; picked.clear()
            const d = await call('/tags/get_galaxy_clusters/' + encodeURIComponent(x.uuid))
            if (open.value === x.uuid) entries.value = d ? d.clusters : []
        }
        const found = computed(() => { const t = q.value.trim().toLowerCase(); return (entries.value || []).filter(e => !t || (e.value + ' ' + e.description).toLowerCase().includes(t)) })
        const pick = id => { if (picked.has(id)) picked.delete(id); else picked.add(id) }
        async function addPicked(x) {
            busy.value = x.uuid
            const d = await call('/tags/add_tags_galaxy', { uuid: x.uuid, cluster_uuids: [...picked] })
            busy.value = ''
            if (d) { create_message(`${num(picked.size)} tag${s(picked.size)} of ${x.name} added.`, 'success-subtle'); open.value = null; list.load(true) }
        }
        onMounted(() => list.load())
        return { shortText, list, columns, missing, busy, job, add, start, addAll, open, choose, entries, q, found, picked, pick, addPicked, num, s, SHOWN }
    },
    template: `
<div class="rb-misp"><p>Not here yet. What you add becomes tags anyone can put on a rule.</p>
    <button v-if="list.f.kind && list.data && list.data.counts[list.f.kind]" type="button" class="imp-btn" :disabled="!!busy || !!job" @click="addAll"><i class="fa-solid fa-plus"></i>Add all the {{ list.f.kind === 'taxonomy' ? 'taxonomies' : 'galaxies' }}</button>
    <button type="button" class="imp-btn" :disabled="!!busy || !!job" title="Also brings the tags already here up to date" @click="start('/tags/admin/update_misp')"><i class="fa-solid fa-rotate"></i>Get the latest from MISP</button></div>
<job-line v-if="job" :uuid="job" class="rb-job" @done="job = ''; list.load(true)" @failed="list.load(true)"></job-line>
<v2-list-bar :list="list" noun="set" placeholder="Search a taxonomy, a galaxy…"></v2-list-bar>
<div v-if="!list.loading && missing" class="v2-empty"><i class="fa-solid fa-box-open"></i>The MISP repositories are not on this server. Install them from Admin › Server › Submodules.</div>
<v2-list-empty v-else-if="!list.loading && !list.items.length" :list="list" icon="fa-solid fa-circle-check" noun="taxonomy or galaxy">Everything MISP offers is already here.</v2-list-empty>
<v2-rows v-else :list="list" :columns="columns" id-key="uuid" :open="open">
    <template #cell-name="{ item: x }"><div class="v2-cell"><span class="v2-row-tile" :style="{ '--c': x.kind === 'taxonomy' ? '#4f7be0' : '#8b6fe0' }"><i :class="x.kind === 'taxonomy' ? 'fa-solid fa-sitemap' : 'fa-solid fa-atom'"></i></span>
        <div><b class="rb-set">{{ x.name }}</b><small class="rb-set-desc" :title="x.description">{{ shortText(x.description, 140) }}</small></div></div></template>
    <template #cell-kind="{ item: x }">{{ x.kind === 'taxonomy' ? 'Taxonomy' : 'Galaxy' }}</template>
    <template #cell-count="{ item: x }">{{ num(x.count) }}</template>
    <template #actions="{ item: x }"><button type="button" class="imp-btn imp-btn--main pp-btn-s" :disabled="!!busy" @click="add(x)">{{ busy === x.uuid ? 'Adding…' : 'Add' }}</button><button v-if="x.kind === 'galaxy'" type="button" class="imp-btn pp-btn-s" :aria-expanded="open === x.uuid" @click="choose(x)">Choose…</button></template>
    <template #expand="{ item: x }"><div class="rb-entries"><span v-if="!entries" class="v2-sk" style="width:60%"></span><template v-else>
        <div class="rb-line"><input v-model="q" type="text" :placeholder="'Search the ' + num(entries.length) + ' entries…'" aria-label="Search the entries"><button type="button" class="imp-btn imp-btn--main" :disabled="!picked.size || !!busy" @click="addPicked(x)">Add {{ num(picked.size) }} tag{{ s(picked.size) }}</button></div>
        <ul><li v-for="e in found.slice(0, SHOWN)" :key="e.uuid || e.value"><label><input type="checkbox" class="v2-row-check" :checked="e.already_imported || picked.has(e.uuid)" :disabled="e.already_imported || !e.uuid" @change="pick(e.uuid)"><b>{{ e.value }}</b><small :title="e.description">{{ shortText(e.description, 110) }}</small></label></li></ul>
        <p v-if="found.length > SHOWN" class="pp-note">The first {{ SHOWN }} of {{ num(found.length) }}: search for the others.</p><p v-if="!found.length" class="pp-note">No entry matches.</p></template></div></template>
</v2-rows>
<pagination-component v-if="list.pages > 1" :current-page="list.page" :total-pages="list.pages" @change-page="list.goTo"></pagination-component>`,
}
