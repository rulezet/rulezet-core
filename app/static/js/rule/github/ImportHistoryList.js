/**
 * ImportHistoryList.js — the list shell of the Import & update page (v2, /rule/github/manage): imports, updates, sync schedules,
 * proposed repositories. Same toolbar as the rule index (big search · filters + count | sort, card / table, rows),
 * v2 cards with a rail (like the Git sources) or the rule index's table, skeletons, pagination.
 * The page keeps its data and requests: this component only shows them and says what changed.
 *
 * Layout: the Git sources page's (GitRepoList.js) — search + view, count and GitHub-style FilterMenus, cards or table.
 * Props: items, total, loading, noun ('import' → "12 imports"), placeholder, search,
 *        filters [{ key, label, options? | load?, searchable?, align? }], filterValues { key: value },
 *        sorts [{ value, label }], sort, perPage, perPageOptions, page, totalPages,
 *        columns [{ label, num? }], storageKey (remembers card / table), defaultView ('card' | 'table'),
 *        href(item) → where a click on a row / card goes (none = not clickable; a click on a button, a link or a menu inside stays theirs).
 * Slots: #card="{ item, index }" (inside <article class="grc">: a .grc-rail and a .grc-body),
 *        #row="{ item, index }" (the <td>s of a row), #tools (buttons after the search), #empty.
 *        columns[].sort = the server sort key of that column (click on its header = sort, again = other direction), firstDir 'asc' | 'desc'.
 * Emits: update:search, filter(key, value), clear-filters, update:sort, update:per-page, page(n).
 * CSS: css/rule/github/import_history_list.css (+ ruleList.css, dataTable.css, v2 rule_list.css, git_sources.css).
 */
import FilterMenu from '/static/js/components/FilterMenu.js'
import PaginationComponent from '/static/js/rule/paginationComponent.js'
const { ref, computed, watch } = Vue

