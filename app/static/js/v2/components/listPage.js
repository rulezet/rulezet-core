/**
 * listPage.js — the same list on every v2 page: useList() holds the search, the filters, the sort, the page and the
 * address (everything can be linked), V2ListBar shows them (search, count, filter menus, sort, chips, like the other
 * v2 lists), V2Rows the rows as a table or as cards — always cards first on a phone — with their skeleton, and what
 * opens under a row. The page only writes the cells.
 *
 *   const list = useList({
 *       url: '/report/admin/data',
 *       filters: [{ key: 'status', label: 'Status', facet: '/report/admin/facet', initial: 'pending' },   // counts asked to the server
 *                 { key: 'kind', label: 'Kind', options: [{ value, label }] }],                           // or a fixed list
 *                 { key: 'src', label: 'Source', facet: '…', search: true },                              // many values: a search box (?term=)
 *                 { key: 'view', facet: '…', quick: true, options: [{ value, label }] }],                // as buttons, one click
 *       sorts: [{ value: 'created_at:desc', label: 'Newest' }, …],       // first = default; none = no sort menu
 *       searchParam: 'search', perPage: 20, extra: () => ({ … }),        // more parameters, not in the address
 *       viewKey: 'rz-reports-view',                                      // table | cards, kept for next time
 *       read: d => ({ items: d.items, total: d.total, pages: d.pages }),
 *   })
 * Styles: css/v2/list.css (v2-rows…) + git_sources.css and filter-menu.css (the bar), as the other lists.
 */
import FilterMenu from '/static/js/components/FilterMenu.js'
import PaginationComponent from '/static/js/rule/paginationComponent.js'
import { startView } from '/static/js/components/phoneView.js'
import { create_message } from '/static/js/toaster.js'

const { reactive, computed, watch } = Vue

