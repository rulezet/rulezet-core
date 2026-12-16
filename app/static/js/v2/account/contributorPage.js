/**
 * contributorPage.js — the v2 Contributors page (templates/v2/account/contributor.html).
 * Same data and actions as the classic page (account/contributor.html): the leaderboard (/account/leaderboard/global),
 * the admins' points recompute (/account/refresh → background job, polled at /jobs/api/<uuid>), the podium (top 3 by
 * points, with confetti when it is you). One table with every figure: the categories just sort it and mark their column.
 * The tab lives in ?tab= (board · me · rules); an address carrying the rules list's own parameters opens Top rules.
 */
import { create_message } from '/static/js/toaster.js'
import MyContributions from '/static/js/v2/account/MyContributions.js'
import PaginationComponent from '/static/js/rule/paginationComponent.js'
import RuleList from '/static/js/rule/ruleList.js'
import TagsDisplaysList from '/static/js/tags/tagsDisplaysList.js'
import VulnerabilityDisplaysList from '/static/js/vulnerability/vulnerabilityDisplayList.js'

const { createApp, ref, reactive, computed, onMounted, nextTick } = Vue

const CATS = [
    { key: 'total_points', label: 'Global', icon: 'fa-solid fa-globe', help: 'Total points' },
    { key: 'rules_owned', label: 'Rule authors', icon: 'fa-solid fa-file-shield', help: 'Rules owned' },
    { key: 'suggestions_accepted', label: 'Quality masters', icon: 'fa-solid fa-check-double', help: 'Edit suggestions accepted' },
    { key: 'rules_popular_score', label: 'Popularity', icon: 'fa-solid fa-star', help: 'Votes on their rules' },
    { key: 'bundles_owned', label: 'Bundle architects', icon: 'fa-solid fa-layer-group', help: 'Bundles published' },
    { key: 'rule_tests_contributed', label: 'Range testers', icon: 'fa-solid fa-flask', help: 'Days with rule tests' },
    { key: 'attack_mappings_contributed', label: 'MITRE mappers', icon: 'fa-solid fa-crosshairs', help: 'ATT&CK mappings' },
]
const COLS = [
    { key: 'total_points', label: 'Points', help: 'Total points' },
    { key: 'rules_owned', label: 'Rules', help: 'Rules owned' },
    { key: 'suggestions_accepted', label: 'Accepted', help: 'Edit suggestions accepted' },
    { key: 'rules_popular_score', label: 'Popularity', help: 'Votes on their rules (net)' },
    { key: 'bundles_owned', label: 'Bundles', help: 'Bundles published' },
    { key: 'rule_tests_contributed', label: 'Tests', help: 'Days with rule tests' },
    { key: 'attack_mappings_contributed', label: 'ATT&CK', help: 'Techniques mapped by hand' },
    { key: 'last_contribution_date', label: 'Last active', help: 'Last contribution' },
]
const ACTIVE = [{ key: '', label: 'All time' }, { key: 'week', label: '7 days' }, { key: 'month', label: '30 days' }, { key: 'year', label: '1 year' }]
const RULE_LIST_PARAMS = ['sort', 'dir', 'view', 'search', 'rule_type', 'tags', 'sources', 'licenses', 'page', 'vulnerabilities', 'attacks', 'platforms', 'malware']

function leaderboard(endpoint) {
    const state = reactive({ items: [], page: 1, totalPages: 1, totalItems: 0, perPage: 10, sortBy: 'total_points', sortDir: 'desc', search: '', activeSince: '', loading: true })
    let timer = null
    async function fetchPage() {
        state.loading = true
        try {
            const p = new URLSearchParams({ page: state.page, per_page: state.perPage, sort_by: state.sortBy, dir: state.sortDir })
            if (state.search) p.set('search', state.search)
            if (state.activeSince) p.set('active_since', state.activeSince)
            const d = await (await fetch(endpoint + '?' + p)).json()
            state.items = d.leaderboard || []
            state.totalPages = d.total_pages || 1
            state.totalItems = d.total_items ?? state.items.length
        } catch (e) {
            state.items = []
            create_message('Could not load the leaderboard.', 'danger-subtle')
        } finally { state.loading = false }
    }
    return {
        state, fetchPage,
        sortBy(col) { state.sortBy = col; state.sortDir = 'desc'; state.page = 1; fetchPage() },
        sortColumn(col) {
            if (state.sortBy === col) state.sortDir = state.sortDir === 'desc' ? 'asc' : 'desc'
            else { state.sortBy = col; state.sortDir = 'desc' }
            state.page = 1; fetchPage()
        },
        sortIcon(col) { return state.sortBy !== col ? 'fa-solid fa-sort' : state.sortDir === 'desc' ? 'fa-solid fa-sort-down' : 'fa-solid fa-sort-up' },
        setActive(k) { state.activeSince = k; state.page = 1; fetchPage() },
        goToPage(p) { state.page = p; fetchPage() },
        onSearchInput() { clearTimeout(timer); timer = setTimeout(() => { state.page = 1; fetchPage() }, 350) },
        clearSearch() { state.search = ''; state.page = 1; fetchPage() },
    }
}

