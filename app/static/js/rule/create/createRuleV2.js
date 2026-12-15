/**
 * createRuleV2.js — what the v2 create page (templates/v2/rule/rule.html) adds on top of the shared
 * logic (templates/rule/_create_rule_script.html, also the classic page's):
 *
 *  - "Write or paste a rule": as soon as a rule is pasted / typed, POST /rule/analyze_content reads it
 *    (rule_analyze_core.py) — format detected, validity and the validator's errors, metadata found in
 *    the text, existing copy — and fills the form: title, description, license, version, source,
 *    uuid, references, CVEs, ATT&CK. A field the user edited is never overwritten.
 *  - the steps of that flow (Rule → Details → Create) with what is still missing.
 *
 * Registered through window.__rzCreateExtend before the shared script runs (module order).
 */
import FormatChip, { formatLook } from '/static/js/rule/formatChip.js';
import CodeViewer from '/static/js/components/code-viewer.js';
import JsonTree from '/static/js/components/JsonTree.js';
import { carryRule } from '/static/js/rule/carriedRule.js';
import RuleDrop from '/static/js/components/RuleDrop.js';

const FORM = window.__rzCreateForm || {};
window.__rzCreateComponents = { 'format-chip': FormatChip, 'code-viewer': CodeViewer, 'json-tree': JsonTree, 'rule-drop': RuleDrop };

window.__rzCreateLanding = true;

