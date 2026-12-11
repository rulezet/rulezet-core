/**
 * code-viewer.js — Syntax-highlighted code display component
 *
 * Props:
 *   code          String   (required) — source code to display
 *   language      String   — 'json' | 'javascript' | 'python' | 'bash' | 'sql'
 *                            | 'html' | 'css' | 'text' | 'auto'  (default: 'auto')
 *   title         String   — optional filename shown in header
 *   maxHeight     String   — CSS value, e.g. '500px' (default: '520px')
 *   foldable      Boolean  — enable JSON fold/unfold tree (default: true for JSON)
 *   showLines     Boolean  — show line numbers (default: true)
 *   showHeader    Boolean  — show the header bar at all (default: true); false = line numbers + code only
 *   showMeta      Boolean  — show the file name and language badge in the header (default: true);
 *                            false keeps only the search bar and the buttons on the right
 *
 * Features:
 *   - Syntax highlighting via highlight.js (lazy-loaded from /static/js/hljs.min.js)
 *   - JSON interactive tree: collapse/expand any object or array
 *   - Integrated search: real-time highlight, prev/next, match counter
 *   - Line numbers (sync-scrolled with code pane)
 *   - Word-wrap toggle
 *   - Copy to clipboard
 *   - Language badge + auto-detection
 *   - Colors adapt to every theme via CSS variables
 *
 * Usage:
 *   import CodeViewer from '/static/js/components/code-viewer.js'
 *   <code-viewer :code="source" language="json" title="config.json"></code-viewer>
 */

const { ref, computed, watch, onMounted, nextTick } = Vue

// ── highlight.js lazy loader ───────────────────────────────────────────────────
// Injects a <script> tag once, reuses window.hljs for all instances.

let _hljs_ready = null

async function register_extra_languages(hljs) {
    // Languages missing from the bundled hljs.min.js (a minimal custom build,
    // see KNOWN_HLJS_LANGS below) that this project ships its own grammar for.
    // Awaited before load_hljs() resolves, so callers never race a highlight
    // call against the registration.
    if (!hljs.getLanguage('yara')) {
        const { default: yaraLanguage } = await import('/static/js/components/hljs-yara.js')
        hljs.registerLanguage('yara', yaraLanguage)
    }
    if (!hljs.getLanguage('suricata')) {
        const { default: suricataLanguage } = await import('/static/js/components/hljs-suricata.js')
        hljs.registerLanguage('suricata', suricataLanguage)
    }
    if (!hljs.getLanguage('toml')) {
        const { default: tomlLanguage } = await import('/static/js/components/hljs-toml.js')
        hljs.registerLanguage('toml', tomlLanguage)
    }
    if (!hljs.getLanguage('seclang')) {
        const { default: seclangLanguage } = await import('/static/js/components/hljs-seclang.js')
        hljs.registerLanguage('seclang', seclangLanguage)
    }
}

function load_hljs() {
    if (_hljs_ready) return _hljs_ready
    if (window.hljs) {
        _hljs_ready = register_extra_languages(window.hljs).then(() => window.hljs)
        return _hljs_ready
    }
    _hljs_ready = new Promise((resolve, reject) => {
        const s = document.createElement('script')
        s.src = '/static/js/hljs.min.js'
        s.onload = () => register_extra_languages(window.hljs).then(() => resolve(window.hljs))
        s.onerror = () => reject(new Error('highlight.js failed to load'))
        document.head.appendChild(s)
    })
    return _hljs_ready
}

// ── HTML escaping ──────────────────────────────────────────────────────────────

function esc(s) {
    return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
}

// ── Search (same model as Vitrine core/search.js) ─────────────────────────────
// Marks are put in the RENDERED DOM (text nodes, entities decoded), never in the
// HTML string: Vue keeps them until the code itself changes, and moving to another
// match only switches a class — no re-render, so nothing cancels the scroll.
// A match spanning several highlight tokens gets several <mark>, same index.