export default {
    name: 'ImportHistoryList',
    delimiters: ['[[', ']]'],
    components: { 'filter-menu': FilterMenu, 'pagination-component': PaginationComponent },
    props: {
        items: { type: Array, default: () => [] },
        total: { type: Number, default: 0 },
        loading: { type: Boolean, default: false },
        noun: { type: String, default: 'item' },
        placeholder: { type: String, default: 'Search…' },
        search: { type: String, default: '' },
        filters: { type: Array, default: () => [] },
        filterValues: { type: Object, default: () => ({}) },
        sorts: { type: Array, default: () => [] },
        sort: { type: String, default: '' },
        perPage: { type: Number, default: 20 },
        perPageOptions: { type: Array, default: () => [20, 50, 100] },
        page: { type: Number, default: 1 },
        totalPages: { type: Number, default: 1 },
        columns: { type: Array, default: () => [] },
        storageKey: { type: String, default: '' },
        defaultView: { type: String, default: 'table' },
        href: { type: Function, default: null },
    },
    emits: ['update:search', 'filter', 'clear-filters', 'update:sort', 'update:per-page', 'page'],
    setup(props, { emit }) {
        const key = props.storageKey ? 'rz-ihl-view2:' + props.storageKey : ''   // v2: table by default (an older card choice is not kept)
        const view = ref((key && localStorage.getItem(key)) || props.defaultView)
        watch(view, v => { if (key) localStorage.setItem(key, v) })

        const q = ref(props.search)
        watch(() => props.search, v => { if (v !== q.value) q.value = v })
        let timer = null
        function onSearch() { clearTimeout(timer); timer = setTimeout(() => emit('update:search', q.value), 300) }
        function clearSearch() { q.value = ''; emit('update:search', '') }

        const activeCount = computed(() => props.filters.filter(f => props.filterValues[f.key]).length)
        // the active filters as chips (like the rules list): the label of the option picked, remembered from the menu
        const picked = ref({})
        const chips = computed(() => props.filters.filter(f => props.filterValues[f.key]).map(f => {
            const v = String(props.filterValues[f.key])
            const o = (f.options || []).find(x => String(x.value) === v) || (picked.value[f.key]?.value == v ? picked.value[f.key] : null)
            return { key: f.key, label: f.label, value: o ? o.label : v }
        }))
        function onPicked(key, o) { picked.value = { ...picked.value, [key]: o } }
        const plural = computed(() => props.total === 1 ? props.noun : props.noun + 's')
        const sortModel = computed({ get: () => props.sort, set: v => emit('update:sort', v) })
        const perPageModel = computed({ get: () => props.perPage, set: v => emit('update:per-page', Number(v)) })

        // a click anywhere on a row / card opens it, except on what is clickable inside (buttons, links, menus, windows)
        function open(e, item) {
            if (!props.href) return
            if (e.target.closest('a, button, input, select, label, .dropdown, .modal, .user-chip, [data-no-open]')) return
            const url = props.href(item)
            if (!url) return
            if (e.ctrlKey || e.metaKey || e.button === 1) window.open(url, '_blank'); else window.location.href = url
        }
        // a click on a sortable column header (columns[].sort = server sort key) sorts by it, a second click flips the direction;
        // it is the same sort as the "Sort:" menu, both stay in step
        const sortKey = computed(() => (props.sort || '').split(':')[0])
        const sortDir = computed(() => (props.sort || '').split(':')[1] || 'desc')
        function sortBy(c) {
            if (!c.sort) return
            const dir = sortKey.value === c.sort ? (sortDir.value === 'asc' ? 'desc' : 'asc') : (c.firstDir || 'desc')
            emit('update:sort', c.sort + ':' + dir)
        }
        const sortLabel = computed(() => {
            const o = props.sorts.find(x => x.value === props.sort)
            if (o) return o.label.toLowerCase()
            const c = props.columns.find(x => x.sort && x.sort === sortKey.value)   // a header sort the menu does not list
            return c ? c.label.toLowerCase() + (sortDir.value === 'asc' ? ' ↑' : ' ↓') : ''
        })
        return { view, q, onSearch, clearSearch, activeCount, plural, sortModel, perPageModel, open, sortLabel, chips, onPicked, sortKey, sortDir, sortBy }
    },
    template: `
<div class="ihl">
  <!-- the Git sources' layout (GitRepoList): search + view, then a band with the count and the GitHub-style filter menus -->
  <div class="grl-toolbar">
    <div class="grl-search">
      <i class="fas fa-search"></i>
      <input v-model="q" type="text" :placeholder="placeholder" @input="onSearch" @keydown.esc="q && clearSearch()" :aria-label="placeholder" />
      <button v-if="q" type="button" @click="clearSearch" aria-label="Clear the search"><i class="fas fa-xmark"></i></button>
    </div>
    <div class="grl-view" role="group" aria-label="View">
      <button type="button" :class="{ 'is-on': view === 'card' }" @click="view = 'card'" title="Cards"><i class="fas fa-rectangle-list"></i></button>
      <button type="button" :class="{ 'is-on': view === 'table' }" @click="view = 'table'" title="Table"><i class="fas fa-table-cells-large"></i></button>
    </div>
    <slot name="tools"></slot>
  </div>

  <div class="grl-head" :class="{ 'is-table': view === 'table' && (items.length || loading) }">
    <span v-if="loading" class="grl-count ihl-count-sk"><span class="sk"></span></span>
    <span v-else class="grl-count"><b>[[ Number(total || 0).toLocaleString('en-US') ]]</b> [[ plural ]]</span>
    <div class="lt-menus">
      <filter-menu v-for="(f, i) in filters" :key="f.key" :label="f.label" :title="f.title || ''"
          :model-value="filterValues[f.key] || ''" @update:model-value="v => $emit('filter', f.key, v)" @picked="o => onPicked(f.key, o)"
          :options="f.options || null" :load="f.load || null" :searchable="!!(f.searchable || f.load)" :placeholder="f.placeholder || 'Filter…'" :no-search="!!f.noSearch" skeleton
          :align="i === 0 ? 'start' : 'end'"></filter-menu>
      <filter-menu v-if="perPageOptions.length > 1" :label="perPage + ' / page'" title="Per page" :model-value="String(perPage)"
          @update:model-value="v => $emit('update:per-page', Number(v || perPage))" :options="perPageOptions.map(n => ({ value: String(n), label: String(n) }))"></filter-menu>
      <filter-menu v-if="sorts.length" :label="'Sort: ' + sortLabel" title="Sort by" :model-value="sort"
          @update:model-value="v => v && $emit('update:sort', v)" :options="sorts"></filter-menu>
    </div>
    <div v-if="chips.length" class="lt-chips grl-chips ihl-chips">
      <span v-for="c in chips" :key="c.key" class="lt-chip"><span class="lt-chip-key">[[ c.label ]]:</span>[[ c.value ]]
        <button type="button" @click="$emit('filter', c.key, '')" :aria-label="'Remove ' + c.label"><i class="fas fa-xmark"></i></button></span>
      <button type="button" class="lt-chips-clear" @click="$emit('clear-filters')"><i class="fas fa-xmark me-1"></i>Clear filters</button>
    </div>
  </div>

  <!-- skeletons shaped like the real view -->
  <!-- every load (first one, a filter, a page, the sort) shows them -->
  <div v-if="loading">
    <div v-if="view === 'card'" class="grl-cards" aria-busy="true" aria-label="Loading">
      <div v-for="i in Math.min(perPage, 8)" :key="i" class="grc grc--sk">
        <div class="grc-rail"><span class="sk sk-pic"></span><span class="sk sk-s"></span><span class="sk sk-n"></span></div>
        <div class="grc-body"><div class="sk sk-t"></div><div class="sk sk-s"></div><div class="sk"></div><div class="sk sk-block sk-block--half"></div></div>
      </div>
    </div>
    <div v-else class="grl-table-wrap" aria-busy="true" aria-label="Loading">
      <table class="grl-table grl-table--sk"><tbody><tr v-for="n in Math.min(perPage, 12)" :key="n">
        <td><div class="grt-repo"><span class="sk sk-av"></span><span class="sk sk-w"></span></div></td>
        <td v-for="c in columns.length - 1" :key="c"><span class="sk"></span></td></tr></tbody></table>
    </div>
  </div>

  <div v-else-if="!items.length" class="ihl-empty"><slot name="empty">Nothing here.</slot></div>

  <div v-else-if="view === 'card'" class="grl-cards ihl-cards" :class="{ 'is-loading': loading }">
    <article v-for="(item, index) in items" :key="item.uuid || index" class="grc ihl-card" :class="{ 'is-link': !!href }" @click="open($event, item)"><slot name="card" :item="item" :index="index"></slot></article>
  </div>

  <div v-else class="grl-table-wrap ihl-table" :class="{ 'is-loading': loading }">
    <table class="grl-table">
      <thead><tr><th v-for="c in columns" :key="c.label" :class="{ num: c.num, 'w-act': c.act, 'ihl-th-sort': c.sort, 'is-sorted': c.sort && sortKey === c.sort }"
          :title="(c.sort ? 'Sort by ' + c.label.toLowerCase() : null)" @click="sortBy(c)"
          :aria-sort="c.sort && sortKey === c.sort ? (sortDir === 'asc' ? 'ascending' : 'descending') : null">
          <template v-if="c.act">Actions</template>
          <template v-else>[[ c.label ]]<i v-if="c.sort" class="fas ihl-sort-ico" :class="sortKey === c.sort ? (sortDir === 'asc' ? 'fa-sort-up' : 'fa-sort-down') : 'fa-sort'"></i></template></th></tr></thead>
      <tbody><tr v-for="(item, index) in items" :key="item.uuid || index" class="dt-row" :class="{ 'is-link': !!href }" @click="open($event, item)"><slot name="row" :item="item" :index="index"></slot></tr></tbody>
    </table>
  </div>

  <pagination-component v-if="totalPages > 1" :current-page="page" :total-pages="totalPages" @change-page="n => $emit('page', n)"></pagination-component>
</div>`,
}
