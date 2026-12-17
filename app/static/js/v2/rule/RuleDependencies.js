/**
 * Rulezet v2 — rule page, tab Dependencies (?tab=dependencies; "Linked rules" in the classic interface): the rules this
 * one needs to work, the rules that need it, and the ones only linked to it. As lists, or as a diagram
 * (js/rule_relation/dependencyFlow.js). Data: /rule_relation/rule/<id> and /rule_relation/rule/<id>/dependencies.
 *   props: ruleId · CSS: css/v2/rule/rule_tabs.css (.rp-*)
 */
import DependencyFlow from '/static/js/rule_relation/dependencyFlow.js'
import FormatChip from '/static/js/rule/formatChip.js'
const { ref, computed, watch, onMounted, onBeforeUnmount, nextTick } = Vue

// why one rule needs / names another: [seen from the rule that needs, seen from the rule needed]
const WHY = {
    yara_condition_ref: ['named in its condition', 'names this rule in its condition'], depends_on: ['needed, said by a person', 'needs this rule, said by a person'], rule_ref: ['used by its rule() part', 'uses this rule in its rule() part'],
    if_sid: ['its parent (if_sid)', 'has this rule as parent (if_sid)'], if_matched_sid: ['its parent (if_matched_sid)', 'has this rule as parent (if_matched_sid)'], if_group: ['its parent group (if_group)', 'waits for the group of this rule (if_group)'], if_matched_group: ['its parent group (if_matched_group)', 'waits for the group of this rule (if_matched_group)'],
    sigma_correlation: ['combined by this correlation', 'combines this rule in a correlation'], flowbits: ['sets the flowbit it waits for', 'waits for a flowbit this rule sets'], xbits: ['sets the xbit it waits for', 'waits for an xbit this rule sets'], hostbits: ['sets the hostbit it waits for', 'waits for a hostbit this rule sets'],
    sigma_filter: ['filtered by this rule', 'filters this rule'], sigma_related: ['named as related', 'names this rule as related'], references: ['referenced', 'references this rule'], related: ['related', 'related'], variant_of: ['this rule is a variant of it', 'a variant of this rule'], duplicate_of: ['this rule is a duplicate of it', 'a duplicate of this rule'],
}
const SHOWN = 10

