/**
 * userModules.js — the Rule actions modules every logged-in user has (setting rule_actions.modules):
 * Add / remove tags, Delete (own rules only, admins any), Download & bundle, Add to folder.
 *
 * Each module first asks the server which of the picked rules it may act on
 * (POST /rule-actions/resolve) and shows it, then acts — the server checks again.
 * Same layout for every module: settings, then the launch bar (summary left, button right).
 */
import TagInput from '/static/js/tags/tagInput.js'
import RuleExportAction from '/static/js/rule/ruleExportAction.js'
import CollectionPicker from '/static/js/components/CollectionPicker.js'
import JobTracker from '/static/js/jobs/JobTracker.js'

const { ref, computed, watch, nextTick } = Vue;

// The rules a module may act on, for the scope picked at the top of the page
function useResolved(key, props) {
    const ids = ref([]), refused = ref(0), error = ref(''), loading = ref(false)
    async function load() {
        error.value = ''; ids.value = []; refused.value = 0
        if (props.scope.rule_ids === 'ALL') {
            error.value = 'This module needs picked rules: use My rules or Choose rules above.'
            return
        }
        if (Array.isArray(props.scope.rule_ids) && !props.scope.rule_ids.length) return   // nothing picked yet
        loading.value = true
        try {
            const r = await fetch('/rule-actions/resolve', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': props.csrfToken },
                body: JSON.stringify({ module: key, rule_ids: props.scope.rule_ids }),
            })
            const d = await r.json()
            if (d.success) { ids.value = d.ids; refused.value = d.refused }
            else error.value = d.message || 'Could not read the rules.'
        } catch (e) { error.value = 'Could not read the rules.' }
        finally { loading.value = false }
    }
    watch(() => props.scope, load, { immediate: true, deep: true })
    const summary = computed(() => loading.value ? 'Reading the rules…'
        : `${ids.value.length.toLocaleString()} rule${ids.value.length === 1 ? '' : 's'}`
          + (refused.value ? ` — ${refused.value.toLocaleString()} not yours, left out` : ''))
    return { ids, refused, error, loading, summary, reload: load }
}

const scopeProps = {
    csrfToken: { type: String, required: true },
    scope:     { type: Object, required: true },
}

export const TagsModule = {
    name: 'TagsModule',
    delimiters: ['[[', ']]'],
    components: { TagInput, JobTracker },
    props: scopeProps,
    emits: ['notify'],
    setup(props, { emit }) {
        const r = useResolved('tags', props)
        const mode = ref('add'), tags = ref([]), busy = ref(false), jobUuid = ref(null)
        async function launch() {
            busy.value = true
            try {
                const res = await fetch('/rule-actions/run/tags', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': props.csrfToken },
                    body: JSON.stringify({ mode: mode.value, tag_ids: tags.value.map(t => t.id), rule_ids: r.ids.value }),
                })
                const d = await res.json()
                emit('notify', d.message, d.success ? 'success-subtle' : 'danger-subtle')
                if (d.success) jobUuid.value = d.job.uuid
            } finally { busy.value = false }
        }
        return { ...r, mode, tags, busy, jobUuid, launch }
    },
    template: `
<div>
  <div class="d-flex gap-2 mb-3">
    <button type="button" class="bpf-scope-btn" :class="{ 'bpf-scope-btn--on': mode === 'add' }" @click="mode = 'add'"><i class="fa-solid fa-plus"></i>Add</button>
    <button type="button" class="bpf-scope-btn" :class="{ 'bpf-scope-btn--on': mode === 'remove' }" @click="mode = 'remove'"><i class="fa-solid fa-minus"></i>Remove</button>
  </div>
  <tag-input v-model="tags" label="Tags" :placeholder="mode === 'add' ? 'Tags to add…' : 'Tags to remove…'"></tag-input>
  <div class="mt-3">
    <div v-if="error" class="alert alert-warning small mb-0"><i class="fa-solid fa-circle-info me-2"></i>[[ error ]]</div>
    <div v-else class="ra-launch">
      <div class="ra-launch__text"><i class="fa-solid fa-list-check me-2"></i>[[ summary ]]</div>
      <button class="btn btn-primary btn-sm rounded-pill px-4" :disabled="busy || loading || !ids.length || !tags.length" @click="launch">
        <i class="fa-solid me-1" :class="busy ? 'fa-spinner fa-spin' : 'fa-play'"></i>[[ mode === 'add' ? 'Add' : 'Remove' ]] tags
      </button>
    </div>
  </div>
  <job-tracker v-if="jobUuid" :key="jobUuid" class="mt-3" :job-uuid="jobUuid"></job-tracker>
</div>`,
}

