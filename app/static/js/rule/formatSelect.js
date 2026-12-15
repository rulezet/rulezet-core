/**
 * formatSelect.js — the Format filter of the rules list: the chosen format shown like the format
 * badge of the rows (logo + colour, formatChip.js), and a menu of every format with its logo.
 *
 *   <format-select v-model="ruleType" :formats="rulesFormats" @change="onFilterChange" />
 *
 * Props:
 *   modelValue  the chosen format ('' = all formats)
 *   formats     [{ id, name }] (/rule/get_rules_formats)
 *   emptyLabel  the option for '' ('All formats' in a filter, 'Skip them' in a form)
 *   placeholder what the button says when nothing is chosen
 *   required    a format must be chosen: no option for '' (a form)
 *   inputId     id of the button, for a <label for>
 * Emits: update:modelValue, change
 */
import { formatLook } from '/static/js/rule/formatChip.js'

export default {
    name: 'FormatSelect',
    delimiters: ['[[', ']]'],
    props: {
        modelValue: { type: String, default: '' },
        formats: { type: Array, default: () => [] },
        emptyLabel: { type: String, default: 'All formats' },
        placeholder: { type: String, default: 'Format' },
        required: { type: Boolean, default: false },
        inputId: { type: String, default: null },
    },
    emits: ['update:modelValue', 'change'],
    // Open / closed is kept here, not by Bootstrap's dropdown: picking a format, a click
    // anywhere outside (capture phase, so a parent's @click.stop can't stop it), Escape or
    // Tab out all close it. The menu is position:fixed under the trigger, so a parent with
    // overflow:hidden can't cut it.
    data() { return { open: false, active: 0, menuStyle: null } },
    computed: {
        options() { return this.required ? [...this.formats] : [{ name: '' }, ...this.formats] },
    },
    mounted() {
        this._outside = (e) => { if (this.open && !this.$el.contains(e.target)) this.close(false) }
        this._reposition = () => { if (this.open) this.place() }
        document.addEventListener('click', this._outside, true)
        window.addEventListener('scroll', this._reposition, true)
        window.addEventListener('resize', this._reposition)
    },
    beforeUnmount() {
        document.removeEventListener('click', this._outside, true)
        window.removeEventListener('scroll', this._reposition, true)
        window.removeEventListener('resize', this._reposition)
    },
    methods: {
        look(name) { return formatLook(name) },
        place() {
            const r = this.$refs.trigger.getBoundingClientRect()
            this.menuStyle = { position: 'fixed', top: (r.bottom + 4) + 'px', left: r.left + 'px', display: 'block' }
        },
        toggle() { this.open ? this.close(false) : this.show() },
        show() {
            this.place()
            this.open = true
            this.active = Math.max(0, this.options.findIndex(o => o.name === this.modelValue))
            this.$nextTick(() => this.scrollActive())
        },
        close(focusTrigger = true) {
            this.open = false
            if (focusTrigger) this.$refs.trigger?.focus()
        },
        pick(name) {
            this.close()
            if (name === this.modelValue) return
            this.$emit('update:modelValue', name)
            this.$emit('change', name)
        },
        scrollActive() {
            const row = this.$refs.menu?.querySelector(`[data-index="${this.active}"]`)
            if (row) row.scrollIntoView({ block: 'nearest' })
        },
        move(to) {
            const n = this.options.length
            this.active = (to + n) % n
            this.$nextTick(() => this.scrollActive())
        },
        onKeydown(e) {
            if (!this.open) {
                if (['Enter', ' ', 'ArrowDown', 'ArrowUp'].includes(e.key)) { e.preventDefault(); this.show() }
                return
            }
            switch (e.key) {
                case 'ArrowDown': e.preventDefault(); this.move(this.active + 1); break
                case 'ArrowUp':   e.preventDefault(); this.move(this.active - 1); break
                case 'Home':      e.preventDefault(); this.move(0); break
                case 'End':       e.preventDefault(); this.move(-1); break
                case 'Enter': case ' ': e.preventDefault(); this.pick(this.options[this.active].name); break
                case 'Escape':    e.preventDefault(); e.stopPropagation(); this.close(); break
                case 'Tab':       this.close(false); break
                default:
                    // type a letter: jump to the next format starting with it
                    if (e.key.length === 1 && /\w/.test(e.key)) {
                        const k = e.key.toLowerCase(), n = this.options.length
                        for (let i = 1; i <= n; i++) {
                            const j = (this.active + i) % n
                            if (this.options[j].name && this.look(this.options[j].name).title.toLowerCase().startsWith(k)) { this.move(j); break }
                        }
                    }
            }
        },
    },
    template: `
<div class="fsel" @keydown="onKeydown">
    <button type="button" class="fsel-trigger" ref="trigger" :id="inputId" @click="toggle"
            aria-haspopup="listbox" :aria-expanded="open ? 'true' : 'false'"
            :class="{ 'fsel-trigger--set': modelValue, show: open }" :style="modelValue ? { '--fmt': look(modelValue).color } : null"
            aria-label="Format">
        <template v-if="modelValue">
            <span class="fmt-chip__logo" v-if="look(modelValue).logo"><img :src="look(modelValue).logo" alt=""></span>
            <span class="fsel-label">[[ look(modelValue).title ]]</span>
        </template>
        <span v-else class="fsel-placeholder"><i class="fa-solid fa-file-code"></i>[[ placeholder ]]</span>
        <i class="fa-solid fa-chevron-down fsel-caret"></i>
    </button>
    <ul v-if="open" ref="menu" class="dropdown-menu fsel-menu shadow-lg border-0 show" role="listbox" :style="menuStyle">
        <li v-for="(f, i) in options" :key="f.id || f.name || '__all'" role="option" :aria-selected="modelValue === f.name">
            <button type="button" tabindex="-1" class="fsel-item" :data-index="i"
                    :class="{ 'fsel-item--on': modelValue === f.name, 'fsel-item--active': i === active }"
                    :style="f.name ? { '--fmt': look(f.name).color } : null"
                    @click="pick(f.name)" @mouseenter="active = i">
                <span v-if="!f.name" class="fsel-item__logo fsel-item__logo--all"><i class="fa-solid fa-layer-group"></i></span>
                <span v-else class="fsel-item__logo">
                    <img v-if="look(f.name).logo" :src="look(f.name).logo" alt="" loading="lazy">
                    <i v-else class="fa-solid fa-file-code"></i>
                </span>
                <span class="fsel-item__name">[[ f.name ? look(f.name).title : emptyLabel ]]</span>
                <i v-if="modelValue === f.name" class="fa-solid fa-check fsel-check"></i>
            </button>
        </li>
    </ul>
</div>`,
}
