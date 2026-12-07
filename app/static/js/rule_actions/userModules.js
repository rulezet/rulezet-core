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

// What the scope picked at the top of the page sends to the server
export function scopeBody(scope) {
    return { rule_ids: scope.rule_ids, filters: scope.filters || null }
}

// The rules a module may act on, for that scope: the server counts them (and gives the ids up to `max`)
export function useResolved(key, props, { needIds = false } = {}) {
    const ids = ref([]), count = ref(0), refused = ref(0), error = ref(''), loading = ref(false)
    async function load() {
        error.value = ''; ids.value = []; count.value = 0; refused.value = 0
        if (Array.isArray(props.scope.rule_ids) && !props.scope.rule_ids.length) return   // nothing picked yet
        loading.value = true
        try {
            const r = await fetch('/rule-actions/resolve', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': props.csrfToken },
                body: JSON.stringify({ module: key, ...scopeBody(props.scope) }),
            })
            const d = await r.json()
            if (!d.success) { error.value = d.message || 'Could not read the rules.'; return }
            count.value = d.count; refused.value = d.refused; ids.value = d.ids || []
            if (needIds && d.ids === null)
                error.value = `${d.count.toLocaleString()} rules: at most ${d.max.toLocaleString()} at once — narrow them down with Choose rules.`
        } catch (e) { error.value = 'Could not read the rules.' }
        finally { loading.value = false }
    }
    watch(() => props.scope, load, { immediate: true, deep: true })
    const summary = computed(() => loading.value ? 'Counting the rules…'
        : `${count.value.toLocaleString()} rule${count.value === 1 ? '' : 's'}`
          + (refused.value ? ` — ${refused.value.toLocaleString()} not yours, left out` : ''))
    return { ids, count, refused, error, loading, summary, reload: load }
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
                    body: JSON.stringify({ mode: mode.value, tag_ids: tags.value.map(t => t.id), ...scopeBody(props.scope) }),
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
      <button class="btn btn-primary btn-sm rounded-pill px-4" :disabled="busy || loading || !count || !tags.length" @click="launch">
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
        const r = useResolved('delete', props, { needIds: true })
        const busy = ref(false), done = ref(null)
        async function launch() {
            const n = r.count.value
            if (!(await window.rzConfirm(`Move ${n.toLocaleString()} rule${n === 1 ? '' : 's'} to the trash?`))) return
            busy.value = true
            try {
                const res = await fetch('/rule-actions/run/delete', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': props.csrfToken },
                    body: JSON.stringify(scopeBody(props.scope)),
                })
                const d = await res.json()
                emit('notify', d.message, d.toast_class || (d.success ? 'success-subtle' : 'danger-subtle'))
                if (d.success) { done.value = d; r.reload() }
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
        const view = ref('main')
        // the export window only follows start-view when it changes (and goes back to its main
        // view when closed): through 'main' first, so Download / Add to bundle open where asked
        async function open(v) {
            view.value = 'main'
            await nextTick()
            view.value = v
            await nextTick()
            const el = document.getElementById('ra-export-modal')
            if (el) bootstrap.Modal.getOrCreateInstance(el).show()
        }
        // more rules than ids can carry: the export reads the same filters as the rules list
        const filterQuery = computed(() => {
            const q = new URLSearchParams()
            if (props.scope.rule_ids === 'MINE') q.set('user_id', window.RA_USER_ID)
            for (const [k, v] of Object.entries(props.scope.filters || {})) {
                if (v === null || v === '' || v === false) continue
                q.set(k === 'format' ? 'rule_type' : k, v === true ? 'true' : v)
            }
            return q.toString()
        })
        const useIds = computed(() => r.ids.value.length > 0)
        return { ...r, view, open, filterQuery, useIds }
    },
    template: `
<div>
  <div v-if="error" class="alert alert-warning small mb-0"><i class="fa-solid fa-circle-info me-2"></i>[[ error ]]</div>
  <div v-else class="ra-launch">
    <div class="ra-launch__text"><i class="fa-solid fa-list-check me-2"></i>[[ summary ]]</div>
    <div class="d-flex gap-2">
      <button class="btn btn-outline-primary btn-sm rounded-pill px-3" :disabled="loading || !count" @click="open('bundle')">
        <i class="fa-solid fa-layer-group me-1"></i>Add to bundle
      </button>
      <button class="btn btn-primary btn-sm rounded-pill px-4" :disabled="loading || !count" @click="open('download')">
        <i class="fa-solid fa-download me-1"></i>Download
      </button>
    </div>
  </div>
  <rule-export-action v-if="count" :key="count" :show-button="false" :rule-ids="useIds ? ids : null" :filter-query="useIds ? null : filterQuery" :total-rules="count"
      :csrf-token="csrfToken" current-user-is-authenticated="True" :start-view="view" modal-id="ra-export-modal">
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
        const r = useResolved('folder', props, { needIds: true })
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
