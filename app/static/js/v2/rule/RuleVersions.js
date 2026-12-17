/**
 * Rulezet v2 — rule page, tab Versions (?tab=versions&from=2&to=4): every text this rule had, oldest = revision 1, and
 * what changed between any two of them. A click on a revision compares it with the one before; "From" and "To" take any
 * pair. Changes of tags, title, licence… made without touching the text are listed under the revision they came after: a
 * click on one shows that change alone, never the text.
 * Below: what else happened (proposals, comments, scope…), for signed-in users like the classic History page.
 *   props: ruleId, rule (the current rule), canDelete, signedIn, csrfToken, entry (what to open: the id of a recorded
 *          change, 'created' or 'activity')
 *   data: /rule/get_rules_page_history_ (accepted changes), /rule/history_data (activity)
 * CSS: css/v2/rule/rule_tabs.css (.rv-*).
 */
import DiffViewer from '/static/js/components/diff-viewer.js'
import CodeViewer from '/static/js/components/code-viewer.js'
import UserChip from '/static/js/components/UserChip.js'
import { create_message } from '/static/js/toaster.js'
const { ref, computed, watch, nextTick, onMounted } = Vue

const HOW = { created: 'First text', ownership: 'New owner', metadata: 'Details changed', mixed: 'Text and details changed', content: 'Text changed' }
const PROPOSAL = ['rule.propose_edit', 'rule.proposal_approved', 'rule.proposal_rejected']
const short = (v, n = 70) => { const t = v == null || v === '' ? '—' : String(v); return t.length > n ? t.slice(0, n) + '…' : t }
const norm = t => String(t || '').replace(/\r\n?/g, '\n').trim()

