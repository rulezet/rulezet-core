// RuleDrop — the one place to give Rulezet something to add: paste (Ctrl+V anywhere on the page),
// type, or drop a file. It recognises what it got and tells the page where to go:
//   { kind: 'rule', text, analysis }   a rule (read by POST /rule/analyze_content)
//   { kind: 'json', text }             a Rulezet rule export (JSON with to_string)
//   { kind: 'git',  url }              a git repository address
// A file (canFiles: admins / Git managers only) never goes through the form: it is sent to the import
// (POST /rule/import_rules_from_zip, a .zip or one rule file), which checks every rule in it in the
// background; the page then goes to its live progress. Without canFiles: no button, no drop.
// Paste / type / drop only fill the field; the button reads it (its label says what will happen).
// A file is shown by its name only, its content is never displayed.
// Slot: types (what is accepted, shown while the field is empty). Props: csrf (String), placeholder (String), active (Boolean: listen to page-wide paste).
// Emits: route(payload). CSS: css/components/rule-drop.css.
const { ref, computed, onMounted, onBeforeUnmount, nextTick } = Vue;

const GIT_URL = /^(https?:\/\/|git@)[^\s]+?(\.git)?\/?$/i;
const GIT_HOSTS = /(github\.com|gitlab\.|bitbucket\.org|gitea\.|codeberg\.org|\.git\/?$)/i;
const MAX_JSON = 2 * 1024 * 1024;
const MIN_LOADING_MS = 900;   // long enough to see what happens, never a flash

