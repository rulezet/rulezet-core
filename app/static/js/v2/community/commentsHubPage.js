/**
 * commentsHubPage.js — the v2 Discussions page (v2/community/comments_hub.html).
 * Data: /api/comments/hub (scope, search, mine, min_comments, date_from, sort, dir, page, per_page + the v2 additions
 * type, type_counts=1 and channels=1 — public channels listed with the threads). Who sees which discussion is decided by the server only. Filters in the URL
 * (?mine=1&type=bundle&period=30&min=5&scope=all&q=…&sort=comment_count:desc&page=2).
 * The previews are the shared CommentThread (no new comment from here; edit / delete your own; moderation for admins).
 */
import FilterMenu from '/static/js/components/FilterMenu.js'
import CommentThread from '/static/js/components/comments/comment-thread.js'
import PaginationComponent from '/static/js/rule/paginationComponent.js'
import { create_message } from '/static/js/toaster.js'

const { createApp, ref, reactive, computed, onMounted } = Vue

const TYPES = {
    rule:      { label: 'Rule', plural: 'Rules', icon: 'fa-solid fa-shield-halved' },
    bundle:    { label: 'Bundle', plural: 'Bundles', icon: 'fa-solid fa-layer-group' },
    bundle_mr: { label: 'Merge request', plural: 'Merge requests', icon: 'fa-solid fa-code-merge' },
    blog_post: { label: 'Blog post', plural: 'Blog posts', icon: 'fa-solid fa-newspaper' },
    channel:   { label: 'Channel', plural: 'Public channels', icon: 'fa-solid fa-hashtag' },
}
const TYPE_LIST = Object.entries(TYPES).map(([key, t]) => ({ key, ...t }))
const PERIODS = [{ value: '7', label: 'Last 7 days' }, { value: '30', label: 'Last 30 days' }, { value: '90', label: 'Last 3 months' }, { value: '365', label: 'Last year' }]
const SIZES = [{ value: '2', label: '2 comments or more' }, { value: '5', label: '5 or more' }, { value: '10', label: '10 or more' }, { value: '25', label: '25 or more' }]
const SCOPES = [{ value: 'all', label: 'Include the replies' }]
const SORTS = [
    { value: 'last_activity:desc', label: 'Latest activity' }, { value: 'last_activity:asc', label: 'Oldest activity' },
    { value: 'comment_count:desc', label: 'Most comments' }, { value: 'title:asc', label: 'Title' }, { value: 'object_type:asc', label: 'Type' },
]
const PER_PAGE = 15

function sinceDays(days) {
    if (!days) return ''
    const d = new Date(Date.now() - Number(days) * 86400000)
    return d.toISOString().slice(0, 10)
}
function esc(s) { return String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])) }

