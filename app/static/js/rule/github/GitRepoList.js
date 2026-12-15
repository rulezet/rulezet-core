/**
 * GitRepoList.js — the Git sources list of Rulezet v2 (/rule/github/list_github_url), in the look of
 * the rule and bundle indexes: cards (rail with the owner's picture, host, rule count, stars) or a
 * table, the details read from each host (description, topics, language, last push — stored on
 * GithubRepo by github_repo_meta.py), filter menus (components/FilterMenu.js), selection + export.
 *
 * Same data and actions as the classic githubSelectionTable.js (which the classic page keeps):
 * GET /rule/get_url_github (one row per branch for a repo imported from several branches), export
 * through GithubActionModal, check for updates, report, organisation badge, delete — the last ones
 * for admins / git managers (`canManage`), who also get "Refresh details", "Resync" and
 * "Backfill branches" in the toolbar menu.
 *
 * Props: csrfToken, canManage. CSS: css/v2/rule/git_sources.css (+ components/filter-menu.css).
 */
import CopyButton from '/static/js/components/CopyButton.js'
import PaginationComponent from '/static/js/rule/paginationComponent.js';
import FormatChip, { formatLook } from '/static/js/rule/formatChip.js';
import FilterMenu from '/static/js/components/FilterMenu.js';
import GithubActionModal from '/static/js/rule/github/githubActionModal.js';
import IssueReport, { openIssueReport } from '/static/js/components/issue-report.js';
import { loadOrgBadge } from '/static/js/rule/github/orgBadge.js';
import { repoTreeUrl, gitProviderIcon, gitProviderLabel } from '/static/js/components/git-links.js';
import { create_message } from '/static/js/toaster.js';

const { ref, reactive, computed, watch, onMounted } = Vue;

const QUALITY = [
    { value: 'excellent', label: 'Excellent (80+)' }, { value: 'good', label: 'Good (60–79)' },
    { value: 'fair', label: 'Fair (40–59)' }, { value: 'poor', label: 'Poor (< 40)' }, { value: 'none', label: 'Not scored yet' },
];
const SORTS = [
    { value: 'rule_count:desc', label: 'Most rules' }, { value: 'stars:desc', label: 'Most stars' },
    { value: 'pushed_at:desc', label: 'Recently pushed' }, { value: 'quality_score:desc', label: 'Best quality' },
    { value: 'cve_count:desc', label: 'Most CVEs' }, { value: 'url:asc', label: 'Name (A→Z)' },
];
const VIEW_KEY = 'rz_v2_git_view';
const PER_KEY = 'rz_v2_git_per_page';
const PER_PAGE = [{ value: '24', label: '24 per page' }, { value: '48', label: '48 per page' }, { value: '96', label: '96 per page' }];

function qualityBand(score) {
    if (score == null) return null;
    return score >= 80 ? 'excellent' : score >= 60 ? 'good' : score >= 40 ? 'fair' : 'poor';
}

