/**
 * jobModules.js — Rule actions modules that queue one background job on the picked rules
 * (POST /rule-actions/run/job/<key>, filters of the jobs' rule query): Quality score,
 * Transfer ownership, AI analysis — and Similar rules (its own session page).
 * Same layout as userModules.js: settings, then the launch bar, then the job's progress.
 */
import JobTracker from '/static/js/jobs/JobTracker.js'
import UserPicker from '/static/js/account/UserPicker.js'
import { useResolved, scopeBody } from '/static/js/rule_actions/userModules.js'

const { ref } = Vue;

const scopeProps = {
    csrfToken: { type: String, required: true },
    scope:     { type: Object, required: true },
}

function useJob(key, props, emit) {
    const busy = ref(false), jobUuid = ref(null)
    async function launch(extra = {}) {
        busy.value = true
        try {
            const res = await fetch(`/rule-actions/run/job/${key}`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': props.csrfToken },
                body: JSON.stringify({ ...extra, ...scopeBody(props.scope) }),
            })
            const d = await res.json()
            emit('notify', d.message, d.success ? 'success-subtle' : 'danger-subtle')
            if (d.success) jobUuid.value = d.job.uuid
        } catch (e) { emit('notify', 'Could not queue the job.', 'danger-subtle') }
        finally { busy.value = false }
    }
    return { busy, jobUuid, launch }
}

const LAUNCH = (label, icon, extraDisabled = 'false', args = '') => `
  <div v-if="error" class="alert alert-warning small mb-0 mt-3"><i class="fa-solid fa-circle-info me-2"></i>[[ error ]]</div>
  <div v-else class="ra-launch mt-3">
    <div class="ra-launch__text"><i class="fa-solid fa-list-check me-2"></i>[[ summary ]]</div>
    <button class="btn btn-primary btn-sm rounded-pill px-4" :disabled="busy || loading || !count || ${extraDisabled}" @click="launch(${args})">
      <i class="fa-solid me-1" :class="busy ? 'fa-spinner fa-spin' : '${icon}'"></i>${label}
    </button>
  </div>
  <job-tracker v-if="jobUuid" :key="jobUuid" class="mt-3" :job-uuid="jobUuid"></job-tracker>`

export const QualityModule = {
    name: 'QualityModule',
    delimiters: ['[[', ']]'],
    components: { JobTracker },
    props: scopeProps,
    emits: ['notify'],
    setup(props, { emit }) {
        return { ...useResolved('quality', props), ...useJob('quality', props, emit) }
    },
    template: `
<div>
  <p class="text-muted small mb-0">The score is computed again for each rule. Figures and past runs: below.</p>
  ${LAUNCH('Compute', 'fa-gauge-high')}
</div>`,
}

export const OwnershipModule = {
    name: 'OwnershipModule',
    delimiters: ['[[', ']]'],
    components: { JobTracker, UserPicker },
    props: scopeProps,
    emits: ['notify'],
    setup(props, { emit }) {
        const owner = ref(null)
        const job = useJob('ownership', props, emit)
        async function go() {
            if (!(await window.rzConfirm(`Give these rules to ${owner.value.username}?`))) return
            job.launch({ new_owner_id: owner.value.id })
        }
        return { ...useResolved('ownership', props), ...job, owner, go }
    },
    template: `
<div>
  <label class="small fw-semibold mb-1">New owner</label>
  <user-picker v-model="owner"></user-picker>
  <div v-if="error" class="alert alert-warning small mb-0 mt-3"><i class="fa-solid fa-circle-info me-2"></i>[[ error ]]</div>
  <div v-else class="ra-launch mt-3">
    <div class="ra-launch__text"><i class="fa-solid fa-list-check me-2"></i>[[ summary ]]<span v-if="owner"> → <strong>[[ owner.username ]]</strong></span></div>
    <button class="btn btn-primary btn-sm rounded-pill px-4" :disabled="busy || loading || !count || !owner" @click="go">
      <i class="fa-solid me-1" :class="busy ? 'fa-spinner fa-spin' : 'fa-people-arrows'"></i>Transfer
    </button>
  </div>
  <job-tracker v-if="jobUuid" :key="jobUuid" class="mt-3" :job-uuid="jobUuid"></job-tracker>
</div>`,
}

