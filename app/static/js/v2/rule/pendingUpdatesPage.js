/**
 * pendingUpdatesPage.js — the v2 Changes to review page (menu Git sync) (v2/rule/update_github/update_rules_from_github.html).
 * Same routes as the classic page: /rule/get_rule_changes (list), /rule/update_github/stats | repos | bulk_decision,
 * plus /rule/update_github/facet (each filter menu offers only the values present, with their count, among what the
 * other filters keep). Both tabs are ImportHistoryList (search, filters, card / table, selection for bulk decisions).
 * URL: ?repo=…&format=…&panel=repos keep a view shareable (the out-of-date repositories link to ?repo=…).
 */
import { create_message } from '/static/js/toaster.js'
import UserChip from '/static/js/components/UserChip.js'
import JobTracker from '/static/js/jobs/JobTracker.js'
import FormatChip, { formatLook } from '/static/js/rule/formatChip.js'
import ImportHistoryList from '/static/js/rule/github/ImportHistoryList.js'
import { PuGitLine, PuStatus, PuDiffstat, updateState } from '/static/js/rule/github/pendingUpdateParts.js'
import { gitProviderIcon, repoTreeUrl } from '/static/js/components/git-links.js'

const { createApp, ref, reactive, computed, watch, onMounted } = Vue

