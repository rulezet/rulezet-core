import { getTextColor, mapIcon } from './utils/galaxie.js';
import { rankMatches, useListKeyboard, closeWhenFocusLeaves } from '/static/js/components/combobox-keys.js';

/**
 * TagInput
 * Searchable tag picker with namespace drill-down.
 * Unified badge style with the rest of the tag system.
 */
const TagInput = {
    props: {
        modelValue: { type: Array, default: () => [] },
        placeholder: { type: String, default: 'Search or select tags…' },
        label: { type: String, default: 'Associated Tags' },
        userId: { type: [Number, String], default: null },
        showNamespace: { type: Boolean, default: true },
        // Caps how many tags this picker holds — e.g. maxTags=1 turns it into
        // a single-tag picker (used by the platform-tag pattern config
        // editor, one tag per pattern row). Picking a new tag once the cap
        // is reached replaces the current selection instead of being a no-op,
        // which is the least surprising behavior for a "pick one" field.
        maxTags: { type: Number, default: null },
        inline: { type: Boolean, default: false },   // v2: chips inside the field (classic keeps its own layout)
        // Opt-in (default off, so rule/bundle/platform-tag pickers keep
        // curating from the existing catalog only): lets the user type a
        // name with no match — or several at once, space/comma-separated,
        // "#" optional (e.g. "#linux #test #theo") — and create it via
        // POST /tags/create_tag instead of only picking from what exists.
        // Blog posts are the first user of this (ad-hoc post tags like
        // "release"/"v1.7.2" that aren't a curated taxonomy entry).
        allowCreate: { type: Boolean, default: false },
        // Visibility given to a tag created through this picker. Blog posts
        // default to 'public' (the post itself is public once published);
        // create_tag() itself defaults to 'private' when omitted.
        createVisibility: { type: String, default: 'public' },
        // Required alongside allowCreate — /tags/create_tag is a normal
        // (non-API) POST route, so it's covered by CSRF protection like
        // any other form submission (see tagCreateModal.js's own csrf prop).
        csrf: { type: String, default: '' },
    },
    emits: ['update:modelValue'],
    delimiters: ['[[', ']]'],
    setup(props, { emit }) {
        const searchQuery = Vue.ref('');
        // Browse panel, loaded lazily: the folder list (+ counts) when the
        // panel first opens, then one page of one folder at a time — never
        // the whole catalog (~75k tags / 85 MB after MISP imports).
        const namespaceGroups = Vue.ref(null);        // { Public: [{namespace, count}], Private: [...] }
        const folderTags = Vue.ref([]);
        const folderPage = Vue.ref(0);
        const folderHasMore = Vue.ref(false);
        const folderLoading = Vue.ref(false);
        let folderRequestId = 0;
        const FOLDER_PAGE_SIZE = 50;
        const searchResults = Vue.ref([]);
        const isLoading = Vue.ref(false);
        const isSearching = Vue.ref(false);
        const isDropdownOpen = Vue.ref(false);
        const activeType = Vue.ref(null);
        const activeNamespace = Vue.ref(null);
        let searchDebounceTimer = null;
        let searchRequestId = 0;

        // ── label helpers ─────────────────────────────────────────────────────
        function valueOf(name) {
            if (!name) return '';
            const m = name.match(/="(.+)"$/);
            if (m) return m[1];
            if (name.includes(':')) return name.split(':').slice(1).join(':');
            return name;
        }
        // Full-detail label: parses the RAW tag name directly rather than
        // going through the folder namespace (tag_namespace() in db.py, which collapses
        // "misp-galaxy:tool=..." to just "tool" for the browse-folder
        // grouping). Previously this dropped the predicate entirely for
        // taxonomy tags (showed "ms-caro-malware-full:Trojan", hiding that
        // it's specifically the "malware-type" predicate) and dropped the
        // "misp-galaxy:" prefix for galaxy tags. This picker is used to build
        // a security-relevant config — the admin needs to see precisely
        // which tag they're about to attach, not an abbreviated guess.
        function tagLabel(name) {
            if (!name) return '';
            if (!props.showNamespace) return valueOf(name);
            const colonIdx = name.indexOf(':');
            if (colonIdx === -1) return name;
            const rawNs = name.slice(0, colonIdx);
            const rest  = name.slice(colonIdx + 1);
            // Only a genuine MISP-galaxy predicate="value" pair ends the
            // string in a closing quote right after "=" — e.g.
            // 'tool="Cobalt Strike"'. A plain value that merely contains a
            // literal "=" (a version constraint like '"<=0.6"', a raw
            // key=value string, …) must be left untouched instead of being
            // torn apart at the first "=" found anywhere in the string
            // (that previously turned 'kunai:"<=0.6"' into
            // 'kunai:"<="<=0.6"').
            const predMatch = rest.match(/^(.*?)="(.*)"$/);
            if (!predMatch) return `${rawNs}:${rest}`;
            const pred = predMatch[1];
            return `${rawNs}:${pred}=${valueOf(name)}`;
        }

        function scopeParams(extra = {}) {
            const params = new URLSearchParams(extra);
            if (props.userId) params.append('user_id', String(props.userId));
            return params;
        }

        async function fetchNamespaces() {
            if (namespaceGroups.value || isLoading.value) return;
            isLoading.value = true;
            try {
                const res = await fetch(`/tags/picker/namespaces?${scopeParams()}`);
                if (res.ok) namespaceGroups.value = (await res.json()).groups || {};
            } catch (e) {
                console.error('TagInput fetch error:', e);
            } finally {
                isLoading.value = false;
            }
        }

        // { Public: [{namespace, label, count}], … } — label is the folder
        // name as shown ('' → OTHER), namespace the raw value sent back.
        const sortedGroupedTags = Vue.computed(() => {
            const groups = {};
            for (const [type, folders] of Object.entries(namespaceGroups.value || {})) {
                if (folders.length) groups[type] = folders.map(f => ({ ...f, label: (f.namespace || 'other').toUpperCase() }));
            }
            return groups;
        });

        async function loadFolderPage() {
            if (!activeNamespace.value) return;
            const myRequestId = ++folderRequestId;
            folderLoading.value = true;
            try {
                const params = scopeParams({
                    type: activeType.value, namespace: activeNamespace.value.namespace,
                    page: String(folderPage.value + 1), per_page: String(FOLDER_PAGE_SIZE),
                });
                const res = await fetch(`/tags/picker/tags?${params}`);
                if (myRequestId !== folderRequestId || !res.ok) return;
                const data = await res.json();
                folderTags.value = [...folderTags.value, ...(data.tags || [])];
                folderPage.value = data.page;
                folderHasMore.value = !!data.has_more;
            } catch (e) {
                console.error('TagInput folder error:', e);
            } finally {
                if (myRequestId === folderRequestId) folderLoading.value = false;
            }
        }

        function openFolder(folder) {
            activeNamespace.value = folder;
            folderTags.value = [];
            folderPage.value = 0;
            folderHasMore.value = false;
            loadFolderPage();
        }

        function closeFolder() {
            folderRequestId++;
            activeNamespace.value = null;
            folderTags.value = [];
            folderLoading.value = false;
        }

        // Search is server-side (the /tags/get_all_tags `search` + `limit`
        // params already existed but went unused) instead of a client-side
        // .filter() over the full catalog on every keystroke — with the tag
        // count now in the thousands after bulk MISP taxonomy/galaxy imports,
        // that linear scan-per-keystroke was the main source of input lag.
        const SEARCH_DEBOUNCE_MS = 300;
        const SEARCH_LIMIT = 50;

        async function runSearch(q) {
            const myRequestId = ++searchRequestId;
            isSearching.value = true;
            try {
                const params = scopeParams({ search: q, limit: String(SEARCH_LIMIT), lean: '1' });
                const res = await fetch(`/tags/get_all_tags?${params}`);
                if (myRequestId !== searchRequestId) return; // a newer keystroke already superseded this response
                if (res.ok) {
                    const data = await res.json();
                    searchResults.value = data.tags || [];
                }
            } catch (e) {
                console.error('TagInput search error:', e);
            } finally {
                if (myRequestId === searchRequestId) isSearching.value = false;
            }
        }

        // Ranked again here on the name and on the label shown (name without its
        // namespace): "mit" → "mit" before "mit-2" before "…:commit".
        const filteredSuggestions = Vue.computed(() =>
            rankMatches(searchResults.value, searchQuery.value, (t) => [tagLabel(t.name), t.name]));

        const isTagSelected = (tagId) => props.modelValue.some(t => t.id === tagId);

        // ── Ad-hoc tag creation (allowCreate only) ──────────────────────────
        const isCreatingTags = Vue.ref(false);
        const createTagsError = Vue.ref('');

        // "#linux, #test #theo" -> ['linux', 'test', 'theo'] — "#" is
        // optional and stripped either way, split on whitespace/commas,
        // de-duplicated case-insensitively while keeping first spelling.
        function parseTagTokens(raw) {
            const seen = new Set();
            const names = [];
            for (const part of (raw || '').split(/[\s,]+/)) {
                const name = part.trim().replace(/^#+/, '');
                if (!name) continue;
                const key = name.toLowerCase();
                if (seen.has(key)) continue;
                seen.add(key);
                names.push(name);
            }
            return names;
        }

        const pendingCreateTokens = Vue.computed(() => props.allowCreate ? parseTagTokens(searchQuery.value) : []);

        // Looks up one exact tag name (case-insensitive) — a dedicated
        // lookup per token rather than reusing filteredSuggestions, since
        // those match the whole raw (possibly multi-token) query string.
        async function findExistingTagByName(name) {
            try {
                const params = scopeParams({ search: name, limit: '10', lean: '1' });
                const res = await fetch(`/tags/get_all_tags?${params}`);
                if (!res.ok) return null;
                const data = await res.json();
                const needle = name.toLowerCase();
                return (data.tags || []).find(t => t.name.toLowerCase() === needle) || null;
            } catch (e) {
                console.error('TagInput lookup error:', e);
                return null;
            }
        }

        async function createTagByName(name) {
            const res = await fetch('/tags/create_tag', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': props.csrf },
                body: JSON.stringify({ name, visibility: props.createVisibility }),
            });
            const data = await res.json().catch(() => ({}));
            if (res.ok && data.status === 'success' && data.tag) {
                // create_tag's response only carries id/uuid/name/color —
                // fill in the rest with the same defaults the backend gives
                // a manually-created tag so the chip/dropdown render exactly
                // like any other tag (see tags_core.create_tag()).
                return { icon: 'fa-tag', visibility: props.createVisibility, ...data.tag };
            }
            // "A tag with this name already exists" — a race with someone
            // else, or a name outside this picker's own search scope
            // (private tag owned by another user). Either way, resolve it
            // by name instead of failing the whole batch.
            if (res.status === 409) {
                return await findExistingTagByName(name);
            }
            throw new Error(data.message || 'Could not create tag.');
        }

        // Resolves every parsed token — existing tag selected as-is, unknown
        // ones created — then adds whichever aren't already selected.
        async function createAndSelectTags() {
            const names = pendingCreateTokens.value;
            if (!names.length || isCreatingTags.value) return;
            isCreatingTags.value = true;
            createTagsError.value = '';
            try {
                const resolved = [];
                for (const name of names) {
                    const existing = await findExistingTagByName(name);
                    resolved.push(existing || await createTagByName(name));
                }
                let next = props.modelValue;
                for (const tag of resolved) {
                    if (!tag || next.some(t => t.id === tag.id)) continue;
                    next = (props.maxTags != null && next.length >= props.maxTags) ? [tag] : [...next, tag];
                }
                emit('update:modelValue', next);
                searchQuery.value = '';
                searchResults.value = [];
            } catch (e) {
                createTagsError.value = e.message || 'Could not create tag(s).';
            } finally {
                isCreatingTags.value = false;
            }
        }

        function onSearchEnter() {
            if (props.allowCreate && searchQuery.value.trim()) createAndSelectTags();
        }

        // ── Keyboard: ↓ ↑ move, Enter picks a tag / opens a folder (or creates the
        //    typed tags when nothing matches), Backspace in an empty field goes back
        //    one level, Escape closes, Tab moves on ──
        const listEl = Vue.ref(null);
        const shownRows = Vue.computed(() => {
            if (searchQuery.value) return filteredSuggestions.value;
            if (!activeType.value) return Object.keys(sortedGroupedTags.value);
            if (!activeNamespace.value) return sortedGroupedTags.value[activeType.value] || [];
            return folderTags.value;
        });
        const keys = useListKeyboard({
            count: () => (isDropdownOpen.value ? shownRows.value.length : 0),
            onPick: (i) => {
                const row = shownRows.value[i];
                if (row == null) return;
                if (searchQuery.value || activeNamespace.value) toggleTag(row);
                else if (!activeType.value) { activeType.value = row; keys.reset(); }
                else { openFolder(row); keys.reset(); }
            },
            onClose: () => { isDropdownOpen.value = false; },
            listEl,
            typed: () => false,   // several tags can be picked: Tab just moves on
        });
        function onInputKeydown(e) {
            if (!isDropdownOpen.value && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) {
                e.preventDefault(); openDropdown(); return;
            }
            if (e.key === 'Enter' && searchQuery.value && !filteredSuggestions.value.length) {
                e.preventDefault(); onSearchEnter(); return;
            }
            if (e.key === 'Backspace' && !searchQuery.value && (activeType.value || activeNamespace.value)) {
                e.preventDefault();
                if (activeNamespace.value) closeFolder(); else activeType.value = null;
                keys.reset();
                return;
            }
            keys.onKeydown(e);
        }
        Vue.watch([searchQuery, activeType, activeNamespace, filteredSuggestions], () => keys.reset());
        const onFocusOut = (e) => { const root = e.currentTarget; closeWhenFocusLeaves(() => root, () => { isDropdownOpen.value = false; })(); };

        function toggleTag(tag) {
            if (isTagSelected(tag.id)) {
                emit('update:modelValue', props.modelValue.filter(t => t.id !== tag.id));
            } else if (props.maxTags != null && props.modelValue.length >= props.maxTags) {
                emit('update:modelValue', [tag]);
            } else {
                emit('update:modelValue', [...props.modelValue, tag]);
            }
        }

        // Explicit chevron button — a dedicated, always-reliable open/close
        // control, instead of relying only on the input's focus event.
        function toggleDropdown() {
            if (!isDropdownOpen.value) fetchNamespaces();
            isDropdownOpen.value = !isDropdownOpen.value;
        }

        // Focusing the input should only ever OPEN the panel, never close an
        // already-open one — a toggle here misfired shut in some browsers
        // when the input re-gained focus while already open.
        function openDropdown() {
            fetchNamespaces();
            isDropdownOpen.value = true;
        }

        Vue.watch(searchQuery, (val) => {
            clearTimeout(searchDebounceTimer);
            const q = val.trim();
            if (!q) {
                searchRequestId++; // invalidate any in-flight search response
                searchResults.value = [];
                isSearching.value = false;
                return;
            }
            // Typing must always surface the results panel — the "click
            // outside closes it" listener below could otherwise leave the
            // panel closed while the input (still focused) keeps accepting
            // keystrokes, making it look like typing "does nothing".
            isDropdownOpen.value = true;
            activeType.value = null;
            closeFolder();
            searchDebounceTimer = setTimeout(() => runSearch(q), SEARCH_DEBOUNCE_MS);
        });

        Vue.onMounted(() => {
            window.addEventListener('click', (e) => {
                if (!e.target.closest('.tag-input-container')) isDropdownOpen.value = false;
            });
        });

        return {
            searchQuery, filteredSuggestions, isLoading, isSearching, isDropdownOpen,
            toggleTag, isTagSelected, toggleDropdown, openDropdown,
            getTextColor, mapIcon, tagLabel,
            sortedGroupedTags, activeType, activeNamespace,
            folderTags, folderHasMore, folderLoading, openFolder, closeFolder, loadFolderPage,
            isCreatingTags, createTagsError, pendingCreateTokens, createAndSelectTags, onSearchEnter,
            listEl, active: keys.active, onInputKeydown, onFocusOut,
        };
    },
    template: `
        <div class="tag-input-container text-start position-relative" @focusout="onFocusOut">
            <label v-if="inline" class="form-label-styled">[[ label ]]</label>
            <div v-if="inline" class="v2cf" :class="{ 'is-open': isDropdownOpen }" @click="$refs.tin && $refs.tin.focus()">
                <i class="fas fa-tags v2cf-icon"></i>
                <span v-for="tag in modelValue" :key="tag.id" class="v2chip" :style="{ '--chip': tag.color || '#6c757d' }">
                    <span class="v2chip-dot"></span>[[ tagLabel(tag.name) ]]
                    <button type="button" class="v2chip-x" aria-label="Remove" @click.stop="toggleTag(tag)">×</button>
                </span>
                <input ref="tin" type="text" v-model="searchQuery" @focus="openDropdown" @click="openDropdown" @keydown="onInputKeydown"
                    @keydown.backspace="!searchQuery && modelValue.length && toggleTag(modelValue[modelValue.length - 1])"
                    role="combobox" aria-autocomplete="list" :aria-expanded="isDropdownOpen ? 'true' : 'false'"
                    class="v2cf-input" :placeholder="modelValue.length ? 'Add…' : placeholder">
                <span v-if="isLoading || isSearching" class="spinner-border spinner-border-sm text-primary"></span>
                <button type="button" class="v2cf-caret" title="Show tag panel" @click.stop="toggleDropdown"><i class="fas fa-chevron-down" :class="{ 'is-up': isDropdownOpen }"></i></button>
            </div>
            <label v-if="!inline" class="form-label fw-bold text-muted small text-uppercase">[[ label ]]</label>

            <div v-if="!inline" class="input-group shadow-sm rounded-3 border" style="border-width:2px; background: var(--card-bg-color)">
                <span class="input-group-text border-0" style="background: var(--card-bg-color); cursor:pointer">
                    <i class="fas fa-tags small" style="color: #0d6efd"></i>
                </span>
                <input type="text" v-model="searchQuery" @focus="openDropdown" @click="openDropdown" @keydown="onInputKeydown"
                    role="combobox" aria-autocomplete="list" :aria-expanded="isDropdownOpen ? 'true' : 'false'"
                    class="form-control border-0 shadow-none px-2"
                    :placeholder="placeholder"
                    style="height:46px; background: var(--card-bg-color); color: var(--text-color)">
                <div v-if="isLoading || isSearching" class="input-group-text border-0" style="background: var(--card-bg-color)">
                    <div class="spinner-border spinner-border-sm text-primary"></div>
                </div>
                <span role="button" tabindex="0" @click.stop="toggleDropdown" @keydown.enter.stop="toggleDropdown"
                    class="input-group-text border-0" title="Show tag panel"
                    style="background: var(--card-bg-color); cursor:pointer">
                    <i class="fas fa-chevron-down small"
                       :style="{ color: 'var(--subtle-text-color)', transition: 'transform .15s', transform: isDropdownOpen ? 'rotate(180deg)' : 'none' }"></i>
                </span>
            </div>

            <!-- Dropdown -->
            <div v-if="isDropdownOpen" @click.stop @mousedown.prevent ref="listEl"
                 class="dropdown-menu show shadow-lg border-0 p-3 w-100 mt-1"
                 style="max-height:450px; overflow-y:auto; z-index:1060; min-width:350px; background: var(--card-bg-color); border-radius:12px;">

                <!-- Search results -->
                <div v-if="searchQuery">
                    <div v-if="isSearching && !filteredSuggestions.length" class="text-center py-4">
                        <div class="spinner-border spinner-border-sm text-primary"></div>
                    </div>
                    <div v-for="(tag, i) in filteredSuggestions" :key="tag.id" @click.stop="toggleTag(tag)"
                         :data-cb-index="i" @mouseenter="active = i"
                         class="dropdown-item rounded-2 py-2 d-flex align-items-center justify-content-between cursor-pointer mb-1 border"
                         :class="{ 'border-primary bg-primary-subtle': isTagSelected(tag.id), 'cb-hl': i === active }"
                         style="cursor:pointer">
                        <span class="tag-split shadow-sm">
                            <span class="tag-left" v-html="mapIcon(tag.icon)"></span>
                            <span class="tag-right" :style="{ backgroundColor: tag.color || '#6c757d' }">
                                <span :style="{ color: getTextColor(tag.color || '#6c757d') }" class="fw-bold">
                                    [[ tagLabel(tag.name) ]]
                                </span>
                            </span>
                        </span>
                        <div class="d-flex align-items-center gap-2">
                            <i v-if="isTagSelected(tag.id)" class="fas fa-check-circle text-primary"></i>
                            <small :class="tag.visibility === 'public' ? 'text-success' : 'text-danger'">
                                <i :class="tag.visibility === 'public' ? 'fas fa-eye' : 'fas fa-eye-slash'"></i>
                            </small>
                        </div>
                    </div>
                    <div v-if="!isSearching && filteredSuggestions.length === 0 && !allowCreate" class="text-center py-4">
                        <i class="fas fa-search fa-2x mb-2 opacity-25 d-block" style="color: var(--text-color)"></i>
                        <p class="fw-bold small mb-0" style="color: var(--text-color)">No tags found.</p>
                    </div>

                    <!-- Ad-hoc creation (allowCreate only) — offered once nothing
                         in the catalog matches the raw query as typed. -->
                    <div v-if="!isSearching && filteredSuggestions.length === 0 && allowCreate" class="text-center py-3">
                        <i class="fas fa-tag fa-2x mb-2 opacity-25 d-block" style="color: var(--text-color)"></i>
                        <p class="fw-bold small mb-2" style="color: var(--text-color)">No matching tag yet.</p>
                        <button type="button" class="btn btn-sm btn-primary rounded-pill px-3" :disabled="isCreatingTags || !pendingCreateTokens.length"
                                @click.stop="createAndSelectTags">
                            <span v-if="isCreatingTags" class="spinner-border spinner-border-sm me-1"></span>
                            <i v-else class="fas fa-plus me-1"></i>
                            Create [[ pendingCreateTokens.map(n => '#' + n).join(', ') ]]
                        </button>
                        <p class="mb-0 mt-2" style="font-size:.72rem; color: var(--subtle-text-color);">
                            Tip: separate several with spaces or commas, e.g. "#linux #test #theo".
                        </p>
                        <p v-if="createTagsError" class="text-danger small mb-0 mt-2">[[ createTagsError ]]</p>
                    </div>
                </div>

                <!-- Type level -->
                <div v-else-if="!activeType">
                    <!-- Without this, a slow first fetch left the dropdown looking
                         empty/broken (neither the type rows nor "No tags available"
                         render while isLoading) — looked like clicking just did nothing. -->
                    <div v-if="isLoading" class="text-center py-4">
                        <div class="spinner-border spinner-border-sm text-primary"></div>
                    </div>
                    <template v-else>
                        <div v-for="(namespaces, type, i) in sortedGroupedTags" :key="type"
                             @click.stop="activeType = type" :data-cb-index="i" @mouseenter="active = i"
                             :class="{ 'cb-hl': i === active }"
                             class="p-2 rounded border d-flex align-items-center justify-content-between mb-2"
                             style="cursor:pointer">
                            <div class="d-flex align-items-center">
                                <i :class="type === 'Public' ? 'fas fa-eye text-success' : 'fas fa-eye-slash text-danger'" class="me-3"></i>
                                <span class="fw-bold" style="color: var(--text-color)">[[ type ]] Tags</span>
                            </div>
                            <i class="fas fa-chevron-right small opacity-50" style="color: var(--text-color)"></i>
                        </div>
                        <div v-if="Object.keys(sortedGroupedTags).length === 0" class="text-center py-3">
                            <p class="text-muted small fw-bold mb-0">No tags available.</p>
                        </div>
                    </template>
                </div>

                <!-- Namespace level -->
                <div v-else-if="!activeNamespace">
                    <button @click.stop="activeType = null" class="btn btn-sm text-primary p-0 fw-bold mb-2">
                        <i class="fas fa-chevron-left me-1"></i>Back
                    </button>
                    <div v-for="(folder, i) in sortedGroupedTags[activeType]" :key="folder.namespace"
                         @click.stop="openFolder(folder)" :data-cb-index="i" @mouseenter="active = i"
                         :class="{ 'cb-hl': i === active }"
                         class="p-2 rounded border d-flex align-items-center justify-content-between mb-2"
                         style="cursor:pointer">
                        <div class="d-flex align-items-center">
                            <i class="fas fa-folder text-primary opacity-75 me-3"></i>
                            <span class="fw-bold" style="color: var(--text-color)">[[ folder.label ]]</span>
                        </div>
                        <span class="badge rounded-pill border" style="background: var(--light-bg-color); color: var(--text-color)">[[ folder.count ]]</span>
                    </div>
                </div>

                <!-- Tag level -->
                <div v-else>
                    <div class="d-flex justify-content-between align-items-center mb-2">
                        <button @click.stop="closeFolder" class="btn btn-sm text-primary p-0 fw-bold">
                            <i class="fas fa-chevron-left me-1"></i>Back
                        </button>
                        <small class="text-uppercase fw-bold text-muted">[[ activeNamespace.label ]] · [[ activeNamespace.count ]]</small>
                    </div>
                    <div v-for="(tag, i) in folderTags" :key="tag.id"
                         @click.stop="toggleTag(tag)" :data-cb-index="i" @mouseenter="active = i"
                         class="dropdown-item rounded border mb-2 p-2 d-flex align-items-center justify-content-between"
                         :class="{ 'border-primary bg-primary-subtle shadow-sm': isTagSelected(tag.id), 'cb-hl': i === active }"
                         style="cursor:pointer">
                        <span class="tag-split shadow-sm">
                            <span class="tag-left" v-html="mapIcon(tag.icon)"></span>
                            <span class="tag-right" :style="{ backgroundColor: tag.color || '#6c757d' }">
                                <span :style="{ color: getTextColor(tag.color || '#6c757d') }">
                                    [[ tagLabel(tag.name) ]]
                                </span>
                            </span>
                        </span>
                        <i :class="isTagSelected(tag.id) ? 'fas fa-check-circle text-primary' : 'fas fa-plus-circle text-muted'"></i>
                    </div>
                    <div v-if="folderLoading" class="text-center py-3">
                        <div class="spinner-border spinner-border-sm text-primary"></div>
                    </div>
                    <button v-else-if="folderHasMore" type="button" @click.stop="loadFolderPage"
                            class="btn btn-sm btn-outline-primary rounded-pill w-100 fw-bold" style="font-size:.75rem;">
                        Load more
                    </button>
                </div>
            </div>

            <!-- Selected tags -->
            <div v-if="!inline" class="d-flex flex-wrap gap-2 mt-3">
                <span v-for="tag in modelValue" :key="tag.id" class="tag-split shadow-sm">
                    <span class="tag-left" v-html="mapIcon(tag.icon)"></span>
                    <span class="tag-right" :style="{ backgroundColor: tag.color || '#6c757d' }">
                        <span :style="{ color: getTextColor(tag.color || '#6c757d') }" class="fw-bold me-2">
                            [[ tagLabel(tag.name) ]]
                        </span>
                        <i class="fas fa-times-circle" style="cursor:pointer"
                           :style="{ color: getTextColor(tag.color || '#6c757d') }"
                           @click.stop="toggleTag(tag)"></i>
                    </span>
                </span>
            </div>
        </div>
    `
};

export default TagInput;