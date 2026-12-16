/**
 * blogListPage.js — the v2 blog list (v2/blog/list_blog.html).
 * List: /blog/api/posts (search, tags, status, sort, dir + the v2 filters author, period 'YYYY' | 'YYYY-MM', kind);
 * menus: /blog/api/facet?field=tag|author|period|kind|status (values present among what the other filters keep);
 * side column: /blog/api/sidebar. The filters live in the URL (?tag=a,b&author=3&period=2026-03&kind=cve&q=…&sort=…)
 * so a topic, an author or a month can be linked to.
 */
import { startView } from '/static/js/components/phoneView.js'
import UserChip from '/static/js/components/UserChip.js'
import FilterMenu from '/static/js/components/FilterMenu.js'
import PaginationComponent from '/static/js/rule/paginationComponent.js'
import { BlogWriteMenu, BlogPostMenu } from '/static/js/v2/blog/BlogAdminTools.js'
import { create_message } from '/static/js/toaster.js'

const { createApp, ref, reactive, computed, watch, onMounted } = Vue

const KINDS = {
    release: { label: 'Release', icon: 'fa-solid fa-rocket' },
    cve: { label: 'Vulnerabilities', icon: 'fa-solid fa-bug' },
    graph: { label: 'Graph', icon: 'fa-solid fa-diagram-project' },
}
const STATUS = { draft: 'Draft', public: 'Public', private: 'Private' }
const SORTS = [
    { value: 'published_at:desc', label: 'Newest' }, { value: 'published_at:asc', label: 'Oldest' },
    { value: 'view_count:desc', label: 'Most read' }, { value: 'title:asc', label: 'Title' },
]
const PER_PAGE = 12
const VIEW_KEY = 'rz-blog-view'

