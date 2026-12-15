/**
 * WorkspaceStatusBar — the lifecycle filter of a workspace's rules (v2 workspace page):
 * All · Draft · Testing · Production · Deprecated, each with its count and colour dot.
 * Clicking the active status again goes back to All (same as the page's setStatus()).
 * Props: counts ({ total, draft, testing, production, deprecated } from /workspace/<uuid>/kpis), active (status | null)
 * Emits: select (status | null)
 * Style: css/v2/workspace/workspace_detail.css (.wsb-*)
 */
// the rule lifecycle statuses (Rule.status values: the code branches on them, not a setting)
export const WS_STATUSES = [
    { key: 'draft',      label: 'Draft',      icon: 'fa-pencil' },
    { key: 'testing',    label: 'Testing',    icon: 'fa-flask' },
    { key: 'production', label: 'Production', icon: 'fa-circle-check' },
    { key: 'deprecated', label: 'Deprecated', icon: 'fa-ban' },
];

const WorkspaceStatusBar = {
    name: 'WorkspaceStatusBar',
    props: {
        counts: { type: Object, default: () => ({}) },
        active: { type: String, default: null },
    },
    emits: ['select'],
    setup(props) {
        const pct = key => {
            const t = props.counts.total || 0;
            return t ? Math.round(((props.counts[key] || 0) / t) * 100) : 0;
        };
        return { WS_STATUSES, pct };
    },
    template: `
<div class="wsb" role="group" aria-label="Filter the rules by lifecycle status">
    <button type="button" class="wsb-item wsb-item--all" :class="{ 'is-on': !active }" @click="$emit('select', null)">
        <span class="wsb-item__n">{{ counts.total || 0 }}</span>
        <span class="wsb-item__label">All rules</span>
    </button>
    <button v-for="s in WS_STATUSES" :key="s.key" type="button" class="wsb-item" :class="['wsb-item--' + s.key, { 'is-on': active === s.key, 'is-zero': !counts[s.key] }]"
            :title="pct(s.key) + '% of the rules'" @click="$emit('select', s.key)">
        <span class="wsb-item__n">{{ counts[s.key] || 0 }}</span>
        <span class="wsb-item__label"><span class="wsb-dot"></span>{{ s.label }}</span>
    </button>
    <!-- how the rules split across the statuses -->
    <div v-if="counts.total" class="wsb-split" aria-hidden="true">
        <span v-for="s in WS_STATUSES" :key="s.key" :class="'wsb-split--' + s.key" :style="{ width: pct(s.key) + '%' }"></span>
    </div>
</div>`,
};
export default WorkspaceStatusBar;
