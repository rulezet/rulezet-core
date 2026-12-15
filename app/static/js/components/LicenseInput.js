/**
 * LicenseInput — searchable single-select license picker.
 *
 * Props:
 *   modelValue  (String)  — the selected SPDX license identifier, '' if none
 *   label       (String)  — field label (default 'License')
 *   placeholder (String)  — input placeholder
 *
 * Emits: update:modelValue (String)
 *
 * Options come from GET /rule/get_license (reads licenses.txt server-side).
 * Cached at module scope so mounting this component more than once on the
 * same page (Manual / GitHub / ZIP tabs on the rule-create page) only
 * fetches the list once.
 *
 * Keyboard: Tab / click to focus, type to search (best match first: "mit" →
 * MIT, then MIT-0…), ↓ ↑ to move, Enter or Tab to pick, Escape to close.
 * On a picked license: Enter / Space / ↓ reopens, Delete / Backspace clears.
 *
 * Usage (Vue template):
 *   <license-input v-model="manualLicense" />
 */

import { rankMatches, useListKeyboard, closeWhenFocusLeaves, focusNextAfter } from '/static/js/components/combobox-keys.js';

const { defineComponent, ref, computed, watch, nextTick, onMounted, onBeforeUnmount } = Vue;

let _licenseCache = null;
let _licenseFetchPromise = null;

function fetchLicenses() {
    if (_licenseCache) return Promise.resolve(_licenseCache);
    if (_licenseFetchPromise) return _licenseFetchPromise;
    _licenseFetchPromise = fetch('/rule/get_license')
        .then(r => (r.ok ? r.json() : Promise.reject(new Error(r.status))))
        .then(data => {
            _licenseCache = Array.isArray(data.licenses) ? data.licenses : [];
            return _licenseCache;
        })
        // not remembered (a restart of the server, a lost connection): the next opening asks again
        .catch(() => { _licenseFetchPromise = null; return null; });
    return _licenseFetchPromise;
}

