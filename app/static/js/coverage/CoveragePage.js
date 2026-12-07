/**
 * CoveragePage.js — one Coverage page (Platforms, or Malware & tools): the top items as a chart, then one card per item (its rules, its details, its rules per format), each
 * opening the rules list filtered on it. Data: GET /coverage/<kind>/data (cached server-side).
 */
import ChartViewer from '/static/js/components/chart-viewer.js'

const { ref, computed, onMounted } = Vue

export default {
    name: 'CoveragePage',
    delimiters: ['[[', ']]'],
    components: { ChartViewer },
    props: {
        kind:  { type: String, required: true },     // platforms | malware
        label: { type: String, required: true },
    },
    setup(props) {
        const data = ref(null), loading = ref(true), error = ref(''), q = ref(''), open = ref(null)
        const sort = ref('count')
        const chartOpen = ref(false)      // the chart is drawn only when opened

        onMounted(async () => {
            try {
                const r = await fetch(`/coverage/${props.kind}/data`)
                if (!r.ok) throw new Error()
                data.value = await r.json()
            } catch (e) { error.value = 'Could not load the figures.' }
            finally { loading.value = false }
        })

        const items = computed(() => {
            if (!data.value) return []
            const s = q.value.trim().toLowerCase()
            let list = data.value.items.filter(i => !s || i.label.toLowerCase().includes(s)
                || i.details.some(d => d.label.toLowerCase().includes(s)))
            if (sort.value === 'name') list = [...list].sort((a, b) => a.label.localeCompare(b.label))
            return list
        })
        const chart = computed(() => {
            const list = (data.value ? data.value.items : []).slice(0, 15).reverse()
            return { categories: list.map(i => i.label), series: [{ name: 'Rules', values: list.map(i => i.count) }] }
        })
        const chartHeight = computed(() => Math.max(160, chart.value.categories.length * 26 + 60) + 'px')
        const pct = (n) => data.value && data.value.rules_covered ? Math.max(2, Math.round(n * 100 / data.value.rules_covered)) : 0
        const rulesHref = (name) => `/rule/rules_list?${data.value.filter}=${encodeURIComponent(name)}`
        const fmt = (n) => (n || 0).toLocaleString()

        return { chartOpen, data, loading, error, q, open, sort, items, chart, chartHeight, pct, rulesHref, fmt }
    },
    template: `
<div>
  <div v-if="loading" class="text-center py-5"><div class="spinner-border text-primary"></div></div>
  <div v-else-if="error" class="alert alert-warning"><i class="fa-solid fa-circle-info me-2"></i>[[ error ]]</div>
  <template v-else>

    <div v-if="!data.items.length" class="card border-0 shadow-sm rounded-3"><div class="card-body p-5 text-center text-muted">
      <i class="fa-solid fa-magnifying-glass fs-2 d-block mb-2"></i>No rule names one yet.
    </div></div>

    <template v-else>
      <!-- top items -->
      <div class="card border-0 shadow-sm rounded-3 mb-4">
        <div class="card-body p-4">
          <div class="ud-section-header cov-toggle" role="button" :aria-expanded="chartOpen" @click="chartOpen = !chartOpen">
            <div class="ud-section-icon"><i class="fa-solid fa-chart-bar"></i></div>
            <div class="flex-grow-1"><div class="ud-section-title">Most covered</div><div class="ud-section-sub">Rules per [[ kind === 'platforms' ? 'platform' : 'family or tool' ]], top 15</div></div>
            <i class="fa-solid" :class="chartOpen ? 'fa-chevron-up' : 'fa-chevron-down'" style="color:var(--subtle-text-color);"></i>
          </div>
          <chart-viewer v-if="chartOpen" class="mt-3" :data="chart" views="bar-h" :height="chartHeight" :minimal="true"></chart-viewer>
        </div>
      </div>

      <!-- every item -->
      <div class="d-flex flex-wrap align-items-center gap-2 mb-3">
        <div class="input-group" style="max-width:360px;">
          <span class="input-group-text bg-transparent"><i class="fa-solid fa-magnifying-glass" style="color:var(--subtle-text-color);"></i></span>
          <input v-model="q" class="form-control" :placeholder="'Search ' + label.toLowerCase() + '…'">
        </div>
        <div class="d-flex gap-1 p-1 rounded-3 ms-auto" style="background:var(--light-bg-color);">
          <button class="cov-sort" :class="{ on: sort === 'count' }" @click="sort = 'count'"><i class="fa-solid fa-arrow-down-wide-short me-1"></i>Most rules</button>
          <button class="cov-sort" :class="{ on: sort === 'name' }" @click="sort = 'name'"><i class="fa-solid fa-arrow-down-a-z me-1"></i>Name</button>
        </div>
        <span class="small text-muted">[[ items.length ]] shown</span>
      </div>

      <div class="row g-3">
        <div v-for="it in items" :key="it.name" class="col-md-6 col-xl-4">
          <div class="cov-card" :style="{ '--brand': it.color || '#0d6efd' }">
            <div class="cov-card__head">
              <span class="cov-card__icon"><i :class="it.icon || 'fa-solid fa-circle'"></i></span>
              <div class="flex-grow-1 min-w-0">
                <div class="fw-bold cov-ellipsis">[[ it.label ]]</div>
                <div class="small text-muted">[[ fmt(it.count) ]] rule[[ it.count === 1 ? '' : 's' ]]<template v-if="it.details.length"> · [[ it.details.length ]] detail[[ it.details.length === 1 ? '' : 's' ]]</template></div>
              </div>
              <a :href="rulesHref(it.name)" class="btn btn-sm btn-outline-primary rounded-pill px-3">Rules <i class="fa-solid fa-arrow-right ms-1"></i></a>
            </div>
            <div class="cov-bar"><span :style="{ width: pct(it.count) + '%' }"></span></div>
            <div v-if="it.formats.length" class="d-flex flex-wrap gap-1 mt-2">
              <span v-for="f in it.formats.slice(0, 6)" :key="f.name" class="cov-chip"><b>[[ f.name ]]</b> [[ fmt(f.count) ]]</span>
            </div>
            <template v-if="it.details.length">
              <button class="cov-more" @click="open = open === it.name ? null : it.name">
                <i class="fa-solid" :class="open === it.name ? 'fa-chevron-up' : 'fa-chevron-down'"></i>
                [[ open === it.name ? 'Hide' : 'Show' ]] the details
              </button>
              <div v-if="open === it.name" class="d-flex flex-wrap gap-1 mt-2">
                <a v-for="d in it.details" :key="d.name" :href="rulesHref(d.name)" class="cov-chip cov-chip--link">[[ d.label ]] <span>[[ fmt(d.count) ]]</span></a>
              </div>
            </template>
          </div>
        </div>
      </div>
      <div v-if="!items.length" class="text-center text-muted py-4">Nothing matches "[[ q ]]".</div>
    </template>
  </template>
</div>`,
}
