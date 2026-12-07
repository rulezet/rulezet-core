/**
 * CoveragePage.js — the Coverage overview of Platforms, or of Malware & tools, in cards:
 * one card per kind / platform (rules, share, its biggest families or details), then the most
 * covered families / details, then the sources with the most of these rules. One search filters
 * everything, kinds AND their details ("lockbit" keeps Ransomware and shows LockBit). Every name
 * opens its own page (/coverage/<kind>/<item>, a kit like the CVE / ATT&CK ones).
 * Data: GET /coverage/<kind>/data (cached server-side).
 */
const { ref, computed, onMounted } = Vue

export default {
    name: 'CoveragePage',
    delimiters: ['[[', ']]'],
    props: {
        kind:  { type: String, required: true },     // platforms | malware
        label: { type: String, required: true },
    },
    setup(props) {
        const data = ref(null), loading = ref(true), error = ref(''), q = ref('')
        const isMalware = props.kind === 'malware'
        const words = isMalware
            ? { kinds: 'By kind', kind: 'kind', top: 'Most covered families & tools', detail: 'family', details: 'families',
                placeholder: 'LockBit, Emotet, Mimikatz, Ransomware…' }
            : { kinds: 'By platform', kind: 'platform', top: 'Most covered details', detail: 'detail', details: 'details',
                placeholder: 'Windows, Sysmon, AWS, Linux…' }

        onMounted(async () => {
            try {
                const r = await fetch(`/coverage/${props.kind}/data`)
                if (!r.ok) throw new Error()
                data.value = await r.json()
            } catch (e) { error.value = 'Could not load the figures.' }
            finally { loading.value = false }
        })

        const itemUrl = (item) => `/coverage/${props.kind}/` + encodeURIComponent(item).replace(/%3A/g, ':')
        const fmt = (n) => (n || 0).toLocaleString()
        const query = computed(() => q.value.trim().toLowerCase())
        const kinds = computed(() => data.value ? data.value.items : [])
        const covered = computed(() => data.value ? data.value.rules_covered || 1 : 1)
        const share = (n) => Math.max(1, Math.round(n * 100 / covered.value))

        // a kind is shown when its name or one of its details matches; its chips show the matches first
        const cards = computed(() => kinds.value.map(k => {
            const hits = query.value ? k.details.filter(d => d.label.toLowerCase().includes(query.value)) : []
            const nameHit = !query.value || k.label.toLowerCase().includes(query.value)
            return { ...k, nameHit, hits, chips: (hits.length ? hits : k.details).slice(0, 4) }
        }).filter(k => k.nameHit || k.hits.length))

        const allDetails = computed(() => kinds.value.flatMap(k => k.details.map(d => ({
            item: d.name, label: d.label, rules: d.count, kind: k.label, icon: k.icon, color: k.color,
        }))).sort((a, b) => b.rules - a.rules))
        const top = computed(() => (query.value
            ? allDetails.value.filter(d => d.label.toLowerCase().includes(query.value) || d.kind.toLowerCase().includes(query.value))
            : allDetails.value).slice(0, 12))
        const sources = computed(() => (data.value && data.value.sources) || [])
        const maxSource = computed(() => Math.max(1, ...sources.value.map(s => s.rules)))
        const sourceUrl = (source) => `/rule/rules_list?sources=${encodeURIComponent(source)}`

        return { data, loading, error, q, query, isMalware, words, itemUrl, fmt, share, cards, top, sources, maxSource, sourceUrl }
    },
    template: `
<div>
  <!-- search: filters every section -->
  <div class="cov-toolbar">
    <div class="dt-search cov-grid-search">
      <i class="fas fa-search dt-search-icon"></i>
      <input class="dt-search-input" type="text" v-model="q" :placeholder="words.placeholder">
    </div>
    <span v-if="data" class="cov-toolbar__note">
      <b>[[ fmt(data.rules_covered) ]]</b> of [[ fmt(data.rules_total) ]] rules name a [[ words.kind ]] · <b>[[ data.items.length ]]</b> [[ words.kind ]]s · <b>[[ fmt(data.details_total) ]]</b> [[ words.details ]]
    </span>
  </div>

  <div v-if="loading" aria-busy="true">
    <div class="cov-grid"><span v-for="n in 8" :key="n" class="cov-skel cov-skel--card"></span></div>
  </div>
  <div v-else-if="error" class="alert alert-warning"><i class="fa-solid fa-circle-info me-2"></i>[[ error ]]</div>
  <div v-else-if="!data.items.length" class="h-card"><div class="h-card__body text-center text-muted py-5">
    <i class="fa-solid fa-magnifying-glass fs-2 d-block mb-2"></i>No rule names a [[ words.kind ]] yet.
  </div></div>
  <template v-else>

    <!-- one card per kind / platform -->
    <div class="cov-section-title"><span class="cov-section-title__bar"></span>[[ words.kinds ]]<small>[[ cards.length ]]</small></div>
    <div class="cov-grid">
      <div v-for="k in cards" :key="k.name" class="cov-kcard" :style="{ '--brand': k.color || '#0d6efd' }">
        <a :href="itemUrl(k.name)" class="cov-kcard__head">
          <span class="cov-kcard__icon"><i :class="k.icon"></i></span>
          <span class="cov-kcard__titles">
            <span class="cov-kcard__name">[[ k.label ]]</span>
            <span class="cov-kcard__sub">[[ k.details.length ]] [[ k.details.length === 1 ? words.detail : words.details ]]</span>
          </span>
          <span class="cov-kcard__count">[[ fmt(k.count) ]]<small>rules</small></span>
        </a>
        <div class="cov-kcard__share">
          <span class="kit-row__bar" :style="{ '--bar': k.color }"><span :style="{ width: share(k.count) + '%' }"></span></span>
          <span>[[ share(k.count) ]] %</span>
        </div>
        <div v-if="k.chips.length" class="cov-kcard__chips">
          <a v-for="d in k.chips" :key="d.name" :href="itemUrl(d.name)" class="cov-chip-link" :class="{ 'cov-chip-link--hit': k.hits.length }">
            [[ d.label ]]<span>[[ fmt(d.count) ]]</span>
          </a>
          <a v-if="k.details.length > k.chips.length && !k.hits.length" :href="itemUrl(k.name)" class="cov-chip-more">+[[ k.details.length - k.chips.length ]]</a>
        </div>
        <div v-else class="cov-kcard__empty">No [[ words.detail ]] named — the rules only say "[[ k.label ]]".</div>
      </div>
    </div>
    <div v-if="!cards.length" class="text-center text-muted py-4">Nothing matches “[[ q ]]”.</div>

    <!-- most covered families / details -->
    <template v-if="top.length">
      <div class="cov-section-title mt-5"><span class="cov-section-title__bar"></span>[[ words.top ]]</div>
      <div class="cov-grid cov-grid--small">
        <a v-for="(d, i) in top" :key="d.item" :href="itemUrl(d.item)" class="cov-fcard" :style="{ '--brand': d.color || '#0d6efd' }">
          <span class="cov-fcard__rank">[[ i + 1 ]]</span>
          <span class="cov-fcard__body">
            <span class="cov-fcard__name">[[ d.label ]]</span>
            <span class="cov-fcard__kind"><i :class="d.icon"></i>[[ d.kind ]]</span>
          </span>
          <span class="cov-fcard__count">[[ fmt(d.rules) ]]</span>
        </a>
      </div>
    </template>

    <!-- where these rules come from -->
    <template v-if="sources.length && !query">
      <div class="cov-section-title mt-5"><span class="cov-section-title__bar"></span>Top sources<small>repositories and feeds with the most of these rules</small></div>
      <div class="cov-grid cov-grid--small">
        <div v-for="s in sources" :key="s.source" class="cov-scard">
          <span class="cov-scard__icon"><i :class="s.url ? 'fa-brands fa-git-alt' : 'fa-solid fa-database'"></i></span>
          <span class="cov-scard__body">
            <a :href="sourceUrl(s.source)" class="cov-scard__name" :title="s.source">[[ s.label ]]</a>
            <span class="kit-row__bar mt-1"><span :style="{ width: (100 * s.rules / maxSource) + '%' }"></span></span>
          </span>
          <span class="cov-scard__count">[[ fmt(s.rules) ]]</span>
          <a v-if="s.url" :href="s.url" target="_blank" rel="noopener noreferrer" class="cov-scard__ext" title="Open the repository"><i class="fa-solid fa-arrow-up-right-from-square"></i></a>
        </div>
      </div>
    </template>
  </template>
</div>`,
}
