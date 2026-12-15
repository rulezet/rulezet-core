/**
 * WorkspaceCard — one workspace in the workspaces page (v2): its icon in its colour, name, description,
 * how many rules / bundles, owner (when every user's workspaces are shown), last change; the whole card
 * opens the workspace, a ⋮ menu deletes it.
 * Props: ws (Workspace.to_json()), showOwner
 * Emits: remove (ws)
 * Style: css/v2/workspace/workspaces.css (.wsc-*)
 */
const WorkspaceCard = {
    name: 'WorkspaceCard',
    props: {
        ws:        { type: Object, required: true },
        showOwner: { type: Boolean, default: false },
    },
    emits: ['remove'],
    setup(props) {
        const href = Vue.computed(() => `/workspace/${props.ws.uuid}`);
        const changed = Vue.computed(() => (props.ws.updated_at || props.ws.created_at || '').slice(0, 10));
        return { href, changed };
    },
    template: `
<article class="wsc" :style="{ '--ws': ws.color || '#1d4ed8' }">
    <a :href="href" class="wsc-link" :aria-label="'Open ' + ws.name"></a>
    <div class="wsc-top">
        <span class="wsc-icon"><i :class="'fa-solid ' + (ws.icon || 'fa-folder')"></i></span>
        <div class="wsc-head">
            <h3 class="wsc-name" :title="ws.name">{{ ws.name }}</h3>
            <div class="wsc-meta">
                <span v-if="showOwner && ws.owner_name"><i class="fa-solid fa-user"></i>{{ ws.owner_name }}</span>
                <span v-if="changed" title="Last change"><i class="fa-regular fa-clock"></i>{{ changed }}</span>
            </div>
        </div>
        <div class="dropdown wsc-menu">
            <button type="button" class="wsc-sq" data-bs-toggle="dropdown" aria-expanded="false" aria-label="More actions" title="More actions">
                <i class="fa-solid fa-ellipsis-vertical"></i>
            </button>
            <ul class="dropdown-menu dropdown-menu-end shadow-sm">
                <li><a class="dropdown-item" :href="href"><i class="fa-solid fa-arrow-right me-2"></i>Open</a></li>
                <li><a class="dropdown-item" :href="href + '#notes'"><i class="fa-solid fa-file-lines me-2"></i>Notes &amp; docs</a></li>
                <li><hr class="dropdown-divider"></li>
                <li><button type="button" class="dropdown-item text-danger" @click="$emit('remove', ws)"><i class="fa-solid fa-trash me-2"></i>Delete</button></li>
            </ul>
        </div>
    </div>
    <p class="wsc-desc" :class="{ 'is-empty': !ws.description }">{{ ws.description || 'No description.' }}</p>
    <div class="wsc-nums">
        <a :href="href" class="wsc-num"><strong>{{ ws.rule_count || 0 }}</strong><span>rule{{ ws.rule_count === 1 ? '' : 's' }}</span></a>
        <a :href="href + '#bundles'" class="wsc-num"><strong>{{ ws.bundle_count || 0 }}</strong><span>bundle{{ ws.bundle_count === 1 ? '' : 's' }}</span></a>
    </div>
</article>`,
};
export default WorkspaceCard;
