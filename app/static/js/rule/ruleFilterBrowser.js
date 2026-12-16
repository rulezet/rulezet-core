/**
 * ruleFilterBrowser.js — every filter of the rules list in one floating panel, as a column
 * browser (the principle of MISP 3's index filter bar, as in Flowintel's tag filter):
 *
 *   filters │ groups (tag namespace, ATT&CK tactic, source host, platform…) │ values
 *
 * side by side, a search box and a breadcrumb on top, the selection in a tray at the bottom.
 * Picks are kept in the panel and applied once, when it closes (Escape, a click outside,
 * Apply): one reload of the list instead of one per click.
 *
 *   <rule-filter-browser ref="browser" :kinds="kinds" :model-value="value"
 *        :filter-context="facetContextParams" :user-id="numericUserId" :source-rules="source"
 *        @apply="onBrowserApply" />
 *   this.$refs.browser.open(anchorEl, 'tags')
 *
 * Props:
 *   (a kind may carry `endpoint`: its list from another URL than the rules' — the bundle list)
 *   kinds        [{ key, group, label, icon, type }] the filters offered, in order.
 *                type: 'list' (multi), 'single' (one value), 'range' (quality), 'person'
 *                (author / editor + names). Static values: kind.values [{ value, label, icon, color }].
 *   modelValue   { <key>: [values] | 'value' | [min, max] | { mode, values } } — the applied filters
 *   filterContext query string of the other active filters: keeps the counts in step
 *   tagsOnly     a tag picker (components/TagField.js): one kind, 'tags'; the first column lists where tags come
 *                from (taxonomies, galaxies, manual, imported) instead of the filters
 *   only         a picker for one other filter (platforms, malware: classification-picker.js): no filters column,
 *                its groups first
 * Emits:
 *   apply(value) the new value, only when something changed
 *
 * Data: each filter's list is fetched the first time its column opens, and kept while the
 * other filters (filterContext) stay the same. Tags load a namespace at a time and search
 * on the server, like multiTagFIlter.js.
 *
 * Keyboard (the focus stays in the search box): ↑ ↓ move, → / Enter open a filter or a
 * group, ← back a column, Enter picks a value, Backspace in an empty search goes back,
 * Escape applies and closes.
 */
import { rankMatches } from '/static/js/components/combobox-keys.js'
import { MASCOT_ENABLED } from '/static/js/components/mascot.js'
import { TACTIC_COLORS, TACTIC_ORDER } from '/static/js/attack/multiAttackFilter.js'
import { getTextColor, mapIcon } from '/static/js/tags/utils/galaxie.js'

const SHOW = 200          // rows drawn per column, the rest says "N more — type to narrow"
const PER_KIND = 6        // search from the first column: matches shown per filter (the filter opens on the rest)
const TAG_PAGE = 60

const titleCase = (s) => String(s || '').replace(/-/g, ' ').replace(/\b\w/g, c => c.toUpperCase())

// [group label, icon, colour] of a source
function sourceHost(name) {
    const n = String(name).toUpperCase()
    if (n.includes('GITHUB')) return ['GitHub', 'fa-brands fa-github', '#24292f']
    if (n.includes('GITLAB')) return ['GitLab', 'fa-brands fa-gitlab', '#FC6D26']
    if (n.includes('BITBUCKET')) return ['Bitbucket', 'fa-brands fa-bitbucket', '#0052CC']
    if (n.includes('CODEBERG') || n.includes('GITEA') || n.includes('FORGEJO')) return ['Gitea / Codeberg', 'fa-solid fa-mug-hot', '#609926']
    return ['Imports & files', 'fa-solid fa-file-import', '#6c757d']
}
const LICENSE_COLORS = { MIT: '#198754', APACHE: '#0aa2c0', GPL: '#dc3545', BSD: '#6f42c1', 'Detection Rule License': '#0d6efd', 'Creative Commons': '#fd7e14', Other: '#6c757d' }
const shortSource = (name) => { const m = String(name).match(/^https?:\/\/[^/]+\/(.+?)\/?$/); return m ? m[1].replace(/\.git$/, '') : name }

function licenseFamily(name) {
    const n = String(name).toUpperCase()
    for (const f of ['MIT', 'APACHE', 'GPL', 'BSD', 'DRL', 'CC']) if (n.includes(f)) return f === 'DRL' ? 'Detection Rule License' : f === 'CC' ? 'Creative Commons' : f
    if (n.includes('DETECTION RULE LICENSE')) return 'Detection Rule License'
    return 'Other'
}

// group a flat list: groupOf(item) → [label, icon]
function groupBy(values, groupOf) {
    const map = new Map()
    for (const v of values) {
        const [label, icon, color] = groupOf(v)
        if (!map.has(label)) map.set(label, { id: label, label, icon, color, count: 0, values: [] })
        const g = map.get(label)
        g.values.push(v)
        g.count += v.count || 0
    }
    return [...map.values()].sort((a, b) => b.count - a.count)
}

// ── one loader per filter: (ctx) → { groups?: [{ id, label, icon, count, values }], values? } ──
async function getJson(url) {
    const res = await fetch(url)
    if (!res.ok) throw new Error('HTTP ' + res.status)
    return res.json()
}
function withCtx(endpoint, ctx) { return endpoint + (ctx ? (endpoint.includes('?') ? '&' : '?') + ctx : '') }