export function mountContributors(el, { csrf, currentUserId, isAdmin, pointSources, levels }) {
    createApp({
        delimiters: ['[[', ']]'],
        components: {
            'my-contributions': MyContributions,
            'pagination-component': PaginationComponent,
            'rule-list': RuleList,
            'tags-displays-list': TagsDisplaysList,
            'vulnerability-displays-list': VulnerabilityDisplaysList,
        },
        setup() {
            // ── tabs (in the URL) ──
            const params = new URLSearchParams(location.search)
            const asked = params.get('tab')
            const tab = ref(['board', 'me', 'rules'].includes(asked) ? asked : (RULE_LIST_PARAMS.some(k => params.has(k)) ? 'rules' : 'board'))
            const seen = reactive({ me: tab.value === 'me', rules: tab.value === 'rules' })
            function setTab(t) {
                tab.value = t
                seen[t] = true
                const u = new URL(location.href)
                if (t === 'board') u.searchParams.delete('tab'); else u.searchParams.set('tab', t)
                history.replaceState(null, '', u)
            }

            const board = leaderboard('/account/leaderboard/global')
            const n = v => (v == null ? '—' : Number(v).toLocaleString('en-US'))
            const initials = c => (((c.first_name || c.username || '?')[0] || '') + ((c.last_name || '')[0] || '')).toUpperCase()
            const brokenAvatar = reactive({})
            const openUser = c => { location.href = '/account/detail_user/' + c.user_id }
            const updatedAt = ref(new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }))

            // ── podium: top 3 by points, fixed whatever the table shows ──
            const top = ref([])
            const podiumLoading = ref(true)
            const podiumPoints = reactive({})
            const podiumMessage = ref('')
            const podiumFxRoot = ref(null)
            let celebrated = false
            const podiumSlots = computed(() => [{ place: 2, delay: .35 }, { place: 1, delay: .7 }, { place: 3, delay: 0 }]
                .filter(x => top.value[x.place - 1]).map(x => ({ ...x, c: top.value[x.place - 1] })))
            function countUp() {
                const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches
                podiumSlots.value.forEach(s => {
                    const target = s.c.total_points || 0
                    if (reduce) { podiumPoints[s.place] = target; return }
                    podiumPoints[s.place] = 0
                    setTimeout(() => {
                        const start = performance.now()
                        const step = now => {
                            const t = Math.min(1, (now - start) / 900)
                            podiumPoints[s.place] = Math.round(target * (1 - Math.pow(1 - t, 3)))
                            if (t < 1) requestAnimationFrame(step)
                        }
                        requestAnimationFrame(step)
                    }, (s.delay + .4) * 1000)
                })
            }
            function confetti() {
                const fx = podiumFxRoot.value
                if (!fx || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return
                const colors = ['#e3a008', '#94a3b8', '#c2763a', '#4f7be0', '#2fb36f']
                fx.innerHTML = ''
                for (let i = 0; i < 80; i++) {
                    const p = document.createElement('div')
                    p.className = 'ud-confetti'
                    p.style.left = Math.random() * 100 + '%'
                    p.style.background = colors[i % colors.length]
                    p.style.animationDelay = (Math.random() * 1.2) + 's'
                    p.style.animationDuration = (2.4 + Math.random() * 1.8) + 's'
                    fx.appendChild(p)
                }
                setTimeout(() => { fx.innerHTML = '' }, 4500)
            }
            async function fetchTop() {
                try {
                    const d = await (await fetch('/account/leaderboard/global?sort_by=total_points&dir=desc&page=1&per_page=3')).json()
                    top.value = d.leaderboard || []
                    podiumLoading.value = false
                    countUp()
                    const i = top.value.findIndex(c => c.user_id == currentUserId)
                    if (i !== -1) {
                        podiumMessage.value = `You're #${i + 1}`
                        if (!celebrated) { celebrated = true; nextTick(confetti) }
                    }
                } catch (e) { top.value = [] } finally { podiumLoading.value = false }
            }

            // ── admins: recompute every user's points (background job) ──
            const isRunning = ref(false)
            const refreshJobUuid = ref(null)
            const refreshPct = ref(0)
            async function refreshData() {
                isRunning.value = true
                const res = await fetch('/account/refresh')
                const d = await res.json()
                create_message(d.message, d.toast_class)
                if (res.ok && d.job_uuid) { refreshJobUuid.value = d.job_uuid; refreshPct.value = 0; poll(d.job_uuid) }
                else isRunning.value = false
            }
            async function poll(uuid) {
                for (;;) {
                    await new Promise(r => setTimeout(r, 1200))
                    if (refreshJobUuid.value !== uuid) return
                    let job = null
                    try { const r = await fetch('/jobs/api/' + uuid); job = r.ok ? await r.json() : null } catch (e) { job = null }
                    if (!job) continue
                    refreshPct.value = Math.round(job.progress_pct ?? (job.total ? 100 * job.done / job.total : 0))
                    if (['done', 'failed', 'cancelled'].includes(job.status)) {
                        if (job.status !== 'done') create_message('The points recompute did not finish.', 'danger-subtle')
                        isRunning.value = false
                        refreshJobUuid.value = null
                        updatedAt.value = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
                        await Promise.all([board.fetchPage(), fetchTop()])
                        if (job.status === 'done') create_message('Points recomputed.', 'success-subtle')
                        return
                    }
                }
            }

            onMounted(() => { board.fetchPage(); fetchTop() })
            return { tab, seen, setTab, board, CATS, COLS, ACTIVE, n, initials, brokenAvatar, openUser, updatedAt,
                     podiumLoading, podiumSlots, podiumPoints, podiumMessage, podiumFxRoot,
                     isAdmin, currentUserId, csrf, pointSources, levels, isRunning, refreshJobUuid, refreshPct, refreshData }
        },
    }).mount(el)
}
