/**
 * JobLine.js — a background job on one line: its name, how far it is, how it ended, a link to its log.
 * Props: uuid. Emits done(job) once it finished well, failed(job) otherwise. Style: css/v2/list.css (v2-job).
 * (The classic job-tracker shows the whole log: too much for a page where the job is not the subject.)
 */
const { ref, computed, watch, onBeforeUnmount } = Vue
const OVER = ['done', 'failed', 'cancelled']

export default {
    name: 'JobLine',
    props: { uuid: { type: String, required: true } },
    emits: ['done', 'failed'],
    setup(props, { emit }) {
        const job = ref(null)
        let timer = null
        async function look() {
            const uuid = props.uuid
            try {
                const r = await fetch('/jobs/status/' + uuid)
                if (r.ok && uuid === props.uuid) job.value = await r.json()
            } catch (e) { /* asked again in two seconds */ }
            if (uuid !== props.uuid) return
            if (job.value && OVER.includes(job.value.status)) { emit(job.value.status === 'done' ? 'done' : 'failed', job.value); return }
            timer = setTimeout(look, 2000)
        }
        watch(() => props.uuid, () => { clearTimeout(timer); job.value = null; look() }, { immediate: true })
        onBeforeUnmount(() => clearTimeout(timer))
        const state = computed(() => job.value?.status || 'pending')
        const text = computed(() => ({ pending: 'Waiting to start', running: job.value?.total ? `${Number(job.value.done).toLocaleString('en-US')} of ${Number(job.value.total).toLocaleString('en-US')}` : 'Running', paused: 'Paused',
                                       done: 'Done', failed: 'Failed', cancelled: 'Cancelled' }[state.value] || state.value))
        const pct = computed(() => state.value === 'done' ? 100 : job.value?.progress_pct || 0)
        const icon = computed(() => ({ done: 'fa-solid fa-circle-check', failed: 'fa-solid fa-circle-xmark', cancelled: 'fa-solid fa-ban', paused: 'fa-solid fa-pause' }[state.value] || 'fa-solid fa-circle-notch fa-spin'))
        return { job, state, text, pct, icon }
    },
    template: `<div class="v2-job" :class="'is-' + state" role="status"><i :class="icon"></i><b>{{ job ? job.label : 'Starting…' }}</b><span class="v2-job-bar"><span :style="{ width: pct + '%' }"></span></span><span>{{ text }}</span><a :href="'/jobs/detail/' + uuid" target="_blank" rel="noopener">See its log</a></div>`,
}
