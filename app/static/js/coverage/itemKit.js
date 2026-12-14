// The page of one platform or malware family / kind (templates/coverage/item.html, backend
// features/coverage/coverage_kit_core.py) — the same kit as a CVE or ATT&CK technique page:
// coverage per format and gaps, charts (loaded only when their card is opened), what it is
// (MISP galaxy for malware), what it is linked to, top sources, bundles, every rule, zip, bundle.
import { formatLook } from '/static/js/rule/formatChip.js';
import KitBundleList from '/static/js/components/KitBundleList.js';
import RuleList from '/static/js/rule/ruleList.js';
import TagsDisplaysList from '/static/js/tags/tagsDisplaysList.js';
import VulnerabilityDisplaysList from '/static/js/vulnerability/vulnerabilityDisplayList.js';
import ChartViewer from '/static/js/components/chart-viewer.js';
import { useCollapsedCards } from '/static/js/components/collapsible-cards.js';
import { create_message } from '/static/js/toaster.js';

const { createApp, ref, computed, onMounted } = Vue;

const csrf = () => document.getElementById('csrf_token')?.value || '';

createApp({
    delimiters: ['[[', ']]'],
    components: { RuleList, TagsDisplaysList, VulnerabilityDisplaysList, ChartViewer, 'kit-bundle-list': KitBundleList },
    setup() {
        const { kind, item } = window.COVERAGE_ITEM;
        const itemUrl = (it) => `/coverage/${kind}/` + encodeURIComponent(it).replace(/%3A/g, ':');
        const base = itemUrl(item);
        const loading = ref(true), kit = ref(null), stats = ref(null);
        const descOpen = ref(false), refsOpen = ref(false), techOpen = ref(false), bundleBusy = ref(false);
        const csrfToken = csrf();

        async function loadStats() {
            if (stats.value) return;
            const res = await fetch(base + '/kit_stats');
            stats.value = res.ok ? await res.json() : null;
        }
        const { collapsed, toggle } = useCollapsedCards('coverage-kit', { charts: true },
            (card) => { if (card === 'charts') loadStats(); });

        const info = computed(() => (kit.value ? kit.value.info : { children: [], siblings: [], match_words: [] }));
        const coverageChart = computed(() => ({
            categories: ['Coverage'],
            series: [{ name: 'Coverage', values: [stats.value ? stats.value.coverage_pct : 0] }],
            meta: { unit: '%' },
        }));
        // the sub-families / details card: searchable, the 30 biggest first
        const familyQ = ref(''), familyAll = ref(false);
        const family = computed(() => info.value.children && info.value.children.length ? info.value.children : (info.value.siblings || []));
        const familyFiltered = computed(() => {
            const q = familyQ.value.trim().toLowerCase();
            return q ? family.value.filter(d => d.label.toLowerCase().includes(q)) : family.value;
        });
        const familyShown = computed(() => familyAll.value || familyQ.value ? familyFiltered.value : familyFiltered.value.slice(0, 30));
        const rulesUrl = computed(() => kit.value ? `/rule/rules_list?${kit.value.filter}=${encodeURIComponent(item)}` : '#');
        const sourceRulesUrl = (source) => `/rule/rules_list?${kit.value.filter}=${encodeURIComponent(item)}&sources=${encodeURIComponent(source)}`;

        async function load() {
            loading.value = true;
            try {
                const res = await fetch(base + '/kit_data');
                kit.value = res.ok ? await res.json() : null;
                if (kit.value && !collapsed.charts) loadStats();
            } finally {
                loading.value = false;
            }
        }

        async function createBundle(isPublic = true) {
            bundleBusy.value = true;
            try {
                const res = await fetch(base + '/bundle', {
                    method: 'POST',
                    headers: { 'X-CSRFToken': csrf(), Accept: 'application/json', 'Content-Type': 'application/json' },
                    body: JSON.stringify({ public: isPublic }),
                });
                let data;
                try { data = await res.json(); }
                catch { return create_message(`Could not create the bundle (HTTP ${res.status}) — reload the page and try again.`, 'danger-subtle'); }
                if (!data.success) return create_message(data.message, 'danger-subtle');
                create_message(data.message, 'success-subtle');
                window.location.href = data.url;
            } finally {
                bundleBusy.value = false;
            }
        }

        onMounted(load);

        // a format tile of "Coverage by format": scroll to the rule list, filtered on that format
        const kitRules = ref(null);
        function filterRules(fmt) {
            collapsed.rules = false;
            const list = kitRules.value;
            if (list) { list.ruleType = fmt; list.onFilterChange(); }
            const el = document.getElementById('kit-rules');
            if (el) setTimeout(() => el.scrollIntoView({ behavior: 'smooth', block: 'start' }), 50);
        }

        return { kitRules, filterRules, formatLook, base, loading, kit, info, stats, coverageChart, descOpen, refsOpen, techOpen, bundleBusy, csrfToken,
                 collapsed, toggle, itemUrl, familyQ, familyAll, family, familyFiltered, familyShown, rulesUrl, sourceRulesUrl, createBundle };
    },
}).mount('#main-container');
