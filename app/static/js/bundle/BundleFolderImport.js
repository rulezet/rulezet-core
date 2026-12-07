/**
 * BundleFolderImport.js — "Import a folder" of the bundle structure editor
 * (edit page, Edit Structure: button in the editor's header).
 *
 * pick() opens the browser's folder picker (not a huge folder: setting
 * bundle.folder_import, 900 files / 25 MB by default). The server reads every
 * rule file like a GitHub import; Markdown, text, JSON and YAML files that hold
 * no rule come along as plain files. The review window has two views:
 *   Review   — every rule and file with what the import does with it: new,
 *              will be updated (only a rule you own, or any as admin), already
 *              on Rulezet (linked as is), invalid (can go to your bad rules);
 *              filters Rules / Files and by status, search, shown in batches.
 *   Result   — the bundle's tree as it will be: its current tree merged with
 *              the folder (same folder and file names, under a folder named
 *              like the picked one); rules already placed in the bundle stay.
 * The import itself is a background job (bundle_folder_import, job_handlers.py):
 * the window follows its progress (GET /bundle/<id>/import_folder/status/<job>)
 * and shows its summary; it goes on if the window is closed.
 * Props: bundleId, bundleName, csrfToken, beforeImport (async: saves the
 * editor's pending changes first). Emits `imported` when the job is done.
 * Server side: bundle_folder_import.py, routes /bundle/<id>/import_folder[/preview].
 */
import RuleImportPreview from '/static/js/components/RuleImportPreview.js';
import { create_message } from '/static/js/toaster.js';

const STATUS = {
    create:   { label: 'New', icon: 'fa-circle-plus', cls: 'bfi-st--create' },
    update:   { label: 'Will be updated', icon: 'fa-rotate', cls: 'bfi-st--update' },
    existing: { label: 'Already on Rulezet', icon: 'fa-link', cls: 'bfi-st--existing' },
    invalid:  { label: 'Invalid', icon: 'fa-circle-xmark', cls: 'bfi-st--invalid' },
    trash:    { label: 'In the trash', icon: 'fa-trash', cls: 'bfi-st--invalid' },
};
const STATUS_FILTERS = [
    { key: 'any',      label: 'Any status' },
    { key: 'create',   label: 'New' },
    { key: 'update',   label: 'To update' },
    { key: 'existing', label: 'Already on Rulezet' },
    { key: 'invalid',  label: 'Invalid' },
];
const IMPORTABLE = ['create', 'update', 'existing'];
const PAGE = 100;               // rows rendered at once: hundreds of rules must not lag
const MAX_FILE_BYTES = 2 * 1024 * 1024;

// ── One node of the "Result in the bundle" tree (children rendered only when open) ──
const TreeNode = {
    name: 'BfiTreeNode',
    delimiters: ['[[', ']]'],
    props: { node: { type: Object, required: true } },
    data() { return { open: !!this.node.touched }; },
    computed: {
        icon() {
            if (this.node.type === 'folder') return this.open ? 'fa-folder-open' : 'fa-folder';
            return this.node.type === 'rule' ? 'fa-shield-halved' : 'fa-file-lines';
        },
    },
    template: `
    <div class="bfi-tn">
        <div class="bfi-tn__row" :class="'bfi-tn--' + node.status" @click="node.type === 'folder' && (open = !open)">
            <i v-if="node.type === 'folder'" class="fa-solid fa-chevron-right bfi-tn__chev" :class="{ 'bfi-tn__chev--open': open }"></i>
            <span v-else class="bfi-tn__chev"></span>
            <i class="fa-solid bfi-tn__icon" :class="icon"></i>
            <span class="bfi-tn__name">[[ node.name ]]</span>
            <span v-if="node.type === 'folder' && node.added" class="bfi-tn__count">+[[ node.added ]]</span>
            <span v-if="node.status !== 'existing'" class="bfi-tn__tag">[[ { new: 'new', updated: 'updated', linked: 'added', replaced: 'replaced', stays: 'stays here' }[node.status] ]]</span>
        </div>
        <div v-if="open && node.children && node.children.length" class="bfi-tn__children">
            <bfi-tree-node v-for="(c, i) in node.children" :key="i + c.name" :node="c"></bfi-tree-node>
        </div>
    </div>`,
};
TreeNode.components = { 'bfi-tree-node': TreeNode };

