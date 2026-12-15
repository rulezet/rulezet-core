// RuleDrop — the one place to give Rulezet something to add: paste (Ctrl+V anywhere on the page),
// type, or drop a file. It recognises what it got and tells the page where to go:
//   { kind: 'rule', text, analysis }   a rule (read by POST /rule/analyze_content)
//   { kind: 'rules', text, paste }      several rules at once (rule_paste_core.analyze_paste)
//   { kind: 'json', text }             a Rulezet rule export (JSON with to_string)
//   { kind: 'file', file, name }       a rule file or a .zip (canFiles only)
//   { kind: 'cleared' }                 the box was emptied
//   { kind: 'git',  url }              a git repository address
// A file (canFiles: admins / Git managers only) never goes through the form: the page asks for its options
// in a window, then sends it to the import. Without canFiles: no button, no drop.
// A file is shown by its name only, its content is never displayed.
// Slot: types (what is accepted, under the field), given start(kind): writes a small text to fill in, the part to
// change selected ('one' | 'several' | 'json' | 'git', setting rule.paste_starters), or 'file': opens the file window. Props: csrf (String), placeholder (String), active (Boolean: listen to page-wide paste).
// Emits: route(payload). CSS: css/components/rule-drop.css.
const { ref, computed, watch, onMounted, onBeforeUnmount, nextTick } = Vue;

const GIT_URL = /^(https?:\/\/|git@)[^\s]+?(\.git)?\/?$/i;
const GIT_HOSTS = /(github\.com|gitlab\.|bitbucket\.org|gitea\.|codeberg\.org|\.git\/?$)/i;
const MAX_JSON = 300000;   // what /rule/import_from_json accepts
const PAUSE_MS = 900;        // no key for that long: a pause in the typing
const STARTERS = 'rule.paste_starters';   // public setting: { kind: { text, select } }
let starters = null;         // one request for the page, at the first click
const MIN_LOADING_MS = 900;   // long enough to see what happens, never a flash

import { isRepoUrl } from '/static/js/rule/gitLink.js';
import TypingDemo from '/static/js/components/TypingDemo.js';
import AcceptedFiles from '/static/js/components/AcceptedFiles.js';
import V2Window from '/static/js/components/V2Window.js';

