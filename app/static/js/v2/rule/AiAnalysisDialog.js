/**
 * Rulezet v2 — the AI analysis window of the rule page: choose the type and the model, then watch the report being
 * written. The steps are the job's own ones (its log: "Writing “Detection logic” (3/14)…"), drawn as a page filling up.
 * Closing the window does not stop the job: a small pill stays on the page and reopens it, also after a reload.
 *   props: ruleId, title, csrfToken, mascot (address of the Rulezy picture, '' = none)
 *   exposed: show() · events: done (a report is ready), read (the user wants to read it)
 * For people who may run an analysis (admin, ai.use). CSS: css/v2/rule/ai_analysis.css.
 */
import { create_message } from '/static/js/toaster.js'
const { ref, computed, onMounted, onBeforeUnmount } = Vue

const TYPES = [
    { key: 'standard', label: 'Standard', icon: 'fa-solid fa-list-check', time: 'Fast', desc: 'What it detects, its logic, false positives, how it can be evaded, what to improve.' },
    { key: 'deep', label: 'In depth', icon: 'fa-solid fa-book-open', time: 'Several minutes', desc: 'A long report written section by section: the threat behind it, every element, errors, triage steps, CVE and ATT&CK context.' },
]

export default {
    name: 'AiAnalysisDialog',
    props: { ruleId: { type: [Number, String], required: true }, title: { type: String, default: '' }, csrfToken: { type: String, default: '' }, mascot: { type: String, default: '' } },
    emits: ['done', 'read'],
    setup(props, { emit, expose }) {
        const KEY = 'rz-ai-job-' + props.ruleId
        const open = ref(false), phase = ref('choose')             // choose | run | done | failed
        const type = ref('standard'), model = ref(''), models = ref(null), enabled = ref(true), isPublic = ref(true), busy = ref(false)
        const job = ref(null), error = ref(''), stage = ref('wait'), doing = ref(''), sections = ref([]), count = ref(0), now = ref(Date.now()), since = ref(0)
        let lastLog = 0, timer = null, clock = null

        async function loadModels() {
            try {
                const d = await fetch('/rule/ai_analysis/models').then(r => r.ok ? r.json() : null)
                models.value = (d && d.models) || []; enabled.value = !d || d.enabled
                model.value = d && models.value.includes(d.default_model) ? d.default_model : models.value[0] || ''
            } catch { models.value = [] }
        }
        function show() {
            open.value = true
            if (phase.value === 'done' || phase.value === 'failed') phase.value = 'choose'
            if (!models.value) loadModels()
        }
        const close = () => { open.value = false }

        // ── run ──
        function watchJob(uuid, kind, started) {
            job.value = uuid; type.value = kind; since.value = started; phase.value = 'run'
            stage.value = 'wait'; doing.value = ''; sections.value = []; count.value = 0; lastLog = 0
            localStorage.setItem(KEY, JSON.stringify({ uuid, kind, started }))
            clearInterval(clock); clock = setInterval(() => { now.value = Date.now() }, 1000)
            tick()
        }
        async function start() {
            busy.value = true
            try {
                const d = await fetch('/jobs/create', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': props.csrfToken },
                    body: JSON.stringify({ job_type: 'ai_generate', label: `AI Rule Analysis${type.value === 'deep' ? ' (in-depth)' : ''} — ${props.title.slice(0, 60)}`,
                        payload: { agent_key: 'rule_analysis', script: type.value, rule_ids: [Number(props.ruleId)], regenerate_existing: true, default_public: isPublic.value, model: model.value, batch_size: 1, max_seconds: 300 } }) }).then(r => r.json())
                if (d.job) watchJob(d.job.uuid, type.value, Date.now())
                else create_message(d.error || 'The analysis could not be started.', 'danger-subtle')
            } catch { create_message('The analysis could not be started: no answer from the server.', 'danger-subtle') } finally { busy.value = false }
        }
        function read(line) {
            const t = line.message.replace(/^Rule #\d+: /, ''), m = t.match(/Writing “(.+)” \((\d+)\/(\d+)\)/)
            if (m) {
                stage.value = 'write'; count.value = Number(m[3]); doing.value = m[1]
                sections.value.forEach(s => { s.done = true })
                if (!sections.value.some(s => s.name === m[1])) sections.value.push({ name: m[1], done: false })
            } else if (/gathering context/i.test(t)) stage.value = 'read'
            else if (/^Summing it up/.test(t)) { stage.value = 'sum'; sections.value.forEach(s => { s.done = true }) }
            else if (/^Generating rule/.test(t)) stage.value = type.value === 'deep' ? 'read' : 'write'
            else if (line.event === 'rule_failed') error.value = t
        }
        async function tick() {
            clearTimeout(timer)
            const uuid = job.value
            try {
                const r = await fetch('/jobs/status/' + uuid)
                if (r.status === 404 || r.status === 403) return end('failed', 'This analysis is no longer in the list of jobs.')
                const s = await r.json(), logs = await fetch(`/jobs/logs/${uuid}?since_id=${lastLog}`).then(x => x.json())
                if (uuid !== job.value) return
                for (const l of logs) { lastLog = Math.max(lastLog, l.id); read(l) }
                if (s.status === 'done') return end('done')
                if (['failed', 'cancelled', 'zombie'].includes(s.status)) return end('failed', s.status === 'cancelled' ? 'The analysis was stopped.' : error.value || s.error || 'The analysis failed.')
            } catch { /* network hiccup: next round */ }
            timer = setTimeout(tick, document.hidden ? 8000 : 2000)
        }
        function end(how, why = '') {
            clearTimeout(timer); clearInterval(clock); localStorage.removeItem(KEY)
            phase.value = how; error.value = why
            if (how === 'done') { window.dispatchEvent(new Event('rz:ai-analysis-done')); emit('done'); if (!open.value) create_message('The AI analysis is ready.', 'success-subtle') }
            else if (!open.value) create_message(why, 'danger-subtle')
        }
        async function stop() {
            if (!(await window.rzConfirm('Stop this analysis? What is already written is lost.'))) return
            await fetch('/jobs/cancel/' + job.value, { method: 'POST', headers: { 'X-CSRFToken': props.csrfToken } }).catch(() => {})
            tick()
        }

        // ── what is drawn ──
        const ORDER = ['wait', 'read', 'write', 'sum']
        const steps = computed(() => {
            const all = [{ key: 'wait', label: 'Waiting for its turn' }, ...(type.value === 'deep' ? [{ key: 'read', label: 'Reading the rule, its CVEs and techniques' }] : []),
                         { key: 'write', label: type.value === 'deep' ? 'Writing the report' : 'Reading the rule and writing the report' }, ...(type.value === 'deep' ? [{ key: 'sum', label: 'Summing it up' }] : [])]
            const at = ORDER.indexOf(stage.value)
            return all.map(s => ({ ...s, state: ORDER.indexOf(s.key) < at ? 'done' : s.key === stage.value ? 'now' : 'next' }))
        })
        // only the in-depth report says how far it is; the other one shows movement, never an invented percentage
        const percent = computed(() => count.value ? Math.round(100 * (stage.value === 'sum' ? count.value : Math.max(0, sections.value.filter(s => s.done).length)) / (count.value + 1)) : null)
        const elapsed = computed(() => { const s = Math.max(0, Math.round((now.value - since.value) / 1000)); return s < 60 ? s + ' s' : Math.floor(s / 60) + ' min ' + String(s % 60).padStart(2, '0') })
        const pageLines = computed(() => count.value ? Math.max(1, Math.ceil(12 * sections.value.length / count.value)) : 12)

        const key = e => { if (e.key === 'Escape' && open.value && !document.querySelector('.rzd-backdrop')) close() }
        onMounted(() => {
            document.addEventListener('keydown', key)
            try { const j = JSON.parse(localStorage.getItem(KEY) || 'null'); if (j && Date.now() - j.started < 6 * 3600e3) watchJob(j.uuid, j.kind, j.started) } catch { /* nothing running */ }
        })
        onBeforeUnmount(() => { document.removeEventListener('keydown', key); clearTimeout(timer); clearInterval(clock) })
        expose({ show })
        return { TYPES, open, phase, type, model, models, enabled, isPublic, busy, job, error, stage, doing, sections, count, steps, percent, elapsed, pageLines, start, stop, close, show,
                 goRead: () => { close(); phase.value = 'choose'; emit('read') } }
    },
    template: `
<teleport to="body">
    <button v-if="phase === 'run' && !open" type="button" class="aia-pill" @click="open = true"><span class="aia-dots"><i></i><i></i><i></i></span>AI analysis{{ percent != null ? ' ' + percent + '%' : ' running' }}</button>
    <div v-if="open" class="v2-overlay" @mousedown.self="close">
        <section class="v2-dialog aia" role="dialog" aria-modal="true" aria-label="AI analysis">
            <header><span class="v2-dialog-ico"><i class="fa-solid fa-robot"></i></span>
                <div><h2>{{ phase === 'done' ? 'The report is ready' : phase === 'failed' ? 'No report this time' : phase === 'run' ? 'Analysis in progress' : 'Analyse this rule with AI' }}</h2><p>{{ title }}</p></div>
                <button type="button" class="v2-dialog-x" aria-label="Close" @click="close"><i class="fa-solid fa-xmark"></i></button></header>

            <template v-if="phase === 'choose'">
                <div class="v2-dialog-body">
                    <p v-if="!models" class="v2-dialog-note">Looking for the models…</p>
                    <p v-else-if="!enabled" class="v2-dialog-note">AI rule analysis is turned off on this instance.</p>
                    <p v-else-if="!models.length" class="v2-dialog-note">No AI model answers right now. An administrator can check it in Admin → AI.</p>
                    <template v-else>
                        <div class="aia-types" role="radiogroup" aria-label="Type of analysis">
                            <button v-for="t in TYPES" :key="t.key" type="button" role="radio" :aria-checked="type === t.key" :class="{ 'is-on': type === t.key }" @click="type = t.key">
                                <i :class="t.icon"></i><b>{{ t.label }}</b><small>{{ t.desc }}</small><em>{{ t.time }}</em></button></div>
                        <div class="aia-opts"><label>Model<select v-model="model"><option v-for="m in models" :key="m" :value="m">{{ m }}</option></select></label>
                            <label class="aia-check"><input type="checkbox" v-model="isPublic">Everyone can read the report</label></div>
                    </template>
                </div>
                <footer><button type="button" class="imp-btn" @click="close">Cancel</button><button type="button" class="imp-btn imp-btn--main" :disabled="busy || !enabled || !model" @click="start"><i class="fa-solid fa-wand-magic-sparkles"></i>{{ busy ? 'Starting…' : 'Start the analysis' }}</button></footer>
            </template>

            <template v-else-if="phase === 'run'">
                <div class="v2-dialog-body aia-run">
                    <div class="aia-scene" :class="'is-' + stage" aria-hidden="true">
                        <div class="aia-page"><span v-for="n in 12" :key="n" :class="{ 'is-in': stage !== 'wait' && stage !== 'read' && n <= pageLines }" :style="{ '--n': n, width: (48 + (n * 29) % 50) + '%' }"></span><div class="aia-scan"></div></div>
                        <img v-if="mascot" :src="mascot" alt=""></div>
                    <div class="aia-what" aria-live="polite">
                        <ol><li v-for="s in steps" :key="s.key" :class="'is-' + s.state"><i></i><span>{{ s.label }}<small v-if="s.key === 'write' && s.state === 'now' && doing">{{ doing }} <b>{{ sections.length }} / {{ count }}</b></small></span></li></ol>
                        <div class="aia-bar" :class="{ 'is-unknown': percent == null }"><span :style="percent != null ? { width: percent + '%' } : {}"></span></div>
                        <p>{{ elapsed }}<template v-if="percent != null"> · {{ percent }}%</template></p>
                    </div>
                </div>
                <footer><button type="button" class="imp-btn pp-del" @click="stop">Stop</button><button type="button" class="imp-btn" @click="close">Continue in the background</button></footer>
            </template>

            <template v-else>
                <div class="v2-dialog-body aia-end"><span :class="phase === 'done' ? 'is-ok' : 'is-bad'"><i class="fa-solid" :class="phase === 'done' ? 'fa-check' : 'fa-xmark'"></i></span>
                    <p>{{ phase === 'done' ? 'Written in ' + elapsed + '. Read it as a help: an AI can be wrong.' : error }}</p></div>
                <footer v-if="phase === 'done'"><button type="button" class="imp-btn" @click="close">Close</button><button type="button" class="imp-btn imp-btn--main" @click="goRead"><i class="fa-solid fa-book-open"></i>Read the report</button></footer>
                <footer v-else><button type="button" class="imp-btn" @click="close">Close</button><button type="button" class="imp-btn imp-btn--main" @click="phase = 'choose'; show()">Try again</button></footer>
            </template>
        </section>
    </div>
</teleport>`,
}
