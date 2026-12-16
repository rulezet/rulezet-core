/**
 * Rulezet v2 — the form of one Configuration setting (js/v2/admin/configPage.js), built from its JSON value.
 * A node edits holder[k] in place (the page works on a copy and compares it with the saved value).
 *   true / false            → a switch
 *   number                  → a number field (a duration in seconds shows "= 30 min")
 *   text                    → a field; a colour, an icon (fa-…), an address get their own look; long text → a box
 *   list of words           → chips you add / remove; list of long texts → one box per item
 *   list of objects         → one folded row per item (its fields inside), add / remove / reorder
 *   list of lists           → one row of fields per item
 *   object                  → its fields (fixed names); a "map" (free names: hosts, formats, models…) → one row per entry
 * Optional hints in the setting's JSON file, by path ("" the value, "*" any item / entry, "kinds.*.color"):
 *   "form": { "<path>": { "label", "help", "widget": text|textarea|color|icon|url|select|chips|code,
 *                          "options": [...], "map": true|false, "key_label", "labels": [...], "icons": true } }
 *   (icons: a list of Font Awesome names shown with their icon)
 */
const { computed, ref } = Vue

const COLOR = /^#([0-9a-f]{3}|[0-9a-f]{6}|[0-9a-f]{8})$/i
const ICON = /^(fa-|fa[srbl]? fa-|fa-(solid|regular|brands) )/
const URL_RE = /^https?:\/\//
const LONG_KEYS = /(^|_)(text|description|overview|context|help|why|body|template|example|message|intro|summary|prompt|content)s?$/i
const TITLE_KEYS = ['label', 'title', 'name', 'key', 'group', 'page', 'format', 'id', 'text']

export const kindOf = v => v === null || v === undefined ? 'null' : Array.isArray(v) ? 'array' : typeof v
export const pretty = k => {
    const s = String(k).replace(/[_\-.]+/g, ' ').replace(/([a-z])([A-Z])/g, '$1 $2').trim()
    return s ? s.charAt(0).toUpperCase() + s.slice(1) : String(k)
}
export function duration(sec) {
    sec = Number(sec) || 0
    if (!sec) return 'off'
    if (sec >= 86400 && sec % 86400 === 0) return sec / 86400 + ' d'
    if (sec >= 3600 && sec % 3600 === 0) return sec / 3600 + ' h'
    if (sec >= 60 && sec % 60 === 0) return sec / 60 + ' min'
    return sec + ' s'
}
// an empty copy of a value's shape: what "Add" puts in
export function blank(v) {
    switch (kindOf(v)) {
        case 'string': return COLOR.test(v) ? '#64748b' : ''
        case 'number': return 0
        case 'boolean': return false
        case 'array': return []
        case 'object': return Object.fromEntries(Object.keys(v).map(k => [k, blank(v[k])]))
        default: return null
    }
}
const isScalar = v => ['string', 'number', 'boolean', 'null'].includes(kindOf(v))
// a short list of values of fixed length (["Blue", "#4d94ff", "#0a58ca"], [10.0, 50.0]): fields side by side, when
// every entry beside it has the same length or the values are of different kinds (a word list never is)
function isRow(holder, k) {
    const arr = holder[k]
    if (!Array.isArray(arr) || !arr.length || arr.length > 4 || !arr.every(isScalar)) return false
    const kinds = new Set(arr.map(x => COLOR.test(String(x)) ? 'color' : kindOf(x)))
    if (kinds.size > 1) return true
    if (kindOf(arr[0]) === 'number') {
        const sib = Array.isArray(holder) ? holder : Object.values(holder)
        return sib.length > 1 && sib.every(x => Array.isArray(x) && x.length === arr.length)
    }
    return false
}
const longText = (v, key) => typeof v === 'string' && (v.includes('\n') || v.length > 90 || LONG_KEYS.test(String(key || '')))

// the hint for a path from the setting's "form" block ('*' matches one step)
// (inside the editor a path's steps are joined by SEP, so a name with dots — "rule.create" — stays one step)
const SEP = '\u001f'
export function hintFor(form, path) {
    if (!form) return {}
    const parts = path ? path.split(SEP) : []
    if (form[parts.join('.')]) return form[parts.join('.')]
    for (const pattern of Object.keys(form)) {
        const p = pattern ? pattern.split('.') : []
        if (p.length === parts.length && p.every((x, i) => x === '*' || x === parts[i])) return form[pattern]
    }
    return {}
}
const join = (path, k) => path ? path + SEP + k : String(k)