export default {
    name: 'GitRepoList',
    components: {
        'pagination-component': PaginationComponent, 'format-chip': FormatChip, 'copy-button': CopyButton, 'filter-menu': FilterMenu,
        'github-action-modal': GithubActionModal, 'issue-report': IssueReport,
    },
    props: {
        csrfToken: { type: String, required: true },
        canManage: { type: Boolean, default: false },
        isAdmin: { type: Boolean, default: false },   // edit the host details by hand
    },
    setup(props) {
        const url0 = new URLSearchParams(location.search);
        const items = ref([]);
        const loading = ref(false), loaded = ref(false);
        const page = ref(1), totalPages = ref(1), total = ref(0);
        const view = ref(localStorage.getItem(VIEW_KEY) || 'card');
        watch(view, v => localStorage.setItem(VIEW_KEY, v));
        const perPage = ref(localStorage.getItem(PER_KEY) || '24');
        watch(perPage, v => { localStorage.setItem(PER_KEY, v); fetchPage(1); });

        // ── filters ──
        const search = ref(url0.get('search') || '');
        const f = reactive({ fav: url0.get('scope') === 'favorites', format: url0.get('format') || '', provider: '', license: '', author: '', quality: '', circl: false, conflicts: false, priv: false });
        const sort = ref(url0.get('sort') ? `${url0.get('sort')}:${url0.get('dir') || 'asc'}` : 'rule_count:desc');
        const sortLabel = computed(() => (SORTS.find(s => s.value === sort.value) || { label: 'Custom' }).label);

        const opts = reactive({ formats: [], providers: [], licenses: [] });
        async function loadOptions() {
            const get = async (u) => { try { const r = await fetch(u); return r.ok ? r.json() : null; } catch { return null; } };
            const [fm, pv, lc] = await Promise.all([get('/rule/get_rules_formats'), get('/rule/get_github_providers_usage'), get('/rule/get_github_licenses_usage')]);
            opts.formats = ((fm && fm.formats) || []).map(x => ({ value: x.name, label: formatLook(x.name).title }));
            opts.providers = (pv || []).map(x => ({ value: x.name, label: x.label || x.name, count: x.count }));
            opts.licenses = (lc || []).map(x => ({ value: x.name, label: x.name, count: x.count }));
        }
        async function loadAuthors(q) {
            try {
                const r = await fetch('/rule/get_github_authors_usage?q=' + encodeURIComponent(q || ''));
                const rows = r.ok ? await r.json() : [];
                return { items: rows.slice(0, 80).map(a => ({ value: a.name, label: a.name, count: a.count })), has_more: false };
            } catch { return { items: [], has_more: false }; }
        }
        const moreOptions = computed(() => [{ value: 'circl', label: 'Organisation repositories only' }, { value: 'conflicts', label: 'With duplicate rules' },
            ...(props.canManage ? [{ value: 'priv', label: 'Private sources (hidden from users)' }] : [])]);
        const moreValue = computed(() => f.circl ? 'circl' : f.conflicts ? 'conflicts' : f.priv ? 'priv' : '');
        function setMore(v) { f.circl = v === 'circl'; f.conflicts = v === 'conflicts'; f.priv = v === 'priv'; }

        const chips = computed(() => {
            const c = [];
            if (f.format) c.push({ key: 'format', label: 'format', value: formatLook(f.format).title });
            if (f.provider) c.push({ key: 'provider', label: 'host', value: (opts.providers.find(p => p.value === f.provider) || {}).label || f.provider });
            if (f.license) c.push({ key: 'license', label: 'license', value: f.license });
            if (f.author) c.push({ key: 'author', label: 'owner', value: f.author });
            if (f.quality) c.push({ key: 'quality', label: 'quality', value: (QUALITY.find(q => q.value === f.quality) || {}).label });
            if (f.circl) c.push({ key: 'circl', label: 'only', value: org.label + ' repositories' });
            if (f.conflicts) c.push({ key: 'conflicts', label: 'only', value: 'with duplicates' });
            if (f.priv) c.push({ key: 'priv', label: 'only', value: 'private sources' });
            if (search.value.trim()) c.push({ key: 'search', label: 'text', value: search.value.trim() });
            return c;
        });
        function removeChip(k) { if (k === 'search') search.value = ''; else if (k === 'circl' || k === 'conflicts' || k === 'priv') f[k] = false; else f[k] = ''; }
        function clearFilters() { search.value = ''; Object.assign(f, { fav: f.fav, format: '', provider: '', license: '', author: '', quality: '', circl: false, conflicts: false, priv: false }); }

        // ── fetch ──
        let seq = 0;
        async function fetchPage(p = 1) {
            const my = ++seq;
            loading.value = true;
            const [key, dir] = sort.value.split(':');
            const params = new URLSearchParams({
                page: p, search: search.value.trim(), search_field: 'url', format: f.format, license: f.license,
                provider: f.provider, quality: f.quality, circl_only: f.circl ? 'true' : 'false',
                conflicts_only: f.conflicts ? 'true' : 'false', sort: key, dir, per_page: perPage.value,
            });
            if (f.author) params.set('authors', f.author);
            if (f.fav) params.set('favorites', 'true');
            if (f.priv) params.set('private_only', 'true');
            try {
                const r = await fetch('/rule/get_url_github?' + params);
                const data = await r.json();
                if (my !== seq) return;
                items.value = (data.github_url || []).map(x => ({ ...x, isUpdating: false }));
                total.value = data.total_url || 0;
                totalPages.value = data.total_pages || 1;
                page.value = p;
            } catch {
                if (my === seq) create_message('Could not load the Git sources.', 'danger-subtle');
            } finally {
                if (my === seq) { loading.value = false; loaded.value = true; }
            }
        }
        let timer = null;
        watch(search, () => { clearTimeout(timer); timer = setTimeout(() => fetchPage(1), 350); });
        watch([() => ({ ...f }), sort], () => fetchPage(1), { deep: true });

        // ── display helpers ──
        const rowKey = r => r.branch ? `${r.url}::${r.branch}` : r.url;
        function repoName(r) {
            try { const parts = new URL(r.url).pathname.replace(/^\/+|\/+$/g, '').replace(/\.git$/, '').split('/'); return { owner: parts.slice(0, -1).join('/'), name: parts[parts.length - 1] }; }
            catch { return { owner: '', name: r.url }; }
        }
        const providerIcon = r => gitProviderIcon(r.url, r.git_provider);
        const providerLabel = r => gitProviderLabel(r.url, r.git_provider);
        const treeUrl = r => repoTreeUrl(r.url, r.branch, r.git_provider);
        const detailUrl = r => '/rule/github_detail?url=' + encodeURIComponent(r.url) + (r.branch ? '&branch=' + encodeURIComponent(r.branch) : '');
        const sortedFormats = r => Object.keys(r.format_counts || {}).sort((a, b) => (r.format_counts[b] || 0) - (r.format_counts[a] || 0));
        const compact = n => n == null ? '—' : n >= 1000 ? (n / 1000).toFixed(n >= 10000 ? 0 : 1).replace(/\.0$/, '') + 'k' : String(n);
        function relDate(d) {
            if (!d) return null;
            const days = Math.floor((Date.now() - new Date(d).getTime()) / 86400000);
            if (days < 1) return 'today'; if (days < 31) return `${days} d ago`;
            if (days < 365) return `${Math.floor(days / 30)} mo ago`; return `${Math.floor(days / 365)} y ago`;
        }

        // ── selection + export ──
        const selected = reactive(new Map());
        const allMode = ref(false);
        const excluded = reactive(new Map());
        const isSelected = r => allMode.value ? !excluded.has(rowKey(r)) : selected.has(rowKey(r));
        function toggle(r) {
            const k = rowKey(r), v = { url: r.url, branch: r.branch || null };
            if (allMode.value) excluded.has(k) ? excluded.delete(k) : excluded.set(k, v);
            else selected.has(k) ? selected.delete(k) : selected.set(k, v);
        }
        const selectedCount = computed(() => allMode.value ? Math.max(total.value - excluded.size, 0) : selected.size);
        const pageAllSelected = computed(() => items.value.length > 0 && items.value.every(isSelected));
        function togglePage() { const on = !pageAllSelected.value; items.value.forEach(r => { if (isSelected(r) !== on) toggle(r); }); }
        function clearSelection() { allMode.value = false; selected.clear(); excluded.clear(); }
        const exportPayload = computed(() => ({
            mode: allMode.value ? 'all' : 'partial', search_query: search.value.trim(), search_field: 'url', format_filter: f.format,
            selected_ids: [...selected.values()], excluded_ids: [...excluded.values()],
        }));
        function openExport() { bootstrap.Modal.getOrCreateInstance(document.getElementById('gitRepoExportModal')).show(); }

        // ── actions ──
        const post = (u, body) => fetch(u, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': props.csrfToken }, body: JSON.stringify(body || {}) });
        async function refreshDetails(urls, onlyMissing = false) {
            const r = await post('/rule/github/refresh_repo_meta', { urls: urls || [], only_missing: onlyMissing });
            const d = await r.json().catch(() => ({}));
            create_message(d.message || 'Could not start it.', d.toast_class || (r.ok ? 'success-subtle' : 'danger-subtle'));
        }
        async function resync() {
            const r = await post('/rule/github/resync_repos');
            const d = await r.json().catch(() => ({}));
            create_message(d.message || 'Resync failed.', d.toast_class || 'danger-subtle');
            if (r.ok) fetchPage(page.value);
        }
        async function computeQuality() {
            const r = await post('/rule/github/compute_repo_quality');
            const d = await r.json().catch(() => ({}));
            create_message(d.message || 'Could not start it.', d.toast_class || 'danger-subtle');
        }
        async function backfill() {
            const r = await post('/rule/github/backfill_branches');
            const d = await r.json().catch(() => ({}));
            create_message(d.message || 'Could not start it.', d.toast_class || 'danger-subtle');
        }
        async function checkUpdates(r) {
            const label = r.branch ? `${r.url} (branch: ${r.branch})` : r.url;
            if (!(await window.rzConfirm(`Check for updates for: ${label}?`))) return;
            r.isUpdating = true;
            try {
                const res = await post('/rule/check_updates_by_url', { url: [{ url: r.url, branch: r.branch || null }] });
                const d = await res.json().catch(() => ({}));
                if (res.status === 201) { location.href = '/rule/update_loading/' + d.session_uuid; return; }
                create_message(d.message || 'Error starting the update check', 'danger-subtle');
            } catch { create_message('Error starting the update check', 'danger-subtle'); }
            r.isUpdating = false;
        }
        async function setBadge(r, value) {
            const res = await post('/rule/github_repo/circl_badge', { url: r.url, value });
            const d = await res.json().catch(() => ({}));
            if (!res.ok || !d.success) { create_message(d.message || 'Could not change the badge', 'danger-subtle'); return; }
            items.value.forEach(x => { if (x.url === r.url) { x.circl = d.circl; x.circl_badge = d.circl_badge; } });
            create_message(org.label + (d.circl ? ' badge shown' : ' badge hidden'), 'success-subtle');
        }
        async function removeRepo(r) {
            if (!(await window.rzConfirm(`Delete every rule imported from ${r.url}? This cannot be undone.`))) return;
            try {
                const res = await fetch('/rule/delete_all_rule_github?url=' + encodeURIComponent(r.url));
                const d = await res.json().catch(() => ({}));
                if (d.status === 'job_queued') create_message(`${d.message} — follow it on the Jobs page.`, 'info-subtle');
                else create_message(d.message || 'Done.', res.ok ? 'success-subtle' : 'danger-subtle');
                if (res.ok) setTimeout(() => fetchPage(page.value), 1500);
            } catch { create_message('Network error — could not reach the server.', 'danger-subtle'); }
        }
        const report = r => openIssueReport('/rule/github/issue_report?url=' + encodeURIComponent(r.url));

        // ── edit the host details by hand (admins) ──
        const FIELDS = ['is_private', 'description', 'homepage', 'language', 'topics', 'default_branch', 'archived', 'stars', 'forks', 'avatar'];
        const ed = reactive({ repo: null, form: {}, auto: {}, file: null, preview: null, removeAvatar: false, saving: false });
        function openEdit(r) {
            ed.repo = r; ed.file = null; ed.preview = r.avatar_url; ed.removeAvatar = false;
            ed.form = { is_private: !!r.is_private, description: r.description || '', homepage: r.homepage || '', language: r.language || '',
                topics: (r.topics || []).join(', '), default_branch: r.default_branch || '', archived: !!r.archived,
                stars: r.stars ?? '', forks: r.forks ?? '' };
            ed.auto = Object.fromEntries(FIELDS.map(k => [k, !(r.meta_manual || []).includes(k === 'is_private' ? 'private' : k)]));
            bootstrap.Modal.getOrCreateInstance(document.getElementById('gitRepoEditModal')).show();
        }
        function touch(k) { ed.auto[k] = false; }
        function pickFile(e) {
            const f = e.target.files[0]; if (!f) return;
            ed.file = f; ed.removeAvatar = false; ed.auto.avatar = false; ed.preview = URL.createObjectURL(f);
        }
        function dropAvatar() { ed.file = null; ed.preview = null; ed.removeAvatar = true; ed.auto.avatar = false; }
        // one click: private <-> public (admins), set by hand so a fetch keeps it
        async function setPrivate(r, value) {
            const fd = new FormData();
            fd.append('url', r.url); fd.append('values', JSON.stringify({ is_private: value })); fd.append('automatic', '[]');
            const res = await fetch('/rule/github/repo_meta/edit', { method: 'POST', headers: { 'X-CSRFToken': props.csrfToken }, body: fd });
            const d = await res.json().catch(() => ({}));
            create_message(res.ok ? (value ? 'Now private — only admins and git managers see it.' : 'Now public.') : (d.message || 'Could not change it.'),
                res.ok ? 'success-subtle' : 'danger-subtle');
            if (res.ok) items.value.forEach(x => { if (x.url === r.url) Object.assign(x, d.repo, { avatar_url: x.avatar_url }); });
        }
        async function saveEdit() {
            const r = ed.repo; if (!r) return;
            const fd = new FormData();
            fd.append('url', r.url);
            const values = {}, automatic = [];
            FIELDS.filter(k => k !== 'avatar').forEach(k => { if (ed.auto[k]) automatic.push(k); else values[k] = ed.form[k]; });
            if (ed.auto.avatar) automatic.push('avatar');
            else if (ed.file) fd.append('avatar', ed.file);
            else if (ed.removeAvatar) fd.append('remove_avatar', '1');
            fd.append('values', JSON.stringify(values)); fd.append('automatic', JSON.stringify(automatic));
            ed.saving = true;
            try {
                const res = await fetch('/rule/github/repo_meta/edit', { method: 'POST', headers: { 'X-CSRFToken': props.csrfToken }, body: fd });
                const d = await res.json().catch(() => ({}));
                create_message(d.message || 'Could not save.', d.toast_class || (res.ok ? 'success-subtle' : 'danger-subtle'));
                if (res.ok) {
                    const bust = d.repo.avatar_url ? d.repo.avatar_url + '?t=' + Date.now() : null;
                    items.value.forEach(x => { if (x.url === r.url) Object.assign(x, d.repo, { avatar_url: bust }); });
                    bootstrap.Modal.getInstance(document.getElementById('gitRepoEditModal'))?.hide();
                    if (automatic.length) refreshDetails([r.url]);   // hand those back to the host now
                }
            } finally { ed.saving = false; }
        }

        // ── favourites (panel above the list) ──
        const favs = ref([]);
        const favSet = computed(() => new Set(favs.value.map(x => x.url)));
        async function loadFavs() {
            try { const r = await fetch('/rule/github/favorites'); favs.value = r.ok ? await r.json() : []; } catch { favs.value = []; }
        }
        async function toggleFav(r) {
            const res = await post('/rule/github/favorite', { url: r.url });
            const d = await res.json().catch(() => ({}));
            create_message(d.message || 'Could not change it.', d.toast_class || (res.ok ? 'success-subtle' : 'danger-subtle'));
            if (res.ok) { await loadFavs(); if (f.fav) fetchPage(page.value); }
        }

        // ── alert on a repository (alerts watch rules whose source contains owner/name) ──
        function alertUrl(r) {
            const { owner, name } = repoName(r);
            const p = new URLSearchParams({ github_repos: (owner ? owner + '/' : '') + name, name: ('New rules from ' + (owner ? owner + '/' : '') + name).slice(0, 120) });
            return '/alert/new?' + p;
        }

        const org = reactive({ label: 'Organisation', logoUrl: '' });
        onMounted(() => { loadFavs(); loadOrgBadge().then(o => Object.assign(org, o)); loadOptions(); fetchPage(1); });

        return {
            items, loading, loaded, page, totalPages, total, view, search, f, sort, sortLabel, opts, loadAuthors,
            QUALITY, SORTS, PER_PAGE, perPage, moreOptions, moreValue, setMore, chips, removeChip, clearFilters, fetchPage,
            rowKey, repoName, providerIcon, providerLabel, treeUrl, detailUrl, sortedFormats, compact, relDate, qualityBand,
            isSelected, toggle, selectedCount, pageAllSelected, togglePage, clearSelection, allMode, exportPayload, openExport,
            refreshDetails, resync, backfill, computeQuality, ed, openEdit, setPrivate, touch, favs, favSet, toggleFav, alertUrl, pickFile, dropAvatar, saveEdit, checkUpdates, setBadge, removeRepo, report, org,
        };
    },
    template: `
<div class="grl">
    <issue-report></issue-report>

    <!-- search + view + tools -->
    <div class="grl-toolbar">
        <div class="grl-seg" role="group" aria-label="Which repositories">
            <button type="button" :class="{ on: !f.fav }" @click="f.fav = false"><i class="fa-solid fa-globe"></i>All</button>
            <button type="button" :class="{ on: f.fav }" @click="f.fav = true"><i class="fa-solid fa-star"></i>Favourites<span v-if="favs.length" class="grl-seg-n">{{ favs.length }}</span></button>
        </div>
        <div class="grl-search">
            <i class="fas fa-search"></i>
            <input v-model="search" type="text" placeholder="Search a repository, an owner or a description…" aria-label="Search Git sources" />
            <button v-if="search" type="button" @click="search = ''" aria-label="Clear the search"><i class="fas fa-xmark"></i></button>
        </div>
        <div class="grl-view" role="group" aria-label="View">
            <button type="button" :class="{ 'is-on': view === 'card' }" @click="view = 'card'" title="Cards"><i class="fas fa-rectangle-list"></i></button>
            <button type="button" :class="{ 'is-on': view === 'table' }" @click="view = 'table'" title="Table"><i class="fas fa-table-cells-large"></i></button>
        </div>
        <div v-if="canManage" class="dropdown">
            <button class="grl-tools" type="button" data-bs-toggle="dropdown" aria-expanded="false" title="Maintenance"><i class="fas fa-screwdriver-wrench"></i></button>
            <ul class="dropdown-menu dropdown-menu-end grl-menu">
                <li class="grl-menu-head">Details from the hosts</li>
                <li><button class="dropdown-item" @click="refreshDetails(null, true)"><i class="fas fa-id-card"></i>Fetch the missing or failed details</button></li>
                <li><button class="dropdown-item" @click="refreshDetails(null)"><i class="fas fa-arrows-rotate"></i>Refresh every repository's details</button></li>
                <li><hr class="dropdown-divider"></li>
                <li class="grl-menu-head">Registry</li>
                <li><button class="dropdown-item" @click="resync"><i class="fas fa-rotate"></i>Resync the counts from the rules</button></li>
                <li><button class="dropdown-item" @click="computeQuality"><i class="fas fa-ranking-star"></i>Compute the quality scores</button></li>
                <li><button class="dropdown-item" @click="backfill"><i class="fas fa-code-branch"></i>Backfill rule branches</button></li>
            </ul>
        </div>
    </div>

    <div v-if="chips.length" class="lt-chips grl-chips">
        <span v-for="c in chips" :key="c.key" class="lt-chip"><span class="lt-chip-key">{{ c.label }}:</span>{{ c.value }}
            <button type="button" @click="removeChip(c.key)" :aria-label="'Remove ' + c.label"><i class="fas fa-xmark"></i></button></span>
        <button type="button" class="lt-chips-clear" @click="clearFilters"><i class="fas fa-xmark me-1"></i>Clear filters</button>
    </div>

    <!-- count + filter menus -->
    <div class="grl-head" :class="{ 'is-table': view === 'table' }">
        <label v-if="canManage" class="grl-check grl-check--page" title="Select the page"><input type="checkbox" :checked="pageAllSelected" @change="togglePage" /></label>
        <span v-if="!loaded" class="grl-count">Loading…</span>
        <span v-else class="grl-count"><b>{{ total.toLocaleString() }}</b> repositor{{ total === 1 ? 'y' : 'ies' }}</span>
        <div class="lt-menus">
            <button type="button" class="grl-org-btn" :class="{ 'is-on': f.circl }" @click="setMore(f.circl ? '' : 'circl')" :aria-pressed="f.circl" :title="'Only ' + org.label + ' repositories'">
                <img v-if="org.logoUrl" :src="org.logoUrl" alt="" />{{ org.label }}</button>
            <filter-menu label="Format" v-model="f.format" :options="opts.formats" searchable placeholder="Filter formats" align="start"></filter-menu>
            <filter-menu label="Host" v-model="f.provider" :options="opts.providers"></filter-menu>
            <filter-menu label="Owner" v-model="f.author" :load="loadAuthors" placeholder="Filter owners"></filter-menu>
            <filter-menu label="License" v-model="f.license" :options="opts.licenses" searchable placeholder="Filter licenses"></filter-menu>
            <filter-menu label="Quality" v-model="f.quality" :options="QUALITY"></filter-menu>
            <filter-menu label="Only" :model-value="moreValue" @update:model-value="setMore" :options="moreOptions" title="Show only"></filter-menu>
            <filter-menu :label="perPage + ' / page'" title="Per page" :model-value="perPage" @update:model-value="v => perPage = v || '24'" :options="PER_PAGE"></filter-menu>
            <filter-menu :label="'Sort: ' + sortLabel" title="Sort by" :model-value="sort" @update:model-value="v => sort = v || 'rule_count:desc'" :options="SORTS"></filter-menu>
        </div>
    </div>

    <div v-if="canManage && (allMode || (pageAllSelected && total > items.length && !allMode))" class="grl-allbar">
        <template v-if="!allMode">The {{ items.length }} repositories of this page are selected.
            <button type="button" @click="allMode = true">Select all {{ total.toLocaleString() }}</button></template>
        <template v-else>All {{ selectedCount.toLocaleString() }} repositories are selected. <button type="button" @click="clearSelection">Clear</button></template>
    </div>

    <!-- skeleton -->
    <div v-if="!loaded && view === 'card'" class="grl-cards" aria-busy="true" aria-label="Loading">
        <div v-for="i in 16" :key="i" class="grc grc--sk">
            <div class="grc-rail"><span class="sk sk-pic"></span><span class="sk sk-s"></span><span class="sk sk-q"></span><span class="sk sk-n"></span></div>
            <div class="grc-body"><div class="sk sk-t"></div><div class="sk sk-s"></div><div class="sk"></div><div class="sk sk-m"></div>
                <div class="sk sk-block"></div><div class="sk sk-block sk-block--half"></div></div>
        </div>
    </div>
    <div v-else-if="!loaded" class="grl-table-wrap" aria-busy="true" aria-label="Loading">
        <table class="grl-table grl-table--sk">
            <thead><tr><th v-if="canManage" class="w-check"></th><th>Repository</th><th>Host</th><th>Description</th><th>Formats</th>
                <th class="num">Rules</th><th class="num">CVE</th><th class="num">Stars</th><th>Quality</th><th>Pushed</th><th>Imported</th><th>Updated</th><th class="w-act"></th></tr></thead>
            <tbody><tr v-for="i in 20" :key="i">
                <td v-if="canManage" class="w-check"><span class="sk sk-box"></span></td>
                <td><div class="grt-repo"><span class="sk sk-av"></span><span class="sk sk-w"></span></div></td>
                <td><span class="sk sk-xs"></span></td><td><span class="sk sk-wide"></span></td><td><span class="sk sk-chip"></span></td>
                <td v-for="c in 7" :key="c"><span class="sk sk-xs"></span></td><td class="w-act"><span class="sk sk-box"></span></td>
            </tr></tbody>
        </table>
    </div>

    <div v-else-if="!items.length" class="grl-empty">
        <i class="fas fa-code-branch"></i>
        <p v-if="f.fav && !favs.length">No favourite yet — star a repository (☆ on its card) to find it here.</p>
        <p v-else>No repository matches.</p>
        <button v-if="chips.length" type="button" class="grl-btn" @click="clearFilters">Clear the filters</button>
    </div>

    <!-- ══ cards ══ -->
    <div v-else-if="view === 'card'" class="grl-cards" :class="{ 'is-loading': loading }">
        <article v-for="r in items" :key="rowKey(r)" class="grc" :class="{ 'is-selected': isSelected(r), 'is-archived': r.archived, 'is-selectable': canManage }" @click="canManage && toggle(r)">
            <aside class="grc-rail">
                <span class="grc-avatar" :class="{ 'is-empty': !r.avatar_url }">
                    <img v-if="r.avatar_url" :src="r.avatar_url" alt="" loading="lazy" />
                    <i v-else :class="providerIcon(r)"></i>
                </span>
                <span class="grc-host"><i :class="providerIcon(r)"></i>{{ providerLabel(r) }}</span>
                <span v-if="r.circl" class="grc-org" :title="org.label + ' repository'"><img v-if="org.logoUrl" :src="org.logoUrl" alt="" />{{ org.label }}</span>
                <div class="grc-quality" :class="r.quality_score != null ? 'grc-quality--' + qualityBand(r.quality_score) : 'is-none'"
                     :title="r.quality_score != null ? 'Quality of the source as computed by Rulezet: the quality of its rules, failed imports, valid and licensed rules, last sync, conflicts' : 'Not scored yet'">
                    <span class="grc-quality-label">Quality</span>
                    <template v-if="r.quality_score != null"><b>{{ Math.round(r.quality_score) }}</b><small>/100</small>
                        <span class="grc-quality-bar"><i :style="{ width: Math.round(r.quality_score) + '%' }"></i></span></template>
                    <em v-else>not scored</em>
                </div>
                <div class="grc-key">
                    <b>{{ (r.rule_count || 0).toLocaleString() }}</b><span>rule{{ r.rule_count === 1 ? '' : 's' }}</span>
                </div>
                <div class="grc-pop">
                    <span v-if="r.stars != null" title="Stars"><i class="fa-regular fa-star"></i>{{ compact(r.stars) }}</span>
                    <span v-if="r.forks != null" title="Forks"><i class="fas fa-code-fork"></i>{{ compact(r.forks) }}</span>
                </div>
            </aside>
            <div class="grc-body">
                <div class="grc-actions" @click.stop>
                    <label v-if="canManage" class="grc-sq grc-sel" :class="{ 'is-on': isSelected(r) }" title="Select"><input type="checkbox" :checked="isSelected(r)" @change="toggle(r)" /><i class="fas fa-check"></i></label>
                    <button type="button" class="grc-sq grc-fav" :class="{ 'is-on': favSet.has(r.url) }" @click="toggleFav(r)"
                            :title="favSet.has(r.url) ? 'Remove from your favourites' : 'Add to your favourites'"><i :class="favSet.has(r.url) ? 'fas fa-star' : 'fa-regular fa-star'"></i></button>
                    <copy-button class="grc-sq" :text="r.url" title="Copy the repository link" said="Repository link copied."></copy-button>
                    <button v-if="isAdmin" type="button" class="grc-sq" @click="openEdit(r)" title="Edit the details (admins)"><i class="fas fa-pen"></i></button>
                    <a class="grc-sq" :href="treeUrl(r)" target="_blank" rel="noopener" :title="'Open on ' + providerLabel(r)"><i class="fas fa-arrow-up-right-from-square"></i></a>
                    <div class="dropdown">
                        <button class="grc-sq" type="button" data-bs-toggle="dropdown" aria-expanded="false" title="More"><i class="fas fa-ellipsis-vertical"></i></button>
                        <ul class="dropdown-menu dropdown-menu-end grl-menu">
                            <li><a class="dropdown-item" :href="detailUrl(r)"><i class="fas fa-circle-info"></i>Repository page</a></li>
                                <li><a class="dropdown-item" :href="alertUrl(r)"><i class="fas fa-bell"></i>Create an alert on its rules</a></li>
                                <li><button class="dropdown-item" @click="toggleFav(r)"><i :class="favSet.has(r.url) ? 'fas fa-star' : 'fa-regular fa-star'"></i>{{ favSet.has(r.url) ? 'Remove from favourites' : 'Add to favourites' }}</button></li>
                            <template v-if="canManage">
                                <li><hr class="dropdown-divider"></li>
                                <li><button class="dropdown-item" :disabled="r.isUpdating" @click="checkUpdates(r)"><i class="fas fa-rotate" :class="{ 'fa-spin': r.isUpdating }"></i>Check for updates</button></li>
                                <li><button class="dropdown-item" @click="refreshDetails([r.url])"><i class="fas fa-id-card"></i>Refresh its details</button></li>
                                <li v-if="isAdmin"><button class="dropdown-item" @click="openEdit(r)"><i class="fas fa-pen"></i>Edit its details</button></li>
                                <li v-if="isAdmin"><button class="dropdown-item" @click="setPrivate(r, !r.is_private)"><i :class="r.is_private ? 'fas fa-lock-open' : 'fas fa-lock'"></i>{{ r.is_private ? 'Make it public' : 'Make it private' }}</button></li>
                                <li><button class="dropdown-item" @click="report(r)"><i class="fas fa-bug"></i>Import report</button></li>
                                <li><hr class="dropdown-divider"></li>
                                <li class="grl-menu-head">{{ org.label }} badge</li>
                                <li><button class="dropdown-item" :class="{ active: r.circl_badge === true }" @click="setBadge(r, true)"><i class="fas fa-check"></i>Always</button></li>
                                <li><button class="dropdown-item" :class="{ active: r.circl_badge === false }" @click="setBadge(r, false)"><i class="fas fa-ban"></i>Never</button></li>
                                <li><button class="dropdown-item" :class="{ active: r.circl_badge === null }" @click="setBadge(r, null)"><i class="fas fa-wand-magic-sparkles"></i>Automatic</button></li>
                                <li><hr class="dropdown-divider"></li>
                                <li><button class="dropdown-item text-danger" @click="removeRepo(r)"><i class="fas fa-trash"></i>Delete its rules</button></li>
                            </template>
                        </ul>
                    </div>
                </div>
                <h3 class="grc-title">
                    <span v-if="repoName(r).owner" class="grc-owner">{{ repoName(r).owner }}/</span><a :href="detailUrl(r)" @click.stop>{{ repoName(r).name }}</a>
                </h3>
                <div class="grc-sub">
                    <span v-if="r.branch" class="grc-branch" title="Branch"><i class="fas fa-code-branch"></i>{{ r.branch }}</span>
                    <span v-if="r.is_private" class="grc-flag grc-flag--private" :title="r.meta_error ? 'Hidden from users: ' + r.meta_error : 'Hidden from users (set by an admin)'"><i class="fas fa-lock"></i>Private</span>
                    <span v-if="r.archived" class="grc-flag">Archived</span>
                    <span v-if="r.language"><i class="fas fa-code"></i>{{ r.language }}</span>
                    <span v-if="r.pushed_at" :title="'Last push ' + r.pushed_at"><i class="fas fa-clock-rotate-left"></i>pushed {{ relDate(r.pushed_at) }}</span>
                </div>
                <p v-if="r.description" class="grc-desc">{{ r.description }}</p>
                <p v-else class="grc-desc grc-desc--none">{{ r.meta_synced_at ? 'No description on ' + providerLabel(r) + '.' : 'Details not fetched yet.' }}</p>
                <span v-if="isAdmin && r.meta_manual && r.meta_manual.length" class="grc-manual" :title="'Set by hand: ' + r.meta_manual.join(', ')"><i class="fas fa-pen"></i>edited by hand</span>
                <div class="grc-blocks">
                    <div v-if="sortedFormats(r).length" class="grc-block grc-block--formats">
                        <span v-for="fm in sortedFormats(r)" :key="fm" class="grc-fmt"><format-chip :format="fm" plain></format-chip><small>{{ r.format_counts[fm] }}</small></span>
                    </div>
                    <div v-if="r.cve_count" class="grc-block grc-block--cve"><b>{{ r.cve_count }}</b></div>
                    <div v-if="r.licenses && r.licenses.length" class="grc-block grc-block--license" :title="r.licenses.join(' · ')"><span>{{ r.licenses.join(' · ') }}</span></div>
                    <div v-if="r.topics && r.topics.length" class="grc-block grc-block--topics">
                        <span v-for="t in r.topics" :key="t" class="grc-topic">{{ t }}</span>
                    </div>
                </div>
                <div class="grc-foot" @click.stop>
                    <span class="grc-when">
                        <span title="Last import"><i class="fas fa-file-import"></i>Imported
                            <a v-if="r.last_import && r.last_import.url_imported" :href="r.last_import.url_imported">{{ r.last_import.date }}</a>
                            <template v-else>{{ r.last_import && r.last_import.date ? r.last_import.date : (r.registered_at || '—') }}</template></span>
                        <span title="Last check for updates"><i class="fas fa-rotate"></i>Updated
                            <a v-if="r.last_update && r.last_update.url_updated" :href="r.last_update.url_updated">{{ r.last_update.date }}</a>
                            <template v-else>{{ r.last_update ? r.last_update.date : 'never' }}</template></span>
                    </span>
                    <a class="grc-view" :href="detailUrl(r)">View details<i class="fas fa-arrow-right"></i></a>
                </div>
            </div>
        </article>
    </div>

    <!-- ══ table ══ -->
    <div v-else class="grl-table-wrap" :class="{ 'is-loading': loading }">
        <table class="grl-table">
            <thead><tr>
                <th v-if="canManage" class="w-check"></th><th>Repository</th><th>Host</th><th>Description</th><th>Formats</th>
                <th class="num">Rules</th><th class="num">CVE</th><th class="num">Stars</th><th>Quality</th><th>Pushed</th><th>Imported</th><th>Updated</th><th class="w-act"></th>
            </tr></thead>
            <tbody>
                <tr v-for="r in items" :key="rowKey(r)" :class="{ 'is-selected': isSelected(r) }">
                    <td v-if="canManage" class="w-check"><input type="checkbox" class="grl-cb" :checked="isSelected(r)" @change="toggle(r)" /></td>
                    <td><div class="grt-repo">
                        <span class="grt-avatar"><img v-if="r.avatar_url" :src="r.avatar_url" alt="" loading="lazy" /><i v-else :class="providerIcon(r)"></i></span>
                        <span class="grt-names"><a :href="detailUrl(r)">{{ repoName(r).name }}<i v-if="r.is_private" class="fas fa-lock grt-lock" title="Private — admins and git managers only"></i></a><small>{{ repoName(r).owner }}<template v-if="r.branch"> · <i class="fas fa-code-branch"></i>{{ r.branch }}</template></small></span>
                        <copy-button class="grc-sq grt-copy" :text="r.url" title="Copy the repository link" said="Repository link copied."></copy-button>
                    </div></td>
                    <td class="grt-host"><i :class="providerIcon(r)"></i>{{ providerLabel(r) }}</td>
                    <td class="grt-desc"><span>{{ r.description || '—' }}</span></td>
                    <td class="grt-fmts"><format-chip v-for="fm in sortedFormats(r)" :key="fm" :format="fm" plain></format-chip><span v-if="!sortedFormats(r).length">—</span></td>
                    <td class="num"><b>{{ (r.rule_count || 0).toLocaleString() }}</b></td>
                    <td class="num">{{ r.cve_count || '—' }}</td>
                    <td class="num">{{ r.stars != null ? compact(r.stars) : '—' }}</td>
                    <td><span v-if="r.quality_score != null" class="grc-q" :class="'grc-q--' + qualityBand(r.quality_score)">{{ Math.round(r.quality_score) }}</span><span v-else>—</span></td>
                    <td class="grt-date">{{ relDate(r.pushed_at) || '—' }}</td>
                    <td class="grt-date"><a v-if="r.last_import && r.last_import.url_imported" :href="r.last_import.url_imported">{{ relDate(r.last_import.date) }}</a><template v-else>{{ relDate(r.registered_at) || '—' }}</template></td>
                    <td class="grt-date"><a v-if="r.last_update && r.last_update.url_updated" :href="r.last_update.url_updated">{{ relDate(r.last_update.date) }}</a><template v-else>never</template></td>
                    <td class="w-act">
                        <div class="dropdown">
                            <button class="grc-sq" type="button" data-bs-toggle="dropdown" aria-expanded="false" title="More"><i class="fas fa-ellipsis-vertical"></i></button>
                            <ul class="dropdown-menu dropdown-menu-end grl-menu">
                                <li><a class="dropdown-item" :href="treeUrl(r)" target="_blank" rel="noopener"><i class="fas fa-arrow-up-right-from-square"></i>Open on {{ providerLabel(r) }}</a></li>
                                <li><a class="dropdown-item" :href="detailUrl(r)"><i class="fas fa-circle-info"></i>Repository page</a></li>
                                <li><a class="dropdown-item" :href="alertUrl(r)"><i class="fas fa-bell"></i>Create an alert on its rules</a></li>
                                <li><button class="dropdown-item" @click="toggleFav(r)"><i :class="favSet.has(r.url) ? 'fas fa-star' : 'fa-regular fa-star'"></i>{{ favSet.has(r.url) ? 'Remove from favourites' : 'Add to favourites' }}</button></li>
                                <template v-if="canManage">
                                    <li><hr class="dropdown-divider"></li>
                                    <li><button class="dropdown-item" :disabled="r.isUpdating" @click="checkUpdates(r)"><i class="fas fa-rotate"></i>Check for updates</button></li>
                                    <li><button class="dropdown-item" @click="refreshDetails([r.url])"><i class="fas fa-id-card"></i>Refresh its details</button></li>
                                <li v-if="isAdmin"><button class="dropdown-item" @click="openEdit(r)"><i class="fas fa-pen"></i>Edit its details</button></li>
                                <li v-if="isAdmin"><button class="dropdown-item" @click="setPrivate(r, !r.is_private)"><i :class="r.is_private ? 'fas fa-lock-open' : 'fas fa-lock'"></i>{{ r.is_private ? 'Make it public' : 'Make it private' }}</button></li>
                                    <li><button class="dropdown-item" @click="report(r)"><i class="fas fa-bug"></i>Import report</button></li>
                                    <li><button class="dropdown-item text-danger" @click="removeRepo(r)"><i class="fas fa-trash"></i>Delete its rules</button></li>
                                </template>
                            </ul>
                        </div>
                    </td>
                </tr>
            </tbody>
        </table>
    </div>

    <pagination-component v-if="loaded && totalPages > 1" :current-page="page" :total-pages="totalPages" @change-page="fetchPage"></pagination-component>

    <!-- selection bar -->
    <div v-if="canManage && selectedCount > 0" class="grl-bar" role="region" aria-label="Selected repositories">
        <span class="grl-bar-count"><b>{{ selectedCount.toLocaleString() }}</b> selected</span>
        <button type="button" class="grl-bar-btn grl-bar-btn--main" @click="openExport"><i class="fas fa-file-export"></i>Export rules</button>
        <button v-if="canManage && !allMode" type="button" class="grl-bar-btn" @click="refreshDetails(exportPayload.selected_ids.map(x => x.url))"><i class="fas fa-id-card"></i>Refresh details</button>
        <button type="button" class="grl-bar-clear" @click="clearSelection"><i class="fas fa-xmark"></i>Clear</button>
    </div>

    <div v-if="isAdmin" class="modal fade grl-edit" id="gitRepoEditModal" tabindex="-1" aria-labelledby="gitRepoEditTitle" aria-hidden="true">
      <div class="modal-dialog modal-lg modal-dialog-scrollable"><div class="modal-content">
        <div class="modal-header">
            <h5 class="modal-title" id="gitRepoEditTitle"><i class="fas fa-pen me-2"></i>Details of {{ ed.repo ? repoName(ed.repo).name : '' }}</h5>
            <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
        </div>
        <div class="modal-body" v-if="ed.repo">
            <p class="grl-edit-intro">What you change here is kept: a fetch from the host leaves it alone. Tick <b>From the host</b> to hand a field back.</p>
            <div class="grl-edit-private">
                <label class="form-check m-0"><input class="form-check-input" type="checkbox" v-model="ed.form.is_private" @change="touch('is_private')" />
                    <span class="form-check-label"><i class="fas fa-lock me-1"></i><b>Private</b> — only admins and git managers see this source</span></label>
                <label class="grl-edit-auto"><input type="checkbox" v-model="ed.auto.is_private" />Automatic</label>
            </div>
            <p class="grl-edit-hint" v-if="ed.repo.meta_error"><i class="fas fa-circle-exclamation me-1"></i>Last fetch: {{ ed.repo.meta_error }}</p>
            <div class="grl-edit-row grl-edit-row--avatar">
                <span class="grl-edit-pic"><img v-if="ed.preview" :src="ed.preview" alt="" /><i v-else :class="providerIcon(ed.repo)"></i></span>
                <div class="grl-edit-field">
                    <div class="grl-edit-label">Picture <label class="grl-edit-auto"><input type="checkbox" v-model="ed.auto.avatar" />From the host</label></div>
                    <div class="d-flex gap-2 flex-wrap">
                        <label class="grl-btn grl-btn--sm"><i class="fas fa-upload me-1"></i>Upload an image<input type="file" accept="image/*" hidden @change="pickFile" /></label>
                        <button v-if="ed.preview" type="button" class="grl-btn grl-btn--sm grl-btn--ghost" @click="dropAvatar">Remove</button>
                    </div>
                    <small class="text-muted">PNG, JPEG, WebP or GIF, 2 MB at most — shown as a 128px square.</small>
                </div>
            </div>
            <div class="grl-edit-field">
                <div class="grl-edit-label">Description <label class="grl-edit-auto"><input type="checkbox" v-model="ed.auto.description" />From the host</label></div>
                <textarea class="form-control" rows="3" maxlength="5000" v-model="ed.form.description" @input="touch('description')"></textarea>
            </div>
            <div class="grl-edit-field">
                <div class="grl-edit-label">Topics <label class="grl-edit-auto"><input type="checkbox" v-model="ed.auto.topics" />From the host</label></div>
                <input class="form-control" v-model="ed.form.topics" @input="touch('topics')" placeholder="yara, malware, threat-hunting" />
                <small class="text-muted">Separated by commas, 30 at most.</small>
            </div>
            <div class="grl-edit-grid">
                <div class="grl-edit-field"><div class="grl-edit-label">Website <label class="grl-edit-auto"><input type="checkbox" v-model="ed.auto.homepage" />From the host</label></div>
                    <input class="form-control" type="url" v-model="ed.form.homepage" @input="touch('homepage')" placeholder="https://…" /></div>
                <div class="grl-edit-field"><div class="grl-edit-label">Language <label class="grl-edit-auto"><input type="checkbox" v-model="ed.auto.language" />From the host</label></div>
                    <input class="form-control" v-model="ed.form.language" @input="touch('language')" /></div>
                <div class="grl-edit-field"><div class="grl-edit-label">Default branch <label class="grl-edit-auto"><input type="checkbox" v-model="ed.auto.default_branch" />From the host</label></div>
                    <input class="form-control" v-model="ed.form.default_branch" @input="touch('default_branch')" /></div>
                <div class="grl-edit-field"><div class="grl-edit-label">Stars <label class="grl-edit-auto"><input type="checkbox" v-model="ed.auto.stars" />From the host</label></div>
                    <input class="form-control" type="number" min="0" v-model="ed.form.stars" @input="touch('stars')" /></div>
                <div class="grl-edit-field"><div class="grl-edit-label">Forks <label class="grl-edit-auto"><input type="checkbox" v-model="ed.auto.forks" />From the host</label></div>
                    <input class="form-control" type="number" min="0" v-model="ed.form.forks" @input="touch('forks')" /></div>
                <div class="grl-edit-field"><div class="grl-edit-label">Archived <label class="grl-edit-auto"><input type="checkbox" v-model="ed.auto.archived" />From the host</label></div>
                    <label class="form-check mt-1"><input class="form-check-input" type="checkbox" v-model="ed.form.archived" @change="touch('archived')" /> <span class="form-check-label">No longer maintained</span></label></div>
            </div>
        </div>
        <div class="modal-footer">
            <button type="button" class="grl-btn grl-btn--ghost" data-bs-dismiss="modal">Cancel</button>
            <button type="button" class="grl-btn grl-btn--main" :disabled="ed.saving" @click="saveEdit"><i class="fas fa-check me-1"></i>Save</button>
        </div>
      </div></div>
    </div>

    <github-action-modal v-if="canManage" modal-id="gitRepoExportModal" title="Export the rules of these repositories" icon="fa-file-export"
        variant="primary" confirm-text="Start export" :selected-count="selectedCount" action-type="export"
        :payload="exportPayload" endpoint="/rule/bulk_action_github" :csrf-token="csrfToken" @success="clearSelection">
    </github-action-modal>
</div>`,
};