export default {
    name: 'RuleDrop',
    components: { 'typing-demo': TypingDemo, 'accepted-files': AcceptedFiles, 'v2-window': V2Window },
    delimiters: ['[[', ']]'],
    props: {
        initial: { type: String, default: '' },        // what the box holds when it opens
        csrf: { type: String, default: '' },
        canFiles: { type: Boolean, default: false },
        formats: { type: Array, default: () => [] },   // [{ name, title, logo, extensions }]: the files accepted
        active: { type: Boolean, default: true },
        placeholder: { type: String, default: '' }      // the page's title says it; the empty field shows an example,
    },
    emits: ['route'],
    setup(props, { emit }) {
        const text = ref(props.initial);
        const file = ref(null);       // { name, size, zip, raw } — the chosen file, instead of the text
        const drag = ref(false);
        const loading = ref('');      // what the loading screen says ('' = hidden)
        const taRef = ref(null);
        const fileRef = ref(null);
        const choosing = ref(false);  // the "Choose a file" window: what is accepted, then the computer's own picker
        const goRef = ref(null);

        function kindOf(t) {
            const s = t.trim();
            if (!s) return null;
            if (!s.includes('\n') && GIT_URL.test(s) && GIT_HOSTS.test(s)) return 'git';
            // no rule format is written in JSON: the JSON import says itself what is wrong with it
            // ({" … : a JSON even with a mistake in it, so that the mistake is shown)
            if (/^(\{\s*"|\[\s*[{["])/.test(s)) return 'json';
            if (/^[{[]/.test(s)) { try { JSON.parse(s); return 'json'; } catch (e) { /* not JSON */ } }
            return 'rule';
        }

        async function handle(t) {
            const k = kindOf(t);
            if (!k) return;
            const started = Date.now();
            const wait = async () => { const left = MIN_LOADING_MS - (Date.now() - started); if (left > 0) await new Promise(r => setTimeout(r, left)); };
            if (k === 'git') { if (!props.canFiles) { loading.value = 'A Git repository, opening your proposal…'; await wait(); loading.value = ''; } emit('route', { kind: 'git', url: t.trim() }); return; }
            if (k === 'json') { loading.value = 'Reading the JSON…'; await wait(); loading.value = ''; emit('route', { kind: 'json', text: t }); return; }
            const steps = ['Checking the format…', 'Validating…', 'Looking for duplicates…'];
            let step = 0; loading.value = steps[0];
            const stepTimer = setInterval(() => { if (step < steps.length - 1) loading.value = steps[++step]; }, 700);
            let analysis = null, error = '';
            try {
                const res = await fetch('/rule/analyze_content', {
                    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': props.csrf },
                    body: JSON.stringify({ content: t, several: true }),
                });
                analysis = await res.json().catch(() => null);
                if (!res.ok || !analysis) { error = (analysis && analysis.errors && analysis.errors[0]) || `The check failed (${res.status}).`; analysis = null; }
            } catch (e) { error = 'Network error — the rule could not be checked.'; }
            await wait();
            clearInterval(stepTimer);
            loading.value = '';
            if (analysis && analysis.rules) { emit('route', { kind: 'rules', text: t, paste: analysis }); return; }
            emit('route', { kind: 'rule', text: t, analysis, error });
        }

        function onPaste(e) {
            const t = (e.clipboardData || window.clipboardData)?.getData('text') || '';
            if (!t.trim()) return;
            // a name, a string… pasted inside what is being written: at the cursor, as in any field
            if (e.target === taRef.value && text.value.trim() && !t.trim().includes('\n') && kindOf(t) === 'rule') return;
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
        // a click on what can be added: a small text to fill in, the part to write already selected
        const starterText = ref('');      // the one in the box, as it was written
        async function start(kind) {
            if (loading.value) return;
            if (kind === 'file') { choosing.value = true; return; }
            starters = starters || fetch('/api/config/settings/' + STARTERS).then(r => (r.ok ? r.json() : null)).then(d => (d && d.value) || {}).catch(() => { starters = null; return {}; });
            const s = (await starters)[kind];
            if (s && s.text) {
                const mine = text.value.trim() && text.value !== starterText.value ? text.value.trimEnd() : '';      // never lost
                if (mine && (kindOf(mine) !== 'rule' || kindOf(s.text) !== 'rule')) { refuse('The box already holds your text: clear it first.'); return; }
                file.value = null; fileError.value = ''; notARule.value = false;
                const before = mine ? mine + '\n\n' : '';
                text.value = before + s.text;
                starterText.value = text.value;
                await nextTick();
                const el = taRef.value, at = s.select ? s.text.indexOf(s.select) : -1;
                if (!el) return;
                el.focus({ preventScroll: true });
                const from = before.length + (at < 0 ? s.text.length : at);
                el.setSelectionRange(from, from + (at < 0 ? 0 : s.select.length));
                if (before) el.scrollTop = el.scrollHeight;
                el.scrollIntoView({ block: 'nearest' });
            } else { file.value = null; nextTick(() => taRef.value && taRef.value.focus()); }
        }
        // what the user wrote (an untouched starter is nothing), for a page that takes it elsewhere
        const written = () => { const t = file.value || text.value === starterText.value ? '' : text.value.trim() && text.value; return { text: t || '', rule: !!t && kindOf(t) === 'rule' }; };
        function readNow() {
            if (loading.value || !ready.value) return;
            if (file.value && file.value.json) { emit('route', { kind: 'json', text: file.value.json }); return; }
            if (file.value) { emit('route', { kind: 'file', file: file.value.raw, name: file.value.name }); return; }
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
            choosing.value = false;
            if (picked) takeFile(picked);
        }
        const refuse = (reason) => emit('route', { kind: 'refused', reason });
        const fileError = ref('');
        const notARule = ref(false);
        const allowed = computed(() => {
            const exts = props.formats.flatMap(f => f.extensions || []);
            return exts.length ? [...new Set([...exts, '.zip', '.json'])] : [];   // not loaded yet: the server decides
        });
        async function takeFile(raw) {
            fileError.value = ''; notARule.value = false;
            // only the files of the list (the server checks it too): refused at once, nothing is read or sent
            const ext = (raw.name.match(/\.[^.]+$/) || [''])[0].toLowerCase();
            if (allowed.value.length && !allowed.value.includes(ext)) {
                text.value = '';
                file.value = { name: raw.name, size: raw.size, raw: null, zip: false };
                notARule.value = true;
                fileError.value = ext ? `${ext} files are not accepted.` : 'A file without extension is not accepted.';
                return;
            }
            // a JSON is checked on its own (a Rulezet export: one rule and its details), never by the rule files import
            if (ext === '.json') {
                if (raw.size > MAX_JSON) { refuse('This JSON is too big (300 KB max): it must hold one rule.'); return; }
                const json = await raw.text().catch(() => '');
                if (!json.trim()) { refuse('This JSON file is empty or could not be read.'); return; }
                text.value = '';
                file.value = { name: raw.name, size: raw.size, raw, json };
                nextTick(() => goRef.value && goRef.value.focus({ preventScroll: true }));
                return;
            }
            text.value = '';
            file.value = { name: raw.name, size: raw.size, raw, zip: /\.zip$/i.test(raw.name) };
            nextTick(() => goRef.value && goRef.value.focus({ preventScroll: true }));
        }
        watch(choosing, v => { if (v) nextTick(() => document.querySelector('.rdrop-browse')?.focus({ preventScroll: true })); });
        // what the file can be, from its extension alone (several formats share .yml or .rules: its content decides)
        const maybe = computed(() => {
            if (!file.value || file.value.zip || file.value.json || notARule.value) return [];
            const ext = (file.value.name.match(/\.[^.]+$/) || [''])[0].toLowerCase();
            return props.formats.filter(f => (f.extensions || []).includes(ext));
        });
        // the button calls the eye when the hands stop: a pause in the typing, at once after a paste, a drop or
        // a file. Still while typing; each new pause calls again.
        const calling = ref(false);
        let callTimer = null;
        watch([text, file], ([now], [before]) => {
            clearTimeout(callTimer);
            calling.value = false;
            if (!ready.value) return;
            const pasted = !!file.value || Math.abs(now.length - (before || '').length) > 1;
            callTimer = setTimeout(() => { calling.value = ready.value; }, pasted ? 60 : PAUSE_MS);
        });
        onBeforeUnmount(() => clearTimeout(callTimer));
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

        const goLabel = computed(() => (file.value ? (file.value.json ? 'Check this JSON' : file.value.zip ? 'Import this ZIP' : 'Import this file') : { git: props.canFiles ? 'Import this repository' : 'Propose this repository', json: 'Check this JSON' }[kindOf(text.value)] || 'Check the rule'));
        const ready = computed(() => (file.value ? !notARule.value : !!text.value.trim() && text.value !== starterText.value && !badLink.value));
        const badLink = computed(() => !file.value && text.value !== starterText.value && kindOf(text.value) === 'git' && !isRepoUrl(text.value));
        // why the main button is still grey, when the mouse stops on it
        const goHint = computed(() => (ready.value ? null : file.value ? 'This file cannot be read: choose another one' : badLink.value ? 'The link must name a repository: owner, then repository' : text.value.trim() ? 'Replace the example with your own first' : 'Write a few characters or paste a rule first'));
        function clear() { emit('route', { kind: 'cleared' }); text.value = ''; file.value = null; nextTick(() => taRef.value && taRef.value.focus({ preventScroll: true })); }
        const logo = '/static/image/logo.png';
        return { logo, written, start, calling, maybe, choosing, allowed, fileError, notARule, file, fileSize, ready, goRef, goHint, badLink, text, drag, loading, taRef, fileRef, goLabel, clear, onPaste, pasteButton, onDrop, onPick, readNow };
    },
    template: `
<div class="rdrop" :class="{ 'is-drag': drag }"
     @dragover.prevent="drag = canFiles" @dragleave.prevent="drag = false" @drop.prevent="onDrop">
  <div class="rdrop-field">
    <div v-if="file" class="rdrop-file" :key="file.name + file.size" role="status">
      <span class="rdrop-file-icon"><i class="fas" :class="file.zip ? 'fa-file-zipper' : file.json ? 'fa-file-code' : 'fa-file-lines'"></i><span class="rdrop-file-ok" :class="{ 'is-no': notARule }"><i class="fas" :class="notARule ? 'fa-xmark' : 'fa-check'"></i></span></span>
      <span class="rdrop-file-name">[[ file.name ]]</span>
      <span class="rdrop-file-size">[[ fileSize ]]</span>
      <div v-if="maybe.length" class="rdrop-maybe">
        <span class="rdrop-maybe-label">[[ maybe.length > 1 ? 'Can be' : 'Format' ]]</span>
        <span v-for="f in maybe" :key="f.name" class="rdrop-maybe-format"><img v-if="f.logo" :src="f.logo" alt="">[[ f.title ]]</span>
      </div>
      <span v-if="maybe.length > 1" class="rdrop-file-note">These formats share this extension. Rulezet reads the content to know which one it is.</span>
      <span v-else-if="file.zip" class="rdrop-file-note">The format of each file inside is recognised one by one.</span>
      <span v-else-if="file.json" class="rdrop-file-note">It must be a rule exported from Rulezet: on the page of a rule, Download, then JSON. Another JSON will not work.</span>
      <span v-if="fileError" class="rdrop-file-error" role="alert">[[ fileError ]]</span>
      <accepted-files v-if="notARule" :formats="formats" class="rdrop-accepted"></accepted-files>
    </div>
    <textarea v-else ref="taRef" v-model="text" class="rdrop-ta" :class="{ 'has-text': text }" spellcheck="false" :placeholder="placeholder"
              aria-label="Paste or type a rule" @paste="onPaste"
              @keydown.ctrl.enter.prevent="readNow" @keydown.meta.enter.prevent="readNow"></textarea>
    <div v-if="badLink" class="rdrop-warn" role="alert"><i class="fas fa-triangle-exclamation"></i>This link does not name a repository. It needs its owner and its name: <b>https://github.com/owner/repository</b></div>
    <typing-demo v-if="!text && !file && !loading" setting="rule.paste_examples" class="rdrop-demo"></typing-demo>
  </div>
  <div class="rdrop-foot">
    <input v-if="canFiles" ref="fileRef" type="file" :accept="allowed.join(',')" class="d-none" @change="onPick">
    <button ref="goRef" type="button" class="rdrop-go rdrop-main" :class="{ 'is-calling': calling }" :disabled="!ready" :title="goHint" @click="readNow">[[ goLabel ]]<i class="fas fa-arrow-right"></i></button>
    <button type="button" class="rdrop-btn" @click="pasteButton"><i class="fas fa-paste"></i>Paste</button>
    <button v-if="canFiles" type="button" class="rdrop-btn" @click="choosing = true"><i class="fas fa-folder-open"></i>[[ file ? 'Another file' : 'Choose a file' ]]</button>
    <button v-if="text || file" type="button" class="rdrop-btn rdrop-btn--quiet" @click="clear">[[ file ? 'Remove the file' : 'Clear' ]]</button>
    <div v-if="$slots.types" class="rdrop-types"><slot name="types" :start="start"></slot></div>
  </div>
  <v2-window v-if="choosing" icon="fa-folder-open" title="Choose a file" text="A rule file, a .zip of them or a Rulezet JSON. You can also drop it on the box." @close="choosing = false">
    <accepted-files :formats="formats"></accepted-files>
    <template #foot>
      <button type="button" class="rdrop-btn" @click="choosing = false">Cancel</button>
      <button type="button" class="rdrop-go rdrop-browse" @click="fileRef.click()"><i class="fas fa-folder-open"></i>Browse my computer</button>
    </template>
  </v2-window>
  <div v-if="drag" class="rdrop-dragmsg"><i class="fas fa-arrow-down"></i>Drop the file here</div>

  <div v-if="loading" class="rdrop-loading" role="status" aria-live="polite">
    <img :src="logo" alt="" class="rdrop-logo">
    <span class="rdrop-loading-text">[[ loading ]]</span>
  </div>
</div>`,
};
