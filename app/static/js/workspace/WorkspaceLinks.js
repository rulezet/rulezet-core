/**
 * WorkspaceLinks — the reference links of a workspace (v2 workspace page, Links tab): a one-line add form and
 * the list (site, title, description, URL). Display only: the page posts / deletes
 * (templates/workspace/_workspace_detail_script.html: newLink, addLink, deleteLink).
 * Props: links, loading, draft (v-model:draft, { title, url, description })
 * Emits: update:draft, add, remove (link)
 * Style: css/v2/workspace/workspace_detail.css (.wln-*)
 */
const host = url => { try { return new URL(url).hostname.replace(/^www\./, ''); } catch (e) { return ''; } };

const WorkspaceLinks = {
    name: 'WorkspaceLinks',
    props: {
        links:   { type: Array, default: () => [] },
        loading: { type: Boolean, default: false },
        draft:   { type: Object, required: true },
    },
    emits: ['update:draft', 'add', 'remove'],
    setup(props, { emit }) {
        const set = (k, v) => emit('update:draft', { ...props.draft, [k]: v });
        const canAdd = Vue.computed(() => (props.draft.title || '').trim() && (props.draft.url || '').trim());
        return { set, canAdd, host };
    },
    template: `
<div class="wln">
    <form class="wln-form" @submit.prevent="canAdd && $emit('add')">
        <input class="wln-input wln-input--title" :value="draft.title" @input="set('title', $event.target.value)" maxlength="200" placeholder="Title — e.g. SIEM playbook" aria-label="Title" required>
        <input class="wln-input wln-input--url" type="url" :value="draft.url" @input="set('url', $event.target.value)" maxlength="1000" placeholder="https://…" aria-label="URL" required>
        <input class="wln-input" :value="draft.description" @input="set('description', $event.target.value)" maxlength="500" placeholder="Description (optional)" aria-label="Description">
        <button type="submit" class="wln-add" :disabled="!canAdd"><i class="fa-solid fa-plus"></i>Add link</button>
    </form>

    <div v-if="loading" class="wln-list">
        <div v-for="i in 3" :key="i" class="wln-row wln-row--skel"><span class="wln-skel"></span></div>
    </div>
    <div v-else-if="!links.length" class="wln-empty">
        <i class="fa-solid fa-link"></i>
        <p>No links yet: add playbooks, reports or any page this work refers to.</p>
    </div>
    <div v-else class="wln-list">
        <div v-for="l in links" :key="l.id" class="wln-row">
            <span class="wln-ico"><i class="fa-solid fa-globe"></i></span>
            <div class="wln-body">
                <a :href="l.url" target="_blank" rel="noopener noreferrer" class="wln-title">{{ l.title }}<i class="fa-solid fa-arrow-up-right-from-square"></i></a>
                <div v-if="l.description" class="wln-desc">{{ l.description }}</div>
                <div class="wln-url"><span v-if="host(l.url)" class="wln-host">{{ host(l.url) }}</span>{{ l.url }}</div>
            </div>
            <button type="button" class="wln-del" title="Delete this link" aria-label="Delete this link" @click="$emit('remove', l)"><i class="fa-solid fa-trash"></i></button>
        </div>
    </div>
</div>`,
};
export default WorkspaceLinks;