// one icon per ATT&CK tactic: what the attacker does at that step
const TACTIC_ICONS = {
    'reconnaissance': 'fa-solid fa-binoculars', 'resource-development': 'fa-solid fa-toolbox', 'initial-access': 'fa-solid fa-door-open',
    'execution': 'fa-solid fa-terminal', 'persistence': 'fa-solid fa-anchor', 'privilege-escalation': 'fa-solid fa-arrow-up-right-dots',
    'defense-evasion': 'fa-solid fa-user-secret', 'credential-access': 'fa-solid fa-key', 'discovery': 'fa-solid fa-magnifying-glass',
    'lateral-movement': 'fa-solid fa-arrows-left-right', 'collection': 'fa-solid fa-box-archive', 'command-and-control': 'fa-solid fa-tower-broadcast',
    'exfiltration': 'fa-solid fa-file-export', 'impact': 'fa-solid fa-burst', 'unknown': 'fa-solid fa-circle-question',
}
const LOADERS = {
    async sources(ctx) {
        const data = await getJson(withCtx('/rule/get_rules_sources_usage', ctx))
        const values = (Array.isArray(data) ? data : data.sources || []).map(s => { const [, icon, color] = sourceHost(s.name); return { value: s.name, label: shortSource(s.name), title: s.name, count: s.count, icon, color } })
        return { groups: groupBy(values, v => sourceHost(v.value)), values }
    },
    async branches(ctx) {
        const data = await getJson(withCtx('/rule/get_rules_branches_usage', ctx))
        return { values: (Array.isArray(data) ? data : data.branches || []).map(b => ({ value: b.name, label: b.name, count: b.count, icon: 'fa-solid fa-code-branch', color: '#6c757d' })) }
    },
    async vulnerabilities(ctx, kind) {
        const data = await getJson(withCtx((kind && kind.endpoint) || '/rule/get_all_rules_vulnerabilities_usage', ctx))
        const values = (data.vulnerabilities || []).map(v => /^GHSA/i.test(v.name)
            ? { value: v.name, label: v.name, count: v.usage_count ?? v.count, icon: 'fa-brands fa-github', color: '#24292f' }
            : { value: v.name, label: v.name, count: v.usage_count ?? v.count, icon: 'fa-solid fa-shield-virus', color: '#dc3545' })
        // one group per kind of id: CVE, GHSA, … then "Other" (no prefix) last; inside, most used first
        const groups = groupBy(values, v => {
            const p = v.value.split('-')
            return p.length > 1 && /^[A-Za-z]+$/.test(p[0]) ? [p[0].toUpperCase(), v.icon, v.color] : ['Other', 'fa-solid fa-circle-question', '#6c757d']
        })
        groups.sort((x, y) => (x.label === 'Other') - (y.label === 'Other') || y.count - x.count)
        return { groups, values }
    },
    async attacks(ctx, kind) {
        const data = await getJson(withCtx((kind && kind.endpoint) || '/attack/techniques/usage', ctx))
        const values = (data.techniques || []).map(t => ({ value: t.id, label: t.id + ' · ' + t.name, count: t.count, icon: 'fa-solid fa-crosshairs',
            color: TACTIC_COLORS[(t.tactic_keys || [])[0]] || '#374151', tactics: t.tactic_keys || [] }))
        const groups = []
        for (const key of [...TACTIC_ORDER, 'unknown']) {
            const vs = values.filter(v => (v.tactics.length ? v.tactics : ['unknown']).includes(key))
            if (vs.length) groups.push({ id: key, label: key === 'unknown' ? 'Unknown tactic' : titleCase(key), icon: TACTIC_ICONS[key] || TACTIC_ICONS.unknown, color: TACTIC_COLORS[key] || '#374151', count: vs.reduce((n, v) => n + (v.count || 0), 0), values: vs })
        }
        return { groups, values }
    },
    async licenses(ctx) {
        const data = await getJson(withCtx('/rule/get_rules_licenses_usage', ctx))
        const values = (Array.isArray(data) ? data : data.licenses || []).map(l => ({ value: l.name, label: l.name, count: l.count, icon: 'fa-solid fa-scale-balanced', color: LICENSE_COLORS[licenseFamily(l.name)] }))
        return { groups: groupBy(values, v => [licenseFamily(v.value), 'fa-solid fa-scale-balanced', v.color]), values }
    },
    platforms: (ctx) => detailed('/rule/get_rules_platforms_usage', ctx, 'fa-solid fa-desktop', '#0d6efd'),
    malware: (ctx) => detailed('/rule/get_rules_malware_usage', ctx, 'fa-solid fa-virus', '#C62828'),
    async person(ctx, kind, mode) {
        const data = await getJson(withCtx((kind && kind.endpoint) || (mode === 'editor' ? '/rule/get_rules_editors_usage' : '/rule/get_rules_authors_usage'), ctx))
        return { values: (Array.isArray(data) ? data : []).map(p => ({ value: p.name, label: p.name, count: p.count, icon: mode === 'editor' ? 'fa-solid fa-user-pen' : 'fa-solid fa-pen-nib', color: '#fd7e14' })) }
    },
    // the bundle list's creators: [{ name, count }] from kind.endpoint
    async creators(ctx, kind) {
        const data = await getJson(withCtx(kind.endpoint, ctx))
        return { values: (Array.isArray(data) ? data : []).map(p => ({ value: p.name, label: p.name, count: p.count, icon: 'fa-solid fa-user', color: '#fd7e14' })) }
    },
    // tags: the namespaces only; a namespace's tags and the search come page by page (tagPage / tagSearch)
    async tags(ctx, kind, mode) {
        const data = await getJson(withCtx((kind && kind.endpoint) || '/rule/get_all_tags_usage', ctx) + (ctx ? '&' : '?') + new URLSearchParams({ view: 'namespaces', tag_source: mode || 'all' }))
        return { groups: (data.namespaces || []).map(n => ({ id: n.namespace, label: n.label || n.namespace, ...familyLook(n), count: n.usage, size: n.tag_count, values: null, page: 0, more: true })) }
    },
}
// platforms / malware: [{ name, label, icon, color, count, details: [{ name, label, count }] }]
async function detailed(endpoint, ctx, fallbackIcon, fallbackColor) {
    const data = await getJson(withCtx(endpoint, ctx))
    const values = []
    const groups = (Array.isArray(data) ? data : []).map(p => {
        const icon = p.icon || fallbackIcon, color = p.color || fallbackColor
        const own = { value: p.name, label: 'All of ' + (p.label || p.name), count: p.count, icon, color }
        const vs = [own, ...(p.details || []).map(d => ({ value: d.name, label: d.label || d.name, count: d.count, icon, color }))]
        values.push(...vs)
        return { id: p.name, label: p.label || p.name, icon, color, count: p.count, values: vs }
    })
    return { groups, values }
}
// misp-galaxy:tool="Mimikatz" → 'Mimikatz' inside its family, 'tool · Mimikatz' elsewhere:
// without the prefix the whole name fits (the full name stays in the tooltip)
export function tagShort(name, withFamily = true) {
    const m = String(name).match(/^misp-galaxy:([^=]+)="?(.*?)"?$/)
    if (!m) return name
    return withFamily ? m[1] + ' · ' + m[2] : m[2]
}
// a tag row is drawn as the tag itself (its colour and icon, as everywhere in Rulezet)
const tagValue = (t, inFamily = false) => ({ value: t.name, label: tagShort(t.name, !inFamily), title: t.name, count: t.usage_count,
    tag: { color: t.color || '#6c757d', icon: t.icon || '' } })