export function mountBlogList(el, { isAdmin }) {
    createApp({
        delimiters: ['[[', ']]'],
        components: { 'user-chip': UserChip, 'filter-menu': FilterMenu, 'pagination-component': PaginationComponent,
            'blog-write-menu': BlogWriteMenu, 'blog-post-menu': BlogPostMenu },
        setup() {
            const u = new URLSearchParams(location.search)
            const f = reactive({
                q: u.get('q') || '', tags: (u.get('tag') || '').split(',').filter(Boolean),
                author: u.get('author') || '', period: u.get('period') || '', kind: u.get('kind') || '', status: u.get('status') || '',
            })
            const q = ref(f.q)
            const sort = ref(SORTS.some(s => s.value === u.get('sort')) ? u.get('sort') : 'published_at:desc')
            const view = ref(startView(localStorage.getItem(VIEW_KEY) || 'grid', 'grid'))
            watch(view, v => localStorage.setItem(VIEW_KEY, v))

            const posts = ref([]), total = ref(0), page = ref(Number(u.get('page')) || 1), totalPages = ref(1), loading = ref(true)
            const broken = reactive({})          // covers that failed to load
            const picked = reactive({})          // labels of the menu options picked (author names, months)
            const side = ref(null)

            function params(extra = {}) {
                const p = new URLSearchParams(extra)
                if (f.q) p.set('search', f.q)
                if (f.tags.length) p.set('tags', f.tags.join(','))
                for (const k of ['author', 'period', 'kind', 'status']) if (f[k]) p.set(k, f[k])
                return p
            }
            function syncUrl() {
                const p = new URLSearchParams()
                if (f.q) p.set('q', f.q)
                if (f.tags.length) p.set('tag', f.tags.join(','))
                for (const k of ['author', 'period', 'kind', 'status']) if (f[k]) p.set(k, f[k])
                if (sort.value !== 'published_at:desc') p.set('sort', sort.value)
                if (page.value > 1) p.set('page', page.value)
                history.replaceState(null, '', location.pathname + (p.toString() ? '?' + p : ''))
            }

            // admins: a post deleted from its ⋮ menu
            function onDeleted() { if (posts.value.length === 1 && page.value > 1) page.value--; fetchPosts(); loadSide() }

            let seq = 0
            async function fetchPosts() {
                const my = ++seq
                loading.value = true
                const [s, d] = sort.value.split(':')
                try {
                    const r = await fetch('/blog/api/posts?' + params({ page: page.value, per_page: PER_PAGE, sort: s, dir: d }))
                    const data = await r.json()
                    if (my !== seq) return
                    posts.value = data.items || []
                    total.value = data.total || 0
                    totalPages.value = data.total_pages || 1
                } catch (e) {
                    create_message('The posts could not be loaded.', 'danger-subtle')
                } finally { if (my === seq) loading.value = false }
                syncUrl()
            }
            async function loadSide() {
                try { const r = await fetch('/blog/api/sidebar'); if (r.ok) side.value = await r.json() } catch (e) { /* the side column stays empty */ }
            }

            // filter menus: values with their count among what the other filters keep
            const facet = (field, look) => async (term = '') => {
                const r = await fetch('/blog/api/facet?' + params({ field }))
                const data = r.ok ? await r.json() : { items: [] }
                const t = (term || '').toLowerCase()
                const items = (data.items || []).map(it => ({ value: String(it.value), count: it.count, ...look(it) }))
                return { has_more: false, items: items.filter(o => !t || o.label.toLowerCase().includes(t)) }
            }
            const menus = [
                { key: 'tag', label: 'Topic', searchable: true, placeholder: 'Filter topics', load: facet('tag', it => ({ label: it.value })) },
                { key: 'author', label: 'Author', load: facet('author', it => ({ label: it.label, user_id: it.user_id, avatar: it.avatar })) },
                { key: 'period', label: 'Date', title: 'Published in', load: facet('period', it => ({ label: it.label })) },
                { key: 'kind', label: 'Kind', title: 'Kind of post', load: facet('kind', it => ({ label: KINDS[it.value]?.label || it.value, icon: KINDS[it.value]?.icon })) },
                ...(isAdmin ? [{ key: 'status', label: 'Status', load: facet('status', it => ({ label: STATUS[it.value] || it.value })) }] : []),
            ]
            const menuValue = key => key === 'tag' ? (f.tags[f.tags.length - 1] || '') : f[key]
            function setFilter(key, v) {
                if (key === 'tag') { if (v) { if (!f.tags.includes(v)) f.tags.push(v) } else f.tags.pop() }
                else f[key] = v || ''
            }
            function toggleTag(t) { const i = f.tags.indexOf(t); if (i >= 0) f.tags.splice(i, 1); else f.tags.push(t) }
            function clearFilters() { Object.assign(f, { q: '', tags: [], author: '', period: '', kind: '', status: '' }); q.value = '' }
            function setSort(v) { sort.value = v; page.value = 1; fetchPosts() }
            watch(() => [f.q, f.tags.join(','), f.author, f.period, f.kind, f.status], () => { page.value = 1; fetchPosts() })

            const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December']
            const periodLabel = v => { const [y, m] = v.split('-'); return m ? MONTHS[Number(m) - 1] + ' ' + y : y }
            const chips = computed(() => [
                ...f.tags.map(t => ({ key: 'tag', value: t, label: 'Topic', text: t })),
                ...(f.author ? [{ key: 'author', value: f.author, label: 'Author', text: picked['author:' + f.author] || authorName(f.author) }] : []),
                ...(f.period ? [{ key: 'period', value: f.period, label: 'Date', text: periodLabel(f.period) }] : []),
                ...(f.kind ? [{ key: 'kind', value: f.kind, label: 'Kind', text: KINDS[f.kind]?.label || f.kind }] : []),
                ...(f.status ? [{ key: 'status', value: f.status, label: 'Status', text: STATUS[f.status] || f.status }] : []),
            ])
            function authorName(id) { const p = posts.value.find(x => String(x.author_id) === String(id)); return p ? p.author_name : 'User ' + id }
            function removeChip(c) { if (c.key === 'tag') toggleTag(c.value); else f[c.key] = '' }
            const sortLabel = computed(() => (SORTS.find(s => s.value === sort.value) || SORTS[0]).label.toLowerCase())

            let timer = null
            function onSearch() { clearTimeout(timer); timer = setTimeout(() => { f.q = q.value.trim() }, 300) }
            function clearSearch() { q.value = ''; f.q = '' }
            function goToPage(n) { page.value = n; fetchPosts(); window.scrollTo({ top: 0, behavior: 'smooth' }) }

            // the latest post, large, on the first page of the plain list
            const featured = computed(() => !loading.value && page.value === 1 && sort.value === 'published_at:desc' && !chips.value.length && !f.q ? posts.value[0] || null : null)
            const listed = computed(() => featured.value ? posts.value.slice(1) : posts.value)

            const postUrl = p => '/blog/post/' + p.uuid
            function open(e, p) {
                if (e.target.closest('a, button, .user-chip')) return
                if (e.ctrlKey || e.metaKey) window.open(postUrl(p), '_blank'); else location.href = postUrl(p)
            }
            const plain = s => (s || '').replace(/```[\s\S]*?```/g, ' ').replace(/!\[[^\]]*\]\([^)]*\)/g, '').replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
                .replace(/[#>*_`~|-]+/g, ' ').replace(/\s+/g, ' ').trim()
            function excerptOf(p, n) { const t = p.excerpt ? p.excerpt.trim() : plain(p.content); return t.length > n ? t.slice(0, n).replace(/\s\S*$/, '') + '…' : t }
            const readingTime = p => Math.max(1, Math.round(plain(p.content).split(' ').length / 220))
            const dateOf = p => p.published_at || (p.created_at || '').slice(0, 10)
            const dayOf = p => dateOf(p).slice(8, 10)
            const monthOf = p => { const d = dateOf(p); return d ? MONTHS[Number(d.slice(5, 7)) - 1].slice(0, 3) + ' ' + d.slice(0, 4) : '' }
            // the default sharing tags (tlp:clear, pap:clear…) are on every post: not shown on the cards (still in the Topic menu)
            const shownTags = p => (p.tag_names || []).filter(t => !/^(tlp|pap):/i.test(t))
            function kindsOf(p) {
                const k = []
                if ((p.tag_names || []).some(t => t.toLowerCase() === 'release')) k.push('release')
                if ((p.cve_ids || []).length) k.push('cve')
                if (p.has_graph) k.push('graph')
                return k
            }

            // the blog's RSS feed (blog.rss_feed): its address, to paste in a feed reader
            const rssUrl = location.origin + '/blog/feed.xml'
            const copied = ref(false)
            async function copyRss() {
                try { await navigator.clipboard.writeText(rssUrl); copied.value = true; setTimeout(() => { copied.value = false }, 1500) }
                catch (e) { create_message('Copy failed: select the address and copy it.', 'warning-subtle') }
            }

            onMounted(() => { fetchPosts(); loadSide() })

            return {
                isAdmin, f, q, sort, view, posts, total, page, totalPages, loading, broken, picked, side,
                menus, menuValue, setFilter, toggleTag, clearFilters, setSort, chips, removeChip, sortLabel, SORTS, KINDS,
                onSearch, clearSearch, goToPage, shownTags, rssUrl, copied, copyRss, featured, listed, postUrl, open, excerptOf, readingTime, dateOf, dayOf, monthOf, kindsOf, onDeleted,
            }
        },
    }).mount(el)
}
