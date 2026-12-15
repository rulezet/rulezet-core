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
import V2Window from '/static/js/components/V2Window.js';
import PastedRules from '/static/js/rule/create/PastedRules.js';
import RuleDrop from '/static/js/components/RuleDrop.js';

const FORM = window.__rzCreateForm || {};
window.__rzCreateComponents = { 'format-chip': FormatChip, 'code-viewer': CodeViewer, 'json-tree': JsonTree, 'rule-drop': RuleDrop, 'v2-window': V2Window, 'pasted-rules': PastedRules };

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
                                       original_uuid: f.original_uuid || '', title: f.title || '', description: state.ruleDescription.value || '' }),
            });
            const data = await res.json().catch(() => null);
            if (!res.ok || !data) throw new Error((data && data.errors && data.errors[0]) || `The check failed (${res.status}).`);
            preview.value = { open: true, loading: false, data, error: '' };
        } catch (err) {
            preview.value = { open: true, loading: false, data: null, error: err.message || 'Network error.' };
        }
        focusMain();
    }
    // the focus enters the window: on the main button (Enter does it), or on the missing title.
    // Never on the license: its list opens with the focus, and must wait for a click
    function focusMain() {
        Vue.nextTick(() => (document.querySelector('.cr-verdict-main:not(:disabled)') || document.querySelector('.cr-pv-title-in') || document.querySelector('.v2w-box'))?.focus({ preventScroll: true }));
    }

    // what the window says: one verdict in plain words, and the one thing to do next
    const FMT = computed(() => (state.manualFormat.value || '').toUpperCase());
    // a copy is already there: said the same way for a pasted rule and for a JSON
    function existingVerdict(x) {
        const by = x.owner ? ` It belongs to ${x.owner}.` : '';
        if (x.kind === 'trash') return { kind: 'warn', icon: 'fa-trash-can', title: 'This rule is in the trash', text: 'A deleted rule has the same content. An admin can restore it instead of creating a copy.' };
        if (x.mine) return { kind: 'warn', icon: 'fa-clone', title: 'You already have this rule in Rulezet', text: 'The same rule cannot be added twice.', main: 'Go to my rule' };
        if (x.claimed) return { kind: 'ok', icon: 'fa-paper-plane', title: 'Your ownership request is sent', text: `${x.owner || 'The owner'} or an admin will answer it. You follow it in your requests.`, main: 'See my requests' };
        return { kind: 'warn', icon: 'fa-clone', title: 'This rule is already in Rulezet', text: `The same rule cannot be added twice.${by} If you wrote it, ask to become its owner.`, main: 'Claim ownership' };
    }
    function existingMain(x) {
        if (x.mine) window.location.href = '/rule/detail_rule/' + x.id;
        else if (x.claimed) window.location.href = '/requests?tab=mine';
        else claimOwnership(x);
    }
    const verdict = computed(() => {
        const p = preview.value, d = p.data;
        if (p.loading) return { kind: 'busy', icon: 'fa-hourglass-half', title: 'Checking your rule…', text: 'Format, syntax and duplicates.' };
        if (p.error || !d) return { kind: 'bad', icon: 'fa-plug-circle-xmark', title: 'The check could not run', text: p.error, main: 'Try again' };
        if (d.existing) return existingVerdict(d.existing);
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
        if (d.existing) { existingMain(d.existing); return; }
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
    // platforms / malware: what is read in the rule (as it will be on save), unless set by hand in the form
    const newClassif = rule => ({ rule, platforms: { detected: [], badges: [], hand: null }, malware: { detected: [], badges: [], hand: null } });
    const classif = ref(newClassif(0));      // rule: one more for each new rule, its pickers start again
    function readClassif(md) {
        for (const k of ['platforms', 'malware']) {
            const d = (md && md[k]) || { values: [], badges: [] };
            if (JSON.stringify(d.values) !== JSON.stringify(classif.value[k].detected)) classif.value[k].detected = d.values;
            classif.value[k].badges = d.badges;
        }
    }
    watch(() => (preview.value.open && preview.value.data ? preview.value.data : analysis.value), d => { if (d) readClassif(d.metadata); });
    function onClassif(k, s) { classif.value[k].hand = s.mode === 'manual' ? s.values : null; }
    const classifShown = computed(() => Object.fromEntries(['platforms', 'malware'].map(k => {
        const c = classif.value[k], color = v => (c.badges.find(b => b.label === v.split(':')[0]) || {}).color || '#6c757d';
        return [k, (c.hand || c.detected).map(value => ({ value, color: color(value) }))];
    })));

    // "Show what was read" / "Show the rule content" of the check window
    const pvMore = ref('');
    watch(() => preview.value.open, open => { if (open) pvMore.value = ''; });
    const pvRead = computed(() => {
        const md = (preview.value.data || {}).metadata || {};
        const all = [['title', 'Title', md.title], ['description', 'Description', md.description], ['license', 'License', md.license], ['version', 'Version', md.version],
            ['author', 'Author named in the rule', md.author], ['source', 'Source', md.source], ['original_uuid', 'Original UUID', md.original_uuid],
            ['cve', 'Vulnerabilities', md.cves || []], ['references', 'References', md.references || []],
            ['platforms', 'Platforms', (md.platforms || {}).values || []], ['malware', 'Malware', (md.malware || {}).values || []]];
        const filled = v => (Array.isArray(v) ? v.length : v);
        const attacks = (md.attacks || []).map(a => ({ id: `${a.technique_id} ${a.name || ''}`.trim(), found: true }));
        return {
            preview: { valid: true, existing: null, attacks, fields: all.filter(x => filled(x[2])).map(([key, label, value]) => ({ key, label, value })) },
            missing: [...all.filter(x => !filled(x[2])).map(x => x[1].toLowerCase().replace('author named in the rule', 'author').replace('uuid', 'UUID')), ...(attacks.length ? [] : ['ATT&CK techniques'])],
        };
    });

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

    // same title = maybe a new version of that rule: its edit page (owner, admin) or a proposal (everyone else),
    // with the pasted rule already in the editor (js/rule/carriedRule.js). Another format = another rule.
    const sameFormat = (r) => (r.format || '').toLowerCase() === (state.manualFormat.value || '').toLowerCase();
    function changeExisting(r) {
        carryRule(r.id, state.manualContent.value);
        window.location.href = r.can_edit ? `/rule/edit_rule/${r.id}` : `/rule/detail_rule/${r.id}/propose_edit`;
    }

    // the formats of this instance (the page's own /rule/get_rules_formats call), most used first,
    // with the logo and title of the formats catalogue
    const dropFormats = computed(() => [...state.rules_formats.value]
        .sort((a, b) => (b.number_of_rule_with_this_format || 0) - (a.number_of_rule_with_this_format || 0))
        .map(x => ({ name: x.name, ...formatLook(x.name),
                     extensions: (state.importFormats.value.find(i => i.key === x.name) || {}).extensions || [] })));

    // a rule alone with an error: put aside in Invalid rules, as those of a paste
    const keeping = ref(false);
    const canKeep = computed(() => { const d = preview.value.data; return !!(d && !d.valid && !d.existing && d.format); });
    async function keepInvalid() {
        if (!canKeep.value || keeping.value) return;
        keeping.value = true;
        try {
            const res = await fetch('/rule/keep_invalid', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': window.__rzCsrf || '' },
                body: JSON.stringify({ rules: [{ content: state.manualContent.value, format: preview.value.data.format, title: f.title }] }) });
            const d = await res.json().catch(() => ({})), r = (d.results || [])[0];
            if (!r || r.status !== 'kept') throw new Error((r && r.message) || d.message || `It could not be kept (${res.status}).`);
            closePreview();
            create_message('Kept in Invalid rules: correct it when you want.', 'success-subtle', false, null, '/rule/bad_rules_summary');
            if (dropBox.value) dropBox.value.clear();
            else { state.manualContent.value = ''; forgetRule(); openMode(''); }
        } catch (err) { create_message(err.message || 'Network error: the rule was not kept.', 'danger-subtle'); }
        keeping.value = false;
    }

    // several rules pasted at once: their own window (PastedRules.js). To correct: the YARA / Sigma editor when the
    // user has it (several rules), else the form (one rule); the others of the paste wait in the box
    const paste = ref(null);
    // what the box holds when the starting page comes back. Kept for this tab (sessionStorage): adding a rule
    // with the form leaves the page, and the next one of the paste must still be there on return
    const REST_KEY = 'rz-paste-rest';
    const boxText = ref('');
    try { boxText.value = sessionStorage.getItem(REST_KEY) || ''; } catch { /* no storage */ }
    if (boxText.value && !state.activeTab.value) create_message('The other rules of your paste are still in the box.', 'info');
    function keepRest(text) {
        boxText.value = text || '';
        try { if (text) sessionStorage.setItem(REST_KEY, text); else sessionStorage.removeItem(REST_KEY); } catch { /* no storage */ }
    }
    const dropBox = ref(null);
    const editorSeed = ref({ yara: null, sigma: null });
    const pasteEditors = [['yara', 'yara_editor'], ['sigma', 'sigma_editor']].filter(x => (window.__rzCreateTabs || []).includes(x[1])).map(x => x[0]);
    function closePaste(done) {
        paste.value = null;
        if (done && dropBox.value) dropBox.value.clear();      // cancelled: the box keeps the text
    }
    function fixPasted({ rules, text, format, editor, rest, restCount }) {
        paste.value = null;
        keepRest(rest);
        if (restCount) create_message(`The ${restCount === 1 ? 'other rule of your paste waits' : restCount + ' other rules of your paste wait'} in the box of the starting page.`, 'info');
        if (editor) {
            editorSeed.value[format] = { text };
            openMode(format + '_editor');
            return;
        }
        forgetRule();
        state.manualContent.value = rules[0].content;
        if (format) { state.manualFormat.value = format; formatPicked.value = true; }
        preview.value = { open: false, loading: false, data: rules[0], error: '' };
        fixInEditor();
    }

    // a JSON (pasted, a file, or the JSON section's Preview): checked by /rule/import_from_json/preview, its result
    // in the same window — add it, or go and fix it in the JSON section
    function openJsonWindow() { jsonModal.value = true; focusMain(); }
    const jsonVerdict = computed(() => {
        const p = state.jsonPreview.value;
        const bad = (title, text, detail) => ({ kind: 'bad', icon: 'fa-xmark', title, text, detail, main: 'Fix this error' });
        if (jsonParsed.value === undefined) return bad('This JSON cannot be read', 'It has a mistake in its writing. Fix it in the editor: your text is kept.', state.jsonValidity.value.message);
        if (state.jsonPreviewError.value) return bad('This JSON is not a rule exported from Rulezet', 'Only the JSON of a Rulezet rule works: on its page, Download, then JSON. You can also complete this one in the editor.', state.jsonPreviewError.value);
        if (!p) return { kind: 'busy', icon: 'fa-hourglass-half', title: 'Checking the rule of this JSON…', text: 'Fields, syntax and duplicates.' };
        if (!p.valid) return bad('The rule in this JSON has an error', 'It cannot be added yet. Fix it in the editor: your text is kept.', p.error);
        if (p.existing) return existingVerdict(p.existing);
        return { kind: 'ok', icon: 'fa-check', title: 'Your rule is ready', text: 'This is what is read from the JSON. Nothing is created until you press “Add the rule”.', main: 'Add the rule' };
    });
    watch(() => jsonVerdict.value.kind, () => { if (jsonModal.value) focusMain(); });
    function jsonMain() {
        const v = jsonVerdict.value, p = state.jsonPreview.value;
        if (v.kind === 'busy' || submitting.value) return;
        if (v.kind === 'bad') { fixJson(); return; }
        if (p && p.existing) { existingMain(p.existing); return; }
        submitting.value = true;
        document.getElementById('json-form').requestSubmit();
    }
    // the JSON section, in its editor, where the problem stays written above it
    function fixJson() {
        jsonModal.value = false; openMode('json'); jsonView.value = 'edit';
        setTimeout(() => document.querySelector('#json-form textarea.se-ta--code')?.focus({ preventScroll: true }), 80);
    }

    // a repository link: Git managers get the short window (branch, license, start), "More options" opens the
    // section; everybody else proposes it, in the section
    const gitWin = ref(false);
    const canImportGit = (window.__rzCreateTabs || []).includes('zip');
    function openGit(link) {
        if (state.url.value !== link) {
            state.branch.value = '';
            state.url.value = link;                  // its branches are read on change, a moment later
            gitReading.value = true;
            clearTimeout(gitTimer);
            gitTimer = setTimeout(() => { if (!state.branchesLoading.value) gitReading.value = false; }, 2500);     // a host that gives none
        }
        state.importError.value = '';
        if (!canImportGit) { openMode('github'); return; }
        gitWin.value = true;
        focusMain();
    }
    const gitReading = ref(false);
    let gitTimer = null;
    watch(state.branchesLoading, on => { gitReading.value = on; });
    watch(gitReading, on => { if (!on && gitWin.value) focusMain(); });
    function closeGit() { if (!state.is_loading.value) gitWin.value = false; }
    function moreGit() { gitWin.value = false; openMode('github'); }

    // a file or a .zip (admins / Git managers): a window for its license, then the import of rule files,
    // in the background, followed on its live page. Its content is never put in the form…
    const fileWin = ref(null);
    async function sendFile() {
        const w = fileWin.value;
        if (!w || w.sending) return;
        w.sending = true; w.error = '';
        const body = new FormData();
        body.append('zipfile', w.file);
        if (state.selectedLicenseZip.value) body.append('license', state.selectedLicenseZip.value);
        try {
            const res = await fetch('/rule/import_rules_from_zip', { method: 'POST', headers: { 'X-CSRFToken': window.__rzCsrf || '' }, body });
            const d = await res.json().catch(() => ({}));
            if (res.status === 201 && d.session_uuid) { window.location.href = '/rule/import_loading/' + d.session_uuid; return; }
            // …unless nothing tells its format (a .spl, a .sig): the user chooses it there
            if (d.need_format && w.file.size <= 2 * 1024 * 1024) {
                const text = await w.file.text().catch(() => '');
                if (text.trim()) {
                    fileWin.value = null;
                    forgetRule(); state.manualContent.value = text; openMode('manual');
                    create_message(`Rulezet does not recognise the format of ${w.name}: choose it here, then check the rule.`, 'warning-subtle');
                    setTimeout(() => document.getElementById('cr-format')?.focus(), 80);
                    return;
                }
            }
            w.error = d.message || `The file could not be sent (${res.status}).`;
        } catch { w.error = 'Network error: the file could not be sent.'; }
        w.sending = false;
    }

    // starting page: what RuleDrop recognised → the right place
    async function routeDrop(r) {
        if (r.kind === 'refused') { create_message(r.reason, 'warning'); return; }
        keepRest('');                                // the box was read, or emptied: nothing waits any more
        if (r.kind === 'cleared') return;
        if (r.kind === 'git') { openGit(r.url); return; }
        if (r.kind === 'file') { fileWin.value = { file: r.file, name: r.name, sending: false, error: '' }; focusMain(); return; }
        if (r.kind === 'rules') { paste.value = r.paste; return; }
        if (r.kind === 'json') { state.jsonContent.value = r.text; openJsonWindow(); return; }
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
        classif.value = newClassif(classif.value.rule + 1);
        licenseAsked.value = titleAsked.value = titleBusy.value = false; clearTimeout(titleTimer); ++titleSeq;
    }
    function openMode(tab) { state.activeTab.value = tab; window.scrollTo({ top: 0, behavior: 'smooth' }); }

    // ?tab= of a way this user has not (ZIP, an editor, AI): the starting page, not an empty one
    const TABS = window.__rzCreateTabs || [];
    if (state.activeTab.value && !TABS.includes(state.activeTab.value)) state.activeTab.value = '';

    onMounted(() => {
        if ((state.manualContent.value || '').trim()) analyze();
    });

    return {
        f, touch, analysis, analyzing, analyzeFailed, formatPicked, pickFormat, autoFormat, found, syncing, syncFromRule,
        missing, stepDone, canCreate, submitting, onSubmit, openMode, licenseAsked, titleAsked, routeDrop, dropFormats, gitWin, gitReading, closeGit, moreGit, keeping, canKeep, keepInvalid, paste, boxText, dropBox, editorSeed, pasteEditors, closePaste, fixPasted, classif, onClassif, classifShown, pvMore, pvRead, fileWin, sendFile, sameFormat, changeExisting, typeTitle, titleState, claiming, verdict, verdictMain, errorLine, errorLines, preview, closePreview, confirmCreate, jsonModal, openJsonWindow, jsonVerdict, jsonMain, fixJson, jsonView, jsonParsed,
    };
};