export const AiAnalysisModule = {
    name: 'AiAnalysisModule',
    delimiters: ['[[', ']]'],
    components: { JobTracker },
    props: { ...scopeProps, canLiftCaps: { type: Boolean, default: false } },
    emits: ['notify'],
    setup(props, { emit }) {
        const opts = ref({ script: 'standard', regenerate_existing: false, default_public: false,
                           batch_size: 50, max_seconds: 900, unlimited_batch: false, unlimited_time: false })
        return { ...useResolved('ai_analysis', props), ...useJob('ai_analysis', props, emit), opts }
    },
    template: `
<div>
  <div class="row g-3">
    <div class="col-md-6">
      <label class="small fw-semibold mb-1">Analysis</label>
      <select class="form-select form-select-sm" v-model="opts.script">
        <option value="standard">Standard analysis</option>
        <option value="deep">In-depth report (long, element by element)</option>
      </select>
      <div class="form-check form-switch mt-2">
        <input class="form-check-input" type="checkbox" id="raAiRegen" v-model="opts.regenerate_existing">
        <label class="form-check-label small" for="raAiRegen">Analyse again the rules already done</label>
      </div>
      <div class="form-check form-switch">
        <input class="form-check-input" type="checkbox" id="raAiPublic" v-model="opts.default_public">
        <label class="form-check-label small" for="raAiPublic">Make the analyses public</label>
      </div>
    </div>
    <div class="col-md-6" v-if="canLiftCaps">
      <label class="small fw-semibold mb-1">Rules per run</label>
      <div class="d-flex align-items-center gap-2">
        <input type="number" min="1" class="form-control form-control-sm" style="max-width:110px" v-model.number="opts.batch_size" :disabled="opts.unlimited_batch">
        <div class="form-check form-switch mb-0"><input class="form-check-input" type="checkbox" id="raAiUb" v-model="opts.unlimited_batch"><label class="form-check-label small" for="raAiUb">No limit</label></div>
      </div>
      <label class="small fw-semibold mb-1 mt-2">Time per run (seconds)</label>
      <div class="d-flex align-items-center gap-2">
        <input type="number" min="1" class="form-control form-control-sm" style="max-width:110px" v-model.number="opts.max_seconds" :disabled="opts.unlimited_time">
        <div class="form-check form-switch mb-0"><input class="form-check-input" type="checkbox" id="raAiUt" v-model="opts.unlimited_time"><label class="form-check-label small" for="raAiUt">No limit</label></div>
      </div>
    </div>
  </div>
  <p class="text-muted small mt-3 mb-0">Results and history on <a href="/ai/admin/rule-analysis" target="_blank">AI → Rule analysis</a>.</p>
  ${LAUNCH('Analyse', 'fa-robot', 'false', 'opts')}
</div>`,
}

export const SimilarModule = {
    name: 'SimilarModule',
    delimiters: ['[[', ']]'],
    props: scopeProps,
    emits: ['notify'],
    setup(props, { emit }) {
        const r = useResolved('similar', props)
        const busy = ref(false)
        // every rule, nothing filtered: the whole-instance scan (mode "all"), as before;
        // otherwise the rules counted for the scope (at most `max`)
        const wholeInstance = () => props.scope.rule_ids === 'ALL' && !(props.scope.filters && Object.values(props.scope.filters).some(v => v))
        async function launch() {
            if (!wholeInstance() && !r.ids.value.length) {
                emit('notify', 'Too many rules for a partial scan — narrow them down, or use All rules.', 'warning-subtle'); return
            }
            busy.value = true
            try {
                const body = wholeInstance() ? { mode: 'all', selected_ids: [] } : { mode: 'partial', selected_ids: r.ids.value }
                const res = await fetch('/rule/similar_rules/update', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': props.csrfToken },
                    body: JSON.stringify(body),
                })
                const d = await res.json()
                if (res.status === 201 && d.session_uuid) window.location.href = `/rule/similar_loading/${d.session_uuid}`
                else emit('notify', d.message || 'Could not start the analysis.', d.toast_class || 'danger-subtle')
            } finally { busy.value = false }
        }
        return { ...r, busy, launch, jobUuid: null }
    },
    template: `
<div>
  <p class="text-muted small mb-0">Opens the similarity session once it starts. Pairs found, scans and history: below.</p>
  <div v-if="error" class="alert alert-warning small mb-0 mt-3"><i class="fa-solid fa-circle-info me-2"></i>[[ error ]]</div>
  <div v-else class="ra-launch mt-3">
    <div class="ra-launch__text"><i class="fa-solid fa-list-check me-2"></i>[[ summary ]]</div>
    <button class="btn btn-primary btn-sm rounded-pill px-4" :disabled="busy || loading || !count" @click="launch">
      <i class="fa-solid me-1" :class="busy ? 'fa-spinner fa-spin' : 'fa-clone'"></i>Compare
    </button>
  </div>
</div>`,
}