export function useList({ url, filters = [], sorts = [], searchParam = 'search', perPage = 20, viewKey = '', idKey = 'id', extra = () => ({}), read = d => ({ items: d.items, total: d.total, pages: d.total_pages || d.pages }), keep = [] }) {
    const u = new URLSearchParams(location.search)
    const touched = [...u.keys()].some(k => k === 'q' || k === 'page' || k === 'all' || filters.some(x => x.key === k))
    const f = reactive(Object.fromEntries(filters.map(x => [x.key, u.get(x.key) || (touched ? '' : x.initial || '')])))
    const labels = reactive({})
    for (const x of filters) for (const o of x.options || []) labels[x.key + ':' + o.value] = o.label
    const list = reactive({
        items: [], total: 0, pages: 1, page: Math.max(1, Number(u.get('page')) || 1), loading: true, failed: false, data: null,
        q: u.get('q') || '', search: u.get('q') || '', f, sorts,
        sort: sorts.length && /^\w+(:(asc|desc))?$/.test(u.get('sort') || '') ? u.get('sort') : (sorts[0]?.value || ''),
        view: startView(localStorage.getItem(viewKey) === 'cards' ? 'cards' : 'table', 'cards'), hasViews: !!viewKey, ticked: new Set(),
    })

    function params(more = {}) {
        const p = new URLSearchParams({ ...extra(), ...more })
        if (list.search) p.set(searchParam, list.search)
        for (const x of filters) if (f[x.key]) p.set(x.key, f[x.key])
        return p
    }
    function syncUrl() {
        const p = new URLSearchParams()
        const now = new URLSearchParams(location.search)
        for (const k of keep) if (now.get(k)) p.set(k, now.get(k))
        if (list.search) p.set('q', list.search)
        for (const x of filters) if (f[x.key]) p.set(x.key, f[x.key])
        // a filter on by default and taken off: said, or a reload would put it back
        if (filters.some(x => x.initial) && !filters.some(x => f[x.key]) && !list.search) p.set('all', '1')
        if (list.sort && list.sort !== sorts[0]?.value) p.set('sort', list.sort)
        if (list.page > 1) p.set('page', list.page)
        history.replaceState(null, '', location.pathname + (p.toString() ? '?' + p : ''))
    }
    let seq = 0
    list.load = async (quiet = false) => {
        const my = ++seq
        if (!quiet) list.loading = true
        const [s, d] = list.sort.split(':')
        try {
            const r = await fetch(url + '?' + params({ page: list.page, per_page: perPage, ...(s ? { sort: s, dir: d || '' } : {}) }))
            const data = await r.json()
            if (my !== seq) return
            if (!r.ok) throw new Error(data.message)
            const { items, total, pages } = read(data)
            Object.assign(list, { data, items: items || [], total: total || 0, pages: pages || 1, failed: false })
            if (list.page > list.pages) { list.page = list.pages; return list.load() }        // the last row of the last page went
        } catch (e) {
            if (my !== seq) return
            list.failed = true
            create_message('The list could not be loaded.', 'danger-subtle')
        }
        list.loading = false
        syncUrl()
        countQuick()
    }
    // filters shown as buttons, with their counts (asked again each time the list changes)
    list.quick = filters.filter(x => x.quick).map(x => ({ key: x.key, options: x.options.map(o => ({ ...o, count: null })) }))
    async function countQuick() {
        for (const x of filters) {
            if (!x.quick || !x.facet) continue
            const r = await fetch(x.facet + '?' + params({ field: x.key })).catch(() => null)
            if (!r?.ok) continue
            const counts = Object.fromEntries((await r.json()).items.map(i => [i.value, i.count]))
            for (const o of list.quick.find(k => k.key === x.key).options) o.count = counts[o.value] ?? 0
        }
    }
    const menus = filters.filter(x => !x.quick)
    const again = () => { list.page = 1; return list.load() }
    list.menus = menus.map(x => ({
        key: x.key, label: x.label, options: x.options || null,
        search: !!x.search,
        load: x.facet ? async (term = '') => {
            const r = await fetch(x.facet + '?' + params({ field: x.key, ...(x.search && term ? { term } : {}) }))
            const items = r.ok ? (await r.json()).items : []
            for (const i of items) labels[x.key + ':' + i.value] = i.label
            return { has_more: false, items }
        } : null,
    }))
    list.setFilter = (k, v) => { f[k] = v || '' }
    list.setSort = v => { list.sort = v; again() }
    // a column header: newest / biggest first, again = the other way
    list.sortBy = k => { const [now, d] = list.sort.split(':'); list.setSort(k + ':' + (now === k && d === 'desc' ? 'asc' : 'desc')) }
    list.setView = v => { list.view = v; localStorage.setItem(viewKey, v) }
    list.tick = id => { if (list.ticked.has(id)) list.ticked.delete(id); else list.ticked.add(id) }
    list.allTicked = computed(() => list.items.length > 0 && list.items.every(x => list.ticked.has(x[idKey])))
    list.tickAll = () => { const on = !list.allTicked; for (const x of list.items) if (on) list.ticked.add(x[idKey]); else list.ticked.delete(x[idKey]) }
    watch(() => list.items, items => { for (const id of [...list.ticked]) if (!items.some(x => x[idKey] === id)) list.ticked.delete(id) })
    list.goTo = n => { list.page = n; list.load(); window.scrollTo({ top: 0, behavior: 'smooth' }) }
    let timer = null
    list.onSearch = () => { clearTimeout(timer); timer = setTimeout(() => { list.search = list.q.trim() }, 300) }
    list.clearSearch = () => { list.q = ''; list.search = '' }
    list.clear = () => { for (const x of menus) f[x.key] = ''; list.clearSearch() }
    list.again = again
    list.chips = computed(() => menus.filter(x => f[x.key]).map(x => ({ key: x.key, label: x.label, text: labels[x.key + ':' + f[x.key]] || x.name?.(f[x.key]) || f[x.key] })))
    list.filtered = computed(() => !!list.search || menus.some(x => f[x.key]))
    list.sortLabel = computed(() => (sorts.find(s => s.value === list.sort) || { label: 'custom' }).label.toLowerCase())
    watch(() => [list.search, ...filters.map(x => f[x.key])].join('|'), again)
    for (const m of list.menus) if (f[m.key] && m.load) m.load()                // the names of the filters given by the address
    return list
}

