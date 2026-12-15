// PastedRules — several rules pasted at once on the create page: one window, three moments.
//   1. the list: each rule with its format, what is wrong with it, the rules it uses. What is ticked is added
//      (the valid ones), kept in Invalid rules (the ones with an error) or opened in the editor
//   2. adding: a few at a time (POST /rule/create_pasted), those used by others first
//   3. done: the rules created, with their links, and the ones that were not with the reason
// Props: paste = the answer of POST /rule/analyze_content {several: true} (rule_paste_core.analyze_paste),
//        csrf, editors = the formats whose editor this user has (['yara', 'sigma']).
// Emits: close(done)  — done: something was added, the box can be emptied
//        fix({ rules, format, editor, rest }) — correct these rules: in the editor of their format (it takes
//              several at once), else one in the form; rest = the text of the others, not to be lost
// CSS: css/v2/rule/pasted_rules.css (window: components/V2Window.js).
import V2Window from '/static/js/components/V2Window.js';
import LicenseInput from '/static/js/components/LicenseInput.js';
import FormatChip from '/static/js/rule/formatChip.js';
import { create_message } from '/static/js/toaster.js';
import CodeViewer from '/static/js/components/code-viewer.js';

const { ref, computed, nextTick, onMounted, watch } = Vue;
const BATCH = 3;     // rules per request: the progress moves, no request is long

