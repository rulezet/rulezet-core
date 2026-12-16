/**
 * TagList.js — the tags of the instance (v2 Admin › Tags): /tags/get_tags and /tags/facet. Public and active are
 * switched in the row; a click opens the details under it; a namespace clicked becomes the filter, and can then be
 * deleted as a whole (/tags/delete_family). Several at once: public, private, active, inactive, export, delete.
 * A tag manager who is not an admin edits and deletes only their own tags, as the server does.
 * Props: isAdmin, userId, reload (a number that changes: read the list again). Emits edit(tag).
 */
import { useList, listComponents } from '/static/js/v2/components/listPage.js'
import { call, num } from '/static/js/v2/people/peopleParts.js'
import TagBadge from '/static/js/tags/manage/TagBadge.js'
import { create_message } from '/static/js/toaster.js'
import { shortText } from '/static/js/v2/rulebase/shortText.js'

const { ref, computed, watch, onMounted } = Vue
const SOURCES = { Taxonomy: ['fa-solid fa-sitemap', '#4f7be0'], Galaxy: ['fa-solid fa-atom', '#8b6fe0'], Imported: ['fa-solid fa-file-import', '#ef6c4a'], Manual: ['fa-solid fa-pen', '#2fb36f'] }
const s = n => n === 1 ? '' : 's'

