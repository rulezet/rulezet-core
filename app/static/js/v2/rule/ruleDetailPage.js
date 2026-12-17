/**
 * Rulezet v2 — rule detail page (templates/v2/rule/detail_rule/detail_rule.html): what it adds to the Vue app shared
 * with the classic page (templates/rule/detail_rule/_detail_rule_script.html):
 *   view      'rule' | 'proposals' | 'notes' | 'bundles' | 'versions' | 'dependencies' | 'similar' | 'samples' | 'suggest' — the page's tabs, kept in the address (?tab=notes&part=ai|scope|resources)
 *   quality   the quality window (?tab=quality opens it)
 *   format    the version of the rule shown in the code block ("View as"): the rule, JSON, MISP, STIX, Velociraptor,
 *             the conversions of a Sigma rule, the MISP graph (drawn when first opened)
 *   tag groups, ATT&CK techniques, the last history events, the description cut to a few lines
 */
import SingleTagDisplay from '/static/js/tags/singleTagDisplay.js'
import AttackDisplayList from '/static/js/attack/attackDisplayList.js'
import RuleResourcesPanel from '/static/js/rule/ruleResourcesPanel.js'
import RuleVersions from '/static/js/v2/rule/RuleVersions.js'
import RuleDependencies from '/static/js/v2/rule/RuleDependencies.js'
import RuleSimilar from '/static/js/v2/rule/RuleSimilar.js'
import RuleSamples from '/static/js/v2/rule/RuleSamples.js'
import CodeViewer from '/static/js/components/code-viewer.js'
import AiAnalysisDialog from '/static/js/v2/rule/AiAnalysisDialog.js'
import FormatChip, { formatLook } from '/static/js/rule/formatChip.js'
import { create_message } from '/static/js/toaster.js'

const { ref, reactive, computed, watch, nextTick, onMounted } = Vue

// lines added / removed between two versions (a count for the column: the real diff is on the History page)
function lineCount(oldText, newText) {
    const left = new Map()
    for (const l of (oldText || '').split(/\r\n?|\n/)) left.set(l, (left.get(l) || 0) + 1)
    let plus = 0
    for (const l of (newText || '').split(/\r\n?|\n/)) { const n = left.get(l); n ? left.set(l, n - 1) : plus++ }
    return { plus, minus: [...left.values()].reduce((a, b) => a + b, 0) }
}

export const v2Components = { 'single-tag': SingleTagDisplay, 'attack-display-list': AttackDisplayList, 'rule-resources-panel': RuleResourcesPanel, 'ai-analysis-dialog': AiAnalysisDialog, 'rule-versions': RuleVersions, 'rule-dependencies': RuleDependencies, 'rule-similar': RuleSimilar, 'rule-samples': RuleSamples,
    ...Object.fromEntries(['ai', 'scope', 'proposals', 'bundles', 'suggest'].map(k => ['rule-' + k, Vue.defineAsyncComponent(() => window.rdParts[k].promise.then(c => ({
        ...c, components: { ...c.components, 'single-tag': SingleTagDisplay, 'format-chip': FormatChip, 'code-viewer': CodeViewer },
        methods: { lineCount }, computed: { isPhone: () => window.innerWidth < 900 } })))])) }

const VIEWS = ['proposals', 'notes', 'bundles', 'versions', 'dependencies', 'similar', 'samples', 'suggest']
const PARTS = ['ai', 'scope', 'resources']
const SIGMA = [['splunk', 'Splunk (SPL)', 'splunk.png', 'text'], ['elastic', 'Elastic (EQL)', 'elastic.svg', 'text'], ['sentinel', 'Microsoft Sentinel (KQL)', 'sentinel.svg', 'text'],
               ['xdr', 'Microsoft XDR (KQL)', 'xdr.svg', 'text'], ['sumologic', 'Sumo Logic (CSE)', 'sumologic.svg', 'json'], ['secops', 'Google SecOps (UDM)', 'secops.svg', 'text'],
               ['loki', 'Grafana Loki (LogQL)', 'loki.svg', 'text']]