export default {
    name: 'BundleFolderImport',
    components: { 'rule-import-preview': RuleImportPreview, 'bfi-tree-node': TreeNode },
    delimiters: ['[[', ']]'],
    props: {
        bundleId:     { type: [Number, String], required: true },
        bundleName:   { type: String, default: '' },
        csrfToken:    { type: String, required: true },
        beforeImport: { type: Function, default: null },
    },
    emits: ['imported'],
    data() {
        return { files: [], folderName: '', loading: false, importing: false, error: '',
                 preview: null, bundleJson: '', picked: {}, bad: {}, jobUuid: null, job: null, pollTimer: null,
                 view: 'review', kind: 'all', status: 'any', search: '', limit: PAGE, expanded: null,
                 STATUS, STATUS_FILTERS, PAGE, limits: { max_files: 900, max_total_mb: 25 } };
    },
    computed: {
        jobPct() { const j = this.job; return j && j.total ? Math.round(100 * j.done / j.total) : 0; },
        jobState() {
            const st = this.job ? this.job.status : 'pending';
            return ['done', 'failed', 'cancelled'].includes(st) ? st : (st === 'pending' ? 'pending' : 'running');
        },
        totalBytes() { return this.files.reduce((n, f) => n + f.size, 0); },
        rules() { return this.preview ? this.preview.rules : []; },
        plainFiles() { return this.preview ? this.preview.files || [] : []; },
        statusCount() {
            const c = { any: this.rules.length, create: 0, update: 0, existing: 0, invalid: 0 };
            for (const r of this.rules) c[r.action === 'trash' ? 'invalid' : r.action]++;
            return c;
        },
        // rules and files in one list, files last
        items() {
            const q = this.search.toLowerCase();
            const match = t => !q || t.toLowerCase().includes(q);
            const rules = this.kind === 'files' ? [] : this.rules.filter(r =>
                (this.status === 'any' || r.action === this.status || (this.status === 'invalid' && r.action === 'trash'))
                && (match(r.title || '') || match(r.folder_path || '')));
            const files = this.kind === 'rules' || this.status !== 'any' ? [] : this.plainFiles.filter(f => match(f.path));
            return [...rules.map(r => ({ ...r, isFile: false })), ...files.map(f => ({ ...f, isFile: true }))];
        },
        visible() { return this.items.slice(0, this.limit); },
        // what the "select all" box acts on: what can be imported; invalid rules go to the bad rules
        selectable() { return this.items.filter(i => i.isFile || IMPORTABLE.includes(i.action) || i.action === 'invalid'); },
        allSelected() { return this.selectable.length > 0 && this.selectable.every(i => this.isOn(i)); },
        keptRules() { return this.rules.filter(r => IMPORTABLE.includes(r.action) && this.picked[r.ref]); },
        keptFiles() { return this.plainFiles.filter(f => this.picked[f.ref]); },
        badCount() { return this.rules.filter(r => r.action === 'invalid' && this.bad[r.ref]).length; },
        nothing() { return !this.keptRules.length && !this.keptFiles.length && !this.badCount; },
        resultTree() { return this.preview && this.view === 'result' ? this.mergeTree() : []; },
        resultSummary() {
            const s = { new: 0, updated: 0, linked: 0, stays: 0, files: this.keptFiles.length };
            for (const r of this.keptRules) {
                if (r.in_bundle) s.stays++;
                else if (r.action === 'create') s.new++;
                else if (r.action === 'update') s.updated++;
                else s.linked++;
            }
            return s;
        },
    },
    methods: {
        importable(r) { return IMPORTABLE.includes(r.action); },
        isOn(i) { return !i.isFile && i.action === 'invalid' ? !!this.bad[i.ref] : !!this.picked[i.ref]; },
        setOn(i, on) { if (!i.isFile && i.action === 'invalid') this.bad[i.ref] = on; else this.picked[i.ref] = on; },
        toggleAll() { const on = !this.allSelected; for (const i of this.selectable) this.setOn(i, on); },
        size(n) { return n > 1048576 ? (n / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(n / 1024)) + ' KB'; },
        modal() { return bootstrap.Modal.getOrCreateInstance(this.$refs.modal); },
        async loadLimits() {
            try {
                const r = await fetch('/api/config/settings/bundle.folder_import');
                const d = await r.json();
                const v = (d && d.value) || d;
                if (v && v.max_files) this.limits = { max_files: v.max_files, max_total_mb: v.max_total_mb || 25 };
            } catch {}
        },
        pick() { this.$refs.input.value = ''; this.$refs.input.click(); },
        onPick(e) {
            const all = Array.from(e.target.files || []);
            if (!all.length) return;
            // hidden files and folders (.git…) and files far too big for a rule are left out
            this.files = all.filter(f => !(f.webkitRelativePath || f.name).split('/').some(p => p.startsWith('.'))
                                         && f.size <= MAX_FILE_BYTES);
            this.folderName = (all[0].webkitRelativePath || '').split('/')[0] || 'Folder';
            this.preview = null; this.jobUuid = null; this.job = null;
            const maxBytes = this.limits.max_total_mb * 1048576;
            this.error = this.files.length > this.limits.max_files
                ? `${this.files.length.toLocaleString()} files — at most ${this.limits.max_files}: pick a smaller folder.`
                : this.totalBytes > maxBytes
                    ? `${this.size(this.totalBytes)} — at most ${this.limits.max_total_mb} MB: pick a smaller folder.`
                    : !this.files.length ? 'No file to read in this folder.' : '';
            this.modal().show();
            if (!this.error) this.review();
        },
        async review() {
            this.loading = true;
            try {
                const fd = new FormData();
                this.files.forEach(f => fd.append('files', f, f.name));
                fd.append('paths', JSON.stringify(this.files.map(f => f.webkitRelativePath || f.name)));
                const res = await fetch(`/bundle/${this.bundleId}/import_folder/preview`, {
                    method: 'POST', headers: { 'X-CSRFToken': this.csrfToken }, body: fd });
                const data = await res.json().catch(() => ({}));
                if (!data.success) { this.error = data.message || (res.status === 413 ? 'The folder is too heavy.' : 'Reading the folder failed.'); return; }
                // read-only: no deep reactivity on hundreds of rules (selection lives in picked / bad)
                this.preview = Vue.markRaw(data.preview);
                this.bundleJson = data.bundle_json;
                // selected by default: what can be imported and isn't in the bundle yet, every file
                const picked = {};
                for (const r of data.preview.rules) if (this.importable(r)) picked[r.ref] = !r.in_bundle;
                for (const f of data.preview.files || []) picked[f.ref] = true;
                this.picked = picked; this.bad = {};
                this.view = 'review'; this.kind = 'all'; this.status = 'any'; this.search = ''; this.limit = PAGE; this.expanded = null;
            } catch {
                this.error = 'Reading the folder failed.';
            } finally {
                this.loading = false;
            }
        },
        // ── "Result in the bundle": the current tree + what the import adds ──
        // mirrors bundle_folder_import.add_folder_to_bundle (place_rules_in_structure):
        // <folder>/<sub-folders>, folders of the same name reused, placed rules stay
        mergeTree() {
            const clone = nodes => (nodes || []).map(n => ({ ...n, status: 'existing', touched: false, added: 0,
                                                             children: n.type === 'folder' ? clone(n.children) : undefined }));
            const tree = clone(this.preview.tree);
            const byRule = new Map(), parents = new Map();
            const index = (nodes, chain) => nodes.forEach(n => {
                if (n.rule_id) { byRule.set(n.rule_id, n); parents.set(n, chain); }
                if (n.children) index(n.children, [...chain, n]);
            });
            index(tree, []);
            const touch = (chain, add) => chain.forEach(f => { f.touched = true; f.added += add; });
            const folderAt = parts => {
                let list = tree;
                const chain = [];
                for (const name of parts) {
                    let f = list.find(n => n.type === 'folder' && n.name === name);
                    if (!f) { f = { type: 'folder', name, status: 'new', touched: true, added: 0, children: [] }; list.push(f); }
                    chain.push(f); list = f.children;
                }
                return chain;
            };
            const dirs = p => [this.folderName, ...String(p || '').split('/').slice(0, -1)];
            for (const r of this.keptRules) {
                const placed = r.existing_id && byRule.get(r.existing_id);
                if (placed) {          // already in the bundle tree: it stays where it is
                    placed.status = r.action === 'update' ? 'updated' : 'stays';
                    touch(parents.get(placed), 0);
                    continue;
                }
                const chain = folderAt(dirs(r.folder_path));
                chain[chain.length - 1].children.push({ type: 'rule', name: r.tree_name,
                    status: r.action === 'create' ? 'new' : r.action === 'update' ? 'updated' : 'linked' });
                touch(chain, 1);
            }
            for (const f of this.keptFiles) {
                const chain = folderAt(dirs(f.path));
                const list = chain[chain.length - 1].children;
                const same = list.find(n => n.type === 'file' && n.name === f.name);
                if (same) same.status = 'replaced';
                else list.push({ type: 'file', name: f.name, status: 'new' });
                touch(chain, same ? 0 : 1);
            }
            // folders first, like the editor
            const sort = nodes => {
                nodes.sort((a, b) => (a.type === 'folder' ? 0 : 1) - (b.type === 'folder' ? 0 : 1));
                nodes.forEach(n => n.children && sort(n.children));
            };
            sort(tree);
            return tree;
        },
        // ── the import job: progress, then its summary ──
        async poll() {
            clearTimeout(this.pollTimer);
            try {
                const r = await fetch(`/bundle/${this.bundleId}/import_folder/status/${this.jobUuid}`);
                const d = await r.json();
                if (d.success) this.job = d;
            } catch {}
            const st = this.job && this.job.status;
            if (st === 'done' || st === 'failed' || st === 'cancelled') {
                if (st === 'done') create_message(`${this.folderName} imported into the bundle.`, 'success-subtle');
                this.$emit('imported');
                return;
            }
            this.pollTimer = setTimeout(() => this.poll(), 1200);
        },
        async doImport() {
            this.importing = true;
            try {
                if (this.beforeImport) await this.beforeImport();
                const res = await fetch(`/bundle/${this.bundleId}/import_folder`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': this.csrfToken },
                    body: JSON.stringify({ bundle_json: this.bundleJson,
                                           refs: [...this.keptRules.map(r => r.ref), ...this.keptFiles.map(f => f.ref)],
                                           bad_refs: this.rules.filter(r => r.action === 'invalid' && this.bad[r.ref]).map(r => r.ref) }),
                });
                const data = await res.json().catch(() => ({}));
                if (!data.success) { create_message(data.message || 'Import failed.', 'danger-subtle'); return; }
                this.jobUuid = data.job_uuid;
            } catch {
                create_message('Import failed.', 'danger-subtle');
            } finally {
                this.importing = false;
            }
        },
    },
    watch: {
        jobUuid(v) { if (v) { this.view = 'job'; this.poll(); } },
        kind() { this.limit = PAGE; if (this.kind === 'files') this.status = 'any'; },
        status() { this.limit = PAGE; },
        search() { this.limit = PAGE; },
    },
    // closing the window doesn't stop following the import: the tree still reloads when it's done
    mounted() { this.loadLimits(); },
    beforeUnmount() { clearTimeout(this.pollTimer); },
    template: `
    <div>
        <input ref="input" type="file" webkitdirectory directory multiple hidden @change="onPick">

        <div class="modal fade bfi" ref="modal" tabindex="-1" aria-hidden="true">
            <div class="modal-dialog modal-xl modal-dialog-centered modal-dialog-scrollable">
                <div class="modal-content border-0 shadow-lg rounded-4">
                    <div class="modal-header border-0 pb-2">
                        <div class="bfi-title">
                            <div class="bfi-title__icon"><i class="fa-solid fa-folder-open"></i></div>
                            <div>
                                <h5 class="mb-0 fw-bold">Import <span class="text-primary">[[ folderName ]]</span></h5>
                                <small class="text-muted">[[ files.length.toLocaleString() ]] file(s), [[ size(totalBytes) ]] → bundle <strong>[[ bundleName ]]</strong></small>
                            </div>
                        </div>
                        <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
                    </div>

                    <div v-if="preview && !error && !loading && !jobUuid" class="bfi-views">
                        <button type="button" class="bfi-view" :class="{ 'bfi-view--on': view === 'review' }" @click="view = 'review'">
                            <i class="fa-solid fa-list-check"></i>Review <span class="bfi-view__n">[[ rules.length + plainFiles.length ]]</span></button>
                        <button type="button" class="bfi-view" :class="{ 'bfi-view--on': view === 'result' }" @click="view = 'result'">
                            <i class="fa-solid fa-sitemap"></i>Result in the bundle</button>
                    </div>

                    <div class="modal-body pt-3">
                        <div v-if="error" class="bfi-empty bfi-empty--error">
                            <i class="fa-solid fa-circle-exclamation"></i><div>[[ error ]]</div>
                            <button type="button" class="btn btn-light border btn-sm rounded-pill px-3" @click="pick">
                                <i class="fa-solid fa-folder-open me-1"></i>Choose another folder</button>
                        </div>

                        <div v-else-if="loading" class="bfi-empty">
                            <i class="fa-solid fa-spinner fa-spin text-primary"></i>
                            <div>Reading the rules of [[ files.length.toLocaleString() ]] file(s)…</div>
                        </div>

                        <!-- The import: progress, then what was done -->
                        <div v-else-if="jobUuid" class="bfi-job">
                            <div class="bfi-job__head">
                                <div class="bfi-job__icon" :class="'bfi-job__icon--' + jobState">
                                    <i class="fa-solid" :class="{ pending: 'fa-hourglass-half', running: 'fa-spinner fa-spin',
                                        done: 'fa-check', failed: 'fa-xmark', cancelled: 'fa-xmark' }[jobState]"></i>
                                </div>
                                <div>
                                    <div class="bfi-job__title">[[ { pending: 'Getting ready…', running: 'Importing ' + folderName + '…',
                                        done: folderName + ' is in the bundle', failed: 'The import stopped before the end',
                                        cancelled: 'The import was stopped' }[jobState] ]]</div>
                                    <div class="bfi-job__sub" v-if="jobState === 'running' || jobState === 'pending'">
                                        Each rule is checked, then added. You can close this window: the import goes on.</div>
                                    <div class="bfi-job__sub" v-else-if="jobState === 'done'">The tree of the bundle has been reloaded.</div>
                                    <div class="bfi-job__sub" v-else>What was already imported stays in the bundle. Import the folder again
                                        to finish: rules already added are recognised and not duplicated.</div>
                                </div>
                            </div>

                            <div v-if="jobState !== 'done'" class="bfi-job__progress">
                                <div class="bfi-job__bar"><div :class="'bfi-job__fill--' + jobState" :style="{ width: (jobState === 'pending' ? 3 : Math.max(3, jobPct)) + '%' }"></div></div>
                                <div class="bfi-job__count"><strong>[[ (job ? job.done : 0).toLocaleString() ]]</strong>
                                    / [[ (job ? job.total : keptRules.length).toLocaleString() ]] rules · [[ jobPct ]]%</div>
                            </div>

                            <template v-if="job && job.report">
                                <div class="bfi-job__stats">
                                    <div class="bfi-job__stat bfi-job__stat--green"><strong>[[ job.report.created ]]</strong><span>created</span></div>
                                    <div class="bfi-job__stat bfi-job__stat--blue"><strong>[[ job.report.updated ]]</strong><span>updated</span></div>
                                    <div class="bfi-job__stat bfi-job__stat--gold"><strong>[[ job.report.reused ]]</strong><span>already on Rulezet</span></div>
                                    <div class="bfi-job__stat"><strong>[[ job.report.files ]]</strong><span>files</span></div>
                                    <div v-if="job.report.bad_rules" class="bfi-job__stat bfi-job__stat--red"><strong>[[ job.report.bad_rules ]]</strong><span>to your bad rules</span></div>
                                    <div v-if="job.report.skipped_count" class="bfi-job__stat bfi-job__stat--red"><strong>[[ job.report.skipped_count ]]</strong><span>skipped</span></div>
                                </div>
                                <p class="small text-muted mt-3 mb-0"><strong class="text-body">[[ job.report.added ]]</strong> rule(s) added to the bundle.
                                    <a v-if="job.report.bad_rules" href="/rule/bad_rules_summary" target="_blank" rel="noopener" class="ms-1">See your bad rules</a></p>
                                <details v-if="job.report.skipped.length" class="bfi-job__skipped">
                                    <summary>Why [[ job.report.skipped_count ]] rule(s) were skipped</summary>
                                    <div v-for="(k, n) in job.report.skipped" :key="n"><strong>[[ k.title ]]</strong> — [[ k.reason ]]</div>
                                </details>
                            </template>
                        </div>

                        <!-- Review -->
                        <template v-else-if="preview && view === 'review'">
                            <div class="bfi-bar">
                                <div class="bfi-seg">
                                    <button type="button" :class="{ on: kind === 'all' }" @click="kind = 'all'">All <b>[[ rules.length + plainFiles.length ]]</b></button>
                                    <button type="button" :class="{ on: kind === 'rules' }" @click="kind = 'rules'"><i class="fa-solid fa-shield-halved"></i>Rules <b>[[ rules.length ]]</b></button>
                                    <button type="button" :class="{ on: kind === 'files' }" :disabled="!plainFiles.length" @click="kind = 'files'"><i class="fa-solid fa-file-lines"></i>Files <b>[[ plainFiles.length ]]</b></button>
                                </div>
                                <div class="bfi-search">
                                    <i class="fa-solid fa-magnifying-glass"></i>
                                    <input v-model.trim="search" placeholder="Search a rule, a file or a path…">
                                </div>
                            </div>
                            <div v-if="kind !== 'files'" class="bfi-chips">
                                <button v-for="f in STATUS_FILTERS" :key="f.key" type="button" class="bfi-chip"
                                        :class="['bfi-chip--' + f.key, { 'bfi-chip--on': status === f.key }]"
                                        :disabled="f.key !== 'any' && !statusCount[f.key]" @click="status = f.key">
                                    [[ f.label ]] <b>[[ statusCount[f.key] ]]</b></button>
                            </div>

                            <div class="bfi-list">
                                <div class="bfi-list__head">
                                    <label class="bfi-check-all">
                                        <input type="checkbox" class="form-check-input mt-0" :checked="allSelected" :disabled="!selectable.length" @change="toggleAll">
                                        <span>[[ allSelected ? 'Unselect' : 'Select' ]] the [[ items.length.toLocaleString() ]] shown</span>
                                    </label>
                                    <span v-if="statusCount.invalid" class="bfi-list__hint"><i class="fa-solid fa-bug me-1"></i>Tick an invalid rule to save it to your bad rules</span>
                                </div>
                                <div v-for="i in visible" :key="i.ref" class="bfi-row" :class="{ 'bfi-row--off': !isOn(i) }">
                                    <div class="bfi-row__head">
                                        <input type="checkbox" class="form-check-input mt-0" :checked="isOn(i)" @change="setOn(i, $event.target.checked)"
                                               :disabled="!i.isFile && !importable(i) && i.action !== 'invalid'"
                                               :title="i.isFile ? 'Add this file' : i.action === 'invalid' ? 'Save to my bad rules' : importable(i) ? 'Add this rule' : 'Cannot be imported'">
                                        <span class="bfi-fmt" :class="{ 'bfi-fmt--file': i.isFile }">[[ i.isFile ? (i.name.split('.').pop() || 'file') : i.format ]]</span>
                                        <button type="button" class="bfi-row__main" @click="expanded = expanded === i.ref ? null : i.ref">
                                            <span class="bfi-row__title">[[ i.isFile ? i.name : (i.title || '(untitled)') ]]</span>
                                            <span class="bfi-row__path"><i class="fa-regular fa-folder me-1"></i>[[ folderName ]]/[[ i.isFile ? i.path : i.folder_path ]]</span>
                                        </button>
                                        <span v-if="i.isFile" class="bfi-st bfi-st--file"><i class="fa-solid fa-file-lines"></i>File · [[ size(i.size) ]]</span>
                                        <template v-else>
                                            <span v-if="i.in_bundle" class="bfi-st bfi-st--in" title="Already in this bundle: it stays where it is in the tree"><i class="fa-solid fa-box-archive"></i>In this bundle</span>
                                            <span v-if="i.action === 'existing' && i.existing_id && !i.can_edit" class="bfi-st bfi-st--in" title="Someone else's rule: added as it is, never updated by your import"><i class="fa-solid fa-lock"></i>Not yours</span>
                                            <span v-if="i.action === 'invalid' && bad[i.ref]" class="bfi-st bfi-st--bad"><i class="fa-solid fa-bug"></i>To my bad rules</span>
                                            <span class="bfi-st" :class="STATUS[i.action].cls" :title="i.action === 'update' ? 'Changes: ' + i.changes.join(', ') : (i.error || '')">
                                                <i class="fa-solid" :class="STATUS[i.action].icon"></i>[[ STATUS[i.action].label ]]</span>
                                        </template>
                                        <i class="fa-solid fa-chevron-down bfi-row__chev" :class="{ 'bfi-row__chev--open': expanded === i.ref }"></i>
                                    </div>
                                    <div v-if="!i.isFile && !importable(i) && i.error" class="bfi-row__err"><i class="fa-solid fa-triangle-exclamation me-1"></i>[[ i.error ]]</div>
                                    <template v-if="expanded === i.ref">
                                        <pre v-if="i.isFile" class="bfi-row__excerpt">[[ i.excerpt ]]<span v-if="i.size > 1500" class="text-muted"> …</span></pre>
                                        <div v-else-if="i.preview" class="bfi-row__body"><rule-import-preview :preview="i.preview"></rule-import-preview></div>
                                    </template>
                                </div>
                                <button v-if="items.length > limit" type="button" class="bfi-more" @click="limit += PAGE">
                                    Show [[ Math.min(PAGE, items.length - limit) ]] more <span class="text-muted">([[ (items.length - limit).toLocaleString() ]] left)</span></button>
                                <div v-if="!items.length" class="bfi-empty bfi-empty--small">Nothing matches.</div>
                            </div>
                        </template>

                        <!-- Result in the bundle -->
                        <template v-else-if="preview && view === 'result'">
                            <div class="bfi-legend">
                                <span class="bfi-tn--new"><i class="fa-solid fa-circle"></i>New <b>[[ resultSummary.new + resultSummary.files ]]</b></span>
                                <span class="bfi-tn--updated"><i class="fa-solid fa-circle"></i>Updated <b>[[ resultSummary.updated ]]</b></span>
                                <span class="bfi-tn--linked"><i class="fa-solid fa-circle"></i>Added, already on Rulezet <b>[[ resultSummary.linked ]]</b></span>
                                <span class="bfi-tn--stays"><i class="fa-solid fa-circle"></i>Already in the bundle, stays <b>[[ resultSummary.stays ]]</b></span>
                                <span class="bfi-tn--existing"><i class="fa-solid fa-circle"></i>Unchanged</span>
                            </div>
                            <div class="bfi-tree">
                                <bfi-tree-node v-for="(n, k) in resultTree" :key="k + n.name" :node="n"></bfi-tree-node>
                                <div v-if="!resultTree.length" class="bfi-empty bfi-empty--small">Nothing selected.</div>
                            </div>
                            <p class="small text-muted mt-2 mb-0"><i class="fa-solid fa-circle-info me-1"></i>
                                Folder and file names are kept; a rule shows as its title with its format's extension, like in the editor.
                                Folders with changes are open.</p>
                        </template>
                    </div>

                    <div v-if="jobUuid" class="modal-footer border-0 pt-0">
                        <button type="button" class="btn btn-primary btn-sm rounded-pill px-4" data-bs-dismiss="modal">
                            [[ jobState === 'running' || jobState === 'pending' ? 'Close — the import goes on' : 'Close' ]]</button>
                    </div>
                    <div v-else class="modal-footer border-0 pt-0">
                        <span v-if="preview" class="me-auto small text-muted">
                            <strong class="text-body">[[ keptRules.length ]]</strong> rule(s) ·
                            <strong class="text-body">[[ keptFiles.length ]]</strong> file(s)<template v-if="badCount"> ·
                            <strong class="text-body">[[ badCount ]]</strong> to bad rules</template></span>
                        <button type="button" class="btn btn-light border btn-sm rounded-pill px-3" data-bs-dismiss="modal">Cancel</button>
                        <button v-if="preview && view === 'review'" type="button" class="btn btn-outline-primary btn-sm rounded-pill px-3" @click="view = 'result'">
                            <i class="fa-solid fa-sitemap me-1"></i>See the result</button>
                        <button type="button" class="btn btn-primary btn-sm rounded-pill px-4" :disabled="!preview || nothing || importing" @click="doImport">
                            <i class="fa-solid me-1" :class="importing ? 'fa-spinner fa-spin' : 'fa-plus'"></i>Import into the bundle
                        </button>
                    </div>
                </div>
            </div>
        </div>
    </div>`,
};