async function tagPage(ctx, mode, group, url = '/rule/get_all_tags_usage') {
    const data = await getJson(withCtx(url, ctx) + (ctx ? '&' : '?') + new URLSearchParams({
        view: 'tags', tag_source: mode || 'all', tag_ns: group.id, tag_page: String(group.page + 1), tag_per_page: String(TAG_PAGE) }))
    group.values = [...(group.values || []), ...(data.tags || []).map(t => tagValue(t, true))]
    group.page = data.page || group.page + 1
    group.more = !!data.has_more
}
async function tagSearch(ctx, mode, q, signal, url = '/rule/get_all_tags_usage') {
    const res = await fetch(withCtx(url, ctx) + (ctx ? '&' : '?') + new URLSearchParams({
        view: 'tags', tag_source: mode || 'all', tag_q: q, tag_per_page: String(TAG_PAGE) }), { signal })
    if (!res.ok) throw new Error('HTTP ' + res.status)
    const data = await res.json()
    return (data.tags || []).map(t => tagValue(t))
}

// a tag family (namespace): its galaxy's own icon when it has one — that is what tells the
// families apart — else the icon of where its tags come from
const SOURCE_LOOK = {
    Galaxy: ['fa-solid fa-atom', '#9b7ede'], Taxonomy: ['fa-solid fa-list', '#0d6efd'],
    Manual: ['fa-solid fa-tag', '#198754'], Imported: ['fa-solid fa-user-tag', '#fd7e14'],
}
function familyLook(n) {
    const [icon, color] = SOURCE_LOOK[n.source] || ['fa-solid fa-folder', '#6c757d']
    const brand = n.color && !/^#?f{3,6}$/i.test(n.color) ? n.color : color
    return n.icon ? { iconHtml: mapIcon(n.icon), color: brand } : { icon, color: brand }
}

const TAG_SOURCE_NAMES = { all: 'All tags', Taxonomy: 'Taxonomies', Galaxy: 'Galaxies', Manual: 'Manual tags', Imported: 'Imported tags' }
const TAG_SOURCES = [['all', 'All'], ['Taxonomy', 'Taxonomy'], ['Galaxy', 'Galaxy'], ['Manual', 'Manual'], ['Imported', 'Imported']]
const fmt = (n) => (n == null ? '' : Number(n).toLocaleString('en-US'))