const CUT = 30          // lines of code shown before "Show all"
const EVENTS_SHOWN = 2   // in the column: the rest is in the Versions tab
const TAGS_SHOWN = 12   // per group, before "Show all"

export default function useRulePageV2(o) {
    // ── the page's tabs ──
    const params = new URLSearchParams(location.search)
    const view = ref(VIEWS.includes(params.get('tab')) && !params.get('comment') ? params.get('tab') : 'rule')
    const part = ref(PARTS.includes(params.get('part')) ? params.get('part') : 'ai')
    const quality = ref(params.get('tab') === 'quality')
    const seen = reactive({ [view.value]: true, ...(view.value === 'notes' ? { [part.value]: true } : {}) })       // a tab's content is built when first opened
    function show(v, p) {
        const moved = view.value !== v
        view.value = v; seen[v] = true
        if (p) { part.value = p }
        if (v === 'notes') seen[part.value] = true
        const url = new URL(location.href)
        for (const k of ['tab', 'part', 'from', 'to', 'result', 'from_proposal', 'compare_with']) url.searchParams.delete(k)
        if (v !== 'rule') url.searchParams.set('tab', v)
        if (v === 'notes') url.searchParams.set('part', part.value)
        window.history.replaceState(null, '', url)
        if (moved) window.scrollTo({ top: 0 })
    }
    const aiDialog = ref(null)
    // a phone shows two or three tabs: bring the open one in sight (sideways only, the page does not move)
    const tabInSight = async () => { await nextTick(); const t = document.querySelector('.rd-tabs .is-active'); if (t) t.parentElement.scrollLeft = t.offsetLeft - t.parentElement.offsetLeft - 24 }
    watch(view, tabInSight)
    onMounted(tabInSight)
    // the review window opens above the quality one: Esc closes the top one first
    document.addEventListener('keydown', e => { if (e.key === 'Escape' && quality.value && !document.querySelector('.rqp-modal, .modal.show, .rzd-backdrop')) quality.value = false })
    watch(quality, v => document.documentElement.classList.toggle('v2-has-drawer', v), { immediate: true })

    // ── the code block ──
    const format = ref('rule'), expanded = ref(!!o.highlightQuery), searching = ref(!!o.highlightQuery), copied = ref(false)
    const formats = computed(() => {
        const look = formatLook(o.currentRule.value.format)       // the format's own logo and name, as on its chip
        const out = [{ key: 'rule', label: look.title, color: look.color, src: look.logo, icon: 'fa-solid fa-code', code: o.currentRule.value.to_string || '', lang: o.currentRule.value.format || 'auto' },
                     { key: 'json', label: 'JSON', img: 'json.svg', code: o.ruleJsonData.value, lang: 'json' }]
        if (o.mispObjectData.value) out.push({ key: 'misp_object', label: 'MISP object', img: 'misp.svg', code: o.mispObjectData.value, lang: 'json', push: 'misp', as: 'object' })
        if (o.mispEventData.value) out.push({ key: 'misp_event', label: 'MISP event', img: 'misp.svg', code: o.mispEventData.value, lang: 'json', push: 'misp', as: 'event' })
        if (o.hasGraph) out.push({ key: 'graph', label: 'Graph', icon: 'fa-solid fa-diagram-project', code: '' })
        if (o.rule_stix.value) out.push({ key: 'stix', label: 'STIX', img: 'logo_stix.svg', code: o.rule_stix.value, lang: 'json' })
        if (o.velociraptorArtifactData.value) out.push({ key: 'velociraptor', label: 'Velociraptor', img: 'velociraptor-remove-bg.svg', code: o.velociraptorArtifactData.value, lang: 'yaml', push: 'velociraptor' })
        if ((o.currentRule.value.format || '').toLowerCase() === 'sigma') {
            for (const [key, label, img, lang] of SIGMA) if (o.sigmaConvert[key].content) out.push({ key, label, img, code: o.sigmaConvert[key].content, lang })
        }
        return out.map(f => f.img ? { ...f, src: '/static/custom-icon/' + f.img } : f)
    })
    const shownFormat = computed(() => formats.value.find(f => f.key === format.value) || formats.value[0])
    const codeLines = computed(() => shownFormat.value.code ? shownFormat.value.code.split(/\r\n?|\n/).length : 0)
    const isCut = computed(() => codeLines.value > CUT && !expanded.value)
    async function pickFormat(key) {
        format.value = key
        if (key === 'graph') { await nextTick(); o.refreshVizGraph() }
    }
    function copyCode() {
        navigator.clipboard.writeText(shownFormat.value.code || '').then(
            () => { copied.value = true; setTimeout(() => { copied.value = false }, 1800) },
            () => create_message('Could not copy.', 'danger-subtle'))
    }

    // ── tags, one group per kind ──
    const opened = reactive({})
    const tagGroups = computed(() => {
        const of = f => o.displayTags.value.filter(f)
        return [{ key: 'taxonomy', label: 'Taxonomies', tags: of(t => t.source === 'Taxonomy') }, { key: 'galaxy', label: 'Galaxies', tags: of(t => t.source === 'Galaxy') },
                { key: 'manual', label: 'Added by people', tags: of(t => !['Taxonomy', 'Galaxy', 'Imported'].includes(t.source)) }, { key: 'imported', label: 'From the rule', tags: of(t => t.source === 'Imported') }]
            .filter(g => g.tags.length).map(g => ({ ...g, more: g.tags.length - TAGS_SHOWN, shown: opened[g.key] ? g.tags : g.key === 'imported' ? [] : g.tags.slice(0, TAGS_SHOWN) }))   // the rule's own tags mostly repeat the groups above: folded
    })
    const attack = ref([])
    const vulnsShown = computed(() => opened.vulns ? o.displayVulnerabilities.value : o.displayVulnerabilities.value.slice(0, TAGS_SHOWN))

    // ── last events (signed-in users, like the History page) ──
    const events = ref([])
    const short = (v, n = 60) => { const t = v == null ? '' : String(v); return t.length > n ? t.slice(0, n) + '…' : t }
    const timeline = computed(() => {
        const look = e => ({ ...e, changes: (e.metadata_changes || []).slice(0, 4), text: e.description && e.description !== e.title ? short(e.description, 140) : '',
                             ...(e.new_content && e.old_content ? lineCount(e.old_content, e.new_content) : { plus: 0, minus: 0 }),
                             ago: window.dayjs(e.created_at).fromNow(), full: new Date(e.created_at).toLocaleString() })
        // an update refused by someone keeps its diff, but changed nothing; tags added in bulk only have a sentence
        const refused = e => (e.description || '').trim().toLowerCase() === 'rejected' ? { ...e, title: 'Update rejected', description: '', level: 'warning', icon: 'fa-solid fa-xmark' }
            : /^Bulk-tagged with/.test(e.description || '') ? { ...e, title: 'Tags added', description: e.description.replace(/^Bulk-tagged with:?\s*/, ''), icon: 'fa-solid fa-tag' } : e
        const list = events.value.slice(0, EVENTS_SHOWN).map(refused).map(look), r = o.currentRule.value
        // where it all started, always there (old rules have no "created" event, visitors see no event)
        if (r.creation_date && !events.value.some(e => e.change_type === 'created')) {
            const d = window.dayjs.utc(r.creation_date)
            list.push({ uuid: 'added', title: 'Added to Rulezet', icon: 'fa-solid fa-plus', level: 'success', actor: { id: r.user_id, name: r.editor, avatar: r.editor_avatar }, changes: [], ago: d.fromNow(), full: d.local().format('D MMM YYYY, HH:mm') })
        }
        return list.slice(0, EVENTS_SHOWN)
    })
    // a click on an event opens that change in the Versions tab (a proposal: its discussion)
    const entry = ref('')
    async function openEvent(e) {
        if (e.proposal_id) { location.href = '/rule/proposal_content_discuss?id=' + e.proposal_id; return }
        entry.value = ''; await nextTick()          // the same event twice opens it twice
        entry.value = e.uuid === 'added' || e.change_type === 'created' ? 'created' : String(e.uuid).startsWith('upd-') ? String(e.uuid).slice(4) : 'activity'
        show('versions')
    }

    // ── description: a few lines, the rest on demand ──
    const descBox = ref(null), descLong = ref(false), descOpen = ref(false)
    const measure = async () => { await nextTick(); const el = descBox.value; if (el && !descOpen.value) descLong.value = el.scrollHeight > el.clientHeight + 4 }
    watch(descBox, measure)
    watch(() => o.currentRule.value.description, measure)

    onMounted(async () => {
        fetch('/attack/rule/' + o.ruleId).then(r => r.json()).then(d => { attack.value = Array.isArray(d) ? d : [] }).catch(() => {})
        if (o.signedIn) fetch('/rule/history_data/' + o.ruleId).then(r => r.json()).then(d => { events.value = (d.items || []).filter(e => e.title !== e.action).map(e => ({ ...e, icon: (e.icon || '').includes('fa-sparkles') ? 'fa-solid fa-plus' : e.icon })) }).catch(() => {})
    })

    const scoreLevel = computed(() => {
        const s = o.currentRule.value.quality_score
        if (s == null) return { label: 'Not scored yet', cls: '' }
        return s >= 80 ? { label: 'Excellent', cls: 'is-good' } : s >= 60 ? { label: 'Good', cls: 'is-good' } : s >= 40 ? { label: 'Fair', cls: 'is-mid' } : { label: 'Needs work', cls: 'is-low' }
    })
    // the score counts up once, the bar with it
    const scoreShown = ref(0)
    const still = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    watch(() => o.currentRule.value.quality_score, to => {
        to = Math.round(to || 0)
        const from = scoreShown.value, t0 = performance.now()
        if (still || from === to) { scoreShown.value = to; return }
        const step = t => { const k = Math.min(1, (t - t0) / 700); scoreShown.value = Math.round(from + (to - from) * (1 - (1 - k) ** 3)); if (k < 1) requestAnimationFrame(step) }
        requestAnimationFrame(step)
    }, { immediate: true })

    // how it was written: said by its owner, else an AI named in the rule, else not known
    const writtenWith = computed(() => {
        const r = o.currentRule.value
        return { human: { label: 'By a human', icon: 'fa-solid fa-user-pen', cls: 'is-human' }, ai: { label: 'With AI', icon: 'fa-solid fa-robot', cls: 'is-ai' },
                 human_ai: { label: 'By a human with AI', icon: 'fa-solid fa-user-gear', cls: 'is-both' } }[r.written_with]
            || (r.ai_writers && r.ai_writers.length ? { label: 'With', icon: 'fa-solid fa-robot', cls: 'is-plain' } : { label: 'Not said', icon: 'fa-solid fa-user-pen', cls: 'is-plain' })
    })
    const copiedId = ref('')
    function copyId(which, text) {
        navigator.clipboard.writeText(text).then(() => { copiedId.value = which; setTimeout(() => { copiedId.value = '' }, 1600) }, () => create_message('Could not copy.', 'danger-subtle'))
    }
    const known = v => v && v !== 'Unknown' && v !== 'None'

    return { view, part, quality, aiDialog, seen, show, format, formats, shownFormat, pickFormat, codeLines, isCut, expanded, searching, copied, copyCode, copiedId, copyId, scoreShown, writtenWith,
             tagGroups, attack, vulnsShown, opened, TAGS_SHOWN, timeline, entry, openEvent, short, descBox, descLong, descOpen, scoreLevel, known }
}
