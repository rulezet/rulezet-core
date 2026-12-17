/**
 * Rulezet v2 — rule page, tab Samples (?tab=samples, &result=<id> = an older test): the rule run on sample sets — the
 * verdict, every sample (the problems first) and, beside them, the rule with what each of its strings matched in the
 * sample that is open. Same data as the classic page, as JSON: GET /rule/detail_rule/<id>/samples_data?result=
 *   props: ruleId, canTest (owner / admin of a YARA rule: the link to the editor) · CSS: css/v2/rule/rule_tabs.css (.ro-*)
 */
const { ref, computed, watch, onMounted, nextTick } = Vue

const OUTCOMES = {       // label, icon, colour class, order in the list: what is wrong comes first
    false_positive: ['False positive', 'fa-solid fa-triangle-exclamation', 'is-closed'], missed: ['Missed', 'fa-solid fa-eye-slash', 'is-open'], error: ['Error', 'fa-solid fa-bug', 'is-closed'], timeout: ['Too slow', 'fa-solid fa-hourglass-end', 'is-open'],
    detected: ['Detected', 'fa-solid fa-bullseye', 'is-accepted'], matched: ['Matched', 'fa-solid fa-crosshairs', ''], clean: ['Clean, as expected', 'fa-solid fa-check', 'is-accepted'], not_matched: ['No match', 'fa-solid fa-minus', ''], pending: ['Not run', 'fa-regular fa-clock', ''],
}
const ORDER = Object.keys(OUTCOMES), STEP = 30
const EXPECTED = { match: 'should match', no_match: 'should not match, it is a clean file', unknown: 'has no expected result' }
const bytes = h => (h || '').match(/../g) || []
const ascii = h => bytes(h).map(b => { const c = parseInt(b, 16); return c >= 32 && c < 127 ? String.fromCharCode(c) : '·' }).join('')
const spaced = h => bytes(h).join(' ')
const hex = n => '0x' + Number(n).toString(16).padStart(4, '0')
const size = n => n < 1024 ? n + ' B' : n < 1048576 ? (n / 1024).toFixed(1) + ' KB' : (n / 1048576).toFixed(1) + ' MB'
// a rule written on one line is spread out: sections, strings
const spread = t => t.includes('\n') ? t : t.replace(/\s*(\b(?:meta|strings|condition)\s*:)/g, '\n    $1').replace(/\s+(\$\w*\s*=)/g, '\n        $1').replace(/\{\s*\n/, '{\n').replace(/\s*\}\s*$/, '\n}')

