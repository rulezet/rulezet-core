/**
 * MyContributions.js — the "My contributions" tab of the v2 Contributors page (v2/account/contributor.html).
 * Replaces, in v2 only, the classic UserContributionStatsComponent (KPI cards, gauge, radar), with the same data:
 * /account/user_contributions/<id> (stats, badges, new badges, secret badges) and /account/badges_catalog.
 * Shows where you stand (level, points, rank, streak, next level), where your points come from (count × value of
 * each source, from the setting gamification.points passed by the page), your activity and your badges.
 * Props: userId · sources [{key, label, icon, description, points}] · levels [[level, points], …]
 */
import { create_message } from '/static/js/toaster.js'
import { MASCOT_ENABLED } from '/static/js/components/mascot.js'

const { ref, computed, onMounted, nextTick } = Vue

// stat behind each point source (gamification.points keys → Gamification.to_json fields)
const COUNT_OF = {
    suggestions_accepted: s => s.suggestions_accepted,
    rules_owned: s => s.rules_owned,
    bundles_owned: s => s.bundles_owned,
    rule_tests_contributed: s => s.rule_tests_contributed,
    attack_mappings_contributed: s => s.attack_mappings_contributed,
    rules_popular_score: s => Math.max(0, s.rules_popular_score || 0),
    rules_liked_or_disliked: s => (s.rules_liked || 0) + (s.rules_disliked || 0),
    consecutive_days_active: s => s.consecutive_days_active,
}
const PALETTE = ['#4f7be0', '#14a3b8', '#2fb36f', '#f2a93b', '#ef6c4a', '#8b6fe0', '#e0569b', '#7f8ea3']