export const DeleteModule = {
    name: 'DeleteModule',
    delimiters: ['[[', ']]'],
    props: scopeProps,
    emits: ['notify'],
    setup(props, { emit }) {
        const r = useResolved('delete', props)
        const busy = ref(false), done = ref(null)
        async function launch() {
            const n = r.ids.value.length
            if (!(await window.rzConfirm(`Move ${n} rule${n === 1 ? '' : 's'} to the trash?`))) return
            busy.value = true
            try {
                const res = await fetch('/rule-actions/run/delete', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': props.csrfToken },
                    body: JSON.stringify({ rule_ids: r.ids.value }),
                })
                const d = await res.json()
                emit('notify', d.message, d.toast_class || (d.success ? 'success-subtle' : 'danger-subtle'))
                if (d.success) { done.value = d; r.ids.value = [] }
            } finally { busy.value = false }
        }
        return { ...r, busy, done, launch }
    },
    template: `
<div>
  <p class="text-muted small mb-3">
    The rules go to the trash in one batch: nothing is lost, an administrator can restore the whole batch from the Trash page.
  </p>
  <div v-if="done" class="alert alert-success small">
    <i class="fa-solid fa-check me-2"></i>[[ done.message ]] <span class="text-muted">Batch [[ done.batch_uuid.slice(0, 8) ]]</span>
  </div>
  <div v-if="error" class="alert alert-warning small mb-0"><i class="fa-solid fa-circle-info me-2"></i>[[ error ]]</div>
  <div v-else class="ra-launch">
    <div class="ra-launch__text"><i class="fa-solid fa-list-check me-2"></i>[[ summary ]]</div>
    <button class="btn btn-danger btn-sm rounded-pill px-4" :disabled="busy || loading || !ids.length" @click="launch">
      <i class="fa-solid me-1" :class="busy ? 'fa-spinner fa-spin' : 'fa-trash'"></i>Move to trash
    </button>
  </div>
</div>`,
}

export const ExportModule = {
    name: 'ExportModule',
    delimiters: ['[[', ']]'],
    components: { RuleExportAction },
    props: scopeProps,
    emits: ['notify'],
    setup(props) {
        const r = useResolved('export', props)
        const view = ref('download')
        async function open(v) {
            view.value = v
            await nextTick()
            const el = document.getElementById('ra-export-modal')
            if (el) bootstrap.Modal.getOrCreateInstance(el).show()
        }
        return { ...r, view, open }
    },
    template: `
<div>
  <div v-if="error" class="alert alert-warning small mb-0"><i class="fa-solid fa-circle-info me-2"></i>[[ error ]]</div>
  <div v-else class="ra-launch">
    <div class="ra-launch__text"><i class="fa-solid fa-list-check me-2"></i>[[ summary ]]</div>
    <div class="d-flex gap-2">
      <button class="btn btn-outline-primary btn-sm rounded-pill px-3" :disabled="loading || !ids.length" @click="open('bundle')">
        <i class="fa-solid fa-layer-group me-1"></i>Add to bundle
      </button>
      <button class="btn btn-primary btn-sm rounded-pill px-4" :disabled="loading || !ids.length" @click="open('download')">
        <i class="fa-solid fa-download me-1"></i>Download
      </button>
    </div>
  </div>
  <rule-export-action v-if="ids.length" :key="view + ids.length" :rule-ids="ids" :total-rules="ids.length"
      :csrf-token="csrfToken" :current-user-is-authenticated="true" :start-view="view" modal-id="ra-export-modal">
  </rule-export-action>
</div>`,
}

export const FolderModule = {
    name: 'FolderModule',
    delimiters: ['[[', ']]'],
    components: { CollectionPicker },
    props: scopeProps,
    emits: ['notify'],
    setup(props) {
        const r = useResolved('folder', props)
        const picker = ref(null)
        return { ...r, picker, open: () => picker.value && picker.value.open() }
    },
    template: `
<div>
  <div v-if="error" class="alert alert-warning small mb-0"><i class="fa-solid fa-circle-info me-2"></i>[[ error ]]</div>
  <div v-else class="ra-launch">
    <div class="ra-launch__text"><i class="fa-solid fa-list-check me-2"></i>[[ summary ]]</div>
    <button class="btn btn-primary btn-sm rounded-pill px-4" :disabled="loading || !ids.length" @click="open">
      <i class="fa-solid fa-folder-plus me-1"></i>Choose the folder
    </button>
  </div>
  <collection-picker ref="picker" kind="rule" :object-ids="ids" :csrf-token="csrfToken" :show-button="false"></collection-picker>
</div>`,
}