// an object with free names (an entry can be added): hint first, else a guess — many entries of the same kind of
// object / list, or names that are clearly data (hosts, "a:b" prefixes, models…), never code names like "max_chars"
export function isMap(obj, hint) {
    if (hint && typeof hint.map === 'boolean') return hint.map
    const keys = Object.keys(obj), vals = Object.values(obj)
    if (keys.length < 2) return false
    const kinds = new Set(vals.map(kindOf))
    if (kinds.size !== 1) return false
    const kind = [...kinds][0]
    if ((kind === 'object' || kind === 'array') && keys.length >= 3) {
        if (kind === 'object') {   // same fields in each entry
            const f = JSON.stringify(Object.keys(vals[0]).sort())
            return vals.filter(v => JSON.stringify(Object.keys(v).sort()) === f).length >= vals.length * 0.6
        }
        return true
    }
    return keys.some(k => /[.:\/ ]|^\d+$/.test(k) || /^[a-z0-9-]+\.[a-z]{2,}$/i.test(k))
}

export function titleOf(item, fallback) {
    if (kindOf(item) === 'object') {
        for (const k of TITLE_KEYS) if (typeof item[k] === 'string' && item[k].trim()) return item[k].length > 70 ? item[k].slice(0, 70) + '…' : item[k]
        const s = Object.values(item).find(v => typeof v === 'string' && v.trim())
        if (s) return s.length > 70 ? s.slice(0, 70) + '…' : s
    }
    if (Array.isArray(item)) { const s = item.find(v => typeof v === 'string'); if (s) return s }
    if (isScalar(item) && item !== null) return String(item)
    return fallback
}

