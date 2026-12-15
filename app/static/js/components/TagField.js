/**
 * TagField.js — the tags of a form: the chosen ones as tags (their colour and icon), and the tag browser of
 * the rules list filters (rule/ruleFilterBrowser.js, tagsOnly) to add more: where they come from on the left
 * (taxonomies, galaxies, manual, imported), then the family, then the tags; a search over every tag.
 *
 *   <tag-field v-model="selectedTags"></tag-field>
 *
 * modelValue: [{ id, name, color, icon, … }] (what the forms send). Tags from GET /tags/picker/usage.
 * CSS: css/components/tag-field.css (+ css/rule/ruleList.css for the browser).
 */
import RuleFilterBrowser from '/static/js/rule/ruleFilterBrowser.js'
import { getTextColor, mapIcon } from '/static/js/tags/utils/galaxie.js'

const URL = '/tags/picker/usage'
const KINDS = [{ key: 'tags', group: '', label: 'Tags', icon: 'fa-solid fa-tags', type: 'list', endpoint: URL }]
const short = n => String(n || '').replace(/^misp-galaxy:/, '').replace(/="?([^"]*)"?$/, ': $1')

export default {
    name: 'TagField',
    components: { 'rule-filter-browser': RuleFilterBrowser },
    delimiters: ['[[', ']]'],
    props: {
        modelValue: { type: Array, default: () => [] },
        placeholder: { type: String, default: 'Add tags: taxonomies, galaxies…' },
    },
    emits: ['update:modelValue'],
    data() { return { kinds: KINDS, busy: false } },
    computed: {
        value() { return { tags: this.modelValue.map(t => t.name) } },
    },
    methods: {
        mapIcon, getTextColor, short,
        open() { this.$refs.browser.open(this.$refs.box, 'tags') },
        remove(t) { this.$emit('update:modelValue', this.modelValue.filter(x => x.id !== t.id)) },
        async onApply(v) {
            const my = this.seq = (this.seq || 0) + 1      // picks come one by one: only the last one counts
            const names = (v && v.tags) || []
            const known = new Map(this.modelValue.map(t => [t.name, t]))
            const missing = names.filter(n => !known.has(n))
            if (missing.length) {
                this.busy = true
                try {
                    const d = await fetch(URL + '?' + new URLSearchParams({ view: 'selected', names: missing.join(',') })).then(r => r.json())
                    for (const t of d.tags || []) known.set(t.name, t)
                } catch (e) { console.error('Tags could not be read', e) }
                this.busy = false
            }
            if (my !== this.seq) return
            this.$emit('update:modelValue', names.map(n => known.get(n)).filter(Boolean))
        },
    },
    template: `
<div class="tgf">
    <div ref="box" class="tgf-box" role="button" tabindex="0" :aria-label="placeholder" @click="open" @keydown.enter.prevent="open" @keydown.space.prevent="open">
        <i class="fas fa-tags tgf-icon"></i>
        <span v-for="t in modelValue" :key="t.id" class="tag-split tgf-tag" :title="t.name" @click.stop>
            <span v-if="t.icon" class="tag-left" v-html="mapIcon(t.icon)"></span>
            <span class="tag-right" :style="{ backgroundColor: t.color || '#6c757d', color: getTextColor(t.color || '#6c757d') }">[[ short(t.name) ]]
                <button type="button" class="tgf-x" :aria-label="'Remove ' + t.name" @click.stop="remove(t)">×</button></span>
        </span>
        <span class="tgf-add">[[ modelValue.length ? 'Add…' : placeholder ]]</span>
        <span v-if="busy" class="spinner-border spinner-border-sm"></span>
        <button v-if="modelValue.length" type="button" class="v2cf-clear" title="Remove them all" @click.stop="$emit('update:modelValue', [])">Clear</button>
        <i class="fas fa-chevron-down tgf-caret"></i>
    </div>
    <rule-filter-browser ref="browser" :kinds="kinds" :model-value="value" :tags-only="true" @apply="onApply"></rule-filter-browser>
</div>`,
}