const MAX_MATCHES = 5000

class TextSearch {
    constructor(root, skip) { this.root = root; this.skip = skip || ''; this.matches = []; this.current = -1 }

    run(query) {
        this.clear()
        if (!query || !this.root) return 0
        const skip = this.skip
        const walker = document.createTreeWalker(this.root, NodeFilter.SHOW_TEXT, {
            acceptNode: n => (skip && n.parentElement && n.parentElement.closest(skip)) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT,
        })
        const nodes = [], starts = []
        let text = ''
        for (let n = walker.nextNode(); n; n = walker.nextNode()) {
            if (!n.nodeValue) continue
            nodes.push(n); starts.push(text.length); text += n.nodeValue
        }
        const hay = text.toLowerCase(), q = query.toLowerCase(), found = []
        for (let k = hay.indexOf(q); k !== -1 && found.length < MAX_MATCHES; k = hay.indexOf(q, k + q.length)) found.push(k)
        const matches = found.map(() => [])
        // wrap from the end so the offsets still to do stay valid while nodes are split
        for (let m = found.length - 1; m >= 0; m--) {
            const start = found[m], end = start + q.length
            let i = find_node(starts, end - 1)
            while (i >= 0 && starts[i] + nodes[i].nodeValue.length > start) {
                const from = Math.max(start, starts[i]) - starts[i]
                const to = Math.min(end, starts[i] + nodes[i].nodeValue.length) - starts[i]
                if (to > from) matches[m].unshift(wrap_mark(nodes[i], from, to, m))
                i--
            }
        }
        this.matches = matches
        return matches.length
    }

    // makes match `index` the current one; returns its first mark
    go(index) {
        if (!this.matches.length) return null
        const n = this.matches.length, next = ((index % n) + n) % n
        for (const mk of this.matches[this.current] || []) mk.classList.remove('cv-match--focus')
        this.current = next
        for (const mk of this.matches[next]) mk.classList.add('cv-match--focus')
        return this.matches[next][0] || null
    }

    clear() {
        const parents = new Set()
        for (const group of this.matches) for (const mk of group) {
            const parent = mk.parentNode
            if (!parent) continue
            mk.replaceWith(...mk.childNodes)
            parents.add(parent)
        }
        for (const p of parents) p.normalize()
        this.matches = []; this.current = -1
    }
}

function find_node(starts, offset) {
    let lo = 0, hi = starts.length - 1
    while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (starts[mid] <= offset) lo = mid; else hi = mid - 1 }
    return lo
}

function wrap_mark(node, from, to, index) {
    const middle = node.splitText(from)
    middle.splitText(to - from)
    const mark = document.createElement('mark')
    mark.className = 'cv-match'
    mark.dataset.match = String(index)
    middle.replaceWith(mark)
    mark.appendChild(middle)
    return mark
}

// ── Auto-highlight (non-interactive) ────────────────────────────────────────────
// Independent from the search box: marks every occurrence of the given terms in
// orange, e.g. to show which YARA string patterns were found in a test. Terms are
// escaped and OR'd into one pass so overlapping/adjacent matches don't double-wrap.