export default {
    name: 'TagList',
    components: { ...listComponents, 'tag-badge': TagBadge },
    props: { isAdmin: Boolean, userId: { type: Number, required: true }, reload: { type: Number, default: 0 } },
    emits: ['edit'],
    setup(props) {
        const list = useList({
            url: '/tags/get_tags', perPage: 50, viewKey: 'rz-tags-view',
            filters: [{ key: 'source', label: 'From', facet: '/tags/facet', quick: true, options: Object.keys(SOURCES).map(v => ({ value: v, label: v })) }, { key: 'namespace', label: 'Namespace', facet: '/tags/facet', search: true },
                      { key: 'visibility', label: 'Visibility', facet: '/tags/facet' }, { key: 'is_active', label: 'Status', facet: '/tags/facet', name: v => v === 'active' ? 'Active' : 'Inactive' }],
            sorts: [{ value: 'created_at:desc', label: 'Newest' }, { value: 'name:asc', label: 'Name' }, { value: 'created_at:asc', label: 'Oldest' }],
            read: d => ({ items: d.tags, total: d.total_tags, pages: d.total_pages }),
        })
        const columns = [{ key: 'tag', label: 'Tag', main: true, sort: 'name' }, { key: 'source', label: 'From', sort: 'source' }, { key: 'used', label: 'Used by' },
                         { key: 'public', label: 'Public' }, { key: 'active', label: 'Active' }]
        const source = t => SOURCES[t.source] || SOURCES.Manual
        // its family: misp-galaxy:tool="X" → tool, tlp:red → tlp, none for a tag without one
        const family = t => t.name.startsWith('misp-galaxy:') ? t.name.slice(12).split('=')[0] : t.name.includes(':') ? t.name.split(':')[0] : ''
        // cards: one per family of the page, its tags inside
        const families = computed(() => {
            const m = new Map()
            for (const t of list.items) {
                const k = (t.source || 'Manual') + '|' + family(t)
                if (!m.has(k)) m.set(k, { key: k, name: family(t), source: t.source || 'Manual', look: source(t), tags: [] })
                m.get(k).tags.push(t)
            }
            return [...m.values()]
        })
        const mine = t => props.isAdmin || t.created_by_user_id === props.userId
        const open = ref(null), busy = ref(false)
        const toggle = t => { open.value = open.value === t.id ? null : t.id }

        async function flip(t, what) {
            const d = await call(`/tags/toggle_${what === 'public' ? 'visibility' : 'status'}?tag_uuid=${encodeURIComponent(t.uuid)}`)
            if (!d) return false
            if (what === 'public') t.visibility = t.visibility === 'public' ? 'private' : 'public'; else t.is_active = !t.is_active
            return true
        }
        async function remove(t) {
            const used = (t.rule_count || 0) + (t.bundle_count || 0)
            if (!(await window.rzConfirm(`Delete the tag ${t.name}?\n\n${used ? `${num(t.rule_count)} rule${s(t.rule_count)} and ${num(t.bundle_count)} bundle${s(t.bundle_count)} lose it. ` : ''}It cannot be undone.`))) return
            if (await call('/tags/delete_tag/' + t.id, {})) { create_message('Tag deleted.', 'success-subtle'); list.load(true) }
        }
        async function removeNamespace() {
            const ns = list.f.namespace, src = list.f.source || ''
            // the name of its tags tells a galaxy (misp-galaxy:tool="…") from a taxonomy (tool:…): /tags/get_family
            const family = list.items[0].name.startsWith('misp-galaxy:') ? 'misp-galaxy:' + ns : ns
            const d = await call('/tags/get_family?' + new URLSearchParams({ family, source: src || 'all' }))
            if (!d) return
            if (!(await window.rzConfirm(`Delete the whole namespace ${ns}?\n\n${num(d.total)} tag${s(d.total)}${src ? ' from ' + src : ''}. The rules and bundles lose them. It cannot be undone.`))) return
            busy.value = true
            const done = await call('/tags/delete_family', { family, source: src || null })
            busy.value = false
            if (done) { create_message(done.message, 'success-subtle'); list.setFilter('namespace', '') }
        }

        // ── several ──
        const picked = computed(() => list.items.filter(t => list.ticked.has(t.id)))
        async function bulkFlip(what, to) {
            const now = t => what === 'public' ? t.visibility === 'public' : !!t.is_active
            const change = picked.value.filter(t => now(t) !== to)
            busy.value = true
            let n = 0
            for (const t of change) if (await flip(t, what)) n++
            busy.value = false
            list.ticked.clear()
            create_message(n ? `${num(n)} tag${s(n)} changed.` : 'They already were.', 'success-subtle')
        }
        async function bulkRemove() {
            const ids = picked.value.filter(mine).map(t => t.id)
            if (!ids.length) { create_message('You can only delete your own tags.', 'warning-subtle'); return }
            if (!(await window.rzConfirm(`Delete ${num(ids.length)} tag${s(ids.length)}?\n\nThe rules and bundles lose them. It cannot be undone.`))) return
            busy.value = true
            const d = await call('/tags/remove_tags_bulk', { ids })
            busy.value = false
            if (d) { create_message(d.message, 'success-subtle'); list.ticked.clear(); list.load(true) }
        }
        function exportPicked() {
            const url = URL.createObjectURL(new Blob([JSON.stringify(picked.value, null, 2)], { type: 'application/json' }))
            Object.assign(document.createElement('a'), { href: url, download: 'rulezet-tags.json' }).click()
            URL.revokeObjectURL(url)
        }
        watch(() => props.reload, () => list.load(true))
        onMounted(() => list.load())
        return { shortText, family, families, list, columns, source, mine, open, toggle, busy, flip, remove, removeNamespace, picked, bulkFlip, bulkRemove, exportPicked, num, s }
    },
    template: `
<v2-list-bar :list="list" noun="tag" placeholder="Search a tag…"></v2-list-bar>
<div v-if="list.f.namespace && list.items.length && isAdmin" class="rb-ns"><i class="fa-regular fa-folder-open"></i><span>Only the namespace <b>{{ list.f.namespace }}</b></span><button type="button" :disabled="busy" @click="removeNamespace">Delete the whole namespace</button></div>
<v2-list-empty v-if="!list.loading && !list.items.length" :list="list" icon="fa-solid fa-tags" noun="tag">No tag yet.</v2-list-empty>
<div v-else-if="list.view === 'cards'" class="rb-families">
    <template v-if="list.loading"><div v-for="n in 6" :key="n" class="rb-family" aria-busy="true"><span class="v2-sk" style="width:40%;height:14px"></span><span class="v2-sk" style="width:90%"></span><span class="v2-sk" style="width:70%"></span></div></template>
    <section v-else v-for="g in families" :key="g.key" class="rb-family">
        <header><span class="rb-src" :style="{ '--c': g.look[1] }"><i :class="g.look[0]"></i></span>
            <button v-if="g.name && !list.f.namespace" type="button" class="rb-family-name" title="Only this family: all its tags" @click="list.setFilter('namespace', g.name)">{{ g.name }}</button><b v-else class="rb-family-name">{{ g.name || 'No family' }}</b>
            <small>{{ g.source }} · {{ num(g.tags.length) }} tag{{ s(g.tags.length) }}{{ list.pages > 1 && !list.f.namespace ? ' on this page' : '' }}</small></header>
        <div class="rb-family-tags"><button v-for="t in g.tags" :key="t.id" type="button" class="rb-family-tag" :class="{ 'is-off': !t.is_active }" :title="(t.description || t.name) + (mine(t) ? ' — click to edit' : '')" @click="mine(t) && $emit('edit', t)">
            <tag-badge :tag="t" :show-namespace="false"></tag-badge><span v-if="t.rule_count" class="rb-family-n">{{ num(t.rule_count) }}</span></button></div>
    </section>
</div>
<v2-rows v-else :list="list" :columns="columns" :open="open" opens selectable @open="toggle">
    <template #actions="{ item: t }"><template v-if="mine(t)"><button type="button" class="imp-btn pp-btn-s" title="Edit" @click="$emit('edit', t)"><i class="fa-solid fa-pen"></i></button><button type="button" class="imp-btn pp-btn-s pp-del" title="Delete" @click="remove(t)"><i class="fa-solid fa-trash"></i></button></template><span v-else class="pp-none">—</span></template>
    <template #cell-tag="{ item: t }"><div class="rb-tag"><tag-badge :tag="t" :show-namespace="true"></tag-badge><small v-if="t.description" :title="t.description">{{ shortText(t.description, 90) }}</small></div></template>
    <template #cell-source="{ item: t }"><span class="rb-src" :style="{ '--c': source(t)[1] }"><i :class="source(t)[0]"></i>{{ t.source || 'Manual' }}</span><button v-if="family(t) && !list.f.namespace" type="button" class="rb-nslink" title="Only this namespace" @click="list.setFilter('namespace', family(t))">{{ family(t) }}</button></template>
    <template #cell-used="{ item: t }"><a v-if="t.rule_count" class="rb-used" :href="'/rule/rules_list?tags=' + encodeURIComponent(t.name)">{{ num(t.rule_count) }} rule{{ s(t.rule_count) }}</a><a v-if="t.bundle_count" class="rb-used" :href="'/bundle/list?tags=' + encodeURIComponent(t.name)">{{ num(t.bundle_count) }} bundle{{ s(t.bundle_count) }}</a><span v-if="!t.rule_count && !t.bundle_count" class="pp-none">—</span></template>
    <template #cell-public="{ item: t }"><input type="checkbox" class="pp-switch" :checked="t.visibility === 'public'" :aria-label="t.name + ' is public'" @click.prevent="flip(t, 'public')"></template>
    <template #cell-active="{ item: t }"><input type="checkbox" class="pp-switch" :checked="t.is_active" :aria-label="t.name + ' is active'" @click.prevent="flip(t, 'active')"></template>
    <template #expand="{ item: t }"><div class="rb-detail"><p v-if="t.description">{{ t.description }}</p>
        <dl class="pp-facts"><div><dt>Full name</dt><dd><code>{{ t.name }}</code></dd></div><div><dt>UUID</dt><dd><code>{{ t.uuid }}</code></dd></div><div v-if="t.external_id"><dt>In MISP</dt><dd><code>{{ t.external_id }}</code></dd></div>
            <div><dt>Added</dt><dd>{{ t.created_at }}<template v-if="t.created_by_user_name"> by <a :href="'/account/detail_user/' + t.created_by_user_id">{{ t.created_by_user_name }}</a></template></dd></div></dl>
        <div v-if="mine(t)" class="v2-cell-actions"><button type="button" class="imp-btn" @click="$emit('edit', t)"><i class="fa-solid fa-pen"></i>Edit</button><button type="button" class="imp-btn pp-del" @click="remove(t)"><i class="fa-solid fa-trash"></i>Delete</button></div>
        <p v-else class="pp-note">Only an admin or the person who added it can change this tag.</p></div></template>
</v2-rows>
<pagination-component v-if="list.pages > 1" :current-page="list.page" :total-pages="list.pages" @change-page="list.goTo"></pagination-component>
<div v-if="list.ticked.size" class="v2-bulk" role="status"><span>{{ list.ticked.size }} selected</span>
    <button type="button" class="imp-btn" :disabled="busy" @click="bulkFlip('public', true)">Public</button><button type="button" class="imp-btn" :disabled="busy" @click="bulkFlip('public', false)">Private</button>
    <button type="button" class="imp-btn" :disabled="busy" @click="bulkFlip('active', true)">Active</button><button type="button" class="imp-btn" :disabled="busy" @click="bulkFlip('active', false)">Inactive</button>
    <button type="button" class="imp-btn" @click="exportPicked"><i class="fa-solid fa-download"></i>Export</button><button type="button" class="imp-btn pp-del" :disabled="busy" @click="bulkRemove"><i class="fa-solid fa-trash"></i>Delete</button>
    <button type="button" class="v2-dialog-x" aria-label="Clear the selection" @click="list.ticked.clear()"><i class="fa-solid fa-xmark"></i></button></div>`,
}
