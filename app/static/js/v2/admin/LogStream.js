/**
 * Rulezet v2 — the timeline of the Activity logs (templates/admin/logs.html, v2 only): one line per event, by day —
 * hour, level (colour of the dot), title, description, who. A click selects the event, its detail is beside the list.
 * The shared components/timeline.js stays for the rule and bundle history.
 *   props: items (logs of /admin/get_logs_page), loading, selected (uuid) · emits select(log)
 * CSS: css/v2/admin/logs.css (lg-*).
 */
const { computed } = Vue

const midnight = d => { const x = new Date(d); x.setHours(0, 0, 0, 0); return x }
function dayName(iso) {
    if (!iso) return 'Unknown date'
    const days = Math.round((midnight(Date.now()) - midnight(iso)) / 86400000)
    if (days === 0) return 'Today'
    if (days === 1) return 'Yesterday'
    return new Date(iso).toLocaleDateString(undefined, { weekday: 'long', month: 'short', day: 'numeric', year: 'numeric' })
}
const hour = iso => iso ? new Date(iso).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' }) : ''
const full = iso => iso ? new Date(iso).toLocaleString() : ''

export default {
    name: 'LogStream',
    props: { items: { type: Array, default: () => [] }, loading: Boolean, selected: { type: String, default: '' } },
    emits: ['select'],
    setup(props) {
        const days = computed(() => {
            const m = new Map()
            for (const l of props.items) { const k = dayName(l.created_at); m.has(k) ? m.get(k).push(l) : m.set(k, [l]) }
            return [...m].map(([name, logs]) => ({ name, logs }))
        })
        return { days, hour, full }
    },
    template: `
<div class="lg-stream" :aria-busy="loading">
    <template v-if="loading && !items.length"><div v-for="n in 12" :key="n" class="lg-ev is-sk"><span></span></div></template>
    <p v-else-if="!items.length" class="lg-none">No log matches these filters.</p>
    <section v-for="d in days" :key="d.name">
        <h3 class="lg-day">{{ d.name }}</h3>
        <button v-for="l in d.logs" :key="l.uuid" type="button" class="lg-ev" :class="{ 'is-on': selected === l.uuid }" :aria-pressed="selected === l.uuid" @click="$emit('select', l)">
            <time :title="full(l.created_at)">{{ hour(l.created_at) }}</time>
            <i class="lg-dot" :class="'is-' + l.level" :title="l.level"></i>
            <span class="lg-what"><b>{{ l.title || l.action }}</b><small v-if="l.description">{{ l.description }}</small></span>
            <span class="lg-who">{{ l.actor_name || 'System' }}</span>
        </button>
    </section>
</div>`,
}