function escape_re(s) {
    return String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

function inject_auto_marks(html, terms) {
    const list = (terms || []).filter(Boolean).map(String)
    if (!list.length) return html
    const pattern = list.map(escape_re).join('|')
    let re
    try { re = new RegExp(pattern, 'gi') } catch { return html }
    return html.replace(/>([^<]*)</g, (full, text) => {
        if (!text) return full
        const marked = text.replace(re, m => `<mark class="cv-match cv-match--auto">${m}</mark>`)
        return `>${marked}<`
    })
}

// ── JSON tree builder ──────────────────────────────────────────────────────────
// Builds a flat array of display lines with fold metadata.

function esc_str(s) {
    return String(s)
        .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
}

function build_json_tree(json_str) {
    let obj
    try { obj = JSON.parse(json_str) } catch { return null }

    const lines = []

    function walk(val, depth, key, is_last) {
        const ind = '  '.repeat(depth)
        const k = key !== null ? `<span class="cv-key">"${esc_str(String(key))}"</span><span class="cv-punct">: </span>` : ''
        const tail = is_last ? '' : '<span class="cv-punct">,</span>'

        if (val === null) {
            lines.push({ depth, type: 'leaf', html: `${ind}${k}<span class="cv-null">null</span>${tail}` })
        } else if (typeof val === 'boolean') {
            lines.push({ depth, type: 'leaf', html: `${ind}${k}<span class="cv-bool">${val}</span>${tail}` })
        } else if (typeof val === 'number') {
            lines.push({ depth, type: 'leaf', html: `${ind}${k}<span class="cv-num">${val}</span>${tail}` })
        } else if (typeof val === 'string') {
            lines.push({ depth, type: 'leaf', html: `${ind}${k}<span class="cv-str">"${esc_str(val)}"</span>${tail}` })
        } else if (Array.isArray(val)) {
            const open_idx = lines.length
            lines.push({
                depth, type: 'open', bracket: '[', open_idx, close_idx: -1,
                size: val.length, html: `${ind}${k}<span class="cv-punct">[</span>`
            })
            val.forEach((v, i) => walk(v, depth + 1, null, i === val.length - 1))
            lines[open_idx].close_idx = lines.length
            lines.push({ depth, type: 'close', open_idx, html: `${ind}<span class="cv-punct">]</span>${tail}` })
        } else {
            const keys = Object.keys(val)
            const open_idx = lines.length
            lines.push({
                depth, type: 'open', bracket: '{', open_idx, close_idx: -1,
                size: keys.length, html: `${ind}${k}<span class="cv-punct">{</span>`
            })
            keys.forEach((k2, i) => walk(val[k2], depth + 1, k2, i === keys.length - 1))
            lines[open_idx].close_idx = lines.length
            lines.push({ depth, type: 'close', open_idx, html: `${ind}<span class="cv-punct">}</span>${tail}` })
        }
    }

    walk(obj, 0, null, true)
    return lines
}

// ── Auto language detection ────────────────────────────────────────────────────

const KNOWN_HLJS_LANGS = new Set([
    'bash','c','cpp','css','diff','go','html','http','java','javascript','json',
    'kotlin','lua','markdown','nginx','php','plaintext','python','ruby','rust',
    'shell','sql','swift','typescript','xml','yaml','text',
    'yara',     // registered at runtime — see register_extra_languages() above
    'suricata', // registered at runtime — see register_extra_languages() above
    'toml',     // registered at runtime — see register_extra_languages() above
    'seclang',  // registered at runtime — see register_extra_languages() above (OWASP CRS / ModSecurity)
])

const LANG_ALIASES = {
    nse: 'lua',       // Nmap Script Engine = Lua
    sigma: 'yaml',    // Sigma rules are YAML
    atr: 'yaml',      // ATR format is YAML
    kunai: 'yaml',    // Kunai rules are YAML
    plum: 'yaml',     // Plum-Antibodies rules are YAML
    splunk: 'yaml',   // Splunk Security Content detections are YAML (SPL lives in the 'search' field)
    wazuh: 'xml',     // Wazuh rules are XML
    zeek: 'text',
    crs: 'seclang',   // OWASP CRS rules are ModSecurity SecLang
    nova: 'yara',     // NOVA rules use a YARA-like syntax (no dedicated grammar yet)
    kql: 'sql',       // KQL syntax is SQL-like
    elastic: 'toml',  // Elastic Security rules are TOML — see hljs-toml.js
    sagan: 'suricata',// Sagan shares Suricata's exact header/option grammar (issue #61)
}

function detect_language(code, hint) {
    if (hint && hint !== 'auto') {
        const mapped = LANG_ALIASES[hint] || hint
        return KNOWN_HLJS_LANGS.has(mapped) ? mapped : 'text'
    }
    const t = String(code || '').trimStart()
    if (/^[\[{]/.test(t)) {
        try { JSON.parse(code); return 'json' } catch { }
    }
    if (/^(def |class |import |from |#!.*python)/.test(t)) return 'python'
    if (/^(<!DOCTYPE|<html)/i.test(t)) return 'html'
    if (/^(SELECT|INSERT|UPDATE|DELETE|CREATE|DROP)/i.test(t)) return 'sql'
    if (/^(#!.*bash|#!.*sh|^\$\s)/.test(t) || /\$\(/.test(t)) return 'bash'
    if (/^(const |let |var |function |import |export |=>)/.test(t)) return 'javascript'
    return 'text'
}

// ── Component ──────────────────────────────────────────────────────────────────

export default {
    name: 'CodeViewer',

    props: {
        code: { type: String, required: true },
        language: { type: String, default: 'auto' },
        title: { type: String, default: '' },
        maxHeight: { type: String, default: '520px' },
        foldable: { type: Boolean, default: true },
        showLines: { type: Boolean, default: true },
        showMeta: { type: Boolean, default: true },
        showHeader: { type: Boolean, default: true },
        initialSearch: { type: String, default: '' },
        // Non-interactive: terms always highlighted, independent of the search box
        // — e.g. the exact byte sequences a rule test matched.
        extraHighlights: { type: Array, default: () => [] },
        // Wrap long lines instead of pushing them into horizontal scroll —
        // on by default everywhere; pass :word-wrap="false" to opt out.
        wordWrap: { type: Boolean, default: true },
    },

    template: `
    <div class="cv-root">

        <!-- ── Header ──────────────────────────────────────────────── -->
        <div v-if="showHeader" class="cv-header">
            <div v-if="showMeta" class="cv-header-left">
                <span v-if="title" class="cv-title">
                    <i class="fas fa-file-code"></i> {{ title }}
                </span>
                <span class="cv-lang-badge" v-if="effective_lang !== 'text'">{{ effective_lang }}</span>
            </div>

            <div class="cv-header-center">
                <div class="cv-search-wrap">
                    <i class="fas fa-search cv-search-icon"></i>
                    <input
                        class="cv-search-input"
                        type="text"
                        placeholder="Search…"
                        v-model="search_term"
                        @input="typed = true"
                        @keydown.enter.exact.prevent="go_next_match"
                        @keydown.shift.enter.prevent="go_prev_match"
                        :class="{ 'cv-search-input--has-val': search_term }"
                    />
                    <span class="cv-search-count" v-if="search_term">
                        <template v-if="total_matches">{{ cur_match + 1 }} / {{ total_matches }}</template>
                        <template v-else>no match</template>
                    </span>
                    <button v-if="search_term" class="cv-search-clear" @click="search_term = ''; cur_match = 0">
                        <i class="fas fa-xmark"></i>
                    </button>
                </div>
                <div class="cv-search-nav" v-if="search_term && total_matches > 1">
                    <button class="cv-btn cv-btn--icon" @click="go_prev_match" title="Previous (Shift+Enter)">
                        <i class="fas fa-chevron-up"></i>
                    </button>
                    <button class="cv-btn cv-btn--icon" @click="go_next_match" title="Next (Enter)">
                        <i class="fas fa-chevron-down"></i>
                    </button>
                </div>
            </div>

            <div class="cv-header-right">
                <span class="cv-line-count">{{ line_count }} lines</span>

                <button
                    v-if="effective_lang === 'json' && foldable"
                    class="cv-btn cv-btn--sm"
                    :class="{ 'is-active': json_mode }"
                    @click="json_mode = !json_mode"
                    title="Toggle JSON tree view">
                    <i class="fas fa-diagram-project"></i>
                    <span>Tree</span>
                </button>

                <button
                    v-if="json_mode"
                    class="cv-btn cv-btn--sm"
                    @click="collapse_all"
                    title="Collapse all">
                    <i class="fas fa-minimize"></i>
                </button>
                <button
                    v-if="json_mode"
                    class="cv-btn cv-btn--sm"
                    @click="expand_all"
                    title="Expand all">
                    <i class="fas fa-maximize"></i>
                </button>

                <button class="cv-btn cv-btn--sm" @click="wrap = !wrap" :class="{ 'is-active': wrap }" title="Toggle word wrap">
                    <i class="fas fa-arrow-turn-down"></i>
                </button>

                <button class="cv-btn cv-btn--sm" @click="copy_code" title="Copy code">
                    <i :class="copied ? 'fas fa-check' : 'fas fa-copy'"></i>
                </button>
            </div>
        </div>

        <!-- ── Loading ───────────────────────────────────────────────── -->
        <div v-if="!hljs_ready" class="cv-loading">
            <i class="fas fa-spinner fa-spin"></i> Loading…
        </div>

        <!-- ── JSON tree mode ────────────────────────────────────────── -->
        <div v-else-if="json_mode && json_lines" class="cv-body" ref="body_ref" :style="{ maxHeight: maxHeight }">
            <div class="cv-gutter" v-if="showLines" aria-hidden="true">
                <div v-for="(line, i) in visible_json_lines" :key="i" class="cv-lnum">{{ i + 1 }}</div>
            </div>
            <pre class="cv-pre" :class="{ 'cv-pre--wrap': wrap }"><div
                v-for="(line, i) in visible_json_lines"
                :key="line.open_idx ?? ('l' + i)"
                class="cv-json-line"
                :class="'cv-json-line--d' + Math.min(line.depth, 8)"
                :data-match-line="i"
            ><button
                v-if="line.type === 'open'"
                class="cv-fold-btn"
                @click="toggle_fold(line.open_idx)"
                :title="collapsed.has(line.open_idx) ? 'Expand' : 'Collapse'">
                <i :class="collapsed.has(line.open_idx) ? 'fas fa-chevron-right' : 'fas fa-chevron-down'"></i>
            </button><span
                v-else
                class="cv-fold-spacer"></span><span
                class="cv-json-content"
                v-html="line.html"></span><span
                v-if="line.type === 'open' && collapsed.has(line.open_idx)"
                class="cv-fold-summary"
                @click="toggle_fold(line.open_idx)"
            > {{ line.bracket === '{' ? '{' : '[' }} <span class="cv-fold-count">{{ line.size }} {{ line.size === 1 ? 'item' : 'items' }}</span> {{ line.bracket === '{' ? '}' : ']' }}</span
            ></div></pre>
        </div>

        <!-- ── Plain highlight mode ──────────────────────────────────── -->
        <div v-else-if="hljs_ready" class="cv-body" ref="body_ref" :style="{ maxHeight: maxHeight }">
            <div class="cv-gutter" v-if="showLines" ref="gutter_ref" aria-hidden="true">
                <div v-for="n in line_count" :key="n" class="cv-lnum">{{ n }}</div>
            </div>
            <pre
                class="cv-pre"
                :class="{ 'cv-pre--wrap': wrap }"
                v-html="highlighted_with_extras"
                ref="pre_ref"
                @scroll="sync_gutter_scroll">
            </pre>
        </div>

    </div>
    `,

    setup(props) {

        // ── Core state ────────────────────────────────────────────────
        const hljs_ready = ref(false)
        const hljs_ref = ref(null)
        const wrap = ref(props.wordWrap)
        const copied = ref(false)
        const json_mode = ref(false)

        // ── Search ────────────────────────────────────────────────────
        const search_term = ref(props.initialSearch || '')
        const cur_match = ref(0)

        watch(() => props.initialSearch, v => { search_term.value = v || ''; cur_match.value = 0 })

        // ── JSON fold ─────────────────────────────────────────────────
        const collapsed = ref(new Set())

        // ── Refs ──────────────────────────────────────────────────────
        const body_ref = ref(null)
        const gutter_ref = ref(null)
        const pre_ref = ref(null)

        // ── Derived ───────────────────────────────────────────────────
        // Content can arrive with \r\n or lone \r line endings (rules ported
        // from Windows tooling or old malware-sample sets) — split('\n') alone
        // then treats the whole thing as one giant line. Normalize once, up
        // front, and read this everywhere instead of props.code directly.
        const normalized_code = computed(() => String(props.code ?? '').replace(/\r\n?/g, '\n'))

        const effective_lang = computed(() => detect_language(normalized_code.value, props.language))

        const line_count = computed(() => {
            if (!normalized_code.value) return 0
            return normalized_code.value.split('\n').length
        })

        // Highlight.js output (raw, no search marks)
        const highlighted_html = computed(() => {
            if (!hljs_ref.value) return esc(normalized_code.value)
            const lang = effective_lang.value
            if (lang === 'text') return esc(normalized_code.value)
            try {
                const res = hljs_ref.value.highlight(normalized_code.value, { language: lang, ignoreIllegals: true })
                return res.value
            } catch {
                try {
                    const res = hljs_ref.value.highlightAuto(normalized_code.value)
                    return res.value
                } catch {
                    return esc(normalized_code.value)
                }
            }
        })

        // Total matches for current search
        const total_matches = ref(0)

        // Auto-highlighted HTML (extraHighlights only, no interactive search yet)
        const highlighted_with_extras = computed(() => {
            const html = highlighted_html.value
            if (!props.extraHighlights || !props.extraHighlights.length) return html
            // Plain-text mode (e.g. YARA/text language): no HTML tags to anchor on —
            // match directly against the escaped code, escaping each term the same way.
            if (!html.includes('<')) {
                const terms = props.extraHighlights.filter(Boolean).map(t => esc(String(t)))
                if (!terms.length) return html
                let re
                try { re = new RegExp(terms.map(escape_re).join('|'), 'gi') } catch { return html }
                return html.replace(re, m => `<mark class="cv-match cv-match--auto">${m}</mark>`)
            }
            return inject_auto_marks(html, props.extraHighlights)
        })

        // JSON tree lines
        const json_lines = computed(() => {
            if (effective_lang.value !== 'json') return null
            return build_json_tree(normalized_code.value)
        })

        // Visible JSON lines (accounting for collapsed nodes)
        const visible_json_lines = computed(() => {
            const lines = json_lines.value
            if (!lines) return []
            if (!collapsed.value.size) return lines

            const result = []
            let skip_until = -1

            for (let i = 0; i < lines.length; i++) {
                const line = lines[i]

                if (i <= skip_until) {
                    // Inside a collapsed block — only show close bracket as hidden
                    if (i === skip_until) {
                        // skip_until is the close line — skip it too
                    }
                    continue
                }

                result.push(line)

                if (line.type === 'open' && collapsed.value.has(line.open_idx)) {
                    // Hide everything up to and including the matching close
                    skip_until = line.close_idx
                }
            }
            return result
        })

        // ── Search navigation ─────────────────────────────────────────
        let searcher = null

        // Re-run the search on the rendered code: after a new term, and after any
        // re-render that rebuilt the code (code / language / JSON tree / folds).
        // reveal: bring the current match into view (only for the user's own search,
        // so a search set by the initialSearch prop never moves the page).
        async function run_search(reveal = false) {
            await nextTick()
            if (searcher) searcher.clear()
            const root = body_ref.value
            searcher = root ? new TextSearch(root, '.cv-gutter, .cv-fold-btn, .cv-fold-summary') : null
            total_matches.value = searcher ? searcher.run(search_term.value) : 0
            if (cur_match.value >= total_matches.value) cur_match.value = 0
            show_match(reveal)
        }

        // As Vitrine core/code-view.js revealMatch: the browser scrolls the code pane
        // and, only if needed, the page ('nearest'), so the match is on screen.
        function show_match(reveal) {
            const mark = searcher && searcher.go(cur_match.value)
            if (!mark || !reveal) return
            // centre the match in the code pane (the element that scrolls inside the viewer)…
            let pane = mark.parentElement
            while (pane && pane !== body_ref.value?.parentElement && pane.scrollHeight <= pane.clientHeight) pane = pane.parentElement
            if (pane && pane !== body_ref.value?.parentElement) {
                const m = mark.getBoundingClientRect(), b = pane.getBoundingClientRect()
                pane.scrollTop += (m.top + m.height / 2) - (b.top + pane.clientHeight / 2)
            }
            // …then the page, so the match also sits in the middle of the screen
            mark.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'instant' })
        }

        function go_next_match() {
            if (!total_matches.value) return
            cur_match.value = (cur_match.value + 1) % total_matches.value
            show_match(true)
        }

        function go_prev_match() {
            if (!total_matches.value) return
            cur_match.value = (cur_match.value - 1 + total_matches.value) % total_matches.value
            show_match(true)
        }

        // Typing in the box (set by @input) reveals the first match
        const typed = ref(false)
        watch(search_term, () => {
            cur_match.value = 0
            const reveal = typed.value
            typed.value = false
            run_search(reveal)
        })

        // The code was re-rendered (v-html replaced): its marks are gone, put them back
        watch([highlighted_with_extras, visible_json_lines, json_mode, hljs_ready], () => {
            if (search_term.value) run_search(false)
        }, { flush: 'post' })

        // ── JSON fold controls ────────────────────────────────────────
        function toggle_fold(open_idx) {
            const s = new Set(collapsed.value)
            if (s.has(open_idx)) s.delete(open_idx)
            else s.add(open_idx)
            collapsed.value = s
        }

        function collapse_all() {
            const lines = json_lines.value
            if (!lines) return
            const s = new Set()
            lines.forEach(l => { if (l.type === 'open') s.add(l.open_idx) })
            collapsed.value = s
        }

        function expand_all() {
            collapsed.value = new Set()
        }

        // ── Inject search marks in JSON tree ──────────────────────────
        // Auto-enable JSON tree when language is JSON
        watch(effective_lang, (lang) => {
            if (lang === 'json' && props.foldable) json_mode.value = true
            else json_mode.value = false
        }, { immediate: true })

        // ── Gutter scroll sync ────────────────────────────────────────
        function sync_gutter_scroll() {
            if (pre_ref.value && gutter_ref.value) {
                gutter_ref.value.scrollTop = pre_ref.value.scrollTop
            }
        }

        // ── Copy ──────────────────────────────────────────────────────
        function copy_code() {
            navigator.clipboard?.writeText(props.code)
            copied.value = true
            setTimeout(() => { copied.value = false }, 1800)
        }

        // ── Load highlight.js ─────────────────────────────────────────
        onMounted(async () => {
            try {
                hljs_ref.value = await load_hljs()
                hljs_ready.value = true
            } catch (e) {
                hljs_ready.value = true // degrade gracefully: show plain text
            }
            if (search_term.value) run_search(false)
        })

        return {
            hljs_ready, wrap, copied, json_mode,
            search_term, cur_match, total_matches,
            collapsed,
            body_ref, gutter_ref, pre_ref,
            effective_lang, line_count,
            highlighted_with_extras,
            json_lines, visible_json_lines,
            go_next_match, go_prev_match, typed,
            toggle_fold, collapse_all, expand_all,
            sync_gutter_scroll,
            copy_code,
        }
    },
}
