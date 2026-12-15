/**
 * classification-picker.js — the platforms or malware of one rule, set by hand on the create /
 * edit form (otherwise read automatically from the rule).
 *
 *   <classification-picker name="platforms_state" :initial='{"mode":"auto","values":[…]}'
 *       options-url="/rule/get_rules_platforms_usage" label="Platforms" icon="fa-desktop"
 *       placeholder="Windows, Linux:auditd…"></classification-picker>
 *
 * Writes a hidden input `name` = {"mode": "auto" | "manual", "values": [...]}: manual keeps the
 * values and locks the field (the detection, on save and in the bulk jobs, leaves it alone);
 * "Back to automatic" unlocks it (rule_metadata_core.apply_hand_fields). Suggestions = what other
 * rules already have ("Name" and "Name:Detail"), fetched once per page and only when editing;
 * anything else typed is added as a new value.
 */
const { ref, computed, watch } = Vue
import RuleFilterBrowser from '/static/js/rule/ruleFilterBrowser.js'

const optionsCache = {}       // one fetch per options URL for the whole page
function loadOptions(url) {
    if (!optionsCache[url]) {
        optionsCache[url] = fetch(url).then(r => r.ok ? r.json() : []).then(items => {
            const out = []
            for (const it of items || []) {
                const look = { icon: it.icon || null, color: it.color || null }
                out.push({ value: it.name, count: it.count, ...look })
                for (const d of it.details || []) out.push({ value: d.name, count: d.count, ...look })
            }
            return out
        }).catch(() => [])
    }
    return optionsCache[url]
}

