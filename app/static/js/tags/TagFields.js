/**
 * TagFields.js — the fields of the tag create / edit windows (tagCreateModal.js, TagEditModal.js):
 * a live preview of the tag as it shows everywhere (tag-split badge), name with the namespace read from
 * "namespace:value", the icon (IconPicker: setting tags.icon_choices + every Font Awesome icon), the colour
 * (preset swatches, native picker, hex), the description. Optional read-only source.
 * v-model:tag  the object being edited ({ name, icon, color, description, source? })
 * Props: showSource (read-only "Source" line)
 * Style: css/tags/tag-fields.css (added once by this module, like iconPicker.js).
 */
import IconPicker from './utils/iconPicker.js';
import { getTextColor, mapIcon } from './utils/galaxie.js';

if (!document.querySelector('link[data-tag-fields-css]')) {
    const link = document.createElement('link');
    link.rel = 'stylesheet';
    link.dataset.tagFieldsCss = '1';
    link.href = '/static/css/tags/tag-fields.css' + (new URL(import.meta.url).search || '');
    document.head.appendChild(link);
}

const SWATCHES = ['#1d4ed8', '#0ea5e9', '#14b8a6', '#16a34a', '#84cc16', '#eab308', '#f97316',
                  '#dc2626', '#db2777', '#9333ea', '#6366f1', '#64748b', '#111827'];
const HEX = /^#[0-9a-fA-F]{6}$/;

const TagFields = {
    name: 'TagFields',
    components: { IconPicker },
    props: {
        tag:        { type: Object, required: true },
        showSource: { type: Boolean, default: false },
    },
    emits: ['update:tag'],
    delimiters: ['[[', ']]'],
    setup(props, { emit }) {
        const set = (k, v) => emit('update:tag', { ...props.tag, [k]: v });
        const namespace = Vue.computed(() => {
            const n = props.tag.name || '';
            return n.includes(':') ? { ns: n.split(':')[0], value: n.split(':').slice(1).join(':') } : null;
        });
        const color = Vue.computed(() => HEX.test(props.tag.color || '') ? props.tag.color : '#64748b');
        const iconHtml = Vue.computed(() => mapIcon(props.tag.icon || 'fa-tag'));
        return { set, namespace, color, iconHtml, SWATCHES, getTextColor };
    },
    template: `
    <div class="tf">
        <!-- live preview -->
        <div class="tf-preview">
            <span class="tf-preview__label">Preview</span>
            <span class="tag-split tf-preview__tag">
                <span class="tag-left" v-html="iconHtml"></span>
                <span class="tag-right" :style="{ backgroundColor: color, color: getTextColor(color) }">[[ tag.name || 'tag name' ]]</span>
            </span>
        </div>

        <div class="tf-grid">
            <div class="tf-field tf-field--name">
                <label class="tf-label">Name <span class="tf-req">*</span></label>
                <input type="text" class="tf-input tf-input--mono" :value="tag.name" @input="set('name', $event.target.value)"
                       placeholder="namespace:value — e.g. tlp:green" required>
                <div v-if="namespace" class="tf-hint">
                    Grouped under <span class="tf-ns">[[ namespace.ns ]]</span><span class="tf-sep">:</span><span class="tf-val">[[ namespace.value || '…' ]]</span>
                </div>
                <div v-else class="tf-hint">Use <code>namespace:value</code> (e.g. <code>tlp:green</code>) to group related tags in a family.</div>
            </div>

            <div class="tf-field">
                <label class="tf-label">Icon</label>
                <icon-picker :model-value="tag.icon" @update:model-value="v => set('icon', v)" label="" :color="color" all-icons></icon-picker>
            </div>

            <div class="tf-field">
                <label class="tf-label">Colour</label>
                <div class="tf-swatches">
                    <button v-for="c in SWATCHES" :key="c" type="button" class="tf-swatch" :class="{ 'is-on': (tag.color || '').toLowerCase() === c }"
                            :style="{ background: c }" :title="c" :aria-label="'Colour ' + c" @click="set('color', c)"></button>
                    <label class="tf-swatch tf-swatch--custom" title="Another colour">
                        <input type="color" :value="color" @input="set('color', $event.target.value)">
                        <i class="fa-solid fa-eye-dropper"></i>
                    </label>
                </div>
                <input type="text" class="tf-input tf-input--mono tf-input--hex" :value="tag.color" @input="set('color', $event.target.value)" maxlength="7" aria-label="Hex colour">
            </div>

            <div v-if="showSource" class="tf-field">
                <label class="tf-label">Source</label>
                <div class="tf-readonly"><i class="fa-solid fa-lock"></i>[[ tag.source || 'Manual' ]]</div>
            </div>

            <div class="tf-field tf-field--full">
                <label class="tf-label">Description <span class="tf-count">[[ (tag.description || '').length ]]</span></label>
                <textarea class="tf-input" rows="3" :value="tag.description" @input="set('description', $event.target.value)"
                          placeholder="What this tag means, when to use it…"></textarea>
            </div>
        </div>
    </div>`,
};
export default TagFields;