export default {
    name: 'PastedRules',
    components: { 'v2-window': V2Window, 'license-input': LicenseInput, 'format-chip': FormatChip, 'code-viewer': CodeViewer },
    delimiters: ['[[', ']]'],
    props: { paste: { type: Object, required: true }, csrf: { type: String, default: '' }, editors: { type: Array, default: () => [] } },
    emits: ['close', 'fix'],
    setup(props, { emit }) {
        const step = ref('list');                 // list | adding | done
        const license = ref('');
        const licenseAsked = ref(false);
        const done = ref(0);
        const rules = ref(props.paste.rules.map(r => ({
            ...r, title: (r.metadata && r.metadata.title) || '', license: (r.metadata && r.metadata.license) || '', picked: r.valid && !r.existing && r.same_as == null, result: null, open: false,
            askTitle: !(r.metadata && r.metadata.title),
        })));

        // why a rule cannot be added, '' when it can
        function problem(r) {
            if (r.existing) return 'exists';
            if (r.same_as !== null && r.same_as !== undefined) return 'twice';
            if (!r.valid) return 'error';
            return '';
        }
        const kept = r => !!(r.result && r.result.status === 'kept');
        const selectable = r => ['', 'error'].includes(problem(r)) && !kept(r);
        const addable = computed(() => rules.value.filter(r => !problem(r)));
        const chosen = computed(() => addable.value.filter(r => r.picked));
        const noLicense = computed(() => chosen.value.filter(r => !r.license));
        const noTitle = computed(() => chosen.value.filter(r => !r.title.trim()));
        const broken = computed(() => rules.value.filter(r => problem(r) === 'error' && !kept(r)));
        const brokenPicked = computed(() => broken.value.filter(r => r.picked && r.format));
        const known = computed(() => rules.value.filter(r => ['exists', 'twice'].includes(problem(r))));
        const nameOf = r => r.title || r.name || `Rule ${r.index + 1}`;
        const formats = computed(() => [...new Set(rules.value.map(r => r.format).filter(Boolean))]);

        // a rule and those it cannot do without go together
        function toggle(r) {
            if (!selectable(r)) return;
            r.picked = !r.picked;
            if (problem(r)) return;
            if (r.picked) r.uses.filter(u => u.required && u.index !== undefined).forEach(u => { const d = rules.value[u.index]; if (!problem(d) && !d.picked) toggle(d); });
            else rules.value.filter(x => x.picked && x.uses.some(u => u.required && u.index === r.index)).forEach(x => { if (!problem(x)) toggle(x); });
        }
        // ── tabs, selection ──
        const tab = ref('all');
        const inTab = { all: () => true, valid: r => !problem(r), error: r => problem(r) === 'error' && !kept(r), known: r => ['exists', 'twice'].includes(problem(r)) };
        const tabs = computed(() => [['all', 'All'], ['valid', 'Valid'], ['error', 'With an error'], ['known', 'Already there']]
            .map(([key, label]) => ({ key, label, count: rules.value.filter(inTab[key]).length })).filter(t => t.key === 'all' || t.count));
        const shown = computed(() => (step.value === 'list' ? rules.value.filter(inTab[tab.value]) : step.value === 'done' ? [...created.value, ...rules.value.filter(x => !created.value.includes(x))] : rules.value));
        const picked = computed(() => rules.value.filter(r => r.picked));
        const shownSelectable = computed(() => shown.value.filter(selectable));
        const allPicked = computed(() => shownSelectable.value.length > 0 && shownSelectable.value.every(r => r.picked));
        const somePicked = computed(() => shownSelectable.value.some(r => r.picked));
        const selectShown = on => shownSelectable.value.forEach(r => { if (r.picked !== on) toggle(r); });
        // the whole row selects; its links, buttons and code keep their own click, and so does selecting some text
        function onRow(e, r) {
            if (step.value !== 'list' || e.target.closest('a, button, input, .pr-code') || String(window.getSelection())) return;
            toggle(r);
        }
        // the ticked rules, for the editor of their format
        const editorPicks = computed(() => props.editors.map(f => ({ format: f, rules: rules.value.filter(r => r.picked && r.format === f && selectable(r)) })).filter(x => x.rules.length));
        const keeping = ref(false);
        async function keep() {
            const list = brokenPicked.value;
            if (!list.length || keeping.value) return;
            keeping.value = true;
            let results = [];
            try {
                const res = await fetch('/rule/keep_invalid', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': props.csrf },
                    body: JSON.stringify({ rules: list.map(r => ({ content: r.content, format: r.format, title: nameOf(r) })) }) });
                const d = await res.json().catch(() => ({}));
                results = d.results || [];
                if (!results.length) create_message(d.message || `The rules could not be kept (${res.status}).`, 'danger-subtle');
            } catch (e) { create_message('Network error: the rules were not kept.', 'danger-subtle'); }
            list.forEach((r, k) => { if (results[k] && results[k].status === 'kept') { r.result = results[k]; r.picked = false; } else if (results[k]) create_message(results[k].message, 'warning-subtle'); });
            const n_ = results.filter(x => x.status === 'kept').length;
            if (n_) create_message(`${n(n_)} kept in Invalid rules.`, 'success-subtle');
            keeping.value = false;
        }
        const useText = u => (u.missing ? 'not in your paste nor in Rulezet' : u.rule ? 'already in Rulezet' : 'in your paste');

        const n = (count, one = 'rule') => `${count} ${one}${count === 1 ? '' : 's'}`;
        const head = computed(() => {
            if (step.value === 'adding') return { kind: 'todo', icon: 'fa-hourglass-half', title: `Adding ${Math.min(done.value + 1, chosen.value.length)} of ${chosen.value.length}…`, text: 'Keep this window open.' };
            if (step.value === 'done') {
                const bad = failed.value.length;
                if (!created.value.length) return { kind: 'bad', icon: 'fa-xmark', title: 'No rule was added', text: 'The reason is written on each rule.' };
                return { kind: bad ? 'warn' : 'ok', icon: bad ? 'fa-triangle-exclamation' : 'fa-check', title: `${n(created.value.length)} added`,
                         text: bad ? `${n(bad)} could not be added: the reason is written below.` : 'They are in Rulezet, under your name.' };
            }
            const ok = addable.value.length, parts = [];
            const aside = rules.value.filter(kept).length;
            if (aside) parts.push(`${aside} kept in Invalid rules`);
            if (broken.value.length) parts.push(`${broken.value.length} with an error`);
            if (known.value.length) parts.push(`${known.value.length} already there`);
            return { kind: ok ? (broken.value.length ? 'warn' : 'ok') : 'bad', icon: 'fa-layer-group',
                     title: `${n(rules.value.length)} found in your paste`,
                     text: (ok ? `${ok === rules.value.length ? (ok > 1 ? 'All of them' : 'It') : ok} can be added` : 'None of them can be added yet') + (parts.length ? `, ${parts.join(', ')}.` : '. Nothing is created until you confirm.') };
        });
        const ready = computed(() => chosen.value.length > 0 && !noTitle.value.length && (!noLicense.value.length || !!license.value));

        const created = computed(() => rules.value.filter(r => r.result && r.result.status === 'created'));
        const failed = computed(() => rules.value.filter(r => !kept(r)).filter(r => (r.result && r.result.status !== 'created') || (step.value === 'done' && problem(r) === 'error')));

        async function add() {
            if (!ready.value || step.value !== 'list') return;
            step.value = 'adding'; done.value = 0;
            const wanted = new Set(chosen.value.map(r => r.index));
            const queue = props.paste.order.filter(i => wanted.has(i)).map(i => rules.value[i]);
            while (queue.length) {
                // a rule waits for the ones it uses: their ids are needed for the links
                const batch = [queue.shift()];
                while (batch.length < BATCH && queue.length && !queue[0].uses.some(u => batch.some(b => b.index === u.index))) batch.push(queue.shift());
                let results = [];
                try {
                    const res = await fetch('/rule/create_pasted', {
                        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': props.csrf },
                        body: JSON.stringify({ rules: batch.map(r => ({
                            content: r.content, format: r.format, title: r.title, license: r.license || license.value,
                            uses: r.uses.filter(u => u.index !== undefined).map(u => (rules.value[u.index].result || {}).id || (rules.value[u.index].existing || {}).id).filter(Boolean),
                        })) }),
                    });
                    const d = await res.json().catch(() => ({}));
                    results = d.results || batch.map(() => ({ status: 'error', message: d.message || `The server refused it (${res.status}).` }));
                } catch (e) { results = batch.map(() => ({ status: 'error', message: 'Network error: it was not added.' })); }
                batch.forEach((r, k) => { r.result = results[k] || { status: 'error', message: 'No answer for this rule.' }; });
                done.value += batch.length;
            }
            step.value = 'done';
        }

        // ── to correct ──
        const toFix = r => !kept(r) && (step.value === 'done' ? (!created.value.includes(r) && (problem(r) === 'error' || (r.result && r.result.status === 'error'))) : step.value === 'list' && problem(r) === 'error');
        const left = computed(() => rules.value.filter(toFix));
        const EDITOR = { yara: 'YARA editor', sigma: 'Sigma editor' };
        const hasEditor = r => props.editors.includes(r.format);
        // the box and the editors read several rules: the YAML ones need their separator back
        const joined = list => list.map((r, i) => (i && /^(sigma|splunk|atr|plum|kunai)$/.test(r.format || '') ? '---\n' : '') + r.content).join('\n\n');
        // picks: the ticked ones, else the editor gets every rule of the format that is still to add or to correct
        function fix(r, picks = null) {
            const editor = hasEditor(r);
            const pending = rules.value.filter(x => !kept(x) && (step.value === 'done' ? toFix(x) : !['exists', 'twice'].includes(problem(x))));
            const going = picks || (editor ? pending.filter(x => x.format === r.format) : [r]);
            emit('fix', { rules: going, text: joined(going), format: r.format, editor, line: r, rest: joined(pending.filter(x => !going.includes(x))), restCount: pending.length - going.length });
        }
        // one button for all when one place can take them all
        const fixAll = computed(() => {
            if (!left.value.length) return '';
            if (left.value.length === 1) return hasEditor(left.value[0]) ? `Fix it in the ${EDITOR[left.value[0].format]}` : 'Fix this error';
            const f = left.value[0].format;
            return left.value.every(r => r.format === f) && hasEditor(left.value[0]) ? `Fix them in the ${EDITOR[f]}` : '';
        });
        function close() { if (step.value !== 'adding') emit('close', step.value === 'done' && created.value.length > 0); }

        const focusMain = () => nextTick(() => document.querySelector('.pr-main:not(:disabled)')?.focus({ preventScroll: true }));
        onMounted(focusMain);
        watch(step, focusMain);

        return { step, license, licenseAsked, done, rules, problem, addable, chosen, noLicense, noTitle, broken, known, nameOf, formats, toggle, useText, head, ready, created, failed, add, left, toFix, fix, fixAll, kept, selectable, tab, tabs, shown, picked, allPicked, somePicked, selectShown, onRow, editorPicks, brokenPicked, keep, keeping, hasEditor, EDITOR, close, n };
    },
    template: `
<v2-window :kind="head.kind" :icon="head.icon" :title="head.title" :text="head.text" :width="900" @close="close">
  <div v-if="step === 'adding'" class="pr-bar" role="progressbar" :aria-valuenow="done" :aria-valuemax="chosen.length"><span :style="{ width: (chosen.length ? 100 * done / chosen.length : 0) + '%' }"></span></div>

  <div v-if="step === 'list' && (noLicense.length || licenseAsked)" class="cr-pv-ask" :class="license ? 'is-done' : 'is-todo'">
    <div><b>Choose a license<i v-if="license" class="fas fa-circle-check"></i></b>
      <span>For [[ n(noLicense.length) ]] that [[ noLicense.length === 1 ? 'does' : 'do' ]] not state one. The others keep theirs.</span></div>
    <license-input v-model="license" label="License" required @update:model-value="licenseAsked = true"></license-input>
  </div>
  <p v-if="paste.total > paste.limit" class="pr-note">Your paste holds [[ paste.total ]] rules: only the first [[ paste.limit ]] are read. Paste the others after these.</p>

  <!-- which ones are shown, what to do with the ticked ones -->
  <template v-if="step === 'list'">
    <div v-if="tabs.length > 2" class="pr-tabs" role="tablist">
      <button v-for="t in tabs" :key="t.key" type="button" role="tab" :aria-selected="tab === t.key" :class="{ 'is-on': tab === t.key }" @click="tab = t.key">[[ t.label ]]<span>[[ t.count ]]</span></button>
    </div>
    <div class="v2-actions">
      <input type="checkbox" class="form-check-input" aria-label="Select the rules shown" :checked="allPicked" :indeterminate="!allPicked && somePicked" @change="selectShown(!allPicked)">
      <span class="v2-actions__n">[[ picked.length ]] selected</span>
      <span class="v2-actions__text">[[ picked.length ? '' : 'Click on a rule to select it.' ]]</span>
      <button v-for="x in editorPicks" :key="x.format" type="button" class="v2-actions__btn" @click="fix(x.rules[0], x.rules)"><i class="fas fa-code"></i>Open [[ x.rules.length ]] in the [[ EDITOR[x.format] ]]</button>
      <button v-if="brokenPicked.length" type="button" class="v2-actions__btn" :disabled="keeping" title="Kept in Invalid rules, to be corrected later" @click="keep"><i class="fas" :class="keeping ? 'fa-spinner fa-spin' : 'fa-box-archive'"></i>Keep [[ brokenPicked.length ]] in Invalid rules</button>
    </div>
  </template>

  <ul class="pr-list">
    <li v-for="r in shown" :key="r.index" class="pr-row" @click="onRow($event, r)"
        :class="{ 'can-pick': step === 'list' && selectable(r), 'is-picked': step === 'list' && r.picked, 'is-created': r.result && r.result.status === 'created', 'is-bad': (problem(r) === 'error' && !kept(r)) || (r.result && r.result.status === 'error') }">
      <input v-if="step === 'list'" type="checkbox" class="form-check-input" :checked="r.picked" :disabled="!selectable(r)" :aria-label="'Select ' + nameOf(r)" @change="toggle(r)">
      <span v-else class="pr-state">
        <i v-if="r.result && r.result.status === 'created'" class="fas fa-circle-check"></i>
        <i v-else-if="kept(r)" class="fas fa-box-archive"></i>
        <i v-else-if="r.result || problem(r) === 'error'" class="fas fa-circle-xmark"></i>
        <span v-else-if="step === 'adding' && r.picked && !problem(r)" class="spinner-border spinner-border-sm"></span>
        <i v-else class="fas fa-minus"></i></span>
      <div class="pr-body">
        <div class="pr-line">
          <format-chip v-if="r.format" :format="r.format" :plain="true"></format-chip>
          <a v-if="r.result && r.result.status === 'created'" class="pr-title" :href="'/rule/detail_rule/' + r.result.id" target="_blank">[[ r.result.title ]]</a>
          <input v-else-if="step === 'list' && r.askTitle && !problem(r)" v-model="r.title" type="text" class="form-control pr-title-in" :class="{ 'is-todo': !r.title.trim() }" placeholder="This rule has no name: give it a title">
          <span v-else class="pr-title">[[ nameOf(r) ]]</span>
          <button type="button" class="pr-see" :aria-expanded="r.open" @click="r.open = !r.open">[[ r.open ? 'Hide' : 'Show' ]] the rule</button>
        </div>
        <p v-if="kept(r)" class="pr-why">Kept in <a href="/rule/bad_rules_summary" target="_blank">Invalid rules</a>, to be corrected later.</p>
        <p v-else-if="problem(r) === 'exists' && !r.result" class="pr-why">Already in Rulezet: <a :href="'/rule/detail_rule/' + r.existing.id" target="_blank">[[ r.existing.title ]]</a>[[ r.existing.mine ? ' (yours)' : '' ]]</p>
        <p v-else-if="problem(r) === 'twice'" class="pr-why">The same as rule [[ r.same_as + 1 ]] of your paste: added once.</p>
        <p v-else-if="r.result && r.result.status !== 'created'" class="pr-why">[[ r.result.message ]] <a v-if="r.result.id" :href="'/rule/detail_rule/' + r.result.id" target="_blank">Open it</a></p>
        <p v-else-if="problem(r) === 'error'" class="pr-why pr-why--mono">[[ r.errors[0] || 'The validator refuses it.' ]]</p>
        <p v-else-if="step === 'list' && r.same_title && r.same_title.length" class="pr-why">Another rule has this title: <a :href="'/rule/detail_rule/' + r.same_title[0].id" target="_blank">see it</a>. You can still add yours.</p>
        <p v-if="r.uses.length" class="pr-uses"><i class="fas fa-link"></i>Uses
          <template v-for="(u, k) in r.uses" :key="k"><template v-if="k">, </template><a v-if="u.rule" :href="'/rule/detail_rule/' + u.rule.id" target="_blank">[[ u.name ]]</a><b v-else>[[ u.name ]]</b> <span :class="{ 'is-missing': u.missing }">([[ useText(u) ]])</span></template></p>
        <button v-if="toFix(r)" type="button" class="v2-actions__btn pr-fix" @click="fix(r)"><i class="fas fa-pen-to-square"></i>[[ hasEditor(r) ? 'Fix in the ' + EDITOR[r.format] : 'Fix this rule' ]]</button>
        <code-viewer v-if="r.open" class="pr-code" :code="r.content" :language="r.format || 'text'" :show-header="false" max-height="260px"></code-viewer>
      </div>
    </li>
  </ul>
  <p v-if="step === 'list' && paste.ignored && paste.ignored.length" class="pr-note">[[ paste.ignored.length ]] other part[[ paste.ignored.length > 1 ? 's' : '' ]] of the text [[ paste.ignored.length > 1 ? 'look' : 'looks' ]] like no rule and [[ paste.ignored.length > 1 ? 'are' : 'is' ]] left out: “[[ paste.ignored[0].slice(0, 60) ]][[ paste.ignored[0].length > 60 ? '…' : '' ]]”.</p>

  <template v-if="step !== 'adding'" #foot>
    <button type="button" class="cr-btn" @click="close">[[ step === 'done' ? 'Close' : 'Cancel' ]]</button>
    <button v-if="fixAll" type="button" class="cr-btn" :class="{ 'cr-btn--main pr-main': step === 'done' || !addable.length }" @click="fix(left[0])">[[ fixAll ]]</button>
    <a v-if="step === 'done' && created.length" class="cr-btn" :class="{ 'cr-btn--main pr-main': !fixAll }" href="/rule/owner_rules">See my rules</a>
    <button v-if="step === 'list' && addable.length" type="button" class="cr-btn cr-btn--main pr-main" :disabled="!ready" @click="add">[[ !chosen.length ? 'Add the rules' : chosen.length === addable.length && broken.length ? 'Add the ' + n(chosen.length, 'valid rule') : 'Add ' + n(chosen.length) ]]</button>
  </template>
</v2-window>`,
};