const LicenseInput = defineComponent({
    name: 'LicenseInput',
    delimiters: ['[[', ']]'],
    props: {
        modelValue:  { type: String, default: '' },
        label:       { type: String, default: 'License' },
        placeholder: { type: String, default: 'Search a license (e.g. MIT, GPL-3.0)…' },
        required:    { type: Boolean, default: false },
    },
    emits: ['update:modelValue'],

    setup(props, { emit }) {
        const rootEl        = ref(null);
        const inputEl        = ref(null);
        const chipEl         = ref(null);
        const listEl         = ref(null);
        const licenses       = ref([]);
        const isLoading      = ref(false);
        const failed         = ref(false);
        const isDropdownOpen = ref(false);
        const searchQuery    = ref('');

        const filtered = computed(() => rankMatches(licenses.value, searchQuery.value));

        // In a window (V2Window) or a scrolling panel the list floats over everything, fixed to the field: it neither moves the
        // window's content nor is cut by it. Above the field when there is no room below.
        const floating = ref(null);
        function place() {
            const win = rootEl.value && rootEl.value.closest('.v2w, .cr-side-scroll');
            if (!win || !isDropdownOpen.value) { floating.value = null; return; }
            const field = (rootEl.value.querySelector('.license-input__group') || rootEl.value).getBoundingClientRect();
            const below = window.innerHeight - field.bottom - 16, above = field.top - 16, up = below < 200 && above > below;
            floating.value = { position: 'fixed', left: field.left + 'px', right: 'auto', width: field.width + 'px', maxHeight: Math.min(320, up ? above : below) + 'px',
                               ...(up ? { top: 'auto', bottom: (window.innerHeight - field.top + 4) + 'px' } : { top: (field.bottom + 4) + 'px' }) };
        }
        function open() {
            nextTick(place);
            isDropdownOpen.value = true;
            if (!licenses.value.length && !isLoading.value) {
                isLoading.value = true;
                fetchLicenses().then(list => { failed.value = !list; licenses.value = list || []; isLoading.value = false; });
            }
        }
        function close() { isDropdownOpen.value = false; }

        // refocus: 'chip' keeps the focus on the picked license, 'next' moves on
        // to the next field (Tab).
        function select(license, refocus = null) {
            emit('update:modelValue', license);
            searchQuery.value = '';
            close();
            if (refocus === 'chip') nextTick(() => chipEl.value && chipEl.value.focus());
            if (refocus === 'next') nextTick(() => focusNextAfter(rootEl.value));
        }

        function clear(refocus = false) {
            emit('update:modelValue', '');
            searchQuery.value = '';
            if (refocus) nextTick(() => inputEl.value && inputEl.value.focus());
        }

        const keys = useListKeyboard({
            count: () => (isDropdownOpen.value ? filtered.value.length : 0),
            // Enter keeps the focus on the field; Tab lets it move to the next one.
            onPick: (i) => select(filtered.value[i], tabbing ? 'next' : 'chip'),
            onClose: close,
            listEl,
            typed: () => searchQuery.value.trim() !== '',
        });
        let tabbing = false;
        function onInputKeydown(e) {
            // Escape closes the list only, not the window around it
            if (e.key === 'Escape' && isDropdownOpen.value) e.stopPropagation();
            if (!isDropdownOpen.value && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) { open(); return; }
            tabbing = e.key === 'Tab' && !e.shiftKey;
            if (tabbing && isDropdownOpen.value && filtered.value.length && searchQuery.value.trim()) e.preventDefault();
            keys.onKeydown(e);
            tabbing = false;
        }
        watch(searchQuery, () => keys.reset());
        watch(isDropdownOpen, (v) => { if (v) keys.reset(); });

        function onChipKeydown(e) {
            if (e.key === 'Enter' || e.key === ' ' || e.key === 'ArrowDown') {
                e.preventDefault();
                reopen();
            } else if (e.key === 'Delete' || e.key === 'Backspace') {
                e.preventDefault();
                clear(true);
            }
        }
        function reopen() {
            open();
            nextTick(() => inputEl.value && inputEl.value.focus());
        }
        // Focus leaving the whole picker (Tab, click elsewhere) closes the list.
        const onFocusOut = closeWhenFocusLeaves(() => rootEl.value, close);

        const onDocDown = (e) => {
            if (rootEl.value && !rootEl.value.contains(e.target)) close();
        };
        onMounted(() => {
            document.addEventListener('mousedown', onDocDown);
            window.addEventListener('resize', place);
            window.addEventListener('scroll', place, true);
        });
        onBeforeUnmount(() => {
            document.removeEventListener('mousedown', onDocDown);
            window.removeEventListener('resize', place);
            window.removeEventListener('scroll', place, true);
        });

        return {
            rootEl, inputEl, chipEl, listEl, licenses, isLoading, failed, floating, isDropdownOpen, searchQuery,
            filtered, open, close, select, clear, reopen, active: keys.active,
            onInputKeydown, onChipKeydown, onFocusOut,
        };
    },

    template: `
<div class="license-input" ref="rootEl" @focusout="onFocusOut">
    <div class="d-flex align-items-center gap-1 mb-1">
        <label class="form-label-styled mb-0">[[ label ]]</label>
        <span v-if="required" class="req-badge">required</span>
        <span v-else class="opt-badge">optional</span>
    </div>

    <div v-if="modelValue && !isDropdownOpen" class="license-input__selected" ref="chipEl"
         tabindex="0" role="button" :aria-label="'License ' + modelValue + ' — Enter to change, Delete to clear'"
         @click="reopen" @keydown="onChipKeydown">
        <i class="fas fa-scale-balanced"></i>
        <span>[[ modelValue ]]</span>
        <button type="button" class="license-input__clear" tabindex="-1" @click.stop="clear(true)" aria-label="Clear license">
            <i class="fas fa-xmark"></i>
        </button>
    </div>

    <div v-else class="input-group shadow-sm rounded-3 border license-input__group">
        <span class="input-group-text border-0 license-input__icon">
            <i class="fas fa-search small"></i>
        </span>
        <input type="text" v-model="searchQuery" @focus="open" @click="open" @keydown="onInputKeydown" ref="inputEl"
               class="form-control border-0 shadow-none px-2 license-input__field"
               role="combobox" aria-autocomplete="list" :aria-expanded="isDropdownOpen ? 'true' : 'false'"
               :placeholder="placeholder">
        <div v-if="isLoading" class="input-group-text border-0 license-input__icon">
            <div class="spinner-border spinner-border-sm text-primary"></div>
        </div>
    </div>

    <div v-if="isDropdownOpen" @click.stop @mousedown.prevent class="license-input__dropdown shadow-lg" :style="floating" ref="listEl" role="listbox">
        <div v-for="(item, i) in filtered" :key="item" class="license-input__option" role="option"
             :data-cb-index="i" :aria-selected="i === active ? 'true' : 'false'"
             :class="{ 'license-input__option--active': item === modelValue, 'license-input__option--hl': i === active }"
             @mouseenter="active = i"
             @click.stop="select(item, 'chip')">
            <i class="fas fa-scale-balanced"></i>
            <span>[[ item ]]</span>
            <i v-if="item === modelValue" class="fas fa-check-circle ms-auto text-primary"></i>
        </div>
        <div v-if="!isLoading && filtered.length === 0" class="license-input__empty">
            [[ failed ? 'The licenses could not be loaded. Close the list and open it again.' : 'No license matches “' + searchQuery + '”.' ]]
        </div>
    </div>
</div>
`,
});

export default LicenseInput;