export default {
    name: 'MyContributions',
    delimiters: ['[[', ']]'],
    props: {
        userId: { type: Number, required: true },
        sources: { type: Array, default: () => [] },
        levels: { type: Array, default: () => [] },
    },
    setup(props) {
        const loading = ref(true)
        const stats = ref(null)
        const catalog = ref([])
        const unlocked = ref(new Set())
        const fxRoot = ref(null)
        const n = v => (v == null ? '—' : Number(v).toLocaleString('en-US'))

        async function load() {
            loading.value = true
            try {
                const [cat, mine] = await Promise.all([
                    fetch('/account/badges_catalog').then(r => (r.ok ? r.json() : { badges: [] })),
                    fetch(`/account/user_contributions/${props.userId}`).then(r => (r.ok ? r.json() : null)),
                ])
                if (!mine) throw new Error('no data')
                stats.value = mine.user_stats
                unlocked.value = new Set((mine.badges || []).map(b => b.badge_key))
                const known = new Set((cat.badges || []).map(b => b.key))
                catalog.value = [...(cat.badges || []), ...(mine.secret_badges || []).filter(b => !known.has(b.key))]
                const fresh = (mine.new_badges || []).map(k => catalog.value.find(b => b.key === k)?.name).filter(Boolean)
                if (fresh.length) { create_message('New badge: ' + fresh.join(', '), 'success-subtle'); nextTick(confetti) }
            } catch (e) {
                create_message('Could not load your contributions.', 'danger-subtle')
            } finally { loading.value = false }
        }
        function confetti() {
            const fx = fxRoot.value
            if (!fx || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return
            fx.innerHTML = ''
            for (let i = 0; i < 70; i++) {
                const p = document.createElement('div')
                p.className = 'ud-confetti'
                p.style.left = Math.random() * 100 + '%'
                p.style.background = PALETTE[i % PALETTE.length]
                p.style.animationDelay = (Math.random() * 1.2) + 's'
                p.style.animationDuration = (2.4 + Math.random() * 1.8) + 's'
                fx.appendChild(p)
            }
            setTimeout(() => { fx.innerHTML = '' }, 4500)
        }

        // ── level ──
        const level = computed(() => {
            const pts = stats.value?.total_points || 0
            const lv = [...props.levels].sort((a, b) => a[1] - b[1])
            let cur = lv[0] || [1, 0], next = null
            for (const l of lv) { if (pts >= l[1]) cur = l; else { next = l; break } }
            const pct = next ? Math.min(100, Math.max(0, Math.round((pts - cur[1]) / ((next[1] - cur[1]) || 1) * 100))) : 100
            return { level: cur[0], next, pct, missing: next ? next[1] - pts : 0 }
        })

        // ── where the points come from ──
        const breakdown = computed(() => {
            if (!stats.value) return []
            const rows = props.sources.map((s, i) => {
                const count = (COUNT_OF[s.key] || (() => 0))(stats.value) || 0
                return { ...s, count, earned: count * s.points, color: PALETTE[i % PALETTE.length] }
            })
            const total = rows.reduce((a, r) => a + r.earned, 0) || 1
            return rows.map(r => ({ ...r, share: r.earned / total })).sort((a, b) => b.earned - a.earned)
        })
        const earnedTotal = computed(() => breakdown.value.reduce((a, r) => a + r.earned, 0))

        // ── activity ──
        const activity = computed(() => {
            const s = stats.value || {}
            return [
                { label: 'Rules owned', icon: 'fa-solid fa-file-shield', value: s.rules_owned, href: `/account/detail_user/${props.userId}` },
                { label: 'Edits accepted', icon: 'fa-solid fa-check-double', value: s.suggestions_accepted, sub: `${n(s.suggestions_submitted)} sent · ${n(s.suggestions_rejected)} rejected`, href: '/rule/rule_propose_edit' },
                { label: 'Bundles', icon: 'fa-solid fa-layer-group', value: s.bundles_owned, href: `/account/detail_user/${props.userId}` },
                { label: 'Test days', icon: 'fa-solid fa-flask', value: s.rule_tests_contributed },
                { label: 'ATT&CK mappings', icon: 'fa-solid fa-crosshairs', value: s.attack_mappings_contributed, href: '/attack' },
                { label: 'Votes cast', icon: 'fa-solid fa-thumbs-up', value: (s.rules_liked || 0) + (s.rules_disliked || 0), sub: `${n(s.rules_liked)} up · ${n(s.rules_disliked)} down` },
                { label: 'Popularity', icon: 'fa-solid fa-star', value: s.rules_popular_score, sub: 'votes on your rules' },
                { label: 'Streak', icon: 'fa-solid fa-fire', value: s.consecutive_days_active, sub: s.consecutive_days_active === 1 ? 'day in a row' : 'days in a row' },
            ]
        })

        // ── badges: earned first ──
        const badges = computed(() => catalog.value.map(b => ({ ...b, got: unlocked.value.has(b.key) }))
            .sort((a, b) => Number(b.got) - Number(a.got)))
        const badgesGot = computed(() => badges.value.filter(b => b.got).length)
        const user = computed(() => stats.value?.user || {})
        const avatar = computed(() => user.value.profile_picture || null)
        const name = computed(() => user.value.username || [user.value.first_name, user.value.last_name].filter(Boolean).join(' ') || 'You')
        const initials = computed(() => name.value.split(/\s+/).slice(0, 2).map(w => w[0]?.toUpperCase() || '').join(''))
        const lastActive = computed(() => {
            const d = stats.value?.last_contribution_date
            return d ? new Date(d).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' }) : null
        })

        onMounted(load)
        return { loading, stats, n, level, breakdown, earnedTotal, activity, badges, badgesGot, avatar, name, initials, lastActive, fxRoot, mascot: MASCOT_ENABLED, userId: props.userId }
    },
    template: `
<div class="mc">
    <div ref="fxRoot" class="ud-fx"></div>

    <template v-if="loading">
        <section class="ct-card mc-hero"><span class="ct-sk mc-sk-ava"></span><div class="mc-sk-lines"><span class="ct-sk" style="width:180px;height:16px"></span><span class="ct-sk" style="width:260px"></span><span class="ct-sk" style="width:100%;height:8px"></span></div></section>
        <section class="ct-card"><span class="ct-sk" style="width:160px;height:14px"></span><div v-for="k in 5" :key="k" class="mc-src"><span class="ct-sk" style="width:40%"></span><span class="ct-sk" style="width:100%"></span></div></section>
    </template>

    <p v-else-if="!stats" class="ct-none">Your contributions could not be loaded.</p>

    <template v-else>
    <!-- where you stand -->
    <section class="ct-card mc-hero">
        <a class="mc-ava" :href="'/account/detail_user/' + userId"><img v-if="avatar" :src="avatar" alt=""><b v-else>[[ initials ]]</b></a>
        <div class="mc-hero-main">
            <div class="mc-hero-top">
                <a class="mc-name" :href="'/account/detail_user/' + userId">[[ name ]]</a>
                <span class="mc-level">Level [[ level.level ]]</span>
                <span v-if="stats.global_rank" class="mc-rank"><i class="fa-solid fa-ranking-star"></i>#[[ stats.global_rank ]]</span>
                <span class="mc-streak" :class="{ 'is-on': stats.consecutive_days_active > 0 }"><i class="fa-solid fa-fire"></i>[[ stats.consecutive_days_active ]] day[[ stats.consecutive_days_active === 1 ? '' : 's' ]] streak</span>
            </div>
            <div class="mc-points"><b>[[ n(stats.total_points) ]]</b> points<span v-if="lastActive"> · last contribution [[ lastActive ]]</span></div>
            <div class="mc-next">
                <div class="ep-you-bar"><i :style="{ width: level.pct + '%' }"></i></div>
                <span v-if="level.next"><b>[[ n(level.missing) ]]</b> points to Level [[ level.next[0] ]] · [[ level.pct ]]%</span>
                <span v-else><i class="fa-solid fa-crown" style="color:#e3a008"></i> Top level reached</span>
            </div>
        </div>
    </section>

    <div class="mc-grid">
        <!-- where the points come from -->
        <section class="ct-card">
            <header class="v2-sec"><h2>Where your points come from</h2><span class="v2-sec__note">count × value of each action</span></header>
            <div class="mc-stack" v-if="earnedTotal">
                <i v-for="r in breakdown.filter(x => x.earned)" :key="r.key" :style="{ width: (r.share * 100) + '%', background: r.color }" :title="r.label + ': ' + Math.round(r.share * 100) + '%'"></i>
            </div>
            <div v-for="r in breakdown" :key="r.key" class="mc-src" :class="{ 'is-zero': !r.count }">
                <span class="mc-src-icon" :style="{ color: r.color, background: r.color + '1a' }"><i :class="'fa-solid ' + r.icon"></i></span>
                <div class="mc-src-main">
                    <div class="mc-src-top"><b>[[ r.label ]]</b><span class="mc-src-calc">[[ n(r.count) ]] × [[ r.points ]]</span><span class="mc-src-pts">[[ n(r.earned) ]]</span></div>
                    <div class="mc-src-bar"><i :style="{ width: Math.max(r.earned ? 1.5 : 0, r.share * 100) + '%', background: r.color }"></i></div>
                </div>
            </div>
            <a class="ins-all mc-all" href="/account/how_to_earn_points">How points are earned<i class="fa-solid fa-arrow-right"></i></a>
        </section>

        <!-- activity -->
        <section class="ct-card">
            <header class="v2-sec"><h2>Your activity</h2></header>
            <div class="mc-acts">
                <component :is="a.href ? 'a' : 'div'" v-for="a in activity" :key="a.label" class="mc-act" :href="a.href || null">
                    <span class="mc-act-label"><i :class="a.icon"></i>[[ a.label ]]</span>
                    <b>[[ n(a.value ?? 0) ]]</b>
                    <small v-if="a.sub">[[ a.sub ]]</small>
                </component>
            </div>
        </section>
    </div>

    <!-- badges -->
    <section class="ct-card">
        <header class="v2-sec"><h2>Badges</h2><span class="v2-sec__note">[[ badgesGot ]] of [[ badges.length ]] earned</span></header>
        <div class="mc-badge-bar"><i :style="{ width: (badges.length ? badgesGot / badges.length * 100 : 0) + '%' }"></i></div>
        <div class="ep-badges">
            <div v-for="b in badges" :key="b.key" class="ep-badge" :class="['ud-badge-tile--' + b.color, { 'is-got': b.got }]" :title="b.description">
                <span class="ep-badge-icon"><img v-if="mascot" :src="'/static/images/rulezy/' + b.rulezy_pose + '.png'" alt=""><i v-else :class="(b.icon || '').startsWith('fa-') ? 'fa-solid ' + b.icon : b.icon"></i></span>
                <div><b>[[ b.name ]]<i v-if="b.got" class="fa-solid fa-circle-check ep-got"></i></b><p>[[ b.description ]]</p></div>
            </div>
        </div>
        <a class="ins-all mc-all" href="/account/how_to_earn_points">Every badge and how to get it<i class="fa-solid fa-arrow-right"></i></a>
    </section>
    </template>
</div>`,
}