export default {
    name: 'RuleSamples',
    props: { ruleId: { type: Number, required: true }, canTest: Boolean },
    setup(props) {
        const data = ref(null), failed = ref(false), filter = ref('all'), q = ref(''), only = ref(null), open = ref(null), focus = ref(null), shown = ref(STEP)
        async function load(result) {
            failed.value = false
            try {
                const r = await fetch(`/rule/detail_rule/${props.ruleId}/samples_data${result ? '?result=' + result : ''}`); if (!r.ok) throw r
                data.value = await r.json()
            } catch { failed.value = true; return }
            const url = new URL(location.href); result ? url.searchParams.set('result', result) : url.searchParams.delete('result'); if (url.searchParams.get('tab') === 'samples') window.history.replaceState(null, '', url)
            filter.value = 'all'; q.value = ''; only.value = null; open.value = null
            const first = list.value.find(s => s.hits.length); if (first) toggle(first)
        }
        const key = s => s.set + ':' + s.sha256 + ':' + s.label
        const all = computed(() => data.value ? data.value.samples : [])
        const filters = computed(() => ORDER.map(k => ({ key: k, label: OUTCOMES[k][0], n: all.value.filter(s => s.outcome === k).length })).filter(f => f.n))
        const list = computed(() => {
            const t = q.value.trim().toLowerCase()
            return all.value.filter(s => (filter.value === 'all' || s.outcome === filter.value) && (!only.value || s.hits.some(h => h.item === only.value)) && (!t || [s.label, s.set_name, s.sha256].some(v => (v || '').toLowerCase().includes(t))))
                .slice().sort((a, b) => ORDER.indexOf(a.outcome) - ORDER.indexOf(b.outcome))
        })
        watch([filter, q, only], () => { shown.value = STEP })
        const current = computed(() => all.value.find(s => key(s) === open.value) || null)
        function toggle(s) { open.value = open.value === key(s) ? null : key(s); focus.value = null }
        const groups = s => { const by = {}; for (const h of s.hits) (by[h.item || 'condition'] ||= { item: h.item || 'condition', hits: [] }).hits.push(h); return Object.values(by) }
        const strings = computed(() => Object.fromEntries((data.value ? data.value.strings : []).map(s => [s.id, s])))
        const code = computed(() => spread(data.value && data.value.rule_text || '').split('\n').map(text => { const m = text.match(/^\s*(\$\w*)\s*=/); return { text, id: m ? m[1] : null } }))
        const hitsOf = id => current.value ? current.value.hits.filter(h => h.item === id) : []
        async function reveal(id) { focus.value = id; await nextTick(); const box = document.querySelector('.ro-code'), line = box && box.querySelector(`[data-string="${CSS.escape(id)}"]`); if (line) box.scrollTo({ top: Math.max(0, line.offsetTop - box.clientHeight / 3), behavior: 'smooth' }) }
        const date = d => (d || '').slice(0, 16).replace('T', ' ')
        const verdict = computed(() => {
            const l = data.value && data.value.latest; if (!l) return null
            const s = n => n === 1 ? '' : 's'
            if (l.false_positives) return { bad: true, title: `Fires on ${l.false_positives} clean file${s(l.false_positives)}` }
            return { bad: !!l.missed, title: l.missed ? `Misses ${l.missed} sample${s(l.missed)} it should find` : l.detected ? `Finds its ${l.detected} sample${s(l.detected)}, and no clean file` : `Quiet on ${l.total} sample${s(l.total)}` }
        })
        onMounted(() => load(Number(new URLSearchParams(location.search).get('result')) || null))
        return { OUTCOMES, EXPECTED, STEP, data, failed, filter, q, only, open, focus, shown, load, key, all, filters, list, current, toggle, groups, strings, code, hitsOf, reveal, date, verdict, ascii, spaced, hex, size }
    },
    template: `
<div class="rt">
    <header class="v2-sec rt-head"><h2>Samples</h2><span v-if="canTest" class="rt-do"><a :href="'/rule/edit_rule/' + ruleId + '?editor=yara'" class="imp-btn imp-btn--main"><i class="fa-solid fa-vial"></i>{{ data && data.latest ? 'Test again' : 'Test it' }}</a></span></header>
    <p class="rt-what">The rule run on files in a closed sandbox: what it finds, what it misses, and the clean files it fires on.</p>
    <div v-if="failed" class="rt-empty"><i class="fa-solid fa-triangle-exclamation"></i><b>The tests could not be read</b></div>
    <div v-else-if="!data" class="rt-sheet" aria-busy="true"><div v-for="n in 4" :key="n" class="rt-row"><span class="rd-sk" style="width:50%"></span></div></div>
    <template v-else>
        <div v-if="data.history.length" class="ro-top"><div v-if="verdict" class="ro-verdict" :class="{ 'is-bad': verdict.bad }"><i class="fa-solid" :class="verdict.bad ? 'fa-triangle-exclamation' : 'fa-circle-check'"></i><div><b>{{ verdict.title }}</b>
                <small>{{ data.latest.total }} samples: {{ data.latest.detected }} found, {{ data.latest.missed }} missed, {{ data.latest.false_positives }} false positive{{ data.latest.false_positives === 1 ? '' : 's' }}</small></div></div>
            <label v-if="data.history.length > 1 || !data.latest" class="ro-tests">Test<select :value="data.selected_id || ''" @change="load(Number($event.target.value) || null)"><option v-if="!data.latest" value="" disabled>Choose an older one</option><option v-for="h in data.history" :key="h.id" :value="h.id">{{ date(h.created_at) }} · {{ h.current ? 'this version' : 'older version' }} · {{ h.false_positives }} false positive{{ h.false_positives === 1 ? '' : 's' }}</option></select></label></div>
        <div v-if="!data.latest" class="rt-empty"><i class="fa-solid fa-vial"></i><b>{{ data.history.length ? 'This version was not tested yet' : 'Not tested yet' }}</b><p>{{ data.history.length ? 'The rule changed since its last test. The older tests are in the list above.' : 'A rule made with the YARA editor is tested before it is saved.' }}</p></div>
        <template v-else>
            <p v-if="!data.is_current" class="ro-old"><i class="fa-solid fa-clock-rotate-left"></i>A test of an older version of the rule. {{ data.text_missing ? 'Its text is no longer known.' : 'The text shown is that version.' }} <button type="button" class="rd-link" @click="load()">Back to the current one</button></p>
            <div class="ro-sets"><span v-for="s in data.sets" :key="s.id"><b>{{ s.name }}</b>{{ s.total }} {{ s.kind }}<em v-if="s.false_positive"> · {{ s.false_positive }} false positive{{ s.false_positive > 1 ? 's' : '' }}</em><em v-if="s.missed"> · {{ s.missed }} missed</em></span></div>
            <div class="rt-tools"><span class="rt-pills"><button type="button" class="v2-quick" :class="{ 'is-on': filter === 'all' }" @click="filter = 'all'">All <b>{{ all.length }}</b></button><button v-for="f in filters" :key="f.key" type="button" class="v2-quick" :class="{ 'is-on': filter === f.key }" @click="filter = f.key">{{ f.label }} <b>{{ f.n }}</b></button>
                    <button v-if="only" type="button" class="v2-quick is-on" title="Remove this filter" @click="only = null">matched by {{ only }} <i class="fa-solid fa-xmark"></i></button></span>
                <label class="rt-search"><i class="fa-solid fa-magnifying-glass"></i><input type="search" v-model="q" placeholder="Search a file, a set, a SHA-256…" aria-label="Search the samples"></label></div>
            <div class="ro"><div class="ro-list">
                <div v-if="!list.length" class="rt-empty"><b>No sample matches</b></div>
                <div v-else class="rt-sheet"><section v-for="s in list.slice(0, shown)" :key="key(s)" class="rt-item">
                    <button type="button" class="rt-row is-link ro-row" :class="{ 'is-open': open === key(s) }" :aria-expanded="open === key(s)" @click="toggle(s)"><span class="rt-state" :class="OUTCOMES[s.outcome][2]" :title="OUTCOMES[s.outcome][0]"><i :class="OUTCOMES[s.outcome][1]"></i></span>
                        <span class="rt-main"><b>{{ s.label }}</b><small>{{ OUTCOMES[s.outcome][0] }} · {{ s.set_name }}<template v-if="s.hits.length"> · {{ groups(s).map(g => g.item).slice(0, 4).join(', ') }}</template></small></span><i class="fa-solid rt-go" :class="open === key(s) ? 'fa-chevron-up' : 'fa-chevron-down'"></i></button>
                    <div v-if="open === key(s)" class="ro-detail"><p>This file {{ EXPECTED[s.expected] || s.expected }}.<template v-if="s.size != null"> Size: {{ size(s.size) }}.</template><template v-if="s.time_ms != null"> Scan: {{ s.time_ms }} ms.</template></p><code v-if="s.sha256">{{ s.sha256 }}</code>
                        <p v-if="!s.hits.length">The rule did not fire on it.</p>
                        <div v-for="g in groups(s)" :key="g.item" class="ro-hit"><button type="button" class="ro-string" title="Show it in the rule" @click="reveal(g.item)">{{ g.item }} <span>{{ g.hits.length }} match{{ g.hits.length > 1 ? 'es' : '' }}</span></button>
                            <div v-for="(h, i) in g.hits.slice(0, 5)" :key="i" class="ro-bytes"><em>{{ h.where && h.where.offset != null ? hex(h.where.offset) : '' }}</em><div><span>{{ ascii(h.before) }}</span><mark>{{ ascii(h.data) }}</mark><span>{{ ascii(h.after) }}</span><br><span>{{ spaced(h.before) }} </span><mark>{{ spaced(h.data) }}</mark><span> {{ spaced(h.after) }}</span></div></div>
                            <small v-if="g.hits.length > 5">and {{ g.hits.length - 5 }} more</small></div>
                        <small v-if="s.hit_count > s.hits.length">{{ s.hit_count - s.hits.length }} other matches were not kept.</small></div>
                </section></div>
                <button v-if="list.length > shown" type="button" class="rd-link rv-more" @click="shown += STEP">Show more ({{ list.length - shown }})</button></div>
            <aside class="ro-rule"><header><b>The rule</b><small>{{ current ? 'what matched in ' + current.label : 'open a sample to see what matched' }}</small></header>
                <div class="ro-code"><div v-for="(l, i) in code" :key="i" :data-string="l.id" :class="{ 'is-string': l.id, 'is-hit': l.id && hitsOf(l.id).length, 'is-focus': l.id && focus === l.id }"><span>{{ i + 1 }}</span><pre>{{ l.text }}</pre>
                    <button v-if="l.id && strings[l.id]" type="button" :disabled="!strings[l.id].samples" :title="strings[l.id].samples ? 'Only the samples matched by ' + l.id : l.id + ' never matched'" @click="only = only === l.id ? null : l.id">{{ hitsOf(l.id).length ? '×' + hitsOf(l.id).length : strings[l.id].samples ? strings[l.id].samples + ' file' + (strings[l.id].samples > 1 ? 's' : '') : 'never' }}</button></div></div></aside></div>
        </template>
    </template>
</div>`,
}
