/**
 * insightsPage.js — the v2 Insights page (templates/v2/platform/stats.html).
 * One call to /platform/insights_summary (cached on the server, insights_core.py); admins can ask for
 * the figures to be computed again (POST …/refresh). Formats keep their logo and colour (formatLook).
 */
import { formatLook } from '/static/js/rule/formatChip.js'
import { create_message } from '/static/js/toaster.js'
import VulnId from '/static/js/components/VulnId.js'

const { createApp, ref, reactive, computed, onMounted } = Vue

// One ECharts chart from a ready option — the Insights charts need images (format logos) in their labels.
const InsChart = {
    props: { option: { type: Object, required: true }, height: { type: String, default: '280px' } },
    emits: ['pick'],
    template: '<div ref="el" :style="{ height, width: \'100%\' }"></div>',
    mounted() {
        this.chart = window.echarts.init(this.$refs.el, null, { renderer: 'canvas' })
        this.chart.setOption(this.option, true)
        this.chart.on('click', p => this.$emit('pick', p))
        this.ro = new ResizeObserver(() => this.chart && this.chart.resize())
        this.ro.observe(this.$refs.el)
    },
    watch: { option(o) { if (this.chart) this.chart.setOption(o, true) } },
    unmounted() { if (this.ro) this.ro.disconnect(); if (this.chart) this.chart.dispose() },
}
const css = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim()
const TIP = () => ({ backgroundColor: css('--card-bg-color') || '#fff', borderColor: css('--border-color') || '#ddd',
                     textStyle: { color: css('--text-color') || '#222', fontSize: 12 } })
// lively but not loud
const PALETTE = ['#4f7be0', '#14a3b8', '#2fb36f', '#f2a93b', '#ef6c4a', '#8b6fe0', '#e0569b', '#7f8ea3']

const GROWTH = [
    { key: 'rules', label: 'Rules added' },
    { key: 'total', label: 'Total rules' },
    { key: 'bundles', label: 'Bundles' },
]
const PROVIDERS = { github: 'fa-brands fa-github', gitlab: 'fa-brands fa-gitlab', bitbucket: 'fa-brands fa-bitbucket', gitea: 'fa-solid fa-mug-hot' }