export function mountCommentsHub(el, { csrf, currentUserId, isAdmin }) {
    createApp({
        delimiters: ['[[', ']]'],
        components: { 'filter-menu': FilterMenu, 'comment-thread': CommentThread, 'pagination-component': PaginationComponent },
        setup() {
            const u = new URLSearchParams(location.search)
            const f = reactive({ q: u.get('q') || '', type: TYPES[u.get('type')] ? u.get('type') : '', period: u.get('period') || '', min: u.get('min') || '', scope: u.get('scope') === 'all' ? 'all' : '' })
            const mine = ref(u.get('mine') === '1')
            const sort = ref(SORTS.some(s => s.value === u.get('sort')) ? u.get('sort') : 'last_activity:desc')
            const page = ref(Math.max(1, parseInt(u.get('page') || '1', 10) || 1))
            const q = ref(f.q)
            const items = ref([]), total = ref(0), totalPages = ref(1), loading = ref(true), typeCounts = ref(null), hot = ref(null)
            const open = reactive({}), cat = reactive({}), broken = reactive({})
            let seq = 0, timer = null

            function params(extra = {}) {
                const [s, d] = sort.value.split(':')
                const p = new URLSearchParams({
                    scope: f.scope === 'all' ? 'all' : 'main', search: f.q, mine: mine.value ? '1' : '',
                    min_comments: f.min, date_from: sinceDays(f.period), type: f.type, sort: s, dir: d,
                    page: String(page.value), per_page: String(PER_PAGE), type_counts: '1', channels: '1', ...extra,
                })
                return p
            }
            function syncUrl() {
                const p = new URLSearchParams()
                if (mine.value) p.set('mine', '1')
                for (const k of ['type', 'period', 'min', 'scope', 'q']) if (f[k]) p.set(k, f[k])
                if (sort.value !== 'last_activity:desc') p.set('sort', sort.value)
                if (page.value > 1) p.set('page', String(page.value))
                history.replaceState(null, '', location.pathname + (p.toString() ? '?' + p : ''))
            }
            async function load() {
                const my = ++seq
                loading.value = true
                syncUrl()
                try {
                    const r = await fetch('/api/comments/hub?' + params())
                    if (!r.ok) throw new Error(r.status)
                    const d = await r.json()
                    if (my !== seq) return
                    items.value = d.items || []; total.value = d.total || 0; totalPages.value = d.total_pages || 1
                    typeCounts.value = d.type_counts || {}
                    Object.keys(open).forEach(k => delete open[k])
                } catch (e) {
                    if (my === seq) { items.value = []; total.value = 0; create_message('Could not load the discussions.', 'danger-subtle') }
                } finally { if (my === seq) loading.value = false }
            }
            async function loadHot() {
                try {
                    const p = new URLSearchParams({ scope: 'all', date_from: sinceDays(30), sort: 'comment_count', dir: 'desc', per_page: '5', channels: '1' })
                    const r = await fetch('/api/comments/hub?' + p)
                    hot.value = r.ok ? ((await r.json()).items || []) : []
                } catch { hot.value = [] }
            }

            function setFilter(k, v) { f[k] = v || ''; page.value = 1; load() }
            function setMine(v) { if (mine.value === v) return; mine.value = v; page.value = 1; load() }
            function setSort(v) { sort.value = v; page.value = 1; load() }
            function goToPage(n) { page.value = n; load(); window.scrollTo({ top: 0, behavior: 'smooth' }) }
            function onSearch() { clearTimeout(timer); timer = setTimeout(() => { f.q = q.value.trim(); page.value = 1; load() }, 350) }
            function clearSearch() { q.value = ''; f.q = ''; page.value = 1; load() }
            function clearFilters() { Object.assign(f, { q: '', type: '', period: '', min: '', scope: '' }); q.value = ''; page.value = 1; load() }
            function showHot() { Object.assign(f, { period: '30', scope: 'all', type: '', min: '' }); sort.value = 'comment_count:desc'; page.value = 1; load(); window.scrollTo({ top: 0, behavior: 'smooth' }) }

            const typeOptions = computed(() => TYPE_LIST.map(t => ({ value: t.key, label: t.plural, icon: t.icon.replace('fa-solid ', ''), count: typeCounts.value ? (typeCounts.value[t.key] || 0) : undefined })))
            const sortLabel = computed(() => (SORTS.find(s => s.value === sort.value) || SORTS[0]).label)
            const chips = computed(() => {
                const c = []
                if (f.q) c.push({ key: 'q', label: 'Search', text: f.q })
                if (f.type) c.push({ key: 'type', label: 'Type', text: TYPES[f.type].plural })
                if (f.period) c.push({ key: 'period', label: 'Period', text: (PERIODS.find(p => p.value === f.period) || {}).label || f.period + ' days' })
                if (f.min) c.push({ key: 'min', label: 'Size', text: f.min + '+ comments' })
                if (f.scope) c.push({ key: 'scope', label: 'Replies', text: 'included' })
                return c
            })
            function removeChip(c) { if (c.key === 'q') return clearSearch(); setFilter(c.key, '') }

            const typeOf = it => TYPES[it.object_type] || { label: it.object_type, plural: it.object_type, icon: 'fa-regular fa-comment' }
            const edits = it => (it.categories || []).filter(c => c.kind === 'proposal').length
            const activeCat = it => (it.categories || []).find(c => c.key === cat[it.id]) || (it.categories || [])[0] || { key: it.id, object_type: it.object_type, object_id: it.object_id }
            function threadLink(it) { const cats = it.categories || []; return cats.length > 1 ? (activeCat(it).link || it.link) : it.link }
            function toggle(it) { open[it.id] = !open[it.id] }
            function initials(n) { return String(n || '?').split(/\s+/).slice(0, 2).map(w => w[0]?.toUpperCase() || '').join('') }
            function peopleText(it) {
                const n = it.participant_count || 0, shown = it.participants.length
                if (n > shown) return `and ${n - shown} other${n - shown === 1 ? '' : 's'}`
                return n === 1 ? '1 person' : `${n} people`
            }
            function mark(text) {
                let h = esc(text)
                if (f.q) { const re = new RegExp('(' + f.q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + ')', 'gi'); h = h.replace(re, '<mark>$1</mark>') }
                return h
            }
            function ago(iso) {
                if (!iso) return '—'
                const s = (Date.now() - new Date(iso).getTime()) / 1000
                if (s < 60) return 'just now'
                const units = [[31536000, 'year'], [2592000, 'month'], [604800, 'week'], [86400, 'day'], [3600, 'hour'], [60, 'minute']]
                for (const [sec, name] of units) if (s >= sec) { const v = Math.floor(s / sec); return `${v} ${name}${v === 1 ? '' : 's'} ago` }
                return 'just now'
            }
            const fullDate = iso => iso ? new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : ''

            onMounted(() => { load(); loadHot() })
            return {
                f, q, mine, sort, page, items, broken, total, totalPages, loading, typeCounts, hot, open, cat,
                TYPE_LIST, PERIODS, SIZES, SCOPES, SORTS, typeOptions, sortLabel, chips,
                setFilter, setMine, setSort, goToPage, onSearch, clearSearch, clearFilters, removeChip, showHot,
                typeOf, edits, activeCat, threadLink, toggle, initials, peopleText, mark, ago, fullDate,
                csrf, currentUserId, isAdmin,
            }
        },
    }).mount(el)
}
