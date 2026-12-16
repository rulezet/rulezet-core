/**
 * usersPage.js — the v2 user list (v2/admin/user_list.html): /account/users_data_table (search, the filters
 * role, org, seen, verified, identity, provider, sort) and /account/users_facet for the filter menus and their counts.
 * A click on a user opens UserPanel.js, where everything is managed. All of it in the URL (?user=<id> = the open panel).
 */
import { startView } from '/static/js/components/phoneView.js'
import FilterMenu from '/static/js/components/FilterMenu.js'
import PaginationComponent from '/static/js/rule/paginationComponent.js'
import UserPanel from '/static/js/v2/people/UserPanel.js'
import { PersonAvatar, OrgBadge, displayName, ago, isOnline, num, call } from '/static/js/v2/people/peopleParts.js'
import { create_message } from '/static/js/toaster.js'

const { createApp, ref, reactive, computed, watch, onMounted } = Vue

const SORTS = [
    { value: 'created_at:desc', label: 'Newest account' }, { value: 'created_at:asc', label: 'Oldest account' },
    { value: 'seen:desc', label: 'Last active' }, { value: 'first_name:asc', label: 'Name' }, { value: 'rules:desc', label: 'Most rules' },
]
const FILTERS = [['role', 'Role'], ['org', 'Organisation'], ['seen', 'Last active'], ['verified', 'Email'], ['identity', 'Identity'], ['provider', 'Sign-in']]
const VIEW_KEY = 'rz-users-view'

export function mountUsers(el, { currentUserId }) {
    createApp({
        delimiters: ['[[', ']]'],
        components: { 'filter-menu': FilterMenu, 'pagination-component': PaginationComponent, 'user-panel': UserPanel, 'person-avatar': PersonAvatar, 'org-badge': OrgBadge },
        setup() {
            const u = new URLSearchParams(location.search)
            const f = reactive(Object.fromEntries(FILTERS.map(([k]) => [k, u.get(k) || ''])))
            const q = ref(u.get('search') || ''), search = ref(q.value)
            const sort = ref(/^(created_at|seen|first_name|rules):(asc|desc)$/.test(u.get('sort') || '') ? u.get('sort') : 'created_at:desc')
            const view = ref(startView(localStorage.getItem(VIEW_KEY) === 'cards' ? 'cards' : 'table', 'cards'))
            const page = ref(Math.max(1, Number(u.get('page')) || 1)), totalPages = ref(1), total = ref(0)
            const users = ref([]), loading = ref(true), showEmails = ref(false)
            const roles = ref([]), orgs = ref([]), current = ref(null)
            const labels = reactive({})                 // 'role:3' → 'Git Manager', for the chips

            function params(extra = {}) {
                const p = new URLSearchParams(extra)
                if (search.value) p.set('search', search.value)
                for (const [k] of FILTERS) if (f[k]) p.set(k, f[k])
                return p
            }
            function syncUrl() {
                const p = params()
                if (sort.value !== 'created_at:desc') p.set('sort', sort.value)
                if (page.value > 1) p.set('page', page.value)
                if (current.value) p.set('user', current.value.id)
                history.replaceState(null, '', location.pathname + (p.toString() ? '?' + p : ''))
            }
            let seq = 0
            async function load() {
                const my = ++seq
                loading.value = true
                const [s, d] = sort.value.split(':')
                try {
                    const r = await fetch('/account/users_data_table?' + params({ page: page.value, per_page: 24, sort: s, dir: d }))
                    const data = await r.json()
                    if (my !== seq) return
                    users.value = data.items || []; total.value = data.total || 0; totalPages.value = data.total_pages || 1
                } catch (e) { create_message('The users could not be loaded.', 'danger-subtle') }
                if (my === seq) loading.value = false
                syncUrl()
            }
            const facet = key => async () => {
                const r = await fetch('/account/users_facet?' + params({ field: key }))
                const items = r.ok ? (await r.json()).items : []
                for (const i of items) labels[key + ':' + i.value] = i.label
                return { has_more: false, items }
            }
            const menus = FILTERS.map(([key, label]) => ({ key, label, load: facet(key) }))
            function setFilter(k, v) { f[k] = v || '' }
            watch(() => [search.value, ...FILTERS.map(([k]) => f[k])].join('|'), () => { page.value = 1; load() })
            let timer = null
            function onSearch() { clearTimeout(timer); timer = setTimeout(() => { search.value = q.value.trim() }, 300) }
            function clearSearch() { q.value = ''; search.value = '' }
            const chips = computed(() => FILTERS.filter(([k]) => f[k]).map(([k, label]) => ({ key: k, label, text: labels[k + ':' + f[k]] || '…' })))
            function clearFilters() { for (const [k] of FILTERS) f[k] = ''; clearSearch() }

            // a column header sorts; again = the other direction
            function setSort(v) { sort.value = v; page.value = 1; load() }
            const sortKey = computed(() => sort.value.split(':')[0]), sortDir = computed(() => sort.value.split(':')[1])
            function sortBy(k) { setSort(k + ':' + (sortKey.value === k ? (sortDir.value === 'desc' ? 'asc' : 'desc') : (k === 'first_name' ? 'asc' : 'desc'))) }
            const sortIcon = k => sortKey.value !== k ? 'fa-sort' : sortDir.value === 'desc' ? 'fa-sort-down' : 'fa-sort-up'
            const ariaSort = k => sortKey.value !== k ? 'none' : sortDir.value === 'desc' ? 'descending' : 'ascending'
            const sortLabel = computed(() => (SORTS.find(s => s.value === sort.value) || { label: 'Custom' }).label.toLowerCase())
            function setView(v) { view.value = v; localStorage.setItem(VIEW_KEY, v) }
            function goToPage(n) { page.value = n; load(); window.scrollTo({ top: 0, behavior: 'smooth' }) }

            function open(x, e) {
                if (e && e.target.closest('a')) return
                current.value = x
                syncUrl()
            }
            function close() { current.value = null; syncUrl() }
            function onDeleted() { close(); if (users.value.length === 1 && page.value > 1) page.value--; load() }

            onMounted(async () => {
                load()
                call('/admin/roles/overview').then(d => { if (d) roles.value = d.roles })
                call('/account/organisations').then(d => { if (d) orgs.value = d.organisations })
                for (const [k] of FILTERS) if (f[k]) facet(k)()            // names of the filters given by the address
                const id = Number(u.get('user'))
                if (id) { const d = await call('/account/users_data_table?id=' + id); if (d && d.items[0]) open(d.items[0]) }
            })
            // the panel's changes show in the list: same object when the user is on the page
            watch(users, list => { if (current.value) { const i = list.findIndex(x => x.id === current.value.id); if (i >= 0) list[i] = current.value } })

            return {
                f, q, view, setView, page, totalPages, total, users, loading, showEmails, roles, orgs, current, currentUserId, menus, setFilter, onSearch, clearSearch,
                chips, clearFilters, SORTS, sort, setSort, sortBy, sortIcon, ariaSort, sortLabel, goToPage, open, close, onDeleted, displayName, ago, isOnline, num, search,
            }
        },
    }).mount(el)
}