export default {
    name: 'RuleVersions',
    components: { DiffViewer, CodeViewer, UserChip },
    props: { ruleId: { type: [Number, String], required: true }, rule: { type: Object, required: true }, canDelete: Boolean, signedIn: Boolean, csrfToken: { type: String, default: '' }, entry: { type: String, default: '' } },
    setup(props) {
        const rows = ref(null), activity = ref([]), allActivity = ref(false), from = ref(0), to = ref(0), mode = ref('changes'), note = ref(null), copied = ref(false)
        const phone = window.innerWidth < 900

        async function load() {
            const out = []
            try {
                for (let page = 1, pages = 1; page <= pages && page <= 10; page++) {
                    const d = await fetch(`/rule/get_rules_page_history_?page=${page}&per_page=100&rule_id=${props.ruleId}`).then(r => r.json())
                    out.push(...(d.rule || [])); pages = d.total_pages || 1
                }
            } catch { create_message('The versions could not be read.', 'danger-subtle') }
            rows.value = [...new Map(out.map(r => [r.id, r])).values()].sort((a, b) => a.id - b.id)
        }

        // the recorded changes → the texts the rule had; a change of details only belongs to the revision before it
        const versions = computed(() => {
            const list = [], add = v => list.push({ changes: [], notes: [], ...v })
            for (const r of rows.value || []) {
                const before = r.old_content, after = r.new_content
                const bulk = /^Bulk-tagged with:?\s*/, step = { id: r.id, when: r.analyzed_at, who: r.analyzed_by_name, whoId: r.analyzed_by_user_id, avatar: r.analyzed_by_avatar, version: r.version, how: bulk.test(r.message || '') ? 'Tags added' : HOW[r.change_type] || (r.manuel_submit ? 'Edited by hand' : 'Updated from its source'), message: r.message && !/^(accepted|Content changes were|Rule created|Metadata updated)/.test(r.message) ? r.message.replace(bulk, '') : '' }
                const created = r.change_type === 'created' && !list.length
                if (!list.length && !created && (before || after)) add({ id: 'first', content: before || after, how: 'First text', first: true })
                if (created) add({ ...step, how: HOW.created, content: after || before })
                else if (after && norm(after) !== norm(before)) add({ ...step, content: after, changes: r.metadata_changes || [] })
                else if (list.length) list[list.length - 1].notes.push({ ...step, changes: r.metadata_changes || [] })
            }
            const now = props.rule.to_string
            if (now != null && rows.value) {
                if (!list.length) add({ id: 'now', content: now, how: HOW.created, when: props.rule.creation_date, who: props.rule.editor, whoId: props.rule.user_id, avatar: props.rule.editor_avatar })
                else if (norm(list[list.length - 1].content) !== norm(now)) add({ id: 'now', content: now, how: 'Text in use today', message: 'Changed without being recorded here.', when: props.rule.last_modif })
            }
            const known = v => v && v !== 'Unknown'
            list.forEach((v, i) => { v.n = i + 1; v.current = i === list.length - 1; if (v.current && known(props.rule.version)) v.version = props.rule.version })
            return list
        })
        const newest = computed(() => [...versions.value].reverse())
        const get = n => versions.value.find(v => v.n === n)
        const left = computed(() => get(from.value)), right = computed(() => get(to.value))
        const name = v => v ? 'Revision ' + v.n + (v.version ? ' · v' + v.version : '') + (v.current ? ' · current' : '') : ''
        // every change of details between the two, oldest first
        const details = computed(() => {
            if (!left.value || !right.value) return []
            const [a, b] = [left.value.n, right.value.n].sort((x, y) => x - y), out = []
            for (const v of versions.value) { if (v.n > a && v.n <= b) out.push(...v.changes); if (v.n >= a && v.n < b) v.notes.forEach(x => out.push(...x.changes)) }
            return out
        })
        function openNote(x) { note.value = x; if (phone) document.querySelector('.rv-main')?.scrollIntoView({ behavior: 'smooth', block: 'start' }) }
        // how the rule arrived, without its text; who: only when known for sure (the owner of today may not be the first one)
        const born = computed(() => {
            const r = props.rule, c = (rows.value || []).find(x => x.change_type === 'created'), moved = (rows.value || []).some(x => x.change_type === 'ownership'), ok = v => v && v !== 'Unknown' && v !== 'None'
            return { id: 'created', how: 'Rule created', changes: [], message: '', when: c ? c.analyzed_at : r.creation_date, ...(c ? { who: c.analyzed_by_name, whoId: c.analyzed_by_user_id, avatar: c.analyzed_by_avatar } : moved ? {} : { who: r.editor, whoId: r.user_id, avatar: r.editor_avatar }),
                facts: [['Added on', window.dayjs(String(c ? c.analyzed_at : r.creation_date).replace(' ', 'T')).format('D MMM YYYY, HH:mm')], ['Author', ok(r.author) && r.author], ['Source', ok(r.source) && r.source], ['Format', r.format], ['Licence', ok(r.license) && r.license]].filter(f => f[1]) }
        })
        function openEntry(id) {
            if (!id || !rows.value) return
            if (id === 'created') return openNote(born.value)
            if (id === 'activity') return nextTick(() => document.querySelector('.rv-else')?.scrollIntoView({ behavior: 'smooth' }))
            const n = Number(id), v = versions.value.find(x => x.id === n)
            if (v) return open(v)
            const x = versions.value.flatMap(y => y.notes).find(y => y.id === n)
            if (x) openNote(x)
        }
        watch(() => props.entry, openEntry)
        function open(v) { note.value = null; to.value = v.n; from.value = v.n > 1 ? v.n - 1 : v.n; if (v.n === 1 || versions.value.length === 1) mode.value = 'text'; else mode.value = 'changes' }
        function swap() { [from.value, to.value] = [to.value, from.value] }
        function start() {
            const p = new URLSearchParams(location.search), f = Number(p.get('from')), t = Number(p.get('to')), last = versions.value.length
            if (!last) return
            open(get(t) || get(last))
            if (get(f)) { from.value = f; mode.value = f === to.value ? 'text' : 'changes' }
        }
        watch([from, to], () => {
            const url = new URL(location.href); if (url.searchParams.get('tab') !== 'versions' || !to.value) return
            url.searchParams.set('from', from.value); url.searchParams.set('to', to.value); window.history.replaceState(null, '', url)
        })
        const copy = () => navigator.clipboard.writeText(right.value.content).then(() => { copied.value = true; setTimeout(() => { copied.value = false }, 1600) }, () => create_message('Could not copy.', 'danger-subtle'))
        async function remove(v) {
            if (!(await window.rzConfirm('Delete this entry of the history? The rule itself does not change.'))) return
            const r = await fetch('/rule/history_update_delete/' + v.id, { method: 'DELETE', headers: { 'X-CSRFToken': props.csrfToken } }), d = await r.json().catch(() => ({}))
            create_message(d.message || 'Not deleted.', r.ok ? 'success-subtle' : 'danger-subtle')
            if (r.ok) { rows.value = rows.value.filter(x => x.id !== v.id); if (versions.value.length) open(get(versions.value.length)) }
        }

        const ago = d => d ? window.dayjs(String(d).replace(' ', 'T')).fromNow() : ''
        const events = computed(() => activity.value.filter(e => e.type === 'activity' && e.title !== e.action))
        const shownEvents = computed(() => allActivity.value ? events.value : events.value.slice(0, 8))
        const actor = e => e.actor || null
        const link = e => e.proposal_id && PROPOSAL.includes(e.action) ? '/rule/proposal_content_discuss?id=' + e.proposal_id : null
        onMounted(async () => {
            await load(); start(); if (props.entry !== 'activity') openEntry(props.entry)
            if (props.signedIn) fetch('/rule/history_data/' + props.ruleId).then(r => r.json()).then(d => { activity.value = d.items || []; if (props.entry === 'activity') openEntry('activity') }).catch(() => {})
        })
        return { note, openNote, born, actor, rows, versions, newest, from, to, left, right, mode, details, name, open, swap, copy, copied, remove, ago, short, phone, events, shownEvents, allActivity, link }
    },
    template: `
<div class="rt">
    <header class="v2-sec rt-head"><h2>Versions</h2><span v-if="rows" class="v2-sec__note">{{ versions.length }} revision{{ versions.length > 1 ? 's' : '' }} of the text</span></header>
    <p class="rt-what">Every text this rule had, and what changed from one to the other.</p>
    <div v-if="!rows" class="rv" aria-busy="true"><div class="rv-list"><span v-for="n in 4" :key="n" class="rd-sk"></span></div><div class="rt-sheet rd-sk-block"><span v-for="n in 8" :key="n" class="rd-sk"></span></div></div>
    <div v-else-if="!versions.length" class="rt-empty"><i class="fa-solid fa-clock-rotate-left"></i><b>No version recorded</b></div>
    <div v-else class="rv">
        <ol class="rv-list" aria-label="Revisions, newest first"><li v-for="v in newest" :key="v.n" :class="{ 'is-to': !note && v.n === to, 'is-from': !note && v.n === from && from !== to }">
            <button type="button" class="rv-item" :aria-current="v.n === to ? 'true' : null" @click="open(v)">
                <span class="rv-top"><b>Revision {{ v.n }}</b><em v-if="v.version">v{{ v.version }}</em><span v-if="v.current" class="v2-pill is-yes">Current</span></span>
                <span class="rv-how">{{ v.how }}</span><small v-if="v.message">{{ v.message }}</small></button>
            <div v-if="v.who || v.when" class="rv-by"><user-chip v-if="v.whoId" :user-id="v.whoId" :username="v.who" :avatar="v.avatar" size="xs"></user-chip><time :title="v.when">{{ ago(v.when) }}</time></div>
            <button v-for="x in [...v.notes].reverse()" :key="x.id" type="button" class="rv-note" :class="{ 'is-on': note && note.id === x.id }" @click="openNote(x)"><i class="fa-solid fa-tag"></i><span>{{ x.changes.length ? x.changes.map(c => c.label).join(', ') + ' changed' : x.how }}<small>{{ x.who }}, {{ ago(x.when) }}</small></span></button>
            <button v-if="canDelete && typeof v.id === 'number'" type="button" class="rt-ico is-del" title="Delete from the history" aria-label="Delete from the history" @click="remove(v)"><i class="fa-solid fa-trash"></i></button>
        </li><li class="rv-born"><button type="button" class="rv-note" :class="{ 'is-on': note && note.id === 'created' }" @click="openNote(born)"><i class="fa-solid fa-plus"></i><span>Rule created<small>{{ born.who ? born.who + ', ' : '' }}{{ ago(born.when) }}</small></span></button></li></ol>

        <div v-if="note" class="rv-main rv-only"><div class="rv-bar"><b class="rv-title">{{ note.how }}</b><user-chip v-if="note.whoId" :user-id="note.whoId" :username="note.who" :avatar="note.avatar" size="xs"></user-chip><time :title="note.when">{{ ago(note.when) }}</time><button type="button" class="rt-ico" title="Back to the text" aria-label="Back to the text" @click="note = null"><i class="fa-solid fa-xmark"></i></button></div>
            <p v-if="note.message">{{ note.message }}</p>
            <div v-if="note.changes.length" class="rv-change" v-for="c in note.changes" :key="c.field"><b>{{ c.label }}</b>
                <div v-if="c.type === 'list'" class="rv-tags"><ins v-for="t in c.added" :key="'a' + t"><i class="fa-solid fa-plus"></i>{{ t }}</ins><del v-for="t in c.removed" :key="'r' + t"><i class="fa-solid fa-minus"></i>{{ t }}</del></div>
                <div v-else class="rv-was"><del><small>Before</small>{{ c.old || '—' }}</del><ins><small>After</small>{{ c.new || '—' }}</ins></div></div>
            <dl v-if="note.facts" class="rv-facts"><div v-for="f in note.facts" :key="f[0]"><dt>{{ f[0] }}</dt><dd>{{ f[1] }}</dd></div></dl>
            <p v-else-if="!note.changes.length && !note.message" class="rt-what">What exactly changed was not recorded at that time.</p></div>
        <div v-else class="rv-main">
            <div class="rv-bar">
                <div class="rv-pair" v-if="versions.length > 1 && mode === 'changes'"><label><span>From</span><select v-model.number="from"><option v-for="v in newest" :key="v.n" :value="v.n" :disabled="v.n === to">{{ name(v) }}</option></select></label>
                    <button type="button" class="rt-ico" title="Swap the two" aria-label="Swap the two" @click="swap"><i class="fa-solid fa-right-left"></i></button>
                    <label><span>To</span><select v-model.number="to"><option v-for="v in newest" :key="v.n" :value="v.n" :disabled="v.n === from">{{ name(v) }}</option></select></label></div>
                <b v-else class="rv-title">{{ name(right) }}</b>
                <span class="rv-modes"><button v-if="versions.length > 1" type="button" :class="{ 'is-on': mode === 'changes' }" @click="mode = 'changes'; from === to && (from = to > 1 ? to - 1 : to + 1)">What changed</button><button type="button" :class="{ 'is-on': mode === 'text' }" @click="mode = 'text'">Full text</button></span>
                <button type="button" class="imp-btn rd-btn" :title="'Copy the text of revision ' + to" @click="copy"><i class="fa-solid" :class="copied ? 'fa-check' : 'fa-copy'"></i><span>{{ copied ? 'Copied' : 'Copy' }}</span></button>
            </div>
            <div v-if="mode === 'changes' && details.length" class="rv-details"><b>Also changed</b><div v-for="(c, i) in details.slice(0, 12)" :key="i"><em>{{ c.label }}</em><span v-if="c.type === 'list'"><ins v-for="t in c.added" :key="'a' + t">+{{ t }}</ins><del v-for="t in c.removed" :key="'r' + t">−{{ t }}</del></span><span v-else><del>{{ short(c.old) }}</del> <i class="fa-solid fa-arrow-right"></i> <ins>{{ short(c.new) }}</ins></span></div></div>
            <diff-viewer v-if="mode === 'changes' && left && right" :key="from + '-' + to" :initial-left="left.content" :initial-right="right.content" :left-label="name(left)" :right-label="name(right)" :initial-view="phone ? 'unified' : 'split'" mode="read"></diff-viewer>
            <code-viewer v-else-if="right" :key="'t' + to" :code="right.content" :language="rule.format || 'auto'" :show-header="false" max-height="none"></code-viewer>
        </div>
    </div>

    <template v-if="events.length"><header class="v2-sec rt-head rv-else"><h2>Activity</h2><span class="v2-sec__note">proposals, comments, reviews, scope</span></header>
        <div class="rt-sheet"><component :is="link(e) ? 'a' : 'div'" v-for="e in shownEvents" :key="e.uuid" :href="link(e)" class="rt-row rv-event" :class="{ 'is-link': link(e) }"><span class="rt-state" :class="{ success: 'is-accepted', warning: 'is-open', error: 'is-closed' }[e.level]"><i :class="e.icon"></i></span>
            <span class="rt-main"><b>{{ e.title }}</b><small v-if="e.description">{{ e.description }}</small></span><span class="rt-end"><user-chip v-if="actor(e)" :user-id="actor(e).id" :username="actor(e).name" :avatar="actor(e).avatar" size="xs" @click.stop></user-chip><span v-else class="rt-n">Automatic</span><time class="rt-n" :title="e.created_at">{{ ago(e.created_at) }}</time></span></component></div>
        <button v-if="events.length > 8" type="button" class="rd-link rv-more" @click="allActivity = !allActivity">{{ allActivity ? 'Show less' : 'Show all ' + events.length }}</button></template>
</div>`,
}
