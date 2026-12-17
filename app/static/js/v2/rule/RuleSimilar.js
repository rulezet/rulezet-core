/**
 * Rulezet v2 — rule page, tab Similar (?tab=similar, &compare_with=<rule id> opens one): the rules whose text looks like
 * this one, closest first; "Compare" shows the two texts side by side under the row.
 *   props: ruleId, csrfToken, signedIn (the list is for signed-in users, as in the classic page)
 *   data: GET /rule/similar_detail/<id> · POST /rule/similar_rules/update {mode: 'partial', selected_ids: [id]}
 */
import DiffViewer from '/static/js/components/diff-viewer.js'
import PaginationComponent from '/static/js/rule/paginationComponent.js'
import FormatChip from '/static/js/rule/formatChip.js'
import { create_message } from '/static/js/toaster.js'
const { ref, computed, onMounted } = Vue

export default {
    name: 'RuleSimilar',
    components: { DiffViewer, FormatChip, 'pagination-component': PaginationComponent },
    props: { ruleId: { type: Number, required: true }, csrfToken: { type: String, default: '' }, signedIn: Boolean },
    setup(props) {
        const items = ref(null), total = ref(0), page = ref(1), pages = ref(1), open = ref(null), busy = ref(false), failed = ref(false), phone = window.innerWidth < 900
        async function load(p = 1) {
            try {
                const r = await fetch(`/rule/similar_detail/${props.ruleId}?page=${p}&per_page=20`); if (!r.ok) throw r
                const d = await r.json()
                items.value = d.items; total.value = d.total; page.value = d.current_page; pages.value = d.total_pages || 1
            } catch { failed.value = true; items.value = [] }
        }
        async function compute() {
            busy.value = true
            try {
                const r = await fetch('/rule/similar_rules/update', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': props.csrfToken }, body: JSON.stringify({ mode: 'partial', selected_ids: [props.ruleId] }) }), d = await r.json()
                if (r.status === 201 && d.session_uuid) location.href = '/rule/similar_loading/' + d.session_uuid
                else create_message(d.message || 'The search could not be started.', 'danger-subtle')
            } catch { create_message('The search could not be started.', 'danger-subtle') } finally { busy.value = false }
        }
        const pct = x => Math.round(x.score * (x.score <= 1 ? 100 : 1))
        const look = n => n >= 95 ? ['Almost the same text', 'is-low'] : n >= 80 ? ['Very close', 'is-mid'] : ['Some parts in common', 'is-blue']
        onMounted(async () => {
            if (!props.signedIn) return
            await load()
            const c = Number(new URLSearchParams(location.search).get('compare_with'))
            if (c && items.value.some(x => x.rule_id === c)) open.value = c
        })
        return { items, total, page, pages, open, busy, failed, phone, load, compute, pct, look, close: computed(() => (items.value || []).filter(x => pct(x) >= 95).length) }
    },
    template: `
<div class="rt">
    <header class="v2-sec rt-head"><h2>Similar rules</h2><span v-if="signedIn" class="rt-do"><button type="button" class="imp-btn" :disabled="busy" title="Compare this rule with the others again" @click="compute"><i class="fa-solid fa-rotate" :class="{ 'fa-spin': busy }"></i>Search again</button></span></header>
    <p class="rt-what">Rules whose text looks like this one, the closest first.<template v-if="close"> {{ close }} {{ close > 1 ? 'are' : 'is' }} almost the same.</template></p>
    <div v-if="!signedIn" class="rt-empty"><i class="fa-solid fa-code-compare"></i><b>Log in to see the similar rules</b><a href="/account/login" class="rd-link">Log in</a></div>
    <div v-else-if="!items" class="rt-sheet" aria-busy="true"><div v-for="n in 4" :key="n" class="rt-row"><span class="rd-sk" style="width:50%"></span></div></div>
    <div v-else-if="!items.length" class="rt-empty"><i class="fa-solid fa-code-compare"></i><b>{{ failed ? 'The similar rules could not be read' : 'No similar rule known' }}</b><p v-if="!failed">Either it is unique, or it was never compared with the others.</p></div>
    <div v-else class="rt-sheet"><section v-for="x in items" :key="x.rule_id" class="rt-item">
        <div class="rt-row rs-row"><span class="rs-score" :class="look(pct(x))[1]"><b>{{ pct(x) }}%</b><span><i :style="{ width: pct(x) + '%' }"></i></span></span>
            <div class="rt-main"><a class="rt-title" :href="'/rule/detail_rule/' + x.rule_id">{{ x.rule_b_data.title }}</a>
                <small>{{ look(pct(x))[0] }} · by {{ x.rule_b_data.author && x.rule_b_data.author !== 'Unknown' ? x.rule_b_data.author : x.rule_b_data.editor }}<template v-if="x.rule_b_data.source === x.rule_a_data.source"> · same source</template></small></div>
            <span class="rt-end"><format-chip :format="x.rule_b_data.format" plain></format-chip><button type="button" class="imp-btn rd-btn" :class="{ 'is-on': open === x.rule_id }" :aria-expanded="open === x.rule_id" @click="open = open === x.rule_id ? null : x.rule_id"><i class="fa-solid fa-code-compare"></i>{{ open === x.rule_id ? 'Close' : 'Compare' }}</button></span></div>
        <div v-if="open === x.rule_id" class="rv-main rs-diff"><diff-viewer :initial-left="x.rule_a_data.to_string" :initial-right="x.rule_b_data.to_string" left-label="This rule" :right-label="x.rule_b_data.title" :initial-view="phone ? 'unified' : 'split'" mode="read"></diff-viewer></div>
    </section></div>
    <pagination-component v-if="pages > 1" class="mt-3" :current-page="page" :total-pages="pages" @change-page="load"></pagination-component>
</div>`,
}