/** The bar of a list. Props: list, noun ('report'), plural, placeholder. Slots: #tools (right of the search: buttons), #note (beside the count). */
export const V2ListBar = {
    name: 'V2ListBar',
    components: { 'filter-menu': FilterMenu },
    props: { list: { type: Object, required: true }, noun: { type: String, default: 'result' }, plural: { type: String, default: '' }, placeholder: { type: String, default: 'Search…' } },
    setup: () => ({ num: n => Number(n || 0).toLocaleString('en-US') }),
    template: `
<div class="v2-listbar">
    <div class="grl-toolbar">
        <div class="grl-search"><i class="fas fa-search"></i>
            <input v-model="list.q" type="text" :placeholder="placeholder" :aria-label="placeholder" @input="list.onSearch" @keydown.esc="list.q && list.clearSearch()">
            <button v-if="list.q" type="button" @click="list.clearSearch" aria-label="Clear the search"><i class="fas fa-xmark"></i></button></div>
        <slot name="tools"></slot>
        <div v-if="list.hasViews" class="grl-view" role="group" aria-label="View">
            <button type="button" :class="{ 'is-on': list.view === 'table' }" :aria-pressed="list.view === 'table'" title="Table" aria-label="Table" @click="list.setView('table')"><i class="fas fa-list"></i></button>
            <button type="button" :class="{ 'is-on': list.view === 'cards' }" :aria-pressed="list.view === 'cards'" title="Cards" aria-label="Cards" @click="list.setView('cards')"><i class="fas fa-table-cells-large"></i></button></div>
    </div>
    <div class="grl-head">
        <span class="grl-count"><span v-if="list.loading && !list.data" class="v2-sk" style="width:90px"></span><template v-else><b>{{ num(list.total) }}</b> {{ list.total === 1 ? noun : (plural || noun + 's') }}</template></span>
        <slot name="note"></slot>
        <div v-if="list.menus.length || list.sorts.length" class="lt-menus">
            <template v-for="k in list.quick" :key="k.key"><button v-for="o in k.options" :key="o.value" type="button" class="v2-quick" :class="{ 'is-on': list.f[k.key] === o.value }" :aria-pressed="list.f[k.key] === o.value"
                @click="list.setFilter(k.key, list.f[k.key] === o.value ? '' : o.value)">{{ o.label }}<b v-if="o.count !== null">{{ num(o.count) }}</b></button></template><span v-if="list.quick.length" class="v2-quick-sep"></span>
            <filter-menu v-for="(m, i) in list.menus" :key="m.key" :label="m.label" :model-value="list.f[m.key]" @update:model-value="v => list.setFilter(m.key, v)"
                :options="m.options" :load="m.load" :no-search="!m.search" :placeholder="m.search ? 'Search…' : ''" skeleton :align="i === 0 ? 'start' : 'end'"></filter-menu>
            <filter-menu v-if="list.sorts.length" :label="'Sort: ' + list.sortLabel" title="Sort by" :model-value="list.sort" @update:model-value="v => v && list.setSort(v)" :options="list.sorts"></filter-menu>
        </div>
        <div v-if="list.chips.length" class="lt-chips grl-chips v2-chips">
            <span v-for="c in list.chips" :key="c.key" class="lt-chip"><span class="lt-chip-key">{{ c.label }}:</span>{{ c.text }}<button type="button" @click="list.setFilter(c.key, '')" :aria-label="'Remove ' + c.label"><i class="fas fa-xmark"></i></button></span>
            <button type="button" class="lt-chips-clear" @click="list.clear"><i class="fas fa-xmark me-1"></i>Clear filters</button>
        </div>
    </div>
</div>`,
}

/**
 * The rows, as a table or as cards (the same cells), with their skeleton. A click on a row opens what is under it.
 * columns: [{ key, label, sort: 'created_at' (the header sorts), main: true (the object itself: the card's head),
 *             cls: 'is-num' | 'is-small', label: '' = no label on the card }]
 * Slots: #cell-<key>="{ item }", #actions="{ item }" (buttons of the row), #expand="{ item }" (under the row).
 * Props: open (the id of the row open), opens (rows can be opened), selectable (ticks: list.ticked). Emits open(item).
 */
