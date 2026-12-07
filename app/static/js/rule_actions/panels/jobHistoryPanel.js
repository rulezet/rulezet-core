/**
 * jobHistoryPanel.js — Rule actions › the recent runs of a module (its job types, setting
 * rule_actions.modules "job_types"): status, progress, who (admins see everyone's), link to the job.
 * Used by every module that has no panel of its own (qualityPanel.js, similarPanel.js).
 */
import PaginationComponent from '/static/js/rule/paginationComponent.js'

const { ref, watch, onMounted } = Vue;

const STATUS_CLASS = {
    done: 'bg-success-subtle text-success', running: 'bg-primary-subtle text-primary',
    pending: 'bg-secondary-subtle text-secondary', paused: 'bg-warning-subtle text-warning-emphasis',
    failed: 'bg-danger-subtle text-danger', cancelled: 'bg-secondary-subtle text-secondary',
}

export default {
    name: 'JobHistoryPanel',
    delimiters: ['[[', ']]'],
    components: { PaginationComponent },
    props: { jobTypes: { type: Array, required: true }, csrfToken: { type: String, default: '' } },
    setup(props) {
        const items = ref([]), page = ref(1), totalPages = ref(1), loading = ref(false)
        const PER_PAGE = 10
        // one request per job type, merged newest first (a module has one or two)
        async function load(p = 1) {
            loading.value = true
            try {
                const lists = await Promise.all(props.jobTypes.map(t =>
                    fetch(`/jobs/get_jobs?job_type=${encodeURIComponent(t)}&page=${p}&per_page=${PER_PAGE}`)
                        .then(r => r.ok ? r.json() : { jobs: [], total_pages: 1 })))
                items.value = lists.flatMap(l => l.jobs || [])
                    .sort((a, b) => (b.created_at || '').localeCompare(a.created_at || ''))
                    .slice(0, PER_PAGE * props.jobTypes.length)
                totalPages.value = Math.max(...lists.map(l => l.total_pages || 1))
                page.value = p
            } finally { loading.value = false }
        }
        // removes the history entry only (the server checks: own job, or an admin)
        async function remove(j) {
            if (!(await window.rzConfirm('Delete this run from the history? What it changed stays.'))) return
            const res = await fetch(`/jobs/delete/${j.uuid}`, { method: 'POST', headers: { 'X-CSRFToken': props.csrfToken } })
            if (res.ok) load(page.value)
        }
        watch(() => props.jobTypes.join(','), () => load(1))
        onMounted(() => load(1))
        return { items, page, totalPages, loading, load, remove, badge: s => STATUS_CLASS[s] || STATUS_CLASS.pending }
    },
    template: `
<div>
  <div class="d-flex align-items-center mb-2">
    <span class="small" style="color:var(--subtle-text-color);">Recent runs</span>
    <button class="btn btn-sm btn-outline-secondary rounded-pill px-3 ms-auto" @click="load(page)" :disabled="loading">
      <i class="fa-solid fa-rotate me-1" :class="{ 'fa-spin': loading }"></i>Refresh
    </button>
  </div>
  <div class="table-responsive">
    <table class="table table-hover align-middle mb-0 small">
      <thead><tr><th>Launched</th><th>Run</th><th>By</th><th>Status</th><th>Progress</th><th>Finished</th><th></th></tr></thead>
      <tbody>
        <tr v-for="j in items" :key="j.uuid">
          <td class="text-nowrap">[[ j.created_at ]]</td>
          <td style="min-width:220px;">[[ j.label ]]</td>
          <td class="text-nowrap">[[ j.author ? j.author.username : '' ]]</td>
          <td><span class="badge rounded-pill" :class="badge(j.status)">[[ j.status ]]</span></td>
          <td class="text-nowrap">[[ (j.done || 0).toLocaleString() ]] / [[ (j.total || 0).toLocaleString() ]]</td>
          <td class="text-nowrap">[[ j.finished_at || '—' ]]</td>
          <td class="text-nowrap">
            <a :href="'/jobs/detail/' + j.uuid" class="btn btn-sm btn-outline-primary rounded-pill px-3">Open</a>
            <button v-if="!['running', 'pending'].includes(j.status)" class="btn btn-sm btn-outline-danger rounded-pill px-2 ms-1" title="Delete this run from the history" @click="remove(j)"><i class="fa-solid fa-trash"></i></button>
          </td>
        </tr>
        <tr v-if="!loading && !items.length"><td colspan="7" class="text-center text-muted py-4">No run yet.</td></tr>
      </tbody>
    </table>
  </div>
  <pagination-component v-if="totalPages > 1" class="mt-3" :current-page="page" :total-pages="totalPages" @change-page="load"></pagination-component>
</div>`,
}
