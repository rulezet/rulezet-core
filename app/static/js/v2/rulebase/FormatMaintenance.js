/**
 * FormatMaintenance.js — the checks an admin runs by hand on the Suricata / Sagan rules, each closed until wanted
 * (Admin › Formats, under "Maintenance"): the syntax audit (/rule/admin/suricata_audit/*), the rules sharing a SID
 * (/rule/admin/sid_collisions/*) and, when the server has the real engine, a batch through it
 * (/rule/admin/suricata_deep_validate/*). Rules are only ever sent to the trash, never deleted.
 * Props: deep (the Suricata binary is configured).
 */
import JobLine from '/static/js/v2/components/JobLine.js'
import { call, num } from '/static/js/v2/people/peopleParts.js'
import { create_message } from '/static/js/toaster.js'

const { ref, reactive } = Vue
const s = n => n === 1 ? '' : 's'

export default {
    name: 'FormatMaintenance',
    components: { 'job-line': JobLine },
    props: { deep: Boolean },
    setup() {
        const busy = ref('')
        async function go(what, url, body) { busy.value = what; const d = await call(url, body); busy.value = ''; return d }
        const toTrash = n => window.rzConfirm(`Send ${num(n)} rule${s(n)} to the trash?\n\nThey can be restored from Rule base › Trash.`)

        // syntax audit: fine · should be Sagan · broken
        const audit = reactive({ job: '', result: null, after: '' })
        async function runAudit() { audit.result = null; const d = await go('audit', '/rule/admin/suricata_audit/run', {}); if (d) audit.job = d.job.uuid }
        async function auditDone() { const id = audit.job; const d = await call('/rule/admin/suricata_audit/result/' + id); audit.job = ''; if (d) audit.result = d }
        async function reclassify() {
            const d = await go('audit', '/rule/admin/suricata_audit/reclassify', { ids: audit.result.sagan_ids })
            if (d) { audit.after = d.job.uuid; audit.result.sagan_count = 0 }
        }
        async function trashBroken() {
            if (!(await toTrash(audit.result.broken_count))) return
            const d = await go('audit', '/rule/admin/suricata_audit/trash', { ids: audit.result.broken_ids })
            if (d) { create_message(`${num(d.count)} rule${s(d.count)} sent to the trash.`, 'success-subtle'); audit.result.broken_count = 0 }
        }

        // rules sharing a SID: the oldest one is kept, the others are ticked
        const sid = reactive({ groups: null, ticked: new Set() })
        async function runSid() {
            const d = await go('sid', '/rule/admin/sid_collisions/report')
            if (!d) return
            sid.groups = d.groups
            sid.ticked.clear()
            for (const g of d.groups) for (const r of g.rules.slice(1)) sid.ticked.add(r.id)
        }
        const tick = id => { if (sid.ticked.has(id)) sid.ticked.delete(id); else sid.ticked.add(id) }
        async function trashSid() {
            if (!(await toTrash(sid.ticked.size))) return
            const d = await go('sid', '/rule/admin/sid_collisions/trash', { ids: [...sid.ticked] })
            if (d) { create_message(`${num(d.count)} rule${s(d.count)} sent to the trash.`, 'success-subtle'); runSid() }
        }

        // through the real engine, some rules at a time
        const engine = reactive({ limit: 500, job: '', result: null })
        async function runEngine() { engine.result = null; const d = await go('engine', '/rule/admin/suricata_deep_validate/run', { limit: engine.limit || 500 }); if (d) engine.job = d.job.uuid }
        async function engineDone() { const id = engine.job; const d = await call('/rule/admin/suricata_deep_validate/result/' + id); engine.job = ''; if (d) engine.result = d }
        return { busy, audit, runAudit, auditDone, reclassify, trashBroken, sid, runSid, tick, trashSid, engine, runEngine, engineDone, num, s }
    },
    template: `
<div class="rb-tools">
    <details class="rb-tool"><summary><b>Suricata syntax audit</b><span>Find the rules that are broken, or written for Sagan</span><i class="fa-solid fa-chevron-down"></i></summary>
        <div><p class="pp-note">Every Suricata rule goes through the real syntax and protocol checks. Nothing changes until you choose what to do with the result.</p>
            <button v-if="!audit.job" type="button" class="imp-btn" :disabled="!!busy" @click="runAudit"><i class="fa-solid fa-play"></i>{{ audit.result ? 'Run it again' : 'Run the audit' }}</button>
            <job-line v-else :uuid="audit.job" @done="auditDone" @failed="audit.job = ''"></job-line>
            <div v-if="audit.result" class="rb-result"><p><b>{{ num(audit.result.ok_count) }}</b> fine</p>
                <p><b>{{ num(audit.result.sagan_count) }}</b> should be Sagan <button v-if="audit.result.sagan_count" type="button" class="imp-btn pp-btn-s" :disabled="!!busy" @click="reclassify">Make them Sagan</button></p>
                <p><b>{{ num(audit.result.broken_count) }}</b> broken <button v-if="audit.result.broken_count" type="button" class="imp-btn pp-btn-s pp-del" :disabled="!!busy" @click="trashBroken">Send to the trash</button></p></div>
            <job-line v-if="audit.after" :uuid="audit.after"></job-line></div></details>

    <details class="rb-tool"><summary><b>Rules sharing a SID</b><span>An engine loads only the first rule of each number</span><i class="fa-solid fa-chevron-down"></i></summary>
        <div><p class="pp-note">New collisions are refused at import: this lists the older ones. The oldest rule of each group is kept, the others are ticked.</p>
            <button type="button" class="imp-btn" :disabled="!!busy" @click="runSid"><i class="fa-solid fa-magnifying-glass"></i>{{ busy === 'sid' ? 'Looking…' : sid.groups ? 'Look again' : 'Look for them' }}</button>
            <p v-if="sid.groups && !sid.groups.length" class="pp-note"><i class="fa-solid fa-circle-check"></i> No rule shares its SID.</p>
            <template v-if="sid.groups && sid.groups.length"><div class="rb-sids"><details v-for="g in sid.groups" :key="g.format + g.sid"><summary><code>{{ g.sid }}</code>{{ g.format }}, {{ g.rules.length }} rules</summary>
                    <label v-for="(r, i) in g.rules" :key="r.id"><input type="checkbox" class="v2-row-check" :checked="sid.ticked.has(r.id)" @change="tick(r.id)"><a :href="'/rule/detail_rule/' + r.id" target="_blank" rel="noopener">{{ r.title }}</a><small>{{ r.creation_date }}{{ i === 0 ? ', the oldest' : '' }}</small></label></details></div>
                <button type="button" class="imp-btn pp-del" :disabled="!!busy || !sid.ticked.size" @click="trashSid"><i class="fa-solid fa-trash"></i>Send {{ num(sid.ticked.size) }} rule{{ s(sid.ticked.size) }} to the trash</button></template></div></details>

    <details v-if="deep" class="rb-tool"><summary><b>Through the real Suricata engine</b><span>Slow, some rules at a time</span><i class="fa-solid fa-chevron-down"></i></summary>
        <div><p class="pp-note">It finds what the syntax check cannot (missing files, unknown events), at up to five seconds a rule. Run it again for the next ones.</p>
            <form v-if="!engine.job" class="rb-line" @submit.prevent="runEngine"><label>Rules <input v-model.number="engine.limit" type="number" min="1" max="5000"></label><button type="submit" class="imp-btn" :disabled="!!busy"><i class="fa-solid fa-play"></i>Run</button></form>
            <job-line v-else :uuid="engine.job" @done="engineDone" @failed="engine.job = ''"></job-line>
            <div v-if="engine.result" class="rb-result"><p><b>{{ num(engine.result.ok_count) }}</b> fine</p><p><b>{{ num(engine.result.failed_count) }}</b> refused by the engine</p>
                <ul><li v-for="f in engine.result.failed" :key="f.id"><a :href="'/rule/detail_rule/' + f.id" target="_blank" rel="noopener">{{ f.title }}</a> {{ f.message }}</li></ul></div></div></details>
</div>`,
}