export function mountInsights(el, { csrf, cacheSeconds }) {
    createApp({
        delimiters: ['[[', ']]'],
        components: { 'vuln-id': VulnId, 'ins-chart': InsChart },
        setup() {
            const data = ref(null)
            const failed = ref(false)
            const refreshing = ref(false)
            const growthView = ref('rules')
            const showAll = reactive({ formats: false })

            async function load() {
                failed.value = false
                try {
                    const r = await fetch('/platform/insights_summary')
                    if (!r.ok) throw new Error(r.status)
                    data.value = await r.json()
                } catch (e) { failed.value = true }
            }
            async function refresh() {
                refreshing.value = true
                try {
                    const r = await fetch('/platform/insights_summary/refresh', { method: 'POST', headers: { 'X-CSRFToken': csrf } })
                    if (!r.ok) throw new Error(r.status)
                    data.value = await r.json()
                    create_message('Figures computed again.', 'success-subtle')
                } catch (e) { create_message('Could not refresh the figures.', 'danger-subtle') }
                refreshing.value = false
            }

            const n = v => (v == null ? '—' : Number(v).toLocaleString('en-US'))
            const pct = (v, max) => (max ? Math.max(2, Math.round(v / max * 100)) : 0)
            const look = f => formatLook(f)
            const providerIcon = p => PROVIDERS[p] || 'fa-solid fa-code-branch'

            const recentRows = computed(() => {
                const r = data.value.recent
                return [
                    { key: 'rules', label: 'Rules added', icon: 'fa-solid fa-plus', href: '/rule/rules_list?sort=creation_date&dir=desc', ...r.rules },
                    { key: 'updated', label: 'Rules updated', icon: 'fa-solid fa-pen', href: '/rule/rules_list?sort=last_modif&dir=desc', ...r.updated },
                    { key: 'bundles', label: 'Bundles published', icon: 'fa-solid fa-box', href: '/bundle/list', ...r.bundles },
                    { key: 'users', label: 'New members', icon: 'fa-solid fa-user-plus', href: '/account/contributor', ...r.users },
                    { key: 'comments', label: 'Comments', icon: 'fa-regular fa-comment', href: '/community/comments', ...r.comments },
                    { key: 'proposals', label: 'Edit proposals', icon: 'fa-solid fa-code-pull-request', href: '/rule/rule_propose_edit', ...r.proposals },
                ]
            })
            function deltaText(r) {
                if (!r.before) return r.now ? 'new' : '='
                const d = Math.round((r.now - r.before) / r.before * 100)
                return d === 0 ? '=' : (d > 0 ? '+' : '') + d + '%'
            }
            const deltaClass = r => (r.now > r.before ? 'is-up' : r.now < r.before ? 'is-down' : 'is-flat')


            function ago(iso) {
                const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000)
                if (s < 90) return 'just now'
                if (s < 3600) return Math.round(s / 60) + ' min ago'
                if (s < 86400) return Math.round(s / 3600) + ' h ago'
                return Math.round(s / 86400) + ' d ago'
            }
            const fullDate = iso => new Date(iso).toLocaleString()
            const cacheText = computed(() => {
                const s = cacheSeconds || 0
                if (!s) return 'no time (cache off)'
                if (s % 3600 === 0) return (s / 3600) + (s === 3600 ? ' hour' : ' hours')
                return Math.round(s / 60) + ' minutes'
            })

            // ── charts (ECharts options for InsChart) ──
            // donut of the formats: labels at the end of their line — logo (its own proportions), name, share and count;
            // the total in the hole; a hover card with the logo. Small slices are left to the list beside the chart.
            const formatsChart = computed(() => {
                const f = data.value.formats, top = f.slice(0, 8), restN = f.slice(8).reduce((a, x) => a + x.count, 0)
                const total = f.reduce((a, x) => a + x.count, 0) || 1
                const text = css('--text-color') || '#222', sub = css('--subtle-text-color') || '#777'
                const rich = {
                    name: { fontSize: 12, fontWeight: 700, color: text, padding: [0, 0, 0, 5] },
                    pct: { fontSize: 11, fontWeight: 700, fontFamily: 'Space Mono, monospace', color: text, padding: [4, 0, 0, 0] },
                    cnt: { fontSize: 11, color: sub, padding: [4, 0, 0, 4] },
                }
                const items = top.map((x, i) => {
                    const l = look(x.name), share = x.count / total
                    if (l.logo) rich['l' + i] = { height: 16, backgroundColor: { image: l.logo } }
                    const show = share >= 0.01
                    return { name: l.title, value: x.count, key: x.name, logo: l.logo, itemStyle: { color: l.color },
                             label: { show, formatter: (l.logo ? '{l' + i + '|}' : '') + '{name|' + l.title + '}\n{pct|' + (share * 100).toFixed(share < 0.1 ? 1 : 0) + '%}{cnt|' + n(x.count) + '}' },
                             labelLine: { show } }
                })
                if (restN) items.push({ name: 'Other formats', value: restN, itemStyle: { color: '#b7c0ce' }, label: { show: false }, labelLine: { show: false } })
                const short = total >= 1e6 ? (total / 1e6).toFixed(1) + 'M' : total >= 1e3 ? Math.round(total / 1e3) + 'k' : String(total)
                return {
                    tooltip: { trigger: 'item', ...TIP(), padding: [8, 10], formatter: p => {
                        const img = p.data.logo ? `<img src="${p.data.logo}" style="height:18px;vertical-align:-4px;margin-right:6px">` : `<span style="display:inline-block;width:10px;height:10px;border-radius:3px;background:${p.color};margin-right:6px"></span>`
                        return `${img}<b>${p.name}</b><br><span style="font-family:Space Mono,monospace">${n(p.value)}</span> rules · ${p.percent}%`
                    } },
                    graphic: [{ type: 'text', left: 'center', top: '43%', style: { text: short, fill: text, font: '700 22px Space Mono, monospace', textAlign: 'center' } },
                              { type: 'text', left: 'center', top: '53%', style: { text: 'rules', fill: sub, font: '12px sans-serif', textAlign: 'center' } }],
                    series: [{ type: 'pie', radius: ['52%', '74%'], center: ['50%', '50%'], data: items, startAngle: 100,
                               itemStyle: { borderColor: css('--card-bg-color') || '#fff', borderWidth: 3, borderRadius: 6 },
                               label: { rich, alignTo: 'labelLine', bleedMargin: 6, distanceToLabelLine: 6 },
                               labelLine: { length: 18, length2: 22, smooth: 0.2, lineStyle: { color: css('--border-color') || '#ccc', width: 1.2 } },
                               labelLayout: { hideOverlap: true, moveOverlap: 'shiftY' },
                               emphasis: { scale: true, scaleSize: 5, label: { show: true } } }],
                }
            })
            // a click on a slice gives its title: back to the format key
            const formatKey = title => (data.value.formats.find(x => look(x.name).title === title) || {}).name || ''
            const pickFormat = p => { if (p.data && p.data.key) go('/rule/rules_list?rule_type=', p.data.key) }
            const tactics = computed(() => (data.value.tactics || []).filter(t => t.total))
            // a colour mixed with white (amount 0..1): same hue, easier on the eyes
            function soft(hex, amount = 0.35) {
                const m = /^#?([0-9a-f]{6})$/i.exec(hex || ''); if (!m) return hex
                const v = parseInt(m[1], 16), mix = c => Math.round(c + (255 - c) * amount)
                return '#' + [v >> 16, (v >> 8) & 255, v & 255].map(c => mix(c).toString(16).padStart(2, '0')).join('')
            }
            // ATT&CK tile: tinted by coverage (amber < 50 %, blue < 80 %, green)
            const tileStyle = pct => ({ '--tac': tacColor(pct), background: `color-mix(in srgb, ${tacColor(pct)} 9%, var(--card-bg-color))` })
            const pieOf = (rows, colorOf) => ({
                tooltip: { trigger: 'item', ...TIP(), formatter: p => `<b>${p.name}</b><br>${n(p.value)} rules · ${p.percent}%` },
                series: [{ type: 'pie', radius: ['46%', '72%'], center: ['50%', '50%'], label: { show: false }, labelLine: { show: false },
                           itemStyle: { borderColor: css('--card-bg-color') || '#fff', borderWidth: 2, borderRadius: 5 },
                           data: rows.map((r, i) => ({ name: r.name, value: r.count, itemStyle: { color: colorOf(r, i) } })) }],
            })
            const licensesChart = computed(() => pieOf(data.value.licenses, (r, i) => PALETTE[i % PALETTE.length]))
            const malwareChart = computed(() => {
                const o = pieOf(data.value.malware, (m, i) => m.color || PALETTE[i % PALETTE.length])
                o.series[0].roseType = 'radius'; o.series[0].radius = ['14%', '78%']
                return o
            })
            // growth: rules added per month stacked by format (their colours), total rules, bundles per month
            const growthChart = computed(() => {
                const g = data.value.growth
                const axis = { color: css('--subtle-text-color') || '#888', fontSize: 11 }
                const base = {
                    tooltip: { trigger: 'axis', ...TIP(), axisPointer: { type: 'shadow' } },
                    grid: { top: 14, right: 12, bottom: 4, left: 4, containLabel: true },
                    xAxis: { type: 'category', data: g.months, axisLabel: axis, axisTick: { show: false }, axisLine: { lineStyle: { color: css('--border-color') || '#ddd' } } },
                    yAxis: { type: 'value', axisLabel: { ...axis, formatter: v => v >= 1000 ? (v / 1000) + 'k' : v }, splitLine: { lineStyle: { color: css('--border-color') || '#eee', type: 'dashed' } } },
                }
                if (growthView.value === 'rules') {
                    const list = g.by_format && g.by_format.length ? g.by_format : [{ name: 'Rules', values: g.rules }]
                    return { ...base, series: list.map(s => ({ name: s.name === 'other' ? 'Other formats' : look(s.name).title, type: 'bar', stack: 'r', barMaxWidth: 26,
                        data: s.values, itemStyle: { color: s.name === 'other' ? '#b7c0ce' : look(s.name).color } })) }
                }
                if (growthView.value === 'total') {
                    return { ...base, series: [{ name: 'Total rules', type: 'line', smooth: true, symbol: 'none', data: g.total,
                        lineStyle: { width: 2.5, color: '#4f7be0' }, areaStyle: { color: 'rgba(79, 123, 224, .14)' } }] }
                }
                return { ...base, series: [{ name: 'Bundles', type: 'bar', barMaxWidth: 26, data: g.bundles, itemStyle: { color: '#14a3b8', borderRadius: [4, 4, 0, 0] } }] }
            })
            // a click on the growth chart: the rules of that format / the bundles / every rule
            function pickGrowth(p) {
                if (growthView.value === 'bundles') return go('/bundle/list', '')
                if (growthView.value === 'total') return go('/rule/rules_list', '')
                const s = (data.value.growth.by_format || [])[p.seriesIndex]
                go(s && s.name !== 'other' ? '/rule/rules_list?rule_type=' : '/rule/formats', s && s.name !== 'other' ? s.name : '')
            }
            // podium: 2nd · 1st · 3rd
            const podium = computed(() => {
                const c = data.value.contributors.slice(0, 3).map((x, i) => ({ ...x, place: i + 1 }))
                return c.length === 3 ? [c[1], c[0], c[2]] : c.length === 2 ? [c[1], c[0]] : c
            })
            const growthLegend = computed(() => growthView.value === 'rules' ? (data.value.growth.by_format || []) : [])

            function go(base, value) { if (value !== '' || !base.endsWith('=')) location.href = base + (value ? encodeURIComponent(value) : '') }
            const initials = name => (name || '?').split(/\s+/).filter(Boolean).slice(0, 2).map(w => w[0].toUpperCase()).join('')
            const repoName = label => label.replace(/^(github\.com|gitlab\.com|bitbucket\.org)\//, '')
            const licColor = i => PALETTE[i % PALETTE.length]
            const tacColor = pct => (pct >= 80 ? '#2fb36f' : pct >= 50 ? '#4f7be0' : '#f2a93b')
            const shortLicense = l => l.replace(/\s+https?:\/\/\S+/g, '').slice(0, 48)
            const tint = c => (c ? c + '1a' : null)

            onMounted(load)
            return { data, failed, refreshing, load, refresh, n, pct, look, providerIcon, recentRows, deltaText, deltaClass,
                     GROWTH, growthView, growthChart, showAll, ago, fullDate, cacheText,
                     formatsChart, formatKey, tactics, licensesChart, malwareChart, go, initials, repoName, tint, licColor, shortLicense, soft, tileStyle, tacColor, pickFormat, growthLegend, pickGrowth, podium }
        },
    }).mount(el)
}
