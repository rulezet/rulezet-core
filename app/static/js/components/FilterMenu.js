/**
 * FilterMenu.js — GitHub-style "Author ▾" filter dropdown: a button, a popup with an optional search,
 * the options (with counts) and "Clear filter". Used by the activity log table (log-table.js) and
 * the edit proposals table (rule/proposal/ProposalHistoryTable.js).
 *
 * Props: label, title, options [{value,label,count?,icon?,user_id?,avatar?}] (static) or
 *        load(q, offset) => { items, has_more } (server, fetched when the menu opens),
 *        modelValue (v-model, '' = not set), searchable, placeholder, align ('end' | 'start'),
 *        noSearch (a short server list: no search box), skeleton (grey lines while loading).
 *        An option's icon may carry its own style class (fab fa-github); without one it is a solid (fas) icon.
 * Slot  #before="{ pick }" — extra options above the list.
 * Classes lt-menu-* : styled by css/admin/logs.css on the log pages, css/components/filter-menu.css elsewhere.
 */
const { ref, computed, onMounted, onBeforeUnmount } = Vue
import UserChip from '/static/js/components/UserChip.js'

const FilterMenu = {
    name: 'LtFilterMenu',
    components: { 'user-chip': UserChip },
    props: {
        label:       { type: String, required: true },
        title:       { type: String, default: '' },
        options:     { type: Array,  default: null },   // [{value,label,count?,icon?}]
        load:        { type: Function, default: null }, // async (q, offset) => { items, has_more }
        modelValue:  { type: String, default: '' },
        searchable:  { type: Boolean, default: false },
        placeholder: { type: String, default: 'Filter…' },
        align:       { type: String, default: 'end' },
        noSearch:    { type: Boolean, default: false },  // a server list (load) short enough to need no search box
        skeleton:    { type: Boolean, default: false },  // grey lines instead of the spinner while the list loads
    },
    emits: ['update:modelValue', 'picked'],  // picked: the whole option chosen (its label, for a chip of the active filters)
    setup(props, { emit }) {
        const open = ref(false), q = ref(''), loading = ref(false), remote = ref([]), hasMore = ref(false)
        const root = ref(null), input = ref(null)
        let timer = null, seq = 0

        async function fetchRemote(more = false) {
            if (!props.load) return
            const my = ++seq
            loading.value = true
            try {
                const r = await props.load(q.value, more ? remote.value.length : 0)
                if (my !== seq) return
                remote.value = more ? [...remote.value, ...r.items] : r.items
                hasMore.value = r.has_more
            } finally { if (my === seq) loading.value = false }
        }
        function loadMore() { fetchRemote(true) }
        const shown = computed(() => {
            if (props.load) return remote.value
            const t = q.value.toLowerCase()
            return (props.options || []).filter(o => !t || o.label.toLowerCase().includes(t))
        })
        function toggle() {
            open.value = !open.value
            if (open.value) {
                q.value = ''
                fetchRemote()
                setTimeout(() => input.value?.focus(), 0)
            }
        }
        function onInput() { clearTimeout(timer); timer = setTimeout(fetchRemote, 250) }
        function pick(v) {
            const off = props.modelValue === v
            if (!off) emit('picked', shown.value.find(o => String(o.value) === v) || { value: v, label: v })
            emit('update:modelValue', off ? '' : v); open.value = false
        }
        function onDoc(e) { if (open.value && root.value && !root.value.contains(e.target)) open.value = false }
        function onKey(e) { if (e.key === 'Escape') open.value = false }
        onMounted(() => { document.addEventListener('mousedown', onDoc); document.addEventListener('keydown', onKey) })
        onBeforeUnmount(() => { document.removeEventListener('mousedown', onDoc); document.removeEventListener('keydown', onKey) })
        return { open, q, loading, hasMore, shown, root, input, toggle, onInput, pick, loadMore }
    },
    template: `
<div class="lt-menu" ref="root">
    <button type="button" class="lt-menu-btn" :class="{ 'is-set': modelValue, 'is-open': open }" @click="toggle">
        {{ label }} <i class="fas fa-caret-down"></i>
    </button>
    <div v-if="open" class="lt-menu-pop" :class="'lt-menu-pop--' + align">
        <div class="lt-menu-head">{{ title || ('Filter by ' + label.toLowerCase()) }}</div>
        <div v-if="searchable || (load && !noSearch)" class="lt-menu-search">
            <input ref="input" v-model="q" @input="onInput" :placeholder="placeholder" />
        </div>
        <div class="lt-menu-list">
            <slot name="before" :pick="pick"></slot>
            <div v-if="loading && !shown.length && skeleton" class="lt-menu-sk" aria-busy="true"><span v-for="n in 3" :key="n" :style="{ width: (45 + n * 13) + '%' }"></span></div>
            <div v-else-if="loading && !shown.length" class="lt-menu-empty"><i class="fas fa-spinner fa-spin"></i></div>
            <div v-else-if="!shown.length" class="lt-menu-empty">Nothing found</div>
            <button v-for="o in shown" :key="o.value" type="button" class="lt-menu-item"
                    :class="{ 'is-selected': modelValue === String(o.value) }" @click.prevent="pick(String(o.value))">
                <i class="fas fa-check lt-menu-check"></i>
                <i v-if="o.icon" :class="[/(^|\s)(fa[bsr]|fa-(solid|brands|regular))(\s|$)/.test(o.icon) ? '' : 'fas', o.icon, 'lt-menu-icon']"></i>
                <!-- the chip is a link to the profile (its click does not bubble): caught on the way down, it picks the option -->
                <span v-if="o.user_id" class="lt-menu-label" @click.capture.prevent.stop="pick(String(o.value))">
                    <user-chip :user-id="o.user_id" :username="o.label" :avatar="o.avatar" size="xs"></user-chip>
                </span>
                <span v-else class="lt-menu-label" :title="o.label">{{ o.label }}</span>
                <span v-if="o.count != null" class="lt-menu-count">{{ o.count }}</span>
            </button>
            <button v-if="hasMore && shown.length" type="button" class="lt-menu-more" :disabled="loading" @click="loadMore">
                <i :class="['fas', loading ? 'fa-spinner fa-spin' : 'fa-angles-down']"></i> Load more
            </button>
        </div>
        <button v-if="modelValue" type="button" class="lt-menu-clear" @click="pick(modelValue)">
            <i class="fas fa-xmark"></i> Clear filter
        </button>
    </div>
</div>`,
}

export default FilterMenu
