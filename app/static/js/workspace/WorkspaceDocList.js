/**
 * WorkspaceDocList — the notes (markdown / text documents) and attached files (images, PDF, office) of a
 * workspace, as one flat list each (v2 workspace page, Notes & Docs tab). Display only: the page keeps the
 * data and does the requests (templates/workspace/_workspace_detail_script.html).
 * Props: documents, files, editingId (the open document), loading
 * Emits: open (doc), rename (doc), remove (doc), open-file (file), remove-file (file)
 * Style: css/v2/workspace/workspace_detail.css (.wdl-*)
 */
export function fileIcon(f) {
    const m = f.mime_type || '';
    if (m === 'application/pdf') return 'fa-file-pdf';
    if (m.includes('wordprocessing') || m.includes('opendocument.text')) return 'fa-file-word';
    if (m.includes('spreadsheet')) return 'fa-file-excel';
    if (m.includes('presentation')) return 'fa-file-powerpoint';
    if (m.startsWith('image/')) return 'fa-file-image';
    return 'fa-file';
}
export function formatSize(n) {
    if (n == null) return '';
    if (n < 1024) return `${n} B`;
    if (n < 1048576) return `${(n / 1024).toFixed(0)} KB`;
    return `${(n / 1048576).toFixed(1)} MB`;
}
const extOf = name => { const m = /\.([a-z0-9]+)$/i.exec(name || ''); return m ? m[1].toLowerCase() : ''; };

const WorkspaceDocList = {
    name: 'WorkspaceDocList',
    props: {
        documents: { type: Array, default: () => [] },
        files:     { type: Array, default: () => [] },
        editingId: { type: [Number, String], default: null },
        loading:   { type: Boolean, default: false },
    },
    emits: ['open', 'rename', 'remove', 'open-file', 'remove-file'],
    setup() {
        const preview = d => (d.content || '').replace(/[#*_>`\[\]-]+/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 140);
        return { fileIcon, formatSize, extOf, preview };
    },
    template: `
<div class="wdl">
    <div v-if="loading" class="wdl-list">
        <div v-for="i in 3" :key="i" class="wdl-row wdl-row--skel"><span class="wdl-skel wdl-skel--icon"></span><span class="wdl-skel wdl-skel--line"></span></div>
    </div>
    <template v-else>
        <div v-if="documents.length" class="wdl-list">
            <div v-for="doc in documents" :key="doc.id" class="wdl-row" :class="{ 'is-open': editingId === doc.id }"
                 role="button" tabindex="0" @click="$emit('open', doc)" @keydown.enter="$emit('open', doc)">
                <span class="wdl-icon"><i class="fa-solid fa-file-lines"></i></span>
                <div class="wdl-body">
                    <div class="wdl-title">
                        {{ doc.title }}
                        <span v-if="extOf(doc.title)" class="wdl-ext">{{ extOf(doc.title) }}</span>
                        <span v-if="editingId === doc.id" class="wdl-open">open</span>
                    </div>
                    <div class="wdl-preview">{{ preview(doc) || 'Empty document' }}</div>
                </div>
                <span class="wdl-date" title="Last change">{{ (doc.updated_at || doc.created_at || '–') }}</span>
                <div class="wdl-actions" @click.stop>
                    <button type="button" class="wdl-btn" title="Rename" aria-label="Rename" @click="$emit('rename', doc)"><i class="fa-solid fa-pen"></i></button>
                    <button type="button" class="wdl-btn wdl-btn--del" title="Delete" aria-label="Delete" @click="$emit('remove', doc)"><i class="fa-solid fa-trash"></i></button>
                </div>
            </div>
        </div>

        <template v-if="files.length">
            <div class="wdl-sub"><i class="fa-solid fa-paperclip"></i>Files <span>{{ files.length }}</span></div>
            <div class="wdl-files">
                <div v-for="f in files" :key="f.uuid" class="wdl-file" role="button" tabindex="0"
                     @click="$emit('open-file', f)" @keydown.enter="$emit('open-file', f)">
                    <div class="wdl-file__thumb">
                        <img v-if="f.is_image" :src="f.url" :alt="f.original_name" loading="lazy">
                        <i v-else class="fa-solid" :class="fileIcon(f)"></i>
                    </div>
                    <div class="wdl-file__body">
                        <div class="wdl-file__name" :title="f.original_name">{{ f.original_name }}</div>
                        <div class="wdl-file__meta">{{ formatSize(f.size_bytes) }} · {{ (f.created_at || '–').slice(0, 10) }}</div>
                    </div>
                    <div class="wdl-actions" @click.stop>
                        <a class="wdl-btn" :href="f.url + '?download=1'" title="Download" aria-label="Download"><i class="fa-solid fa-download"></i></a>
                        <button type="button" class="wdl-btn wdl-btn--del" title="Delete" aria-label="Delete" @click="$emit('remove-file', f)"><i class="fa-solid fa-trash"></i></button>
                    </div>
                </div>
            </div>
        </template>

        <div v-if="!documents.length && !files.length" class="wdl-empty">
            <i class="fa-regular fa-file-lines"></i>
            <p>No notes yet. Write one, or import a text file, an image, a PDF or an office file.</p>
        </div>
    </template>
</div>`,
};
export default WorkspaceDocList;