export default {
    name: 'RuleDependencies',
    components: { DependencyFlow, FormatChip },
    props: { ruleId: { type: Number, required: true } },
    setup(props) {
        const deps = ref(null), links = ref(null), failed = ref(false), view = ref('list'), q = ref(''), depth = ref(0), sides = ref({ requires: true, required_by: true }), full = ref(false), more = ref({})
        const why = (type, back) => (WHY[type] || [type, type])[back ? 1 : 0]
        const by = role => (deps.value ? deps.value.nodes : []).filter(n => n.role === role).sort((a, b) => a.depth - b.depth || a.title.localeCompare(b.title))
        const title = id => ((deps.value ? deps.value.nodes : []).find(n => n.id === id) || {}).title
        const reason = n => {
            if (n.depth > 1) return (n.role === 'requires' ? 'needed by ' : 'needs ') + title(n.via)
            const e = deps.value.edges.find(x => n.role === 'requires' ? x.from === props.ruleId && x.to === n.id : x.to === props.ruleId && x.from === n.id)
            return e ? why(e.type, n.role !== 'requires') : ''
        }
        const groups = computed(() => {
            if (!deps.value || !links.value) return []
            const inGraph = new Set(deps.value.nodes.map(n => n.id)), others = new Map()
            for (const [dir, back] of [['outgoing', false], ['incoming', true]]) for (const r of links.value[dir] || []) if (!inGraph.has(r.rule_id) && !others.has(r.rule_id)) others.set(r.rule_id, { id: r.rule_id, title: r.rule_title, format: r.rule_format, why: r.note || why(r.relation_type, back) })
            const t = q.value.trim().toLowerCase(), row = n => ({ id: n.id, title: n.title, format: n.format, why: reason(n), far: n.depth > 1 })
            return [{ key: 'needs', title: 'This rule needs', what: 'Without them it does not compile or never fires.', icon: 'fa-solid fa-arrow-right', rows: by('requires').map(row) },
                    { key: 'needed', title: 'Needed by', what: 'These rules stop working without this one.', icon: 'fa-solid fa-arrow-left', rows: by('required_by').map(row) },
                    { key: 'other', title: 'Also linked', what: 'Close to this rule, each one works alone.', icon: 'fa-solid fa-link', rows: [...others.values()] }]
                .map(g => ({ ...g, total: g.rows.length, rows: t ? g.rows.filter(r => r.title.toLowerCase().includes(t)) : g.rows })).filter(g => g.rows.length)
        })
        const total = computed(() => groups.value.reduce((n, g) => n + g.total, 0))
        const maxDepth = computed(() => deps.value ? Math.max(0, ...deps.value.nodes.map(n => n.depth)) : 0)
        const graph = computed(() => {
            const nodes = (deps.value ? deps.value.nodes : []).filter(n => n.role === 'self' || (sides.value[n.role] && (!depth.value || n.depth <= depth.value))), ids = new Set(nodes.map(n => n.id))
            return { nodes, edges: (deps.value ? deps.value.edges : []).filter(e => ids.has(e.from) && ids.has(e.to)) }
        })
        watch(full, on => { document.documentElement.classList.toggle('v2-has-drawer', on); nextTick(() => window.dispatchEvent(new Event('resize'))) })
        const key = e => { if (e.key === 'Escape') full.value = false }
        onMounted(async () => {
            document.addEventListener('keydown', key)
            try { [deps.value, links.value] = await Promise.all(['/dependencies', ''].map(p => fetch('/rule_relation/rule/' + props.ruleId + p).then(r => { if (!r.ok) throw r; return r.json() }))) } catch { failed.value = true }
        })
        onBeforeUnmount(() => document.removeEventListener('keydown', key))
        return { SHOWN, deps, links, failed, view, q, depth, sides, full, more, groups, total, maxDepth, graph }
    },
    template: `
<div class="rt">
    <header class="v2-sec rt-head"><h2>Dependencies</h2>
        <span v-if="deps && deps.nodes.length > 1" class="rt-do"><a v-if="deps.required_by_count" class="imp-btn" :href="'/rule_relation/rule/' + ruleId + '/dependencies/download?include=all'" title="A zip with the rules it needs and the rules that need it">Everything ({{ deps.nodes.length }})</a>
            <a v-if="deps.requires_count" class="imp-btn imp-btn--main" :href="'/rule_relation/rule/' + ruleId + '/dependencies/download'" title="A zip with this rule and every rule it needs"><i class="fa-solid fa-download"></i>Download with what it needs ({{ deps.requires_count + 1 }})</a></span></header>
    <p class="rt-what"><template v-if="deps && deps.requires_count">This rule does not work alone: it needs {{ deps.requires_count }} other rule{{ deps.requires_count > 1 ? 's' : '' }}. Take them together.</template><template v-else-if="deps">This rule works alone.</template><template v-else>The rules this one works with.</template></p>

    <div v-if="failed" class="rt-empty"><i class="fa-solid fa-triangle-exclamation"></i><b>The links of this rule could not be read</b></div>
    <div v-else-if="!deps || !links" class="rt-sheet" aria-busy="true"><div v-for="n in 3" :key="n" class="rt-row"><span class="rd-sk" style="width:45%"></span></div></div>
    <div v-else-if="!total && !q" class="rt-empty"><i class="fa-solid fa-sitemap"></i><b>No link with another rule</b><p>It needs no other rule, and no rule needs it.</p></div>
    <template v-else>
        <div class="rt-tools"><span v-if="deps.nodes.length > 1" class="rv-modes"><button type="button" :class="{ 'is-on': view === 'list' }" @click="view = 'list'"><i class="fa-solid fa-list"></i>List</button><button type="button" :class="{ 'is-on': view === 'graph' }" @click="view = 'graph'"><i class="fa-solid fa-sitemap"></i>Diagram</button></span>
            <label v-if="deps.nodes.length > 6 || q" class="rt-search"><i class="fa-solid fa-magnifying-glass"></i><input type="search" v-model="q" placeholder="Find a rule…" aria-label="Find a rule"></label>
            <template v-if="view === 'graph'"><button v-if="deps.requires_count && deps.required_by_count" type="button" class="v2-quick" :class="{ 'is-on': sides.requires }" @click="sides.requires = !sides.requires">Needs <b>{{ deps.requires_count }}</b></button><button v-if="deps.requires_count && deps.required_by_count" type="button" class="v2-quick" :class="{ 'is-on': sides.required_by }" @click="sides.required_by = !sides.required_by">Needed by <b>{{ deps.required_by_count }}</b></button>
                <select v-if="maxDepth > 1" v-model.number="depth" aria-label="Levels"><option :value="0">Every level</option><option :value="1">Direct only</option><option v-for="d in maxDepth - 2" :key="d" :value="d + 1">Up to {{ d + 1 }} levels</option></select>
                <button type="button" class="imp-btn rp-full" @click="full = true"><i class="fa-solid fa-expand"></i>Full screen</button></template></div>
        <div v-if="view === 'graph'" class="rp-graph" :class="{ 'is-full': full }"><button v-if="full" type="button" class="imp-btn rp-close" @click="full = false"><i class="fa-solid fa-compress"></i>Close</button>
            <dependency-flow :nodes="graph.nodes" :edges="graph.edges" :root-id="ruleId" :search="q"></dependency-flow></div>
        <template v-else><section v-for="g in groups" :key="g.key" class="rp-group"><h3><i :class="g.icon"></i>{{ g.title }} <b>{{ g.total }}</b><small>{{ g.what }}</small></h3>
            <div class="rt-sheet"><a v-for="r in more[g.key] || q ? g.rows : g.rows.slice(0, SHOWN)" :key="r.id" :href="'/rule/detail_rule/' + r.id" class="rt-row is-link rp-row"><format-chip :format="r.format" plain></format-chip><span class="rt-main"><b>{{ r.title }}</b><small>{{ r.why }}</small></span><span v-if="r.far" class="v2-pill is-off" title="Not directly: through another rule">Indirect</span><i class="fa-solid fa-chevron-right rt-go"></i></a></div>
            <button v-if="!q && g.rows.length > SHOWN" type="button" class="rd-link rv-more" @click="more[g.key] = !more[g.key]">{{ more[g.key] ? 'Show less' : 'Show all ' + g.total }}</button></section>
            <div v-if="!groups.length" class="rt-empty"><b>No rule with that name</b></div></template>
        <p v-if="deps.truncated" class="rt-what">Only the first {{ deps.nodes.length }} rules are shown.</p>
    </template>
</div>`,
}