window.__rzCreateExtend = ({ ref, computed, watch, onMounted, create_message, state, Vue }) => {
    // fields the shared logic does not hold as state (plain inputs on the classic page)
    const f = Vue.reactive({
        title: FORM.title || '', source: FORM.source || '', original_uuid: FORM.original_uuid || '',
        references: FORM.references || '',
    });
    const touched = new Set();               // fields the user typed in: never filled automatically
    const autoValues = {};                   // last value written automatically, per field
    function touch(key) { touched.add(key); }

    const analysis = ref(null);
    const analyzing = ref(false);
    const analyzeFailed = ref('');
    const formatPicked = ref(!!FORM.format);  // the user chose the format: no more detection
    let timer = null, seq = 0;

    async function analyze() {
        const content = state.manualContent.value || '';
        if (!content.trim()) { analysis.value = null; analyzeFailed.value = ''; return; }
        const my = ++seq;
        analyzing.value = true;
        try {
            const res = await fetch('/rule/analyze_content', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': window.__rzCsrf || '' },
                body: JSON.stringify({ content, format: formatPicked.value ? state.manualFormat.value : null }),
            });
            const data = await res.json().catch(() => null);
            if (my !== seq) return;
            if (!res.ok || !data) { analyzeFailed.value = (data && data.errors && data.errors[0]) || `The check failed (${res.status}).`; return; }
            analyzeFailed.value = '';
            analysis.value = data;
            if (data.format && !formatPicked.value) state.manualFormat.value = data.format;
            fill(data.metadata || {});
        } catch {
            if (my === seq) analyzeFailed.value = 'Network error — the rule could not be checked.';
        } finally {
            if (my === seq) analyzing.value = false;
        }
    }

    // write a value unless the user owns that field (typed in it, or it holds something else)
    function put(key, current, value, setter) {
        if (value == null || value === '' || touched.has(key)) return;
        if (current && current !== autoValues[key]) return;
        autoValues[key] = value;
        setter(value);
    }
    function fill(md) {
        put('title', f.title, md.title, v => { f.title = v; });
        put('source', f.source, md.source, v => { f.source = v; });
        put('original_uuid', f.original_uuid, md.original_uuid, v => { f.original_uuid = v; });
        put('references', f.references, (md.references || []).join('\n'), v => { f.references = v; });
        put('description', state.ruleDescription.value, md.description, v => { state.ruleDescription.value = v; });
        put('license', state.manualLicense.value, md.license, v => { state.manualLicense.value = v; });
        if (md.version && (state.formData.version === '1.0' || state.formData.version === autoValues.version)) {
            autoValues.version = md.version; state.formData.version = md.version;
        }
        // lists: add what the rule names, keep what the user added
        const cves = new Set(state.detectedVulnerabilities.value);
        (md.cves || []).forEach(c => cves.add(c));
        state.detectedVulnerabilities.value = [...cves];
        const have = new Set(state.selectedAttacks.value.map(a => a.technique_id));
        state.selectedAttacks.value = [...state.selectedAttacks.value, ...(md.attacks || []).filter(a => !have.has(a.technique_id))];
    }

    watch(state.manualContent, () => { clearTimeout(timer); timer = setTimeout(analyze, 500); });
    function pickFormat(name) { formatPicked.value = true; state.manualFormat.value = name; analyze(); }
    function autoFormat() { formatPicked.value = false; analyze(); }
    // "Fill from the rule": one way, left → right. Everything the rule states replaces the details
    // (even fields typed in by hand); what the user writes on the right never changes the rule.
    const syncing = ref(false);
    async function syncFromRule() {
        if (!(state.manualContent.value || '').trim()) { create_message('Paste a rule first.', 'warning'); return; }
        syncing.value = true;
        try {
            clearTimeout(timer);
            touched.clear();
            Object.keys(autoValues).forEach(k => { delete autoValues[k]; });
            const md = await (async () => { await analyze(); return (analysis.value && analysis.value.metadata) || null; })();
            if (!md) return;
            const set = (k, v, setter) => { if (v != null && v !== '') { autoValues[k] = v; setter(v); } };
            set('title', md.title, v => { f.title = v; });
            set('source', md.source, v => { f.source = v; });
            set('original_uuid', md.original_uuid, v => { f.original_uuid = v; });
            set('references', (md.references || []).join('\n'), v => { f.references = v; });
            set('description', md.description, v => { state.ruleDescription.value = v; });
            set('license', md.license, v => { state.manualLicense.value = v; });
            set('version', md.version, v => { state.formData.version = v; });
            const n = found.value.length;
            create_message(n ? `Details filled from the rule: ${found.value.join(', ')}.` : 'The rule states nothing to fill in.', n ? 'success' : 'info');
        } finally { syncing.value = false; }
    }

    const found = computed(() => {
        const md = (analysis.value && analysis.value.metadata) || {};
        const out = [];
        if (md.title) out.push('title');
        if (md.description) out.push('description');
        if (md.license) out.push('license');
        if (md.author) out.push('author');
        if ((md.cves || []).length) out.push(`${md.cves.length} CVE`);
        if ((md.attacks || []).length) out.push(`${md.attacks.length} ATT&CK`);
        if ((md.references || []).length) out.push(`${md.references.length} reference${md.references.length > 1 ? 's' : ''}`);
        return out;
    });

    // ── steps of "Write or paste" ──
    const missing = computed(() => {
        const m = [];
        if (!(state.manualContent.value || '').trim()) m.push('the rule');
        if (!f.title.trim()) m.push('a title');
        if (!state.manualLicense.value) m.push('a license');
        if (!state.manualFormat.value) m.push('the format');
        return m;
    });
    const stepDone = computed(() => ({
        rule: !!(state.manualContent.value || '').trim() && !!analysis.value && analysis.value.valid,
        details: !!f.title.trim() && !!state.manualLicense.value,
    }));
    const canCreate = computed(() => !missing.value.length && !(analysis.value && analysis.value.existing));
    const submitting = ref(false);
    // Create → a preview of the rule as it will be saved, with a fresh duplicate check
    // (same content, the original UUID of the form, same title); "Create it" posts the form.
    const preview = ref({ open: false, loading: false, data: null, error: '' });
    const jsonModal = ref(false);   // JSON tab: the preview window
    // JSON tab: "Tree" (folded by bracket, read-only) or "Edit"; a pasted JSON opens in the tree
    const jsonView = ref('edit');
    const jsonParsed = computed(() => { try { const t = (state.jsonContent.value || '').trim(); return t ? JSON.parse(t) : undefined; } catch { return undefined; } });
    watch(state.jsonContent, (now, before) => {
        if (!(before || '').trim() && jsonParsed.value !== undefined) jsonView.value = 'tree';
        if (jsonParsed.value === undefined) jsonView.value = 'edit';
    });
    let confirmed = false, formEl = null;
    async function onSubmit(e) {
        if (confirmed) { submitting.value = true; return; }
        e.preventDefault();
        formEl = e.target;
        // a missing license alone is asked in the window; anything else stops here
        if (missing.value.some(m => m !== 'a license' && m !== 'a title')) { create_message('Still missing: ' + missing.value.join(', ') + '.', 'warning-subtle'); return; }
        await openPreview();
    }
    async function openPreview() {
        preview.value = { open: true, loading: true, data: null, error: '' };
        try {
            const res = await fetch('/rule/analyze_content', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': window.__rzCsrf || '' },
                body: JSON.stringify({ content: state.manualContent.value, format: state.manualFormat.value || null,
                                       original_uuid: f.original_uuid || '', title: f.title || '' }),
            });
            const data = await res.json().catch(() => null);
            if (!res.ok || !data) throw new Error((data && data.errors && data.errors[0]) || `The check failed (${res.status}).`);
            preview.value = { open: true, loading: false, data, error: '' };
        } catch (err) {
            preview.value = { open: true, loading: false, data: null, error: err.message || 'Network error.' };
        }
        focusMain();
    }
    // the focus enters the window: on the main button (Enter does it), or on the first field to fill in
    function focusMain() {
        Vue.nextTick(() => (document.querySelector('.cr-verdict-main:not(:disabled)') || document.querySelector('.cr-pv-ask input'))?.focus({ preventScroll: true }));
    }

    // what the window says: one verdict in plain words, and the one thing to do next
    const FMT = computed(() => (state.manualFormat.value || '').toUpperCase());
    const verdict = computed(() => {
        const p = preview.value, d = p.data;
        if (p.loading) return { kind: 'busy', icon: 'fa-hourglass-half', title: 'Checking your rule…', text: 'Format, syntax and duplicates.' };
        if (p.error || !d) return { kind: 'bad', icon: 'fa-plug-circle-xmark', title: 'The check could not run', text: p.error, main: 'Try again' };
        if (d.existing) {
            const x = d.existing, by = x.owner ? ` It belongs to ${x.owner}.` : '';
            if (x.mine) return { kind: 'warn', icon: 'fa-clone', title: 'You already have this rule in Rulezet', text: 'The same rule cannot be added twice.', main: 'Go to my rule' };
            if (x.claimed) return { kind: 'ok', icon: 'fa-paper-plane', title: 'Your ownership request is sent', text: `${x.owner || 'The owner'} or an admin will answer it. You follow it in your requests.`, main: 'See my requests' };
            return { kind: 'warn', icon: 'fa-clone', title: 'This rule is already in Rulezet', text: `The same rule cannot be added twice.${by} If you wrote it, ask to become its owner.`, main: 'Claim ownership' };
        }
        if (!d.valid && !d.format) return { kind: 'bad', icon: 'fa-question', title: 'Rulezet does not recognise this format', text: 'Choose the format yourself: Rulezet will then check the rule with it.', main: 'Choose the format' };
        if (!d.valid) return { kind: 'bad', icon: 'fa-xmark', title: `Your ${FMT.value} rule has an error`, text: 'It cannot be added yet. Fix it in the editor, then check it again: your text is kept.', main: 'Fix this error' };
        const miss = [!f.title.trim() && 'a title', !state.manualLicense.value && 'a license'].filter(Boolean);
        if (miss.length) return { kind: 'todo', icon: 'fa-pen', title: `Your rule is valid, it only needs ${miss.join(' and ')}`, text: 'Fill it in below, then add the rule.', main: 'Add the rule', off: true };
        return { kind: 'ok', icon: 'fa-check', title: 'Your rule is ready', text: 'It will look like this in Rulezet. Nothing is created until you press “Add the rule”.', main: 'Add the rule' };
    });
    const errorLine = computed(() => {
        const msg = String(((preview.value.data || {}).errors || [])[0] || '');
        const m = msg.match(/\bline[ :]+(\d+)/i), lines = (state.manualContent.value || '').split('\n');
        const n = m ? parseInt(m[1], 10) : 0;
        if (n < 1 || n > lines.length) return 0;
        // YARA often names the line after the faulty one: go back to the one that holds the quoted word
        const word = (msg.match(/"([^"]+)"/) || [])[1];
        if (word && !lines[n - 1].includes(word)) {
            for (let i = n - 2; i >= Math.max(0, n - 4); i--) if (lines[i].includes(word)) return i + 1;
        }
        return n;
    });
    // the line of the error with two lines around it
    const errorLines = computed(() => {
        if (!errorLine.value) return [];
        const n = errorLine.value;
        return state.manualContent.value.split('\n').map((text, i) => ({ n: i + 1, text })).slice(Math.max(0, n - 3), n + 2);
    });
    function verdictMain() {
        const d = preview.value.data, v = verdict.value;
        if (v.kind === 'busy' || v.off || submitting.value) return;
        if (!d) { openPreview(); return; }
        if (d.existing) {
            if (d.existing.mine) window.location.href = '/rule/detail_rule/' + d.existing.id;
            else if (d.existing.claimed) window.location.href = '/requests?tab=mine';
            else claimOwnership(d.existing);
            return;
        }
        if (!d.valid) { fixInEditor(); return; }
        confirmCreate();
    }
    // the same request as "Claim ownership" on the rule's page
    const claiming = ref(false);
    async function claimOwnership(x) {
        if (claiming.value) return;
        claiming.value = true;
        try {
            const res = await fetch('/owner_request?' + new URLSearchParams({ rule_id: x.id, source: '', choice: 1 }));
            const d = await res.json().catch(() => null);
            if (!res.ok || !d || !d.success) throw new Error((d && d.message) || `The request failed (${res.status}).`);
            x.claimed = true;
        } catch (err) {
            create_message(err.message || 'Network error.', 'danger-subtle');
        } finally { claiming.value = false; focusMain(); }
    }
    // the editor, with the line of the error selected
    function fixInEditor() {
        const n = errorLine.value, known = !!(preview.value.data && preview.value.data.format);
        closePreview(); openMode('manual');
        setTimeout(() => {
            if (!known) { document.getElementById('cr-format')?.focus(); return; }
            const ta = document.querySelector('.cr-pane--rule textarea.se-ta--code');
            if (!ta) return;
            ta.focus({ preventScroll: true });
            if (!n) return;
            const lines = ta.value.split('\n'), start = lines.slice(0, n - 1).join('\n').length + (n > 1 ? 1 : 0);
            ta.setSelectionRange(start, start + lines[n - 1].length);
            ta.scrollTop = Math.max(0, (n - 5) * (parseFloat(getComputedStyle(ta).lineHeight) || 21));
        }, 80);
    }
    function closePreview() { preview.value = { ...preview.value, open: false }; }
    function confirmCreate() {
        if (!formEl) return;
        confirmed = true; submitting.value = true;
        if (formEl.requestSubmit) formEl.requestSubmit(); else formEl.submit();
    }

    // the check window asked for it: keep its field shown while it is filled in
    const licenseAsked = ref(false);
    const titleAsked = ref(false);
    // title typed in the window: once the typing pauses, say at once if a rule already has it (allowed, only a notice)
    const titleBusy = ref(false);
    let titleTimer = null, titleSeq = 0;
    function typeTitle(value) {
        titleAsked.value = true; touch('title'); f.title = value;
        clearTimeout(titleTimer);
        const my = ++titleSeq, title = value.trim();
        if (preview.value.data) preview.value.data.same_title = [];
        titleBusy.value = !!title;
        if (title) titleTimer = setTimeout(async () => {
            let rules = [];
            try {
                const res = await fetch('/rule/same_title?' + new URLSearchParams({ title }));
                if (res.ok) rules = (await res.json()).rules || [];
            } catch { /* only a notice: nothing to say without an answer */ }
            if (my !== titleSeq) return;
            if (preview.value.data) preview.value.data.same_title = rules;
            titleBusy.value = false;
        }, 450);
    }
    const titleState = computed(() => {
        if (!f.title.trim()) return 'todo';
        if (titleBusy.value) return 'busy';
        return ((preview.value.data || {}).same_title || []).length ? 'same' : 'done';
    });

    // same title = maybe a new version of that rule: its edit page (mine) or a proposal (someone else's),
    // with the pasted rule already in the editor (js/rule/carriedRule.js). Another format = another rule.
    const sameFormat = (r) => (r.format || '').toLowerCase() === (state.manualFormat.value || '').toLowerCase();
    function changeExisting(r) {
        carryRule(r.id, state.manualContent.value);
        window.location.href = r.mine ? `/rule/edit_rule/${r.id}` : `/rule/detail_rule/${r.id}/propose_edit`;
    }

    // the formats of this instance (the page's own /rule/get_rules_formats call), most used first,
    // with the logo and title of the formats catalogue
    const dropFormats = computed(() => [...state.rules_formats.value]
        .sort((a, b) => (b.number_of_rule_with_this_format || 0) - (a.number_of_rule_with_this_format || 0))
        .map(x => ({ name: x.name, ...formatLook(x.name) })));

    // starting page: what RuleDrop recognised → the right place
    async function routeDrop(r) {
        if (r.kind === 'refused') { create_message(r.reason, 'warning'); return; }
        if (r.kind === 'git') { state.url.value = r.url; openMode('github'); return; }
        if (r.kind === 'json') { state.jsonContent.value = r.text; openMode('json'); jsonView.value = 'tree'; return; }
        // a rule: whatever the result, the check window says it and offers the next step
        if (r.text !== state.manualContent.value) forgetRule();
        state.manualContent.value = r.text;
        formEl = document.getElementById('form');
        if (r.error || !r.analysis) { preview.value = { open: true, loading: false, data: null, error: r.error || 'The rule could not be checked.' }; focusMain(); return; }
        ++seq; analyzeFailed.value = ''; analysis.value = r.analysis;
        if (r.analysis.format) state.manualFormat.value = r.analysis.format;
        fill(r.analysis.metadata || {});
        await Vue.nextTick(); clearTimeout(timer);   // the watcher on the content would read it a second time
        preview.value = { open: true, loading: false, data: r.analysis, error: '' };
        focusMain();
    }
    // another rule on the starting page: nothing read from the previous one may stay
    function forgetRule() {
        touched.clear();
        Object.keys(autoValues).forEach(k => { delete autoValues[k]; });
        f.title = f.source = f.original_uuid = f.references = '';
        state.ruleDescription.value = ''; state.manualLicense.value = ''; state.formData.version = '1.0';
        state.manualFormat.value = ''; formatPicked.value = false;
        state.detectedVulnerabilities.value = []; state.selectedAttacks.value = [];
        licenseAsked.value = titleAsked.value = titleBusy.value = false; clearTimeout(titleTimer); ++titleSeq;
    }
    function openMode(tab) { state.activeTab.value = tab; window.scrollTo({ top: 0, behavior: 'smooth' }); }

    onMounted(() => {
        if ((state.manualContent.value || '').trim()) analyze();
    });

    return {
        f, touch, analysis, analyzing, analyzeFailed, formatPicked, pickFormat, autoFormat, found, syncing, syncFromRule,
        missing, stepDone, canCreate, submitting, onSubmit, openMode, licenseAsked, titleAsked, routeDrop, dropFormats, sameFormat, changeExisting, typeTitle, titleState, claiming, verdict, verdictMain, errorLine, errorLines, preview, closePreview, confirmCreate, jsonModal, jsonView, jsonParsed,
    };
};