export default {
    name: 'RuleFilterBrowser',
    delimiters: ['[[', ']]'],
    props: {
        kinds: { type: Array, default: () => [] },
        modelValue: { type: Object, default: () => ({}) },
        filterContext: { type: String, default: '' },
        userId: { type: Number, default: null },
        sourceRules: { type: String, default: '' },
        tagsOnly: { type: Boolean, default: false },
        only: { type: String, default: '' },
    },
    emits: ['apply'],
    data() {
        return {
            mascot: MASCOT_ENABLED,
            enterCol: null,          // a column the cursor goes into as soon as it has rows (still loading)
            isOpen: false, anchor: null, style: null,
            sel: {},                 // working copy of modelValue
            kindKey: null,           // open filter
            groupId: null,           // open group
            term: '',
            active: { col: 0, i: 0 },
            cache: {},               // key → { ctx, mode, data, loading, error }
            results: null,           // tag search results (server)
            searching: false,
            tagSource: 'all',
            tick: 0,                 // re-render after an in-place change of a cached group
            gq: '',                  // the search across the filters: the term, once typing stops (250 ms)
        }
    },
    computed: {
        // a list other than the rules (bundles…) gives a kind its own endpoint: kind.endpoint
        tagsUrl() { const k = this.kinds.find(x => x.key === 'tags'); return (k && k.endpoint) || '/rule/get_all_tags_usage' },
        ctx() {
            const p = new URLSearchParams(this.filterContext)
            if (this.userId !== null && !isNaN(this.userId) && !p.has('user_id')) p.append('user_id', String(this.userId))
            if (this.sourceRules && !p.has('sources')) p.append('sources', this.sourceRules)
            return p.toString()
        },
        kind() { return this.kinds.find(k => k.key === this.kindKey) || null },
        entry() { return this.kind ? this.cache[this.kind.key] : null },
        data() {
            if (!this.kind) return null
            if (this.kind.values) return { values: this.kind.values }
            return this.entry && this.entry.data
        },
        group() {
            this.tick
            return this.data && this.data.groups ? this.data.groups.find(g => g.id === this.groupId) || null : null
        },
        q() { return this.term.trim() },
        // the columns: [{ key, title, rows: [{ key, label, icon, count, on, kind: 'kind'|'group'|'value'|'more', ... }], note }]
        columns() {
            this.tick
            const cols = []
            // 1. filters — or, for a tag picker, where the tags come from
            if (this.tagsOnly) {
                cols.push({ key: 'sources', rows: TAG_SOURCES.map(([s, label]) => {
                    const [icon, color] = s === 'all' ? ['fa-solid fa-layer-group', '#1d4ed8'] : SOURCE_LOOK[s]
                    return { key: 's:' + s, type: 'source', s, label: TAG_SOURCE_NAMES[s] || label, icon, color, open: this.tagSource === s }
                }) })
            }
            const kq = !this.kind && this.q ? this.q.toLowerCase() : ''
            const kinds = kq ? this.kinds.filter(k => k.label.toLowerCase().includes(kq) || k.group.toLowerCase().includes(kq)) : this.kinds
            if (!this.single) cols.push({ key: 'kinds', rows: kinds.map(k => ({
                key: 'k:' + k.key, type: 'kind', kind: k, label: k.label, icon: k.icon, group: k.group,
                open: k.key === this.kindKey, badge: this.countOf(k.key),
            })) })
            if (!this.kind) {
                // typed before choosing a filter: the values of every filter that match, by filter
                if (kq.length >= 2) cols.push(this.gq.toLowerCase() === kq ? this.everywhereCol() : { key: 'everywhere', loading: true, rows: [] })
                else cols.push(kq && !kinds.length ? { key: 'hint', empty: true, rows: [] } : { key: 'hint', hint: true, rows: [] })
                return cols
            }
            const k = this.kind
            if (k.type === 'range') { cols.push({ key: 'range', range: true, rows: [] }); return cols }
            if (this.entry && this.entry.loading && !this.data) { cols.push({ key: 'loading', loading: true, rows: [] }); return cols }
            if (this.entry && this.entry.error) { cols.push({ key: 'error', error: true, rows: [] }); return cols }
            const d = this.data
            if (!d) return cols
            // search: one flat column of matching values
            if (this.q) {
                let vals
                if (k.key === 'tags') vals = this.results || []
                else vals = rankMatches(d.values || [], this.q, v => [v.label, v.value])
                cols.push(this.valueCol('search', vals, this.searching && !vals.length))
                return cols
            }
            if (d.groups) {
                cols.push({ key: 'groups', rows: d.groups.map(g => ({
                    key: 'g:' + g.id, type: 'group', g, label: g.label, icon: g.icon, iconHtml: g.iconHtml, color: g.color, logo: true,
                    count: g.count, open: g.id === this.groupId, badge: this.groupBadge(g),
                })) })
                if (this.group) {
                    const col = this.valueCol('values', this.group.values || [], this.group.values === null)
                    if (k.key === 'tags' && this.group.more && this.group.values) col.rows.push({ key: 'more', type: 'more', label: 'Load more…', icon: 'fa-solid fa-angles-down' })
                    cols.push(col)
                }
            } else {
                cols.push(this.valueCol('values', d.values || [], false))
            }
            return cols
        },
        // the tray: every pick, across the filters
        picks() {
            const out = []
            for (const k of this.kinds) {
                const v = this.sel[k.key]
                if (k.type === 'range') {
                    if (v && (v[0] != null || v[1] != null)) out.push({ kind: k, value: null, label: 'Quality ' + (v[0] ?? 0) + '–' + (v[1] ?? 100) })
                } else if (k.type === 'single') {
                    if (v) out.push({ kind: k, value: v, label: this.labelOf(k, v) })
                } else if (k.type === 'person') {
                    for (const x of (v && v.values) || []) out.push({ kind: k, value: x, label: (v.mode === 'editor' ? 'Editor: ' : 'Author: ') + x })
                } else {
                    for (const x of v || []) out.push({ kind: k, value: x, label: this.labelOf(k, x) })
                }
            }
            return out
        },
        changed() { return JSON.stringify(this.sel) !== JSON.stringify(this.modelValue) },
        crumbs() {
            const out = this.single ? [] : [{ text: 'Filters', go: () => { this.kindKey = null; this.groupId = null; this.term = '' } }]
            if (this.tagsOnly) out.push({ text: 'Tags · ' + (TAG_SOURCE_NAMES[this.tagSource] || this.tagSource), go: () => { this.groupId = null; this.term = '' } })
            else if (this.kind) out.push({ text: this.kind.label, go: () => { this.groupId = null; this.term = '' } })
            if (this.group && !this.q) out.push({ text: this.group.label, go: null })
            if (this.q) out.push({ text: 'Search “' + this.q + '”', go: null })
            return out
        },
        placeholder() {
            if (!this.kind) return 'Search the filters and their values: windows, mimikatz, T1059, CVE…'
            if (this.kind.type === 'range') return 'Quality score'
            return 'Search ' + this.kind.label.toLowerCase().replace(/…$/, '') + (this.group ? ' › ' + this.group.label : '') + '…'
        },
        tagSources() { return TAG_SOURCES },
        single() { return this.tagsOnly || !!this.only },
    },
    watch: {
        // a picker (tagsOnly / only): each pick goes to the field at once, no Apply
        sel: { deep: true, handler(v) { if (this.isOpen && this.single && this.changed) this.$emit('apply', JSON.parse(JSON.stringify(v))) } },
        term(v) {
            this.active = { col: this.columns.length - 1, i: 0 }
            const q = v.trim()
            if ((this.kind && this.kind.key === 'tags') || (!this.kind && this.kinds.some(k => k.key === 'tags'))) this.searchTags(q)
            clearTimeout(this._gqTimer)
            this._gqTimer = setTimeout(() => { this.gq = q }, 250)
            if (!this.kind) {
                // every filter's list, loaded once (then kept) so the values can be searched together
                if (q.length >= 2) for (const k of this.kinds) if (k.key !== 'tags') this.load(k)
                this.active = { col: this.columns.length - 1, i: 0 }
            }
        },
        kindKey() { this.results = null },
        // the column the cursor waits for got its rows: step into it (on the open one, else the first)
        columns(cols) {
            if (this.enterCol === null) return
            const col = cols[this.enterCol]
            if (col && col.rows.length) {
                const open = col.rows.findIndex(r => r.open)
                const c = this.enterCol
                this.enterCol = null
                this.setActive(c, open < 0 ? 0 : open)
            }
        },
    },
    created() {
        this._looks = {}   // 'kind:value' → { icon, color, tag } of a value once seen (not reactive: written while rendering)
    },
    mounted() {
        this._outside = (e) => {
            if (!this.isOpen) return
            if (this.$refs.panel && this.$refs.panel.contains(e.target)) return
            if (this.anchor && this.anchor.contains && this.anchor.contains(e.target)) return
            this.close(true)
        }
        this._place = () => { if (this.isOpen) this.place() }
        document.addEventListener('mousedown', this._outside, true)
        window.addEventListener('resize', this._place)
        window.addEventListener('scroll', this._place, true)
    },
    beforeUnmount() {
        document.removeEventListener('mousedown', this._outside, true)
        window.removeEventListener('resize', this._place)
        window.removeEventListener('scroll', this._place, true)
    },
    methods: {
        fmt, mapIcon, getTextColor,
        lookOf(p) { return this._looks[p.kind.key + ':' + p.value] || {} },
        // values picked before the panel was ever opened (from the URL): learn their look with one
        // light request per filter — tags by name, platforms / malware from their list; sources need none
        async primeLooks(value) {
            const jobs = []
            const tags = (value.tags || []).filter(n => !this._looks['tags:' + n])
            if (tags.length) jobs.push(getJson(this.tagsUrl + '?' + new URLSearchParams({ view: 'selected', names: tags.join(',') }))
                .then(d => (d.tags || []).forEach(t => { this._looks['tags:' + t.name] = { tag: tagValue(t).tag } })))
            for (const key of ['platforms', 'malware']) {
                if (!(value[key] || []).some(v => !this._looks[key + ':' + v])) continue
                jobs.push(LOADERS[key]('').then(d => d.values.forEach(v => { this._looks[key + ':' + v.value] = { icon: v.icon, color: v.color } })))
            }
            for (const v of value.sources || []) { const [, icon, color] = sourceHost(v); this._looks['sources:' + v] = { icon, color } }
            await Promise.allSettled(jobs)
        },
        // for the chips of the list: how a value looked in the panel (null when not seen yet)
        lookFor(kindKey, value) { return this._looks[kindKey + ':' + value] || null },
        // ── open / close ──
        open(anchor, kindKey = null, groupId = null) {
            if (this.isOpen) { this.close(true) }
            this.anchor = anchor || null
            this.sel = JSON.parse(JSON.stringify(this.modelValue || {}))
            this.term = ''
            this.groupId = null
            this.kindKey = null
            this.isOpen = true
            this.place()
            // nothing is loaded until a filter is chosen (a chip opens the panel on its own filter)
            if (this.tagsOnly) {
                this.openKind('tags', false)
                this.active = { col: 0, i: Math.max(0, TAG_SOURCES.findIndex(s => s[0] === this.tagSource)) }
            } else if (this.only) {
                this.openKind(this.only, false)
                this.active = { col: 0, i: 0 }
                this.enterNext(0)
            } else if (kindKey) {
                this.openKind(kindKey, false)
                if (groupId) this.$nextTick(() => this.openGroupById(groupId))
                this.active = { col: 0, i: Math.max(0, this.kinds.findIndex(x => x.key === kindKey)) }
                this.enterNext(1)
            } else {
                this.active = { col: 0, i: 0 }
            }
            this.$nextTick(() => { this.$refs.input && this.$refs.input.focus(); this.place() })
        },
        toggle(anchor, kindKey) { this.isOpen ? this.close(true) : this.open(anchor, kindKey) },
        close(apply = true) {
            if (!this.isOpen) return
            this.isOpen = false
            if (apply && this.changed) this.$emit('apply', JSON.parse(JSON.stringify(this.sel)))
            if (this.anchor && this.anchor.focus) this.anchor.focus()
        },
        place() {
            const vw = document.documentElement.clientWidth
            const width = Math.min(this.tagsOnly ? 860 : this.only ? 720 : 1040, vw - 24)
            let top = 80, left = 12
            if (this.anchor && this.anchor.getBoundingClientRect) {
                const r = this.anchor.getBoundingClientRect()
                top = r.bottom + 6
                left = Math.max(12, Math.min(r.left, vw - width - 12))
            }
            // a tag picker low in the page: above its field when there is not room below
            if (this.single && this.anchor && this.anchor.getBoundingClientRect) {
                const r = this.anchor.getBoundingClientRect(), vh = window.innerHeight, h = Math.min(620, vh - 100)
                if (vh - r.bottom - 18 < h) top = r.top - 6 - h >= 12 ? r.top - 6 - h : Math.max(12, vh - h - 12)
            }
            this.style = { top: top + 'px', left: left + 'px', width: width + 'px' }
        },

        // ── data ──
        async load(kind) {
            if (!kind || kind.values || kind.type === 'range' || !LOADERS[kind.key]) return
            const mode = kind.key === 'person' ? (this.sel.person && this.sel.person.mode) || 'author' : kind.key === 'tags' ? this.tagSource : null
            const e = this.cache[kind.key]
            if (e && e.ctx === this.ctx && e.mode === mode && (e.data || e.loading)) return
            this.cache[kind.key] = { ctx: this.ctx, mode, data: null, loading: true, error: false }
            // the reactive copy: changing it re-renders the columns (the raw object would not)
            const entry = this.cache[kind.key]
            try {
                const data = await LOADERS[kind.key](this.ctx, kind, mode)
                if (this.cache[kind.key] === entry) entry.data = data
            } catch (err) {
                console.error('Filter list error', kind.key, err)
                entry.error = true
            } finally {
                entry.loading = false
            }
        },
        openKind(key, focusNext = true) {
            if (this.kindKey !== key) { this.groupId = null; this.term = '' }
            this.kindKey = key
            this.load(this.kind)
            if (focusNext) this.active = { col: 1, i: 0 }
        },
        async openGroup(g, focusNext = true) {
            this.groupId = g.id
            this.term = ''
            if (focusNext) this.active = { col: 2, i: 0 }
            if (this.kind.key === 'tags' && g.values === null) {
                g.values = null
                try { await tagPage(this.ctx, this.tagSource, g, this.tagsUrl) } catch (e) { g.values = []; console.error(e) }
                this.tick++
            }
        },
        openGroupById(id) {
            const g = this.data && this.data.groups && this.data.groups.find(x => x.id === id)
            if (g) this.openGroup(g)
        },
        async loadMore() {
            const g = this.group
            if (!g) return
            try { await tagPage(this.ctx, this.tagSource, g, this.tagsUrl) } catch (e) { console.error(e) }
            this.tick++
        },
        // the server is asked once typing stops (400 ms), from 2 letters on; a newer search
        // cancels the request still running
        searchTags(q) {
            clearTimeout(this._tagTimer)
            if (this._tagAbort) { this._tagAbort.abort(); this._tagAbort = null }
            if (q.length < 2) { this.results = q ? [] : null; this.searching = false; return }
            this.searching = true
            this._tagTimer = setTimeout(async () => {
                const ctrl = (this._tagAbort = new AbortController())
                try {
                    this.results = await tagSearch(this.ctx, this.tagSource, q, ctrl.signal, this.tagsUrl)
                } catch (e) {
                    if (e.name === 'AbortError') return
                    this.results = []
                }
                if (this._tagAbort === ctrl) { this._tagAbort = null; this.searching = false }
            }, 400)
        },
        setTagSource(s) {
            this.tagSource = s
            this.groupId = null
            this.load(this.kind)
            if (this.q) this.searchTags(this.q)
            this.$refs.input && this.$refs.input.focus()
        },
        setPersonMode(mode) {
            const cur = this.sel.person || { mode: 'author', values: [] }
            if (cur.mode === mode) return
            this.sel = { ...this.sel, person: { mode, values: [] } }
            this.load(this.kind)
            this.$refs.input && this.$refs.input.focus()
        },

        // ── search across the filters (nothing chosen yet) ──
        // one section per filter with matching values: its name (opens the filter on the search) then its
        // first matches, picked right here
        everywhereCol() {
            const q = this.gq, rows = []
            let loading = false
            for (const k of this.kinds) {
                if (k.type === 'range') continue
                let vals
                if (k.key === 'tags') { vals = this.results || []; loading = loading || this.searching }
                else {
                    const e = this.cache[k.key], d = k.values ? { values: k.values } : e && e.data
                    if (!d) { loading = loading || !!(e && e.loading); continue }
                    vals = rankMatches(d.values || [], q, v => [v.label, v.value])
                }
                if (!vals.length) continue
                rows.push({ key: 's:' + k.key, type: 'jump', k, label: k.label, icon: k.icon, count: vals.length, section: true })
                for (const v of vals.slice(0, PER_KIND)) {
                    this._looks[k.key + ':' + v.value] = { icon: v.icon, color: v.color, tag: v.tag, img: v.img }
                    rows.push({ key: 'v:' + k.key + ':' + v.value, type: 'value', k, v, label: v.label, title: k.label + ': ' + (v.title || v.value),
                        icon: v.icon, color: v.color, tag: v.tag, img: v.img, count: v.count, on: this.isOn(k, v.value) })
                }
                if (vals.length > PER_KIND) rows.push({ key: 'm:' + k.key, type: 'jump', k, label: 'All ' + fmt(vals.length) + ' in ' + k.label, icon: 'fa-solid fa-angles-right' })
            }
            return { key: 'everywhere', rows, loading: loading && !rows.length, searching: loading && rows.length > 0, empty: !loading && !rows.length }
        },
        // a filter opened on the search typed
        jump(k) {
            const t = this.term
            this.openKind(k.key, false)
            this.term = t
        },

        // ── selection ──
        valueCol(key, values, loading) {
            const k = this.kind
            const shown = values.slice(0, SHOW)
            for (const v of shown) this._looks[k.key + ':' + v.value] = { icon: v.icon, color: v.color, tag: v.tag, img: v.img }
            const rows = shown.map(v => ({
                key: 'v:' + v.value, type: 'value', v, label: v.label, title: v.title || v.value, icon: v.icon, color: v.color, tag: v.tag, img: v.img,
                count: v.count, on: this.isOn(k, v.value),
            }))
            return { key, rows, loading, more: values.length > SHOW ? values.length - SHOW : 0, empty: !loading && !values.length }
        },
        isOn(k, value) {
            const v = this.sel[k.key]
            if (k.type === 'single') return v === value
            if (k.type === 'person') return !!(v && v.values && v.values.includes(value))
            return Array.isArray(v) && v.includes(value)
        },
        pick(k, value) {
            const cur = this.sel[k.key]
            let next
            if (k.type === 'single') next = cur === value ? '' : value
            else if (k.type === 'person') {
                const p = cur || { mode: 'author', values: [] }
                next = { mode: p.mode, values: p.values.includes(value) ? p.values.filter(x => x !== value) : [...p.values, value] }
            } else {
                const arr = Array.isArray(cur) ? cur : []
                next = arr.includes(value) ? arr.filter(x => x !== value) : [...arr, value]
            }
            this.sel = { ...this.sel, [k.key]: next }
        },
        unpick(p) {
            if (p.kind.type === 'range') this.sel = { ...this.sel, [p.kind.key]: [null, null] }
            else this.pick(p.kind, p.value)
            this.$refs.input && this.$refs.input.focus()
        },
        clearAll() {
            const next = {}
            for (const k of this.kinds) {
                next[k.key] = k.type === 'range' ? [null, null] : k.type === 'single' ? '' : k.type === 'person'
                    ? { mode: (this.sel.person && this.sel.person.mode) || 'author', values: [] } : []
            }
            this.sel = next
            this.$refs.input && this.$refs.input.focus()
        },
        setRange(i, raw) {
            const n = raw === '' || raw == null ? null : Math.max(0, Math.min(100, Number(raw)))
            const cur = [...(this.sel.quality || [null, null])]
            cur[i] = Number.isFinite(n) ? n : null
            this.sel = { ...this.sel, quality: cur }
        },
        preset(min) { this.sel = { ...this.sel, quality: [min, null] } },
        countOf(key) {
            const k = this.kinds.find(x => x.key === key)
            const v = this.sel[key]
            if (!k || v == null) return 0
            if (k.type === 'range') return v[0] != null || v[1] != null ? 1 : 0
            if (k.type === 'single') return v ? 1 : 0
            if (k.type === 'person') return (v.values || []).length
            return v.length || 0
        },
        groupBadge(g) {
            if (!g.values || !this.kind) return 0
            return g.values.filter(v => this.isOn(this.kind, v.value)).length
        },
        labelOf(k, value) {
            if (k.values) { const f = k.values.find(x => x.value === value); if (f) return f.label }
            if (k.key === 'sources') return shortSource(value)
            if (k.key === 'tags') return tagShort(value)
            if (k.key === 'platforms' || k.key === 'malware') return String(value).replace(':', ' · ')
            return value
        },

        // ── rows: click and keyboard ──
        act(row, ci) {
            if (!row) return
            // the row's place, taken before the change (the columns are rebuilt with new row objects)
            const i = Math.max(0, this.columns[ci].rows.findIndex(r => r.key === row.key))
            if (row.type === 'kind') this.openKind(row.kind.key, false)
            else if (row.type === 'source') this.setTagSource(row.s)
            else if (row.type === 'group') this.openGroup(row.g, false)
            else if (row.type === 'more') { this.loadMore(); return }
            else if (row.type === 'value') this.pick(row.k || this.kind, row.v.value)
            else if (row.type === 'jump') { this.jump(row.k); this.enterNext(1); return }
            this.active = { col: ci, i }
            this.$refs.input && this.$refs.input.focus()
        },
        isActive(ci, i) { return this.active.col === ci && this.active.i === i },
        navCols() { return this.columns.map((c, ci) => (c.rows.length ? ci : -1)).filter(ci => ci >= 0) },
        scrollActive() {
            this.$nextTick(() => {
                const el = this.$refs.panel && this.$refs.panel.querySelector('.rfb-row.is-active')
                if (el) el.scrollIntoView({ block: 'nearest' })
            })
        },
        setActive(col, i) {
            const rows = (this.columns[col] || {}).rows || []
            if (!rows.length) return
            this.active = { col, i: Math.max(0, Math.min(rows.length - 1, i)) }
            this.scrollActive()
        },
        moveCol(delta) {
            const cols = this.navCols()
            if (!cols.length) return
            const at = cols.indexOf(this.active.col)
            if (delta > 0) {
                const row = this.currentRow()
                if (row && (row.type === 'kind' || row.type === 'group' || row.type === 'source' || row.type === 'jump')) {
                    const at = this.active.col
                    this.act(row, at)
                    this.enterNext(at + 1)
                    return
                }
            }
            const next = cols[Math.max(0, Math.min(cols.length - 1, (at < 0 ? cols.length - 1 : at) + delta))]
            const rows = this.columns[next].rows
            const open = rows.findIndex(r => r.open)
            this.setActive(next, open < 0 ? 0 : open)
        },
        enterNext(col) {
            this.enterCol = col
            this.$nextTick(() => {
                const c = this.columns[col]
                if (c && c.rows.length && this.enterCol === col) { this.enterCol = null; this.setActive(col, Math.max(0, c.rows.findIndex(r => r.open))) }
            })
        },
        currentRow() { return ((this.columns[this.active.col] || {}).rows || [])[this.active.i] },
        back() {
            const gc = this.only ? 0 : 1
            if (this.groupId) { const i = (this.columns[gc].rows || []).findIndex(r => r.open); this.groupId = null; this.setActive(gc, i); return true }
            if (this.only) return false
            if (this.kindKey) { this.setActive(0, this.tagsOnly ? TAG_SOURCES.findIndex(s => s[0] === this.tagSource) : this.kinds.findIndex(k => k.key === this.kindKey)); return true }
            return false
        },
        onKeydown(e) {
            const inSearch = e.target === this.$refs.input
            const empty = this.term === ''
            switch (e.key) {
                case 'Escape': e.preventDefault(); e.stopPropagation(); this.close(true); return
                case 'ArrowDown': case 'ArrowUp':
                    if (e.target.type === 'number') return
                    e.preventDefault()
                    this.enterCol = null
                    if (!this.currentRow()) { const c = this.navCols(); if (c.length) this.setActive(c[c.length - 1], 0); return }
                    this.setActive(this.active.col, this.active.i + (e.key === 'ArrowDown' ? 1 : -1))
                    return
                case 'ArrowRight': case 'ArrowLeft':
                    if (!inSearch || (!empty && (e.key === 'ArrowRight' ? e.target.selectionStart < this.term.length : e.target.selectionStart > 0))) return
                    e.preventDefault()
                    this.moveCol(e.key === 'ArrowRight' ? 1 : -1)
                    return
                case 'Enter':
                    if (!inSearch) return
                    e.preventDefault()
                    if (e.ctrlKey || e.metaKey) { this.close(true); return }
                    {
                        const row = this.currentRow()
                        if (!row) return
                        const wasOpener = row.type === 'kind' || row.type === 'group' || row.type === 'source' || row.type === 'jump'
                        const at = this.active.col
                        this.act(row, at)
                        if (wasOpener) this.enterNext(at + 1)
                    }
                    return
                case 'Backspace':
                    if (inSearch && empty && this.back()) e.preventDefault()
                    return
            }
        },
    },
    template: `
<teleport to="body">
<div v-if="isOpen" ref="panel" class="rfb-panel shadow-lg" :style="style" role="dialog" aria-label="Filters" @keydown="onKeydown">
    <div class="rfb-top">
        <label class="rfb-search">
            <i class="fa-solid fa-magnifying-glass"></i>
            <input ref="input" v-model="term" type="search" autocomplete="off" spellcheck="false"
                   :placeholder="placeholder" aria-label="Search">
            <span v-if="kindKey && !term && !single" class="rfb-hint"><kbd>⌫</kbd> back</span>
        </label>
        <nav class="rfb-crumbs" aria-label="Where you are">
            <template v-for="(c, i) in crumbs" :key="i">
                <i v-if="i" class="fa-solid fa-chevron-right rfb-crumb-sep"></i>
                <button v-if="c.go && i < crumbs.length - 1" type="button" tabindex="-1" class="rfb-crumb" @click="c.go(); $refs.input.focus()">[[ c.text ]]</button>
                <span v-else class="rfb-crumb is-here">[[ c.text ]]</span>
            </template>
        </nav>
    </div>

    <div class="rfb-cols">
        <div v-for="(col, ci) in columns" :key="col.key" class="rfb-col" :class="'rfb-col--' + col.key">
            <!-- column head: tag source / author-editor switch -->
            <div v-if="!tagsOnly && col.key === 'groups' && kind && kind.key === 'tags'" class="rfb-seg">
                <button v-for="s in tagSources" :key="s[0]" type="button" tabindex="-1"
                        :class="{ on: tagSource === s[0] }" @click="setTagSource(s[0])">[[ s[1] ]]</button>
            </div>
            <div v-if="ci === 1 && kind && kind.type === 'person'" class="rfb-seg">
                <button type="button" tabindex="-1" :class="{ on: !sel.person || sel.person.mode !== 'editor' }" @click="setPersonMode('author')"><i class="fa-solid fa-pen-nib"></i> Author</button>
                <button type="button" tabindex="-1" :class="{ on: sel.person && sel.person.mode === 'editor' }" @click="setPersonMode('editor')"><i class="fa-solid fa-user-pen"></i> Editor</button>
            </div>

            <!-- no filter chosen yet: a short message (Rulezy only shows up when nothing matches) -->
            <div v-if="col.hint" class="rfb-hint-col">
                <div class="rfb-hint-col__msg">
                    <i class="fa-solid fa-sliders rfb-hint-col__icon"></i>
                    <div class="rfb-hint-col__title">What are you looking for?</div>
                    <p>Pick a filter on the left — a source, a tag family, an ATT&amp;CK tactic, a CVE… —
                       and its values open right here. Tick as many as you need: they gather at the bottom
                       and apply together when you close the panel.</p>
                    <div class="rfb-hint-col__keys"><kbd>↑</kbd> <kbd>↓</kbd> choose · <kbd>→</kbd> open · or type what you look for: <em>windows</em> shows it in Platforms, Tags…</div>
                </div>
            </div>
            <div v-else-if="col.loading && col.key === 'everywhere'" class="rfb-state"><span class="spinner-border spinner-border-sm"></span> Searching every filter…</div>
            <div v-else-if="col.loading" class="rfb-state"><span class="spinner-border spinner-border-sm"></span> Loading…</div>
            <div v-else-if="col.error" class="rfb-state text-danger"><i class="fa-solid fa-triangle-exclamation"></i> Could not load this list</div>
            <div v-else-if="col.range" class="rfb-range">
                <div class="rfb-range__title"><i class="fa-solid fa-gauge-high text-success"></i> Quality score, 0 to 100</div>
                <div class="rfb-range__inputs">
                    <label>From <input type="number" min="0" max="100" :value="sel.quality && sel.quality[0]" placeholder="0" @input="setRange(0, $event.target.value)"></label>
                    <label>to <input type="number" min="0" max="100" :value="sel.quality && sel.quality[1]" placeholder="100" @input="setRange(1, $event.target.value)"></label>
                </div>
                <div class="rfb-range__presets">
                    <button v-for="m in [50, 70, 90]" :key="m" type="button" @click="preset(m)">≥ [[ m ]]</button>
                </div>
            </div>
            <template v-else>
                <div class="rfb-rows">
                    <template v-for="(row, i) in col.rows" :key="row.key">
                        <div v-if="row.type === 'kind' && (i === 0 || col.rows[i - 1].group !== row.group)" class="rfb-group-title">[[ row.group ]]</div>
                        <button type="button" tabindex="-1" class="rfb-row"
                                :class="{ 'is-active': isActive(ci, i), 'is-open': row.open, 'is-on': row.on, 'is-more': row.type === 'more' || (row.type === 'jump' && !row.section), 'is-section': row.section }"
                                :title="row.title || row.label" @click="act(row, ci)" @mousemove="active.col !== ci || active.i !== i ? (active = { col: ci, i }) : null">
                            <span v-if="row.type === 'value'" class="rfb-check"><i :class="row.on ? 'fa-solid fa-square-check' : 'fa-regular fa-square'"></i></span>
                            <span v-if="row.tag" class="tag-split rfb-tag">
                                <span v-if="row.tag.icon" class="tag-left" v-html="mapIcon(row.tag.icon)"></span>
                                <span class="tag-right" :style="{ backgroundColor: row.tag.color, color: getTextColor(row.tag.color) }">[[ row.label ]]</span>
                            </span>
                            <template v-else>
                                <img v-if="row.img" :src="row.img" alt="" class="rfb-img">
                                <span v-else-if="row.iconHtml" class="rfb-logo" :style="{ '--brand': row.color || '#9b7ede' }" v-html="row.iconHtml"></span>
                                <span v-else-if="row.icon && row.color" class="rfb-logo" :style="{ '--brand': row.color }"><i :class="row.icon"></i></span>
                                <i v-else-if="row.icon" :class="row.icon" class="rfb-icon"></i>
                                <span class="rfb-label">[[ row.label ]]</span>
                            </template>
                            <span v-if="row.badge" class="rfb-badge">[[ row.badge ]]</span>
                            <span v-else-if="row.count != null" class="rfb-count">[[ fmt(row.count) ]]</span>
                            <i v-if="row.type === 'kind' || row.type === 'group' || row.type === 'source' || row.type === 'jump'" class="fa-solid fa-chevron-right rfb-go"></i>
                        </button>
                    </template>
                </div>
                <!-- nothing matches: Rulezy looking for it (an icon when the cosmetics are off) -->
                <div v-if="col.empty" class="rfb-empty">
                    <img v-if="mascot" src="/static/images/rulezy/lookup.png" alt="" class="rfb-empty__rulezy">
                    <i v-else class="fa-solid fa-magnifying-glass rfb-empty__icon"></i>
                    <div class="rfb-empty__title">Nothing matches</div>
                    <div class="rfb-empty__text">[[ !kind ? 'No filter and no value matches “' + q + '”.' : q ? 'No value matches “' + q + '” here.' : 'No value for the current filters.' ]]</div>
                </div>
                <div v-if="col.searching" class="rfb-state"><span class="spinner-border spinner-border-sm"></span> Still searching other filters…</div>
                <div v-if="col.more" class="rfb-state">[[ fmt(col.more) ]] more — type to narrow</div>
            </template>
        </div>
    </div>

    <div class="rfb-tray">
        <template v-if="picks.length">
            <span class="rfb-tray-label">Selected</span>
            <div class="rfb-tray-items">
                <span v-for="p in picks" :key="p.kind.key + ':' + p.value" class="rfb-pick" :title="p.kind.label + ': ' + p.label">
                    <span v-if="lookOf(p).tag" class="tag-split rfb-tag">
                        <span v-if="lookOf(p).tag.icon" class="tag-left" v-html="mapIcon(lookOf(p).tag.icon)"></span>
                        <span class="tag-right" :style="{ backgroundColor: lookOf(p).tag.color, color: getTextColor(lookOf(p).tag.color) }">[[ p.label ]]</span>
                    </span>
                    <template v-else>
                        <img v-if="lookOf(p).img" :src="lookOf(p).img" alt="" class="rfb-img rfb-img--sm">
                        <span v-else class="rfb-logo rfb-logo--sm" :style="{ '--brand': lookOf(p).color || '#0d6efd' }"><i :class="lookOf(p).icon || p.kind.icon"></i></span>
                        <span>[[ p.label ]]</span>
                    </template>
                    <button type="button" class="rfb-pick-x" @click="unpick(p)" :aria-label="'Remove ' + p.label"><i class="fa-solid fa-xmark"></i></button>
                </span>
            </div>
            <button type="button" class="rfb-tray-clear" @click="clearAll">Clear all</button>
        </template>
        <span v-else class="rfb-tray-empty"><i class="fa-solid fa-hand-pointer"></i> [[ single ? 'Pick in the lists: each one is added to the field at once.' : 'Pick values in the lists: they show here and apply when the panel closes.' ]]</span>
        <span v-if="!single" class="rfb-keys"><kbd>↑</kbd><kbd>↓</kbd><kbd>←</kbd><kbd>→</kbd> move · <kbd>↵</kbd> pick · <kbd>⌫</kbd> back · <kbd>Esc</kbd> apply</span>
        <button v-if="single" type="button" class="btn btn-sm btn-outline-secondary rfb-apply" @click="close(true)">Close</button>
        <button v-else type="button" class="btn btn-sm btn-primary rfb-apply" @click="close(true)">
            [[ changed ? 'Apply' : 'Close' ]]
        </button>
    </div>
</div>
</teleport>`,
}
