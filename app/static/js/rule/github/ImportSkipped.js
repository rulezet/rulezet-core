/**
 * ImportSkipped.js — the rules an import skipped because Rulezet already had them, and the rule each one matches
 * (GET /rule/import/<sid>/skipped, kept by the import: ImporterResult.skipped_rules). Search, format filter, pages;
 * a rule with the same id but another content shows its differences with the one in Rulezet (DiffViewer).
 *
 *   <import-skipped sid="…" :count="12"></import-skipped>
 *
 * Imports made before this list was kept have their count only: the component says so.
 * CSS: css/v2/rule/imports.css (isk-*).
 */
import FormatChip from '/static/js/rule/formatChip.js'
import DiffViewer from '/static/js/components/diff-viewer.js'
import PaginationComponent from '/static/js/rule/paginationComponent.js'

const REASONS = {
    same_content: ['fa-clone', 'Same content as'],
    same_id: ['fa-fingerprint', 'Same id as'],
    in_trash: ['fa-trash-can', 'Same content as a rule in the trash:'],
    conflict: ['fa-code-compare', 'Its name is already used by'],
    already_there: ['fa-clone', 'Already in Rulezet'],
}

export default {
    name: 'ImportSkipped',
    components: { 'format-chip': FormatChip, 'diff-viewer': DiffViewer, 'pagination-component': PaginationComponent },
    delimiters: ['[[', ']]'],
    props: {
        sid: { type: String, required: true },
        count: { type: Number, default: 0 },          // the import's own count (also for the old imports)
    },
    data() { return { items: [], total: 0, page: 1, perPage: 25, q: '', format: '', listed: true, loading: true, error: '', denied: false, open: null, diff: null } },
    computed: {
        pages() { return Math.max(1, Math.ceil(this.total / this.perPage)) },
        formats() { return [...new Set(this.items.map(i => i.format).filter(Boolean))] },
    },
    watch: { count() { this.load(1) } },
    mounted() { this.load(1) },
    methods: {
        reason(i) { return REASONS[i.reason] || REASONS.already_there },
        async load(page = 1) {
            this.loading = true; this.error = ''; this.page = page
            try {
                const p = new URLSearchParams({ page, per_page: this.perPage })
                if (this.q.trim()) p.set('q', this.q.trim())
                if (this.format) p.set('format', this.format)
                const res = await fetch(`/rule/import/${encodeURIComponent(this.sid)}/skipped?` + p)
                const d = await res.json().catch(() => ({}))
                if (res.status === 403) { this.denied = true; this.items = []; this.loading = false; return }
                if (!res.ok) throw new Error(d.message || `The list could not be read (${res.status}).`)
                this.items = d.skipped || []; this.total = d.total || 0; this.listed = d.listed !== false
            } catch (e) { this.error = e.message; this.items = [] }
            this.loading = false
        },
        search() { clearTimeout(this._t); this._t = setTimeout(() => this.load(1), 300) },
        async showDiff(i) {
            if (this.open === i) { this.open = null; return }
            this.open = i; this.diff = { loading: true }
            try {
                const d = await fetch('/rule/get_current_rule?rule_id=' + encodeURIComponent(i.rule_id)).then(r => r.json())
                this.diff = { left: (d.rule && d.rule.to_string) || '', right: i.content || '' }
            } catch { this.diff = { error: 'That rule could not be read.' } }
        },
    },
    template: `
<div class="isk">
    <p v-if="denied" class="isk-note"><i class="fas fa-lock"></i>Only the person who ran this import, admins and Git managers see what it skipped.</p>
    <p v-else-if="!listed && !count" class="isk-note"><i class="fas fa-circle-check"></i>Nothing was skipped: every rule found was new.</p>
    <p v-else-if="!listed" class="isk-note"><i class="fas fa-circle-info"></i>This import was made before Rulezet kept the list of skipped rules: only their number ([[ count ]]) is known.</p>
    <template v-else>
    <div class="isk-bar">
        <label class="isk-search"><i class="fas fa-magnifying-glass"></i><input v-model="q" type="search" placeholder="Search a rule, a file, the rule it matches…" @input="search"></label>
        <select v-if="formats.length > 1 || format" v-model="format" class="form-select isk-format" @change="load(1)">
            <option value="">All formats</option><option v-for="f in formats" :key="f" :value="f">[[ f ]]</option>
        </select>
        <span class="isk-total">[[ total.toLocaleString() ]] skipped</span>
    </div>
    <div v-if="loading" class="isk-sk"><span v-for="n in 5" :key="n" class="v2-sk" style="--h:46px;--r:9px"></span></div>
    <p v-else-if="error" class="isk-note isk-note--bad">[[ error ]]</p>
    <p v-else-if="!items.length" class="isk-note">[[ q || format ? 'No skipped rule matches.' : 'Nothing was skipped: every rule found was new.' ]]</p>
    <ul v-else class="isk-list">
        <li v-for="(i, n) in items" :key="n" :class="{ 'is-open': open === i }">
            <div class="isk-row">
                <format-chip :format="i.format" :plain="true"></format-chip>
                <div class="isk-main">
                    <b class="isk-name">[[ i.name ]]</b>
                    <small class="isk-path"><i class="fas fa-file-lines"></i>[[ i.path ]]</small>
                </div>
                <div class="isk-why">
                    <i class="fas" :class="reason(i)[0]"></i>[[ reason(i)[1] ]]
                    <a v-if="i.rule_id" :href="'/rule/detail_rule/' + i.rule_id" target="_blank">[[ i.rule_title || ('rule #' + i.rule_id) ]]</a>
                    <span v-if="i.reason === 'conflict' && !i.rule_id" class="isk-detail">[[ i.detail ]]</span>
                </div>
                <button v-if="i.content && i.rule_id" type="button" class="isk-diff" @click="showDiff(i)"><i class="fas fa-code-compare"></i>[[ open === i ? 'Hide' : 'Differences' ]]</button>
            </div>
            <div v-if="open === i" class="isk-diffbox">
                <div v-if="diff.loading" class="v2-sk" style="--h:160px;--r:9px"></div>
                <p v-else-if="diff.error" class="isk-note isk-note--bad">[[ diff.error ]]</p>
                <diff-viewer v-else :initial-left="diff.left" :initial-right="diff.right" left-label="In Rulezet" right-label="In this import"></diff-viewer>
            </div>
        </li>
    </ul>
    <pagination-component v-if="pages > 1" :current-page="page" :total-pages="pages" @change-page="load"></pagination-component>
    </template>
</div>`,
}