const VeNode = {
    name: 'VeNode',
    delimiters: ['[[', ']]'],
    props: {
        holder: { type: [Object, Array], required: true },
        k: { type: [String, Number], required: true },
        path: { type: String, default: '' },
        form: { type: Object, default: () => ({}) },
        shape: { default: undefined },          // the file's value at this place (type of an empty list, new items)
        settingKey: { type: String, default: '' },
        depth: { type: Number, default: 0 },
    },
    setup(props) {
        const v = computed(() => props.holder[props.k])
        const hint = computed(() => hintFor(props.form, props.path))
        const kind = computed(() => {
            const h = hint.value.widget
            if (h) return h
            const val = v.value, sh = props.shape
            const ref_ = val === null || val === undefined ? sh : val
            const kd = kindOf(ref_)
            if (kd === 'boolean') return 'switch'
            if (kd === 'number') return 'number'
            if (kd === 'string' || kd === 'null') {
                const s = typeof val === 'string' ? val : (typeof sh === 'string' ? sh : '')
                if (COLOR.test(s) || /(^|_)(color|colour|bg|border|dark_color)$/i.test(String(props.k)) && (s === '' || COLOR.test(s))) return 'color'
                if (ICON.test(s) || (/(^|_)icon$/i.test(String(props.k)) && !s.includes('.'))) return 'icon'
                if (longText(s, props.k)) return 'textarea'
                if (URL_RE.test(s)) return 'url'
                return 'text'
            }
            if (kd === 'array') {
                const arr = (val && val.length ? val : (sh || []))
                if (!arr.length) return 'chips'
                if (arr.every(isScalar)) {
                    if (arr.some(x => longText(x))) return 'texts'
                    if (isRow(props.holder, props.k)) return 'row'
                    return 'chips'
                }
                if (arr.every(Array.isArray)) return 'tuples'
                return 'items'
            }
            if (kd === 'object') return isMap(ref_, hint.value) ? 'map' : 'record'
            return 'text'
        })
        const set = x => { props.holder[props.k] = x }
        const label = computed(() => hint.value.label || pretty(props.k))

        // ── chips ──
        const chip = ref('')
        function addChip() {
            const t = chip.value.trim(); if (!t) return
            const arr = v.value || (props.holder[props.k] = [])
            const num = arr.length ? typeof arr[0] === 'number' : typeof (props.shape || [])[0] === 'number'
            const val = num && !isNaN(Number(t)) ? Number(t) : t
            if (!arr.includes(val)) arr.push(val)
            chip.value = ''
        }
        // ── lists ──
        const open = ref(new Set())
        const toggle = i => { const s = new Set(open.value); s.has(i) ? s.delete(i) : s.add(i); open.value = s }
        const sample = () => {
            const arr = v.value || []
            return arr.length ? arr[0] : (props.shape || [])[0]
        }
        function addItem() {
            const arr = v.value || (props.holder[props.k] = [])
            const s = sample()
            arr.push(s === undefined ? '' : blank(s))
            if (!isScalar(s)) { const o = new Set(open.value); o.add(arr.length - 1); open.value = o }
        }
        const removeAt = i => { v.value.splice(i, 1); open.value = new Set() }
        function move(i, d) {
            const arr = v.value, j = i + d
            if (j < 0 || j >= arr.length) return
            const [x] = arr.splice(i, 1); arr.splice(j, 0, x); open.value = new Set([j])
        }
        // ── maps ──
        const newKey = ref(''), keyError = ref('')
        const known = computed(() => new Set(Object.keys((props.shape && kindOf(props.shape) === 'object') ? props.shape : {})))
        function addEntry() {
            const k = newKey.value.trim()
            keyError.value = !k ? 'Give it a name.' : (k in v.value ? 'This name is already there.' : '')
            if (keyError.value) return
            const vals = Object.values(v.value), sh = vals.length ? vals[0] : Object.values(props.shape || {})[0]
            v.value[k] = sh === undefined ? '' : blank(sh)
            newKey.value = ''
            if (!isScalar(sh)) { const o = new Set(open.value); o.add(k); open.value = o }
        }
        const removeKey = k => { delete v.value[k] }
        const childShape = k => {
            const sh = props.shape
            if (sh === null || sh === undefined) return undefined
            if (Array.isArray(sh)) return sh[k] !== undefined ? sh[k] : sh[0]
            if (kindOf(sh) === 'object') return sh[k] !== undefined ? sh[k] : Object.values(sh)[0]
            return undefined
        }
        const complex = (x, h, k) => !isScalar(x) && !(h && isRow(h, k))
        const iconClass = s => !s ? 'fa-solid fa-question' : /^fa[srbl]? |^fa-(solid|regular|brands) /.test(s) ? s : (s.startsWith('fa-') ? 'fa-solid ' + s : 'fa-solid fa-' + s)
        const isSeconds = computed(() => /seconds?$/i.test(String(props.k)) || (/seconds?$/i.test(props.settingKey) && props.path === ''))
        const tupleLabels = computed(() => hint.value.labels || [])
        const itemHint = computed(() => hintFor(props.form, join(props.path, '*')))
        const entryKeys = computed(() => kindOf(v.value) === 'object' ? Object.keys(v.value) : [])

        return { v, hint, kind, set, label, chip, addChip, open, toggle, addItem, removeAt, move, newKey, keyError, known,
                 addEntry, removeKey, childShape, complex, titleOf, pretty, duration, iconClass, isSeconds, tupleLabels,
                 itemHint, join, entryKeys, kindOf }
    },
    template: `
<!-- scalars -->
<label v-if="kind === 'switch'" class="ve-switch"><input type="checkbox" :checked="!!v" @change="set($event.target.checked)"><span>[[ v ? 'On' : 'Off' ]]</span></label>
<span v-else-if="kind === 'number'" class="ve-num"><input type="number" class="ve-input" :value="v" step="any" @input="set($event.target.value === '' ? 0 : Number($event.target.value))">
    <small v-if="isSeconds" class="ve-aside">= [[ duration(v) ]]</small></span>
<span v-else-if="kind === 'color'" class="ve-color"><input type="color" :value="v && v.length === 7 ? v : '#64748b'" @input="set($event.target.value)" :aria-label="label">
    <input type="text" class="ve-input ve-mono" :value="v === null ? '' : v" placeholder="#rrggbb" @input="set($event.target.value || null)"></span>
<span v-else-if="kind === 'icon'" class="ve-icon"><span class="ve-icon-prev"><i :class="iconClass(v)"></i></span>
    <input type="text" class="ve-input ve-mono" :value="v === null ? '' : v" placeholder="fa-solid fa-…" @input="set($event.target.value)"></span>
<select v-else-if="kind === 'select'" class="ve-input" :value="v" @change="set($event.target.value)"><option v-for="o in hint.options" :key="o" :value="o">[[ o ]]</option></select>
<textarea v-else-if="kind === 'textarea' || kind === 'code'" class="ve-input ve-area" :class="{ 've-mono': kind === 'code' }" :value="v === null ? '' : v" rows="3" @input="set($event.target.value)"></textarea>
<span v-else-if="kind === 'url'" class="ve-url"><input type="url" class="ve-input" :value="v === null ? '' : v" @input="set($event.target.value)">
    <a v-if="v" :href="v" target="_blank" rel="noopener" class="ve-btn-ico" title="Open"><i class="fa-solid fa-arrow-up-right-from-square"></i></a></span>
<input v-else-if="kind === 'text'" type="text" class="ve-input" :value="v === null ? '' : v" :placeholder="v === null ? 'empty' : ''" @input="set($event.target.value === '' && v === null ? null : $event.target.value)">

<!-- a list of words -->
<div v-else-if="kind === 'chips'" class="ve-chips">
    <span v-for="(c, i) in (v || [])" :key="i + ':' + c" class="ve-chip"><i v-if="hint.icons" :class="iconClass(String(c))" class="ve-chip-ico"></i>[[ c ]]<button type="button" :aria-label="'Remove ' + c" @click="removeAt(i)"><i class="fa-solid fa-xmark"></i></button></span>
    <input v-model="chip" type="text" class="ve-chip-in" placeholder="Add…" @keydown.enter.prevent="addChip" @blur="addChip" :aria-label="'Add to ' + label">
</div>

<!-- a short list of values side by side -->
<div v-else-if="kind === 'row'" class="ve-row">
    <div v-for="(cell, j) in v" :key="j" class="ve-row-cell"><small v-if="tupleLabels[j]">[[ tupleLabels[j] ]]</small>
        <ve-node :holder="v" :k="j" :path="join(path, j)" :form="form" :shape="shape ? shape[j] : undefined" :setting-key="settingKey" :depth="depth + 1"></ve-node></div>
</div>

<!-- a list of long texts -->
<div v-else-if="kind === 'texts'" class="ve-list">
    <div v-for="(t, i) in v" :key="i" class="ve-text-row">
        <textarea class="ve-input ve-area ve-mono" :value="t" rows="3" @input="v[i] = $event.target.value"></textarea>
        <button type="button" class="ve-btn-ico is-del" title="Remove" @click="removeAt(i)"><i class="fa-solid fa-trash"></i></button>
    </div>
    <button type="button" class="ve-add" @click="addItem"><i class="fa-solid fa-plus"></i>Add</button>
</div>

<!-- a list of lists (each one a row of fields) -->
<div v-else-if="kind === 'tuples'" class="ve-list">
    <div v-for="(row, i) in v" :key="i" class="ve-tuple">
        <div v-for="(cell, j) in row" :key="j" class="ve-tuple-cell"><small v-if="tupleLabels[j]">[[ tupleLabels[j] ]]</small>
            <ve-node :holder="row" :k="j" :path="join(join(path, '*'), j)" :form="form" :shape="childShape(i) ? childShape(i)[j] : undefined" :setting-key="settingKey" :depth="depth + 1"></ve-node></div>
        <button type="button" class="ve-btn-ico is-del" title="Remove" @click="removeAt(i)"><i class="fa-solid fa-trash"></i></button>
    </div>
    <button type="button" class="ve-add" @click="addItem"><i class="fa-solid fa-plus"></i>Add a row</button>
</div>

<!-- a list of objects: folded rows -->
<div v-else-if="kind === 'items'" class="ve-list">
    <div v-for="(item, i) in v" :key="i" class="ve-item" :class="{ 'is-open': open.has(i) }">
        <div class="ve-item-head">
            <button type="button" class="ve-item-title" :aria-expanded="open.has(i)" @click="toggle(i)"><i class="fa-solid fa-chevron-right ve-fold"></i>
                <span v-if="item && item.icon && typeof item.icon === 'string'" class="ve-item-ico" :style="{ color: item.color || '' }"><i :class="iconClass(item.icon)"></i></span>
                <span v-else-if="item && typeof item.color === 'string' && item.color.startsWith('#')" class="ve-dot" :style="{ background: item.color }"></span>
                <b>[[ titleOf(item, 'Item ' + (i + 1)) ]]</b></button>
            <span class="ve-item-tools">
                <button type="button" class="ve-btn-ico" title="Up" :disabled="i === 0" @click="move(i, -1)"><i class="fa-solid fa-arrow-up"></i></button>
                <button type="button" class="ve-btn-ico" title="Down" :disabled="i === v.length - 1" @click="move(i, 1)"><i class="fa-solid fa-arrow-down"></i></button>
                <button type="button" class="ve-btn-ico is-del" title="Remove" @click="removeAt(i)"><i class="fa-solid fa-trash"></i></button></span>
        </div>
        <div v-if="open.has(i)" class="ve-item-body">
            <ve-node :holder="v" :k="i" :path="join(path, '*')" :form="form" :shape="childShape(i)" :setting-key="settingKey" :depth="depth + 1"></ve-node></div>
    </div>
    <button type="button" class="ve-add" @click="addItem"><i class="fa-solid fa-plus"></i>Add</button>
</div>

<!-- an object with free names: one row per entry -->
<div v-else-if="kind === 'map'" class="ve-list">
    <template v-for="key in entryKeys" :key="key">
        <div v-if="!complex(v[key], v, key)" class="ve-entry">
            <code class="ve-key">[[ key ]]</code>
            <div class="ve-entry-val"><ve-node :holder="v" :k="key" :path="join(path, '*')" :form="form" :shape="childShape(key)" :setting-key="settingKey" :depth="depth + 1"></ve-node></div>
            <button type="button" class="ve-btn-ico is-del" title="Remove" @click="removeKey(key)"><i class="fa-solid fa-trash"></i></button>
        </div>
        <div v-else class="ve-item" :class="{ 'is-open': open.has(key) }">
            <div class="ve-item-head">
                <button type="button" class="ve-item-title" :aria-expanded="open.has(key)" @click="toggle(key)"><i class="fa-solid fa-chevron-right ve-fold"></i>
                    <span v-if="v[key] && typeof v[key].icon === 'string' && v[key].icon" class="ve-item-ico" :style="{ color: v[key].color || '' }"><i :class="iconClass(v[key].icon)"></i></span>
                    <span v-else-if="v[key] && typeof v[key].color === 'string' && v[key].color.startsWith('#')" class="ve-dot" :style="{ background: v[key].color }"></span>
                    <code class="ve-key">[[ key ]]</code><span class="ve-item-sub">[[ titleOf(v[key], '') === key ? '' : titleOf(v[key], '') ]]</span></button>
                <span class="ve-item-tools"><button type="button" class="ve-btn-ico is-del" title="Remove" @click="removeKey(key)"><i class="fa-solid fa-trash"></i></button></span>
            </div>
            <div v-if="open.has(key)" class="ve-item-body">
                <ve-node :holder="v" :k="key" :path="join(path, '*')" :form="form" :shape="childShape(key)" :setting-key="settingKey" :depth="depth + 1"></ve-node></div>
        </div>
    </template>
    <form class="ve-new" @submit.prevent="addEntry">
        <input v-model="newKey" type="text" class="ve-input ve-mono" :placeholder="hint.key_label ? 'New ' + hint.key_label.toLowerCase() + '…' : 'New name…'" aria-label="Name of the new entry">
        <button type="submit" class="ve-add"><i class="fa-solid fa-plus"></i>Add</button>
        <small v-if="keyError" class="ve-err">[[ keyError ]]</small>
    </form>
</div>

<!-- an object with fixed names: its fields -->
<div v-else-if="kind === 'record'" class="ve-record" :class="{ 'is-nested': depth > 0 }">
    <template v-for="key in entryKeys" :key="key">
        <div class="ve-field" :class="{ 'is-wide': complex(v[key], v, key) || longText(v[key], key) }">
            <span class="ve-label">[[ hintFor(form, join(path, key)).label || pretty(key) ]]
                <small v-if="hintFor(form, join(path, key)).help" class="ve-help">[[ hintFor(form, join(path, key)).help ]]</small></span>
            <ve-node :holder="v" :k="key" :path="join(path, key)" :form="form" :shape="childShape(key)" :setting-key="settingKey" :depth="depth + 1"></ve-node>
        </div>
    </template>
</div>
`,
}
// helpers used in the template that are not in setup's return
VeNode.methods = { hintFor, longText }

export default VeNode