export default {
    name: 'RuleDrop',
    delimiters: ['[[', ']]'],
    props: {
        csrf: { type: String, default: '' },
        canFiles: { type: Boolean, default: false },
        formats: { type: Array, default: () => [] },   // [{ name, title }], asked when a file's format is unknown
        fileLicense: { type: String, default: '' },    // given to the file's rules that state none (slot file-options)
        active: { type: Boolean, default: true },
        placeholder: { type: String, default: 'Paste or type your rule here' },
    },
    emits: ['route'],
    setup(props, { emit }) {
        const text = ref('');
        const file = ref(null);       // { name, size, zip, raw } — the chosen file, instead of the text
        const drag = ref(false);
        const loading = ref('');      // what the loading screen says ('' = hidden)
        const taRef = ref(null);
        const fileRef = ref(null);
        const goRef = ref(null);

        function kindOf(t) {
            const s = t.trim();
            if (!s) return null;
            if (!s.includes('\n') && GIT_URL.test(s) && GIT_HOSTS.test(s)) return 'git';
            if (s.startsWith('{')) {
                try { const o = JSON.parse(s); if (o && typeof o === 'object' && (o.to_string || o.content) && (o.format || o.title)) return 'json'; } catch (e) { /* not JSON */ }
            }
            return 'rule';
        }

        async function handle(t) {
            const k = kindOf(t);
            if (!k) return;
            const started = Date.now();
            const wait = async () => { const left = MIN_LOADING_MS - (Date.now() - started); if (left > 0) await new Promise(r => setTimeout(r, left)); };
            if (k === 'git') { loading.value = props.canFiles ? 'A Git repository, opening the import…' : 'A Git repository, opening your proposal…'; await wait(); loading.value = ''; emit('route', { kind: 'git', url: t.trim() }); return; }
            if (k === 'json') { loading.value = 'A Rulezet export — opening the JSON import…'; await wait(); loading.value = ''; emit('route', { kind: 'json', text: t }); return; }
            const steps = ['Checking the format…', 'Validating the rule…', 'Looking for duplicates…'];
            let step = 0; loading.value = steps[0];
            const stepTimer = setInterval(() => { if (step < steps.length - 1) loading.value = steps[++step]; }, 700);
            let analysis = null, error = '';
            try {
                const res = await fetch('/rule/analyze_content', {
                    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': props.csrf },
                    body: JSON.stringify({ content: t }),
                });
                analysis = await res.json().catch(() => null);
                if (!res.ok || !analysis) { error = (analysis && analysis.errors && analysis.errors[0]) || `The check failed (${res.status}).`; analysis = null; }
            } catch (e) { error = 'Network error — the rule could not be checked.'; }
            await wait();
            clearInterval(stepTimer);
            loading.value = '';
            emit('route', { kind: 'rule', text: t, analysis, error });
        }

        function onPaste(e) {
            const t = (e.clipboardData || window.clipboardData)?.getData('text') || '';
            if (!t.trim()) return;
            e.preventDefault();
            file.value = null;
            text.value = t;
            nextTick(() => taRef.value && taRef.value.focus({ preventScroll: true }));
        }
        // the visible Paste button (the browser may ask for permission; Ctrl+V always works)
        async function pasteButton() {
            try { const t = await navigator.clipboard.readText(); if (t && t.trim()) { file.value = null; text.value = t; } }
            catch (e) { /* refused: the field has the focus, Ctrl+V does it */ }
            nextTick(() => taRef.value && taRef.value.focus({ preventScroll: true }));
        }
        function readNow() {
            if (loading.value) return;
            if (file.value) { sendFile(); return; }
            handle(text.value);
        }

        function onDrop(e) {
            drag.value = false;
            const picked = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
            if (picked) {
                if (props.canFiles) takeFile(picked); else refuse('Only text here: paste your rule.');
                return;
            }
            const t = e.dataTransfer && e.dataTransfer.getData('text');
            if (t && t.trim()) { file.value = null; text.value = t; }
        }
        function onPick(e) {
            const picked = e.target.files && e.target.files[0];
            e.target.value = '';   // the same file can be chosen again
            if (picked) takeFile(picked);
        }
        const refuse = (reason) => emit('route', { kind: 'refused', reason });
        const fileError = ref('');
        const askFormat = ref(false);
        const forceFormat = ref('');
        async function takeFile(raw) {
            fileError.value = ''; askFormat.value = false; forceFormat.value = '';
            // a rule exported by Rulezet (JSON) has its own import, with a preview
            if (/\.json$/i.test(raw.name) && raw.size <= MAX_JSON) {
                const t = await raw.text().catch(() => '');
                if (kindOf(t) === 'json') { handle(t); return; }
            }
            text.value = '';
            file.value = { name: raw.name, size: raw.size, raw, zip: /\.zip$/i.test(raw.name) };
            nextTick(() => goRef.value && goRef.value.focus({ preventScroll: true }));
        }
        async function sendFile() {
            fileError.value = '';
            loading.value = 'Sending the file…';
            const body = new FormData();
            body.append('zipfile', file.value.raw);
            if (props.fileLicense) body.append('license', props.fileLicense);
            if (forceFormat.value) body.append('force_format', forceFormat.value);
            try {
                const res = await fetch('/rule/import_rules_from_zip', { method: 'POST', headers: { 'X-CSRFToken': props.csrf }, body });
                const d = await res.json().catch(() => ({}));
                if (res.status === 201 && d.session_uuid) {
                    loading.value = 'Starting the analysis…';
                    window.location.href = '/rule/import_loading/' + d.session_uuid;
                    return;
                }
                askFormat.value = !!d.need_format;
                fileError.value = d.message || `The file could not be sent (${res.status}).`;
            } catch (e) { fileError.value = 'Network error: the file could not be sent.'; }
            loading.value = '';
        }
        const fileSize = computed(() => { const n = file.value ? file.value.size : 0; return n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`; });

        // Ctrl+V anywhere on the page (outside another field) lands here
        function pageWidePaste(e) {
            if (!props.active || loading.value) return;
            const t = e.target;
            if (t && t.closest && t.closest('input, textarea, select, [contenteditable="true"]')) return;
            onPaste(e);
        }
        onMounted(() => {
            document.addEventListener('paste', pageWidePaste);
            if (props.active) nextTick(() => taRef.value && taRef.value.focus({ preventScroll: true }));
        });
        onBeforeUnmount(() => document.removeEventListener('paste', pageWidePaste));

        const goLabel = computed(() => (file.value ? 'Start the analysis' : { git: props.canFiles ? 'Import this repository' : 'Propose this repository', json: 'Import this JSON' }[kindOf(text.value)] || 'Check the rule'));
        const ready = computed(() => (file.value ? !askFormat.value || !!forceFormat.value : !!text.value.trim()));
        function clear() { text.value = ''; file.value = null; nextTick(() => taRef.value && taRef.value.focus({ preventScroll: true })); }
        const logo = '/static/image/logo.png';
        return { logo, fileError, askFormat, forceFormat, file, fileSize, ready, goRef, text, drag, loading, taRef, fileRef, goLabel, clear, onPaste, pasteButton, onDrop, onPick, readNow };
    },
    template: `
<div class="rdrop" :class="{ 'is-drag': drag }"
     @dragover.prevent="drag = canFiles" @dragleave.prevent="drag = false" @drop.prevent="onDrop">
  <div class="rdrop-field">
    <div v-if="file" class="rdrop-file" :key="file.name + file.size" role="status">
      <span class="rdrop-file-icon"><i class="fas" :class="file.zip ? 'fa-file-zipper' : 'fa-file-lines'"></i><span class="rdrop-file-ok"><i class="fas fa-check"></i></span></span>
      <span class="rdrop-file-name">[[ file.name ]]</span>
      <span class="rdrop-file-size">[[ fileSize ]]</span>
      <span v-if="fileError" class="rdrop-file-error" role="alert">[[ fileError ]]</span>
      <span v-else class="rdrop-file-what">Every rule in it is checked. The valid ones are added, the others go to Invalid rules.</span>
      <select v-if="askFormat" v-model="forceFormat" class="form-select rdrop-file-format" aria-label="Format of the file">
        <option value="">Choose the format…</option>
        <option v-for="x in formats" :key="x.name" :value="x.name">[[ x.title ]]</option>
      </select>
      <div class="rdrop-file-options"><slot name="file-options"></slot></div>
    </div>
    <textarea v-else ref="taRef" v-model="text" class="rdrop-ta" :class="{ 'has-text': text }" spellcheck="false" :placeholder="placeholder"
              aria-label="Paste or type a rule" @paste="onPaste"
              @keydown.ctrl.enter.prevent="readNow" @keydown.meta.enter.prevent="readNow"></textarea>
    <div v-if="!text && !file && $slots.types" class="rdrop-types"><slot name="types"></slot></div>
  </div>
  <div class="rdrop-foot">
    <input v-if="canFiles" ref="fileRef" type="file" class="d-none" @change="onPick">
    <button type="button" class="rdrop-btn" @click="pasteButton"><i class="fas fa-paste"></i>Paste</button>
    <button v-if="canFiles" type="button" class="rdrop-btn" @click="fileRef.click()"><i class="fas fa-folder-open"></i>[[ file ? 'Another file' : 'Choose a file' ]]</button>
    <button v-if="text || file" type="button" class="rdrop-btn rdrop-btn--quiet" @click="clear">[[ file ? 'Remove the file' : 'Clear' ]]</button>
    <button ref="goRef" type="button" class="rdrop-go" :disabled="!ready" @click="readNow">[[ goLabel ]]<i class="fas fa-arrow-right"></i></button>
  </div>
  <div v-if="drag" class="rdrop-dragmsg"><i class="fas fa-arrow-down"></i>Drop the file here</div>

  <div v-if="loading" class="rdrop-loading" role="status" aria-live="polite">
    <img :src="logo" alt="" class="rdrop-logo">
    <span class="rdrop-loading-text">[[ loading ]]</span>
  </div>
</div>`,
};