export const V2Rows = {
    name: 'V2Rows',
    props: { list: { type: Object, required: true }, columns: { type: Array, required: true }, idKey: { type: String, default: 'id' }, open: { type: [String, Number], default: null }, opens: Boolean, selectable: Boolean },
    emits: ['open'],
    setup(props, { emit }) {
        const id = item => item[props.idKey]
        function click(item, e) { if (props.opens && !e.target.closest('a, button, input, label, select, textarea, .v2-under')) emit('open', item) }
        const others = computed(() => props.columns.filter(c => !c.main)), main = computed(() => props.columns.find(c => c.main))
        const dir = c => props.list.sort.split(':')[0] === c.sort ? props.list.sort.split(':')[1] : ''
        const span = slots => props.columns.length + (props.selectable ? 1 : 0) + (slots.actions ? 1 : 0) + (props.opens ? 1 : 0)
        return { id, click, others, main, dir, span }
    },
    template: `
<div v-if="list.view === 'table'" class="v2-table-wrap"><table class="v2-table">
    <thead><tr><th v-if="selectable" class="is-tick"><input type="checkbox" class="v2-row-check" :checked="list.allTicked" :disabled="list.loading" aria-label="Select the page" @change="list.tickAll"></th>
        <th v-for="c in columns" :key="c.key" :class="c.cls" :aria-sort="c.sort ? (dir(c) === 'asc' ? 'ascending' : dir(c) === 'desc' ? 'descending' : 'none') : null">
            <button v-if="c.sort" type="button" @click="list.sortBy(c.sort)">{{ c.label }}<i class="fas" :class="dir(c) === 'asc' ? 'fa-sort-up' : dir(c) === 'desc' ? 'fa-sort-down' : 'fa-sort'"></i></button><template v-else>{{ c.label }}</template></th>
        <th v-if="$slots.actions" class="is-actions">Actions</th><th v-if="opens"><span class="visually-hidden">Open</span></th></tr></thead>
    <tbody v-if="list.loading" aria-busy="true"><tr v-for="n in 7" :key="n"><td v-if="selectable"></td><td v-for="(c, i) in columns" :key="c.key" :class="c.cls"><div v-if="c.main" class="v2-cell"><span class="v2-sk v2-sk--tile"></span><div style="flex:1"><span class="v2-sk" :style="{ width: 45 + (n * 17) % 40 + '%', height: '13px' }"></span><span class="v2-sk" style="width:30%"></span></div></div><span v-else class="v2-sk" :style="{ width: 45 + (n * 13 + i * 19) % 45 + '%' }"></span></td><td v-if="$slots.actions"><span class="v2-sk" style="width:80%;height:24px"></span></td><td v-if="opens"></td></tr></tbody>
    <tbody v-else><template v-for="item in list.items" :key="id(item)">
        <tr :class="{ 'is-link': opens, 'is-open': open === id(item), 'is-ticked': list.ticked.has(id(item)) }" @click="click(item, $event)">
            <td v-if="selectable" class="is-tick"><input type="checkbox" class="v2-row-check" :checked="list.ticked.has(id(item))" aria-label="Select" @change="list.tick(id(item))"></td>
            <td v-for="c in columns" :key="c.key" :class="c.cls"><slot :name="'cell-' + c.key" :item="item"></slot></td>
            <td v-if="$slots.actions" class="is-actions"><div class="v2-cell-actions"><slot name="actions" :item="item"></slot></div></td>
            <td v-if="opens" class="is-fold"><button type="button" :aria-expanded="open === id(item)" aria-label="Details" @click="$emit('open', item)"><i class="fa-solid fa-chevron-down"></i></button></td></tr>
        <tr v-if="open !== null && open === id(item)" class="is-under"><td :colspan="span($slots)"><div class="v2-under"><slot name="expand" :item="item"></slot></div></td></tr></template></tbody>
</table></div>

<div v-else class="v2-cards">
    <template v-if="list.loading"><div v-for="n in 6" :key="n" class="v2-card" aria-busy="true"><div class="v2-card-head"><div class="v2-cell"><span class="v2-sk v2-sk--tile"></span><div style="flex:1"><span class="v2-sk" style="width:70%;height:13px"></span><span class="v2-sk" style="width:40%"></span></div></div></div><div class="v2-card-facts"><span class="v2-sk" style="width:80%"></span><span class="v2-sk" style="width:55%"></span></div></div></template>
    <article v-else v-for="item in list.items" :key="id(item)" class="v2-card" :class="{ 'is-link': opens, 'is-open': open === id(item), 'is-ticked': list.ticked.has(id(item)) }" @click="click(item, $event)">
        <div class="v2-card-head"><input v-if="selectable" type="checkbox" class="v2-row-check" :checked="list.ticked.has(id(item))" aria-label="Select" @change="list.tick(id(item))"><slot :name="'cell-' + main.key" :item="item"></slot>
            <button v-if="opens" type="button" class="v2-fold" :aria-expanded="open === id(item)" aria-label="Details" @click="$emit('open', item)"><i class="fa-solid fa-chevron-down"></i></button></div>
        <dl class="v2-card-facts"><div v-for="c in others" :key="c.key"><dt>{{ c.label }}</dt><dd><slot :name="'cell-' + c.key" :item="item"></slot></dd></div></dl>
        <div v-if="$slots.actions" class="v2-cell-actions"><slot name="actions" :item="item"></slot></div>
        <div v-if="open !== null && open === id(item)" class="v2-under"><slot name="expand" :item="item"></slot></div>
    </article>
</div>`,
}

/** Nothing to show: says why, and how to get out of it. Slot = the text when no filter is on. */
export const V2ListEmpty = {
    name: 'V2ListEmpty',
    props: { list: { type: Object, required: true }, icon: { type: String, default: 'fa-solid fa-inbox' }, noun: { type: String, default: 'result' } },
    template: `<div class="v2-empty"><i :class="list.failed ? 'fa-solid fa-plug-circle-xmark' : icon"></i>
        <template v-if="list.failed">The list could not be loaded. <button type="button" @click="list.load()">Try again</button></template>
        <template v-else-if="list.filtered">No {{ noun }} matches. <button type="button" @click="list.clear()">Clear the filters</button></template><slot v-else></slot></div>`,
}

export const listComponents = { 'v2-list-bar': V2ListBar, 'v2-rows': V2Rows, 'v2-list-empty': V2ListEmpty, 'pagination-component': PaginationComponent }