export default {
    name: 'ClassificationPicker',
    components: { 'rule-filter-browser': RuleFilterBrowser },
    delimiters: ['[[', ']]'],
    props: {
        name:        { type: String, required: true },
        initial:     { type: [Object, String], default: () => ({ mode: 'auto', values: [] }) },
        optionsUrl:  { type: String, required: true },
        label:       { type: String, required: true },
        icon:        { type: String, default: 'fa-tag' },
        placeholder: { type: String, default: '' },
        isNew:       { type: Boolean, default: false },   // create page: nothing detected yet
        detected:    { type: Array, default: () => [] },     // create page: what is read in the rule, shown until set by hand
        inline:      { type: Boolean, default: false },   // v2: one chip field like tags — adding a value sets it by hand
        help:        { type: String, default: '' },      // inline: a "?" beside the label saying what goes there
    },
    emits: ['change'],            // { mode, values } — on every change
    setup(props, { emit }) {
        let start = props.initial
        if (typeof start === 'string') { try { start = JSON.parse(start || '{}') } catch (e) { start = {} } }
        const mode = ref(start && start.mode === 'manual' ? 'manual' : 'auto')
        const values = ref(Array.isArray(start && start.values) ? [...start.values] : [])
        let autoValues = [...values.value]             // what the rule had when the page opened, or what is read in it
        watch(() => props.detected, v => {
            if (!props.isNew) return
            autoValues = [...(v || [])]
            if (mode.value === 'auto') values.value = [...autoValues]
        }, { immediate: true })
        const typed = ref(''), options = ref([]), focused = ref(false)

        async function editByHand() {
            mode.value = 'manual'
            options.value = await loadOptions(props.optionsUrl)
        }
        if (mode.value === 'manual') editByHand()
        function backToAuto() { mode.value = 'auto'; values.value = [...autoValues] }

        function add(v) {
            v = (v || '').replace(/\|/g, ' ').trim()
            if (!v) return
            // v2 (inline): only a known platform / malware is chosen, never a new one
            if (props.inline) {
                const known = options.value.find(o => o.value.toLowerCase() === v.toLowerCase())
                if (!known) { typed.value = ''; return }
                v = known.value
            }
            const [name, ...rest] = v.split(':')
            const detail = rest.join(':').trim()
            const clean = detail ? `${name.trim()}:${detail}` : name.trim()
            if (!clean || values.value.includes(clean)) { typed.value = ''; return }
            values.value.push(clean)
            typed.value = ''
            if (props.inline) mode.value = 'manual'
        }
        function remove(v) {
            values.value = values.value.filter(x => x !== v)
            // a detected value taken out: set by hand, or the detection would put it back on save
            if (props.inline && props.isNew) mode.value = (autoValues.length || values.value.length) ? 'manual' : 'auto'
        }
        async function onFocusInline() {
            focused.value = true
            if (!options.value.length) options.value = await loadOptions(props.optionsUrl)
        }
        function onKey(e) {
            if (e.key === 'Enter' || e.key === ',') { e.preventDefault(); add(props.inline && suggestions.value.length ? suggestions.value[0].value : typed.value) }
            else if (e.key === 'Backspace' && !typed.value && values.value.length) remove(values.value[values.value.length - 1])
        }
        const suggestions = computed(() => {
            const q = typed.value.trim().toLowerCase()
            return options.value.filter(o => !values.value.includes(o.value)
                && (!q || o.value.toLowerCase().includes(q))).slice(0, 8)
        })
        const isNewValue = computed(() => {
            const q = typed.value.trim().toLowerCase()
            return !props.inline && q && !options.value.some(o => o.value.toLowerCase() === q)
        })
        function onBlur() { setTimeout(() => { focused.value = false }, 150) }
        const state = computed(() => JSON.stringify(mode.value === 'manual'
            ? { mode: 'manual', values: values.value } : { mode: 'auto', values: [] }))

        watch([mode, values], () => emit('change', { mode: mode.value, values: [...values.value] }), { deep: true })
        const hasDetected = computed(() => props.isNew && props.detected.length > 0)
        // a value's logo and colour (Windows:Sysmon takes Windows's), once the list is there
        if (props.inline) loadOptions(props.optionsUrl).then(o => { if (!options.value.length) options.value = o })
        function look(v) {
            const o = options.value.find(x => x.value === v) || options.value.find(x => x.value === String(v).split(':')[0])
            return { icon: (o && o.icon) || props.icon, color: (o && o.color) || '#1d4ed8' }
        }

        // the browser (rule/ruleFilterBrowser.js): only the values Rulezet knows, nothing new
        const browseKey = /malware/.test(props.optionsUrl) ? 'malware' : 'platforms'
        const browseKinds = [{ key: browseKey, group: '', label: props.label, icon: 'fa-solid ' + props.icon, type: 'list' }]
        const browseValue = computed(() => ({ [browseKey]: [...values.value] }))
        const box = ref(null), browser = ref(null)
        function browse() { browser.value.open(box.value, browseKey) }
        function onBrowse(v) {
            const next = (v && v[browseKey]) || []
            if (JSON.stringify(next) === JSON.stringify(values.value)) return
            values.value = [...next]
            mode.value = 'manual'
        }
        function clearAll() { values.value = []; mode.value = autoValues.length ? 'manual' : 'auto' }
        return { clearAll, browse, onBrowse, browseKey, browseKinds, browseValue, box, browser, look, hasDetected, mode, values, typed, focused, suggestions, isNewValue, state, editByHand, backToAuto, add, remove, onKey, onBlur, onFocusInline }
    },
    template: `
<div class="clp" :class="{ 'clp--manual': mode === 'manual', 'clp--inline': inline }">
  <input type="hidden" :name="name" :value="state">
  <template v-if="inline">
    <label class="form-label-styled">[[ label ]]<span v-if="help" class="cr-help" tabindex="0" role="img" :aria-label="'Help: ' + help" :title="help">?</span>
      <span v-if="mode === 'auto' && hasDetected" class="opt-badge">read in the rule</span>
      <span v-if="mode === 'manual' && (!isNew || hasDetected)" class="opt-badge">set by hand</span>
      <button v-if="mode === 'manual' && (!isNew || hasDetected)" type="button" class="clp__back" @click="backToAuto">back to automatic</button></label>
    <!-- the box: what is chosen; a click opens the column browser of the rules list filters (its groups, then details) -->
    <div ref="box" class="v2cf clp__box2" role="button" tabindex="0" :aria-label="'Choose: ' + label" @click="browse" @keydown.enter.prevent="browse" @keydown.space.prevent="browse">
      <i class="fa-solid v2cf-icon" :class="icon"></i>
      <span v-for="v in values" :key="v" class="v2chip" :style="{ '--chip': look(v).color }" @click.stop>
        <i class="v2chip-ico" :class="look(v).icon" :style="{ color: look(v).color }"></i>[[ v.replace(':', ' · ') ]]<button type="button" class="v2chip-x" @click.stop="remove(v)" :aria-label="'Remove ' + v">×</button>
      </span>
      <span class="clp__ph">[[ values.length ? 'Add…' : 'Choose: ' + placeholder ]]</span>
      <button v-if="values.length" type="button" class="v2cf-clear" title="Remove them all" @click.stop="clearAll">Clear</button>
      <i class="fas fa-chevron-down v2cf-caret"></i>
    </div>
    <rule-filter-browser ref="browser" :kinds="browseKinds" :model-value="browseValue" :only="browseKey" @apply="onBrowse"></rule-filter-browser>
  </template>
  <template v-else>
  <div class="clp__head">
    <i class="fa-solid" :class="icon"></i>
    <span class="clp__label">[[ label ]]</span>
    <span class="clp__mode" :class="mode === 'manual' ? 'clp__mode--manual' : ''">
      <i class="fa-solid" :class="mode === 'manual' ? 'fa-lock' : 'fa-wand-magic-sparkles'"></i>
      [[ mode === 'manual' ? 'Set by hand' : 'Automatic' ]]
    </span>
    <button v-if="mode === 'auto'" type="button" class="clp__btn ms-auto" @click="editByHand">
      <i class="fa-solid fa-pen me-1"></i>Edit by hand
    </button>
    <button v-else type="button" class="clp__btn ms-auto" @click="backToAuto">
      <i class="fa-solid fa-rotate-left me-1"></i>Back to automatic
    </button>
  </div>

  <div v-if="mode === 'auto'" class="clp__auto">
    <template v-if="values.length">
      <span v-for="v in values" :key="v" class="clp__chip">[[ v ]]</span>
    </template>
    <span v-else class="clp__hint">[[ isNew ? 'Read from the rule when it is saved.' : 'Nothing found in the rule.' ]]</span>
  </div>

  <template v-else>
    <div class="clp__box" @click="$refs.input.focus()">
      <span v-for="v in values" :key="v" class="clp__chip clp__chip--edit">
        [[ v ]]<button type="button" @click.stop="remove(v)" :aria-label="'Remove ' + v"><i class="fa-solid fa-xmark"></i></button>
      </span>
      <input ref="input" v-model="typed" class="clp__input" :placeholder="values.length ? '' : placeholder"
             @keydown="onKey" @focus="focused = true" @blur="onBlur">
    </div>
    <div v-if="focused && (suggestions.length || isNewValue)" class="clp__menu">
      <button v-if="isNewValue" type="button" class="clp__opt" @mousedown.prevent="add(typed)">
        <i class="fa-solid fa-plus me-2"></i>Add "[[ typed.trim() ]]" <span class="clp__new">new</span>
      </button>
      <button v-for="o in suggestions" :key="o.value" type="button" class="clp__opt" @mousedown.prevent="add(o.value)">
        [[ o.value ]] <span class="clp__count">[[ o.count ]] rule[[ o.count === 1 ? '' : 's' ]]</span>
      </button>
    </div>
    <div class="clp__hint mt-1">Name, or Name:Detail (e.g. Windows:Sysmon). Kept as you set them: the automatic detection no longer changes them on this rule.</div>
  </template>
  </template>
</div>`,
}