const STATE_LOOK = { ready: ['Update found', 'fas fa-circle-check'], failed: ['Failed check', 'fas fa-circle-xmark'] }
const isUrl = s => /^https?:\/\//i.test(s || '')
const repoName = s => (s || '(no source)').replace(/^https?:\/\/[^/]+\//, '').replace(/\.git$/, '')

export function mountPendingUpdates(el, { csrf, isAdmin }) {
    createApp({
        delimiters: ['[[', ']]'],
        components: {
            'import-history-list': ImportHistoryList, 'user-chip': UserChip, 'job-tracker': JobTracker, 'format-chip': FormatChip,
            'pu-git-line': PuGitLine, 'pu-status': PuStatus, 'pu-diffstat': PuDiffstat,
        },
        setup() {
            const url = new URLSearchParams(location.search)
            const panel = ref(url.get('panel') === 'repos' ? 'repos' : 'updates')

            // ── updates to review ──
            const f = reactive({ format: url.get('format') || '', repo: url.get('repo') || '', state: url.get('state') || '', checked_by: '' })
            const search = ref(''), sort = ref('analyzed_at:desc'), perPage = ref(20)
            const items = ref([]), total = ref(0), page = ref(1), totalPages = ref(1), loading = ref(true)
            const selected = ref([])
            const activeJobUuid = ref(null)

            function params(extra = {}) {
                const p = new URLSearchParams(extra)
                if (search.value) p.set('search', search.value)
                for (const k of ['format', 'repo', 'state', 'checked_by']) if (f[k]) p.set(k, f[k])
                return p
            }
            let seq = 0
            async function fetchUpdates(n = 1) {
                const my = ++seq
                loading.value = true
                const [s, d] = sort.value.split(':')
                try {
                    const r = await fetch('/rule/get_rule_changes?' + params({ page: n, per_page: perPage.value, sort: s, dir: d }))
                    const data = r.ok ? await r.json() : {}
                    if (my !== seq) return
                    items.value = data.items || []
                    total.value = data.total || 0
                    totalPages.value = data.total_pages || 1
                    page.value = n
                } finally { if (my === seq) loading.value = false }
            }

            // a filter menu loads its values with their count, among what the other filters keep
            const facet = (field, label) => async (q = '') => {
                const p = params({ field })
                const r = await fetch('/rule/update_github/facet?' + p)
                const data = r.ok ? await r.json() : {}
                const t = (q || '').toLowerCase()
                const list = (data.items || []).map(it => ({ value: it.value, count: it.count, ...label(it) }))
                return { has_more: false, items: list.filter(o => !t || o.label.toLowerCase().includes(t)) }
            }
            const filterDefs = [
                { key: 'format', label: 'Format', load: facet('format', it => ({ label: formatLook(it.value).title })), noSearch: true },
                { key: 'repo', label: 'Repository', load: facet('repo', it => ({ label: repoName(it.value), icon: gitProviderIcon(isUrl(it.value) ? it.value : null) })), placeholder: 'Filter repositories' },
                { key: 'state', label: 'Status', load: facet('state', it => ({ label: (STATE_LOOK[it.value] || [it.value])[0], icon: (STATE_LOOK[it.value] || [])[1] })), noSearch: true },
                ...(isAdmin ? [{ key: 'checked_by', label: 'Checked by', load: facet('who', it => ({ label: it.label, user_id: it.user_id, avatar: it.avatar })), placeholder: 'Filter people' }] : []),
            ]
            function setFilter(k, v) { f[k] = v || '' }
            function clearFilters() { Object.assign(f, { format: '', repo: '', state: '', checked_by: '' }) }
            watch(f, () => { selected.value = []; syncUrl(); fetchUpdates(1) })
            watch(search, () => { selected.value = [] })

            function syncUrl() {
                const u = new URL(location.href)
                for (const k of ['format', 'repo', 'state']) { if (f[k]) u.searchParams.set(k, f[k]); else u.searchParams.delete(k) }
                if (panel.value === 'repos') u.searchParams.set('panel', 'repos'); else u.searchParams.delete('panel')
                history.replaceState(null, '', u)
            }
            function setPanel(p) { panel.value = p; syncUrl() }

            // ── stats (header) and out-of-date repositories ──
            const stats = reactive({ total: 0, ready: 0, failed: 0, rules: 0, repositories: 0, by_format: [] })
            const statsLoaded = ref(false)
            const repos = ref([]), reposLoading = ref(true)
            async function loadStats() {
                try { const r = await fetch('/rule/update_github/stats'); if (r.ok) { Object.assign(stats, await r.json()); statsLoaded.value = true } } catch (e) { /* header counts stay hidden */ }
            }
            async function loadRepos() {
                reposLoading.value = true
                try { const r = await fetch('/rule/update_github/repos'); if (r.ok) repos.value = (await r.json()).repos || [] }
                catch (e) { /* the tab stays empty */ } finally { reposLoading.value = false }
            }
            // the repositories list is small and comes whole: search, filter, sort and pages happen here
            const repoSearch = ref(''), repoF = reactive({ format: '' }), repoSort = ref('pending:desc'), repoPerPage = ref(20), repoPage = ref(1)
            const repoFormatOptions = computed(() => {
                const n = {}
                repos.value.forEach(r => r.formats.forEach(fm => { n[fm] = (n[fm] || 0) + 1 }))
                return Object.entries(n).sort((a, b) => b[1] - a[1]).map(([value, count]) => ({ value, count, label: formatLook(value).title }))
            })
            const reposFiltered = computed(() => {
                const t = repoSearch.value.toLowerCase()
                const [k, d] = repoSort.value.split(':')
                const list = repos.value.filter(r => (!t || (r.source || '').toLowerCase().includes(t)) && (!repoF.format || r.formats.includes(repoF.format)))
                return list.sort((a, b) => {
                    const x = a[k] ?? '', y = b[k] ?? ''
                    const c = typeof x === 'number' ? x - y : String(x).localeCompare(String(y))
                    return d === 'asc' ? c : -c
                })
            })
            const repoTotalPages = computed(() => Math.max(1, Math.ceil(reposFiltered.value.length / repoPerPage.value)))
            const reposShown = computed(() => reposFiltered.value.slice((repoPage.value - 1) * repoPerPage.value, repoPage.value * repoPerPage.value))

            // ── decisions ──
            async function runDecision(action, ids) {
                const r = await fetch('/rule/update_github/bulk_decision', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf },
                    body: JSON.stringify({ action, ids, search: search.value, format: f.format, repo: f.repo, state: f.state, checked_by: f.checked_by }),
                })
                const data = await r.json().catch(() => ({}))
                if (!data.success) { create_message(data.message || 'Request failed.', 'danger-subtle'); return }
                selected.value = []
                if (data.job) {
                    activeJobUuid.value = data.job.uuid
                    create_message('Queued as a background job — its progress is shown at the top.', 'info-subtle')
                } else {
                    create_message(data.message || 'Done.', 'success-subtle')
                    refresh()
                }
            }
            function decide(u, action) { runDecision(action, [u.id]) }
            function bulk(action) { runDecision(action, selected.value) }
            function refresh() { fetchUpdates(page.value); loadStats(); loadRepos() }
            function onJobDone() { activeJobUuid.value = null; refresh() }

            onMounted(() => { fetchUpdates(1); loadStats(); loadRepos() })

            return {
                panel, setPanel, f, search, sort, perPage, items, total, page, totalPages, loading, selected, activeJobUuid,
                fetchUpdates, filterDefs, setFilter, clearFilters, decide, bulk, onJobDone,
                stats, statsLoaded, repos, reposLoading, repoSearch, repoF, repoSort, repoPerPage, repoPage,
                repoFormatOptions, reposFiltered, repoTotalPages, reposShown,
                look: formatLook, stateOf: updateState, isUrl, repoName,
                repoIcon: r => gitProviderIcon(isUrl(r.source) ? r.source : null, r.git_provider),
                repoLink: r => repoTreeUrl(r.source, r.branch, r.git_provider),
            }
        },
    }).mount(el)
}
