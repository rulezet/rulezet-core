/**
 * ruleList.js — Reusable rule list component (card + table views)
 *
 * Modes:
 *   read    — view only, no selection
 *   select  — checkboxes + confirm button emitting send(ids)
 *   manage  — checkboxes + sticky bulk bar with configurable actions
 *
 * Both views include integrated filter panel and pagination.
 * Card style matches /rule/rules_list exactly.
 *
 * Props:
 *   mode                String   'read'|'select'|'manage'      default:'read'
 *   defaultView         String   'card'|'table'                default:'card'
 *   fetchUrl            String   paginated API endpoint        default:'/rule/data_table'
 *   source              String   Git repository source URL filter
 *   userId              Number   filter by owner
 *   currentUserId       Number   for OWNER badge
 *   currentUserIsAdmin  Boolean
 *   showFilters         Boolean  show filter panel             default:true
 *   showCreate          Boolean  show "New Rule" button        default:false
 *   canVote             Boolean                                default:false
 *   canFavorite         Boolean                                default:false
 *   canEdit             Boolean                                default:false
 *   extraRowActions     Array  [{ key, label, icon }]           default:[] — page-specific
 *                       per-rule buttons; clicking one emits row-action({ action: key, rule })
 *   canDelete           Boolean                                default:false
 *   bulkActions         Array    [{key,label,icon?,variant?}]  default:[]
 *   initialPerPage      Number                                 default:12
 *   hiddenFilters       Array    field keys to hide            default:[]
 *   initialFilters      Object   pre-filled filter values      default:{}
 *   voteFilter          String   'up' | 'down' | 'both': Liked / Disliked / Both switch in the toolbar (emits vote-filter)   default:null
 *   ids                 String|Array  pin listing to an explicit, fixed set of rule ids  default:null
 *   hasCveOnly          Boolean  pin listing to rules with a CVE (also read from ?has_cve=true)  default:false
 *   initialSort         String   default sort column when no ?sort in URL    default:''
 *   initialDir          String   default sort direction                      default:'asc'
 *
 * Events:
 *   create
 *   edit(rule)
 *   delete(rule)
 *   vote({ ruleId, type })           — voted; local state updated automatically
 *   favorite({ ruleId, isFavorited}) — toggled; local state updated automatically
 *   bulk-action({ action, ids, count, query })   — ids 'ALL' = every rule matching `query` (the filters as a query string)
 *   send(ids)
 *
 * Exposed:
 *   fetchData() — re-fetch current page from the outside
 */

import PaginationComponent      from '/static/js/rule/paginationComponent.js'
import MultiVulnerabilityFilter from '/static/js/vulnerability/multiVulnerabilityFilter.js'
import MultiSourceFilter        from '/static/js/rule/multiSourceFilter.js'
import MultiBranchFilter        from '/static/js/rule/multiBranchFilter.js'
import MultiLicenseFilter       from '/static/js/rule/multiLicenseFilter.js'
import MultiPlatformFilter      from '/static/js/rule/multiPlatformFilter.js'
import FormatSelect             from '/static/js/rule/formatSelect.js'
import MultiPersonFilter        from '/static/js/rule/multiPersonFilter.js'
import MultiTagFilter           from '/static/js/tags/multiTagFIlter.js'
import MultiRiskFilter          from '/static/js/tags/multiRiskFilter.js'
import MultiBinaryFilter        from '/static/js/tags/multiBinaryFilter.js'
import TagsDisplaysList         from '/static/js/tags/tagsDisplaysList.js'
import VulnerabilityDisplaysList from '/static/js/vulnerability/vulnerabilityDisplayList.js'
import UserChip                 from '/static/js/components/UserChip.js'
import CodeViewer               from '/static/js/components/code-viewer.js'
import RuleExportAction         from '/static/js/rule/ruleExportAction.js'
import { create_message }       from '/static/js/toaster.js'
import { renderMarkdown, hardenUserHtml } from '/static/js/sanitize.js'
import ReportModal              from '/static/js/components/ReportModal.js'
import IssueReport, { openIssueReport } from '/static/js/components/issue-report.js'
import MultiAttackFilter        from '/static/js/attack/multiAttackFilter.js'
import RuleFilterBrowser, { tagShort } from '/static/js/rule/ruleFilterBrowser.js'
import { mapIcon, getTextColor } from '/static/js/tags/utils/galaxie.js'
import AttackDisplayList        from '/static/js/attack/attackDisplayList.js'
import YaraMatchDetail           from '/static/js/rule_tester/YaraMatchDetail.js'
import { repoTreeUrl as gitTreeUrl, repoBlobUrl as gitBlobUrl } from '/static/js/components/git-links.js'
import FormatChip, { formatLook } from '/static/js/rule/formatChip.js'
import CollectionPicker          from '/static/js/components/CollectionPicker.js'
import WorkspacePicker           from '/static/js/components/WorkspacePicker.js'
import { MASCOT_ENABLED }       from '/static/js/components/mascot.js'

// Organisation badge (CIRCL by default): its repositories and members, fetched once per page
let _orgOwners = null
function loadOrgOwners() {
    if (!_orgOwners) {
        _orgOwners = fetch('/rule/org_badge_owners').then(r => r.ok ? r.json() : null)
            .then(d => d && { label: d.label, logo: d.logo, urls: new Set(d.urls || []), users: new Set(d.user_ids || []) })
            .catch(() => null)
    }
    return _orgOwners
}

const { ref, reactive, computed, watch, onMounted, onUnmounted, nextTick } = Vue

export default {
    name: 'RuleList',
    components: {
        IssueReport,
        PaginationComponent,
        MultiVulnerabilityFilter,
        MultiSourceFilter,
        MultiBranchFilter,
        MultiLicenseFilter,
        MultiPlatformFilter,
        FormatSelect,
        MultiTagFilter,
        MultiPersonFilter,
        MultiRiskFilter,
        MultiBinaryFilter,
        TagsDisplaysList,
        VulnerabilityDisplaysList,
        UserChip,
        CodeViewer,
        RuleExportAction,
        ReportModal,
        MultiAttackFilter,
        RuleFilterBrowser,
        AttackDisplayList,
        YaraMatchDetail,
        FormatChip,
        CollectionPicker,
        WorkspacePicker,
    },

    props: {
        mode:               { type: String,           default: 'read' },
        defaultView:        { type: String,           default: 'card' },
        fetchUrl:           { type: String,           default: '/rule/data_table' },
        source:             { type: String,           default: null },
        // Narrows to rules imported from this exact git branch (Rule.branch)
        // — combined with `source` on the GitHub repo detail page so an
        // admin can view just one branch's rules when a repo has more than
        // one imported. No effect when unset (most rules have no branch).
        branch:             { type: String,           default: null },
        // Pins the sidebar facet counts (tags/ATT&CK/vulnerabilities/licenses/person)
        // to a fixed author, the same way `source` already pins them to a fixed
        // source. Only used when there's no source to pin by (e.g. a rule with no
        // known source but a known author). No effect on any other page.
        authorContext:      { type: String,           default: '' },
        // Pins the listing to an explicit, fixed set of rule ids (backend
        // `/rule/data_table?ids=` support already existed; this just wires
        // it into the component) — e.g. showing exactly the N rules covered
        // by one bulk ownership grant, rather than a live filter.
        ids:                { type: [String, Array],  default: null },
        userId:             { type: [Number, String], default: null },
        currentUserId:      { type: [Number, String], default: null },
        currentUserIsAdmin: { type: Boolean,          default: false },
        showFilters:        { type: Boolean,          default: true },
        showCreate:         { type: Boolean,          default: false },
        // Small toolbar toggle, next to "New Rule" — filters the listing to
        // rules that already have a Rulezy (Rule Analysis) report. Off by
        // default so every other RuleList consumer is unaffected.
        showRulezyFilter:   { type: Boolean,          default: false },
        // how many CVE / ATT&CK chips a card shows before "+N" (the v2 page shows them all)
        cardChipsMax:       { type: Number,           default: 3 },
        // a click on a card's tag / ATT&CK / CVE chip or on its source / license / author adds it to the filters
        // (instead of opening the tag / technique / CVE page) — the v2 page turns it on
        chipsAddToFilter:   { type: Boolean,          default: false },
        canVote:            { type: Boolean,          default: false },
        canFavorite:        { type: Boolean,          default: false },
        canEdit:            { type: Boolean,          default: false },
        // Opt-in, page-local per-row buttons (e.g. bundle detail: "Show in
        // structure"). No effect on pages that don't pass it.
        extraRowActions:    { type: Array,            default: () => [] },
        canDelete:          { type: Boolean,          default: false },
        bulkActions:        { type: Array,            default: () => [] },
        initialPerPage:     { type: Number,           default: 12 },
        hiddenFilters:      { type: Array,            default: () => [] },
        initialFilters:     { type: Object,           default: () => ({}) },
        // 'up' | 'down' | 'both': shows the Liked / Disliked / Both switch in the toolbar (emits vote-filter)
        voteFilter:         { type: String,           default: null },
        csrfToken:          { type: String,           default: '' },
        currentUserIsAuthenticated: { type: Boolean,  default: false },
        // "Alert me for this search" link under the filters (read mode, logged in).
        showAlertButton:    { type: Boolean,          default: true },
        showExport:         { type: Boolean,          default: true },
        syncUrl:            { type: Boolean,          default: true },
        confirmDisabled:    { type: Boolean,          default: false },
        hiddenColumns:      { type: Array,            default: () => [] },
        // table columns off by default but still offered in the Columns picker (the v2 page passes some)
        defaultHiddenColumns: { type: Array,          default: () => [] },
        // how many tag / CVE / ATT&CK chips a table cell shows before "+N"
        tableChipsMax:      { type: Number,           default: 2 },
        // card descriptions rendered as markdown (marked + DOMPurify, sanitize.js) — the v2 page turns it on
        markdownDescriptions: { type: Boolean,        default: false },
        // Export / Bundle and "Alert me" in one bar (the v2 page); off = the classic two rows
        actionsBar:         { type: Boolean,          default: false },
        draggable:          { type: Boolean,          default: false },
        showStatus:         { type: Boolean,          default: false },
        // Opt-in, page-local extension: when true, each `rule` item is expected to
        // carry an embedded `test_result` ({ matched, score, execution_time_ms,
        // quality_hints, details, error }) — used by the Rule Tester's test detail
        // page only. No effect on any other page that doesn't pass this prop.
        showTestResults:    { type: Boolean,          default: false },
        // The payload the tests were run against — { type: 'hex'|'string'|..., value } —
        // enables the per-string "compare with your input" button. Optional.
        testInput:          { type: Object,            default: null },
        // Rule UUID to visually highlight + auto-scroll to once loaded (e.g. when
        // arriving from that rule's own Test History via ?rule_uuid=...). Optional.
        highlightUuid:      { type: String,             default: null },
        // Opt-in, page-local extension: when true, each `rule` item is expected
        // to carry an embedded `validation_risk` ({ hits, proposed_level,
        // proposed_color, upstream_level, upstream_color, mismatch }) — used by
        // the false-positive validation quarantine review page only. No effect
        // on any other page that doesn't pass this prop.
        showValidationRisk: { type: Boolean,            default: false },
        // Opt-in, page-local extension: when true, shows a small "relation"
        // badge per row (card view: top-right badge row; table view: its
        // own column) — used by the rule detail page's dedicated Linked
        // Rules page to say *how* each row relates to the rule being
        // viewed (e.g. "depends on" / "used by"), reusing this component's
        // own card/table rendering instead of a bespoke list. No effect on
        // any other page that doesn't pass this prop.
        showRelationType:   { type: Boolean,            default: false },
        // { [ruleId]: label } — the text shown by showRelationType's badge
        // for that row. Supplied by the parent (it already resolved the
        // relation rows and their direction-aware label — see
        // detail_rule_linked_rules.html) since this component has no
        // notion of rule-to-rule relations itself.
        relationLabels:     { type: Object,             default: () => ({}) },
        // Opt-in: one more fact on every row, read from the feed — { key: 'deleted_note', title: 'Deleted', icon: 'fa-solid fa-trash' }
        // (the trash: when and by whom). A badge on the cards, a column in the table.
        rowNote:            { type: Object,             default: null },
        // rules that cannot be opened (the trash: they are deleted): no link to their page, no ⋮ menu, no chevron; a click
        // on a row opens its content under it, and the page's own actions (extraRowActions) are the only buttons
        inert:              { type: Boolean,            default: false },
        // Shows a "N linked" badge (card view: top-right badge row; table
        // view: its own column) on any row whose rule.linked_rules_count is
        // > 0 — that field is always present on every /rule/data_table row
        // (see serialize_rules_for_data_table), this prop only controls
        // whether it can be rendered: it shows only while the "Has linked
        // rules" filter is on (linkedShown) — a link to that rule's Linked
        // Rules page, no effect on selection/filtering. :show-related-count=
        // "false" hides it for good on a page.
        showRelatedCount:   { type: Boolean,            default: true },
        // Turns on the native Risk-level + Binary rows inside this
        // component's OWN filter panel (right alongside Columns/Filters in
        // the toolbar) — the quarantine-review page's whole filter UI now
        // lives here instead of being hand-rolled by the parent page.
        // Filter state (selected risk level, selected binaries) is owned
        // internally, exactly like the built-in tags/sources/etc. filters.
        showValidationFilters: { type: Boolean,          default: false },
        // [{ level, label, color }] — the MISP false-positive taxonomy,
        // supplied by the parent (single source of truth for labels/colors)
        // since this component has no opinion on that taxonomy itself.
        validationRiskLevels: { type: Array,             default: () => [] },
        // Every distinct binary name across the WHOLE validation run, not
        // just this page's rules — the parent has the full run result
        // client-side already, this component only ever sees one page of it.
        validationBinaryOptions: { type: Array,          default: () => [] },
        // Opens on "Hide already-tagged" instead of everything mixed
        // together — reviewing a run is about what still needs a decision,
        // not what's already settled. Only an initial default: a URL that
        // already carries pending_only/resolved_only (a reload, a shared
        // link, the "Quarantined" KPI tile's resetFilters()) always wins.
        defaultPendingOnly: { type: Boolean,             default: false },
        // Pins the listing to rules that carry at least one CVE — used by the
        // dashboard's "Last CVEs" widget. Not exposed as a user-facing filter.
        hasCveOnly:         { type: Boolean,             default: false },
        // Default sort column/direction when the URL has none (e.g. embedded
        // widgets that don't want to touch the page's own URL via syncUrl).
        initialSort:        { type: String,              default: '' },
        initialDir:         { type: String,              default: 'asc' },
        // mode="select" only: seeds selectedIds/selectedRulesMap with rows a
        // parent already has picked elsewhere (e.g. RelatedRuleInput opening
        // this browser with rules already linked to the rule being edited),
        // so those show pre-checked and in the "N selected" picked panel
        // instead of being silently re-pickable as if they weren't chosen
        // yet. Seeded once at setup — a caller that needs to update this
        // after mount re-mounts the component (v-if toggle), same as every
        // current consumer already does when reopening a picker.
        preSelected:        { type: Array,                default: () => [] },
        // mode="select" only: hides the toolbar's own "Confirm (N)" button —
        // for a consumer that listens to the new 'toggle-select' emit and
        // already commits each pick/unpick live, that button (and its
        // "batch, then confirm" model) is redundant. Every other mode="select"
        // consumer (Task Scheduler, Workspace "Add Rules", bulk admin tools)
        // still gets it by default — they rely on the batch-then-confirm flow.
        showConfirmButton:  { type: Boolean,             default: true },
    },

    emits: ['create', 'edit', 'delete', 'vote', 'favorite', 'bulk-action', 'send', 'toggle-select', 'rule-drag-start', 'rule-drag-end', 'status-change', 'row-action', 'vote-filter'],

    // 'ruleType'/'onFilterChange' let a parent page drive the format filter
    // from outside (e.g. clicking a "12 YARA rules" stat elsewhere on the
    // page) via a template ref — same idea as 'fetchData' already being
    // exposed for an external refresh trigger.
    expose: [
        'fetchData', 'ruleType', 'onFilterChange', 'expandAll', 'collapseAll',
        // Let a parent page drive the validation risk/binary/pending filters
        // from outside (e.g. clickable KPI tiles in ValidationRunner's run
        // report) the same way ruleType already works for the format filter.
        'riskFilter', 'selectedBinaries', 'pendingOnly', 'resolvedOnly',
        'setPendingOnly', 'setResolvedOnly', 'resetFilters',
        // "Act on everything matching the current filters" from the parent
        // (e.g. the AI Rule Analysis page's "Analyse all matching rules").
        'selectableTotal', 'selectAllPages', 'emitSend',
    ],

    template: `
    <div class="rl-wrapper">
        <!-- "Create a report" window (one per page, components/issue-report.js) -->
        <issue-report></issue-report>

        <!-- ── Search, toolbar and the filters in use: stay on screen while the list scrolls ── -->
        <!-- only on a page of its own (the URL keeps the filters): never inside a modal, a widget or a detail page -->
        <div :class="{ 'rl-sticky': syncUrl }" :style="syncUrl ? { top: stickyTop + 'px' } : null">
        <!-- ── Line 1: the search bar (search · where · exact) ── -->
        <div class="rl-searchrow">
            <div class="rl-omni" data-tour="rl-search">
                <i class="fa-solid fa-magnifying-glass rl-omni__icon"></i>
                <input class="rl-omni__input" type="search" placeholder="Search rules…"
                       v-model="search" @input="onSearchInput" @keydown.esc="search && clearSearch()" aria-label="Search rules" />
                <button v-if="search" type="button" class="rl-omni__clear" @click="clearSearch" aria-label="Clear search">
                    <i class="fa-solid fa-xmark"></i>
                </button>
                <template v-if="showFilters">
                    <select v-if="!isFilterHidden('search_field')" v-model="searchField" class="rl-omni__in"
                            :class="{ 'is-set': searchField !== 'all' }" @change="onFilterChange" aria-label="Search in" title="Where the search looks">
                        <option value="all">All fields</option>
                        <option value="title">Title</option>
                        <option value="content">Content</option>
                        <option value="uuid">UUID / ID</option>
                    </select>
                    <button v-if="!isFilterHidden('exact_match')" type="button" class="rl-omni__exact"
                            :class="{ 'is-set': exactMatch }" :aria-pressed="exactMatch ? 'true' : 'false'"
                            title="Exact match" @click="exactMatch = !exactMatch; onFilterChange()">
                        <i class="fa-solid fa-equals"></i><span>Exact</span>
                    </button>
                </template>
            </div>
            <!-- New Rule -->
            <button v-if="showCreate" class="dt-toolbar-btn dt-toolbar-btn--primary rl-create-classic"
                    @click="$emit('create')">
                <i class="fas fa-file-circle-plus"></i>
                <span>New Rule</span>
            </button>

            <!-- Rulezy's picks (rules with an AI analysis) — just him, no
                 button chrome. Negative vertical margin keeps the bigger
                 avatar from stretching the toolbar row's height. -->
            <span v-if="showRulezyFilter && MASCOT_ENABLED" class="rulezy-say rulezy-say--left" role="button" tabindex="0"
                  style="margin:-8px 0;"
                  @click="aiAnalysisOnly = !aiAnalysisOnly"
                  @keydown.enter="aiAnalysisOnly = !aiAnalysisOnly"
                  :title="aiAnalysisOnly ? 'Showing only rules I analyzed' : ''">
                <img :src="aiAnalysisOnly ? '/static/images/rulezy/analyseRule.png' : '/static/images/rulezy/lookup.png'" alt="Rulezy"
                     class="rulezy-say__avatar" style="width:38px;height:38px;"
                     :class="{ 'rulezy-say__avatar--active': aiAnalysisOnly }">
                <span class="rulezy-say__bubble">{{ aiAnalysisOnly ? "Showing you the rules I've analyzed. Click me again to see everything." : "I've got my eye on a few of these. Click me to see which ones!" }}</span>
            </span>
        </div>

        <!-- ── Line 2: format, filters, scope, count | sort, view, columns, expand, per page ── -->
        <div class="rl-toolbar">
            <div class="rl-toolbar-left rl-qbar">
                <template v-if="showFilters">
                    <format-select v-if="!isFilterHidden('format')" v-model="ruleType" :formats="rulesFormats" @change="onFilterChange"></format-select>

                    <button type="button" class="rl-qbtn" data-tour="rl-filters-btn"
                            :class="{ 'is-set': browserCount > 0 }"
                            @click="openFilterBrowser($event.currentTarget)" aria-haspopup="dialog">
                        <i class="fa-solid fa-sliders"></i><span>Filters</span>
                        <span v-if="browserCount" class="rl-qbtn__badge">{{ browserCount }}</span>
                    </button>

                    <div v-if="currentUserIsAuthenticated && !numericUserId && !showValidationFilters" class="rl-seg" role="group" aria-label="Whose rules">
                        <button type="button" :class="{ on: !scopeMine }" @click="scopeMine && (scopeMine = false, onFilterChange())">
                            <i class="fa-solid fa-globe"></i> All
                        </button>
                        <button type="button" :class="{ on: scopeMine }" @click="!scopeMine && (scopeMine = true, onFilterChange())">
                            <i class="fa-solid fa-user"></i> Mine
                        </button>
                    </div>
                </template>

                <!-- opt-in (prop voteFilter): Liked / Disliked / Both switch, for a list of the user's votes (My rules → Likes) -->
                <div v-if="voteFilter" class="rl-seg" role="group" aria-label="Which votes">
                    <button type="button" :class="{ on: voteFilter === 'up' }" @click="voteFilter !== 'up' && $emit('vote-filter', 'up')">
                        <i class="fa-solid fa-thumbs-up"></i> Liked
                    </button>
                    <button type="button" :class="{ on: voteFilter === 'down' }" @click="voteFilter !== 'down' && $emit('vote-filter', 'down')">
                        <i class="fa-solid fa-thumbs-down"></i> Disliked
                    </button>
                    <button type="button" :class="{ on: voteFilter === 'both' }" @click="voteFilter !== 'both' && $emit('vote-filter', 'both')">
                        <i class="fa-solid fa-list"></i> Both
                    </button>
                </div>

                <span class="rl-qcount" :style="{ visibility: loading ? 'hidden' : null }"><!-- always there, hidden while loading: the controls never jump -->
                    <strong>{{ Number(total || 0).toLocaleString("en-US") }}</strong> rule<span v-if="total !== 1">s</span>
                </span>
            </div>

            <div class="rl-toolbar-right">
                <!-- the page's own filters (slot "filters"), on the count's line as on the other v2 lists -->
                <slot name="filters"></slot>
                <!-- Sort dropdown (card mode) -->
                <select data-tour="rl-sort" v-if="viewMode === 'card'" v-model="cardSort" class="rl-sort-select"
                        @change="onCardSortChange" aria-label="Sort rules">
                    <option value="newest">Newest</option>
                    <option value="oldest">Oldest</option>
                    <option value="most_likes">Most liked</option>
                    <option value="title_asc">A → Z</option>
                </select>

                <!-- View toggle -->
                <div data-tour="rl-view-toggle" class="dt-view-toggle" title="Switch view">
                    <button class="dt-view-btn" :class="{ 'dt-view-btn--active': viewMode === 'card' }"
                            @click="viewMode = 'card'" aria-label="Card view">
                        <i class="fas fa-rectangle-list"></i>
                    </button>
                    <button class="dt-view-btn" :class="{ 'dt-view-btn--active': viewMode === 'table' }"
                            @click="viewMode = 'table'" aria-label="Table view">
                        <i class="fas fa-table-cells-large"></i>
                    </button>
                </div>

                <!-- Column picker (table mode) — teleported to <body> so it can
                     never end up hidden behind the table, regardless of any
                     stacking-context/z-index the table (or an ancestor) sets up. -->
                <div v-if="viewMode === 'table'" class="dt-col-picker-wrap">
                    <button class="dt-toolbar-btn" ref="colPickerBtnRef"
                            :class="{ 'dt-toolbar-btn--active': showColPicker }"
                            @click.stop="toggleColPicker" aria-label="Toggle columns">
                        <i class="fas fa-table-columns"></i>
                        <span>Columns</span>
                    </button>
                </div>
                <!-- a card chip's menu (prop chipsAddToFilter): add to filter, a broader / narrower filter, its page -->
                <teleport to="body">
                    <ul v-if="chipMenu" class="dropdown-menu show shadow vdl-menu rl-chip-menu" :style="chipMenu.style" @click.stop>
                        <li class="rl-chip-menu__head">{{ chipMenu.title }}</li>
                        <li v-for="it in chipMenu.items" :key="it.label">
                            <a v-if="it.href" class="vdl-menu-item" :href="it.href"
                               :target="it.external ? '_blank' : null" :rel="it.external ? 'noreferrer' : null" @click="chipMenu = null">
                                <i :class="it.icon"></i> {{ it.label }}
                            </a>
                            <button v-else type="button" class="vdl-menu-item w-100 border-0 bg-transparent text-start"
                                    :disabled="it.disabled" @click="runChipMenuItem(it)">
                                <i :class="it.icon"></i> {{ it.label }}
                            </button>
                        </li>
                    </ul>
                </teleport>
                <teleport to="body">
                    <ul v-if="showColPicker && viewMode === 'table'"
                        class="dropdown-menu show shadow border-0 py-2"
                        :style="colPickerStyle" @click.stop>
                        <li v-for="col in TOGGLEABLE_COLS" :key="col.key">
                            <label class="dropdown-item rounded-2 d-flex align-items-center gap-2"
                                   style="cursor:pointer;font-size:.84rem;user-select:none;">
                                <input type="checkbox"
                                       :checked="colVisible[col.key]"
                                       @change="toggleColumn(col.key)" />
                                {{ col.label }}
                            </label>
                        </li>
                    </ul>
                </teleport>

                <!-- Expand / collapse all -->
                <button class="dt-toolbar-btn"
                        :class="{ 'dt-toolbar-btn--active': allExpanded }"
                        :title="allExpanded ? 'Collapse all' : 'Expand all'"
                        @click="allExpanded ? collapseAll() : expandAll()">
                    <i :class="allExpanded ? 'fas fa-compress-alt' : 'fas fa-expand-alt'"></i>
                    <span>{{ allExpanded ? 'Collapse' : 'Expand' }}</span>
                </button>

                <!-- Select-all / send (mode=select) -->
                <button v-if="mode === 'select' && showConfirmButton"
                        class="dt-toolbar-btn dt-toolbar-btn--primary"
                        :disabled="selectionCount === 0 || confirmDisabled"
                        @click="emitSend">
                    <i class="fas fa-check"></i>
                    <span>Confirm{{ selectionCount > 0 ? ' (' + selectionCount + ')' : '' }}</span>
                </button>

                <!-- Per-page (table mode) -->
                <div v-if="viewMode === 'table'" class="rl-per-page">
                    <span>Rows</span>
                    <select v-model="perPageModel" aria-label="Rows per page">
                        <option v-for="n in [10, 25, 50, 100]" :key="n" :value="n">{{ n }}</option>
                    </select>
                </div>

                <!-- v2 interface only (hidden in the classic one, shown by css/v2/rule/rule_list.css):
                     "New Rule" at the end of the display controls, where the bundle index has "New Bundle" -->
                <button v-if="showCreate" class="dt-toolbar-btn dt-toolbar-btn--primary rl-create-v2 d-none" @click="$emit('create')">
                    <i class="fas fa-file-circle-plus"></i>
                    <span>New Rule</span>
                </button>
            </div>
        </div>

        <!-- ── Filters in use: each filter with every value it holds, each value removable ── -->
        <div v-if="showFilters && (filterSummary.length || activeFilterCount > 0)" class="rl-fchips" data-tour="rl-fp-multi">
            <span class="rl-fchips__label">Filtered by</span>
            <span v-for="c in filterSummary" :key="c.key" class="rl-fgroup">
                <button type="button" class="rl-fgroup__head" :title="'Change ' + c.label"
                        @click="openFilterBrowser($event.currentTarget, c.key)">
                    <img v-if="c.logo" :src="c.logo" alt="" class="rl-tchip__logo">
                    <i v-else :class="c.icon"></i>{{ c.label }}
                </button>
                <span v-for="v in c.values" :key="v.value" class="rl-fval" :title="v.title">
                    <span v-if="v.look.tag" class="tag-split rl-fval__tag">
                        <span v-if="v.look.tag.icon" class="tag-left" v-html="mapIcon(v.look.tag.icon)"></span>
                        <span class="tag-right" :style="{ backgroundColor: v.look.tag.color, color: getTextColor(v.look.tag.color) }">{{ v.label }}</span>
                    </span>
                    <template v-else>
                        <span v-if="v.look.icon" class="rfb-logo rfb-logo--sm" :style="{ '--brand': v.look.color || '#0d6efd' }"><i :class="v.look.icon"></i></span>
                        <span class="rl-fval__text">{{ v.label }}</span>
                    </template>
                    <button type="button" class="rl-fval__x" @click="removeFilterValue(c.key, v.value)" :aria-label="'Remove ' + v.label">
                        <i class="fa-solid fa-xmark"></i>
                    </button>
                </span>
                <button v-if="!c.values.length" type="button" class="rl-fval__x" @click="removeFilter(c.key)" :aria-label="'Remove ' + c.label">
                    <i class="fa-solid fa-xmark"></i>
                </button>
            </span>
            <button type="button" class="rl-fchips__clear" @click="resetFilters">
                <i class="fa-solid fa-rotate-left"></i> Clear all
            </button>
            <!-- select / manage modes: the selection = every rule these filters match (follows them while set) -->
            <button v-if="isSelectable && selectableTotal > 0" type="button" class="rl-fchips__select"
                    :class="{ 'is-on': allPagesSelected }" @click="allPagesSelected ? clearSelection() : selectAllPages()"
                    :title="allPagesSelected ? 'Clear the selection' : 'Select every rule these filters match, on every page'">
                <i :class="allPagesSelected ? 'fa-solid fa-square-check' : 'fa-regular fa-square-check'"></i>
                <template v-if="allPagesSelected">{{ Number(selectableTotal).toLocaleString('en-US') }} matching rules selected</template>
                <template v-else>Select the {{ Number(selectableTotal).toLocaleString('en-US') }} matching rules</template>
            </button>
        </div>
        </div>

        <template v-if="showFilters">
            <rule-filter-browser ref="filterBrowser" :kinds="browserKinds" :model-value="browserValue"
                :filter-context="facetContextParams" :user-id="numericUserId" :source-rules="source || ''"
                @apply="onBrowserApply"></rule-filter-browser>


            <!-- ── Export / Bundle — visible only when at least one filter is active ── -->
            <div data-tour="rl-fp-export" v-if="showExport && hasActiveFilters" class="rl-fp-export-row"
                 :class="{ 'rl-actions-bar': actionsBar }">
                <span v-if="actionsBar" class="rl-actions-bar__text">
                    <i class="fa-solid fa-filter"></i> These results can be downloaded, turned into a bundle or followed
                </span>
                <a v-if="actionsBar && showAlertButton && currentUserIsAuthenticated && mode === 'read' && alertUrl"
                   :href="alertUrl" class="rl-actions-bar__alert">
                    <i class="fa-solid fa-bell"></i> Alert me for this search
                </a>
                <rule-export-action
                    :search-query="search"
                    :sort-by="sortKey"
                    :rule-type="ruleType"
                    :selected-sources="selectedSources"
                    :selected-vulnerabilities="selectedVulns"
                    :selected-licenses="selectedLicenses"
                    :selected-tags="selectedTags"
                    :total-rules="exportTotalRules"
                    :rule-ids="exportRuleIds"
                    :filter-query="exportFilterQuery"
                    :csrf-token="csrfToken"
                    :current-user-is-authenticated="currentUserIsAuthenticated ? 'True' : 'False'"
                    :start-view="exportActionView"
                    modal-id="rl-export-modal">
                </rule-export-action>
            </div>
        </template>
        <!-- the same Export / Bundle window, without its button, for the bulk "Download" / "Add to bundle" of
             picked rules when the filter row above is not shown (no filter active, or no filter panel) -->
        <rule-export-action v-if="!(showFilters && showExport && hasActiveFilters) && (selectedIds.size || allPagesSelected)"
            :show-button="false"
            :search-query="search" :sort-by="sortKey" :rule-type="ruleType"
            :selected-sources="selectedSources" :selected-vulnerabilities="selectedVulns"
            :selected-licenses="selectedLicenses" :selected-tags="selectedTags"
            :total-rules="exportTotalRules" :rule-ids="exportRuleIds" :filter-query="exportFilterQuery"
            :csrf-token="csrfToken" :current-user-is-authenticated="currentUserIsAuthenticated ? 'True' : 'False'"
            :start-view="exportActionView" modal-id="rl-export-modal">
        </rule-export-action>

        <!-- ── "Alert me" — turn the current filters into a saved alert ── -->
        <div v-if="showAlertButton && currentUserIsAuthenticated && mode === 'read' && alertUrl
                    && !(actionsBar && showFilters && showExport && hasActiveFilters)"
             class="rl-alert-row">
            <span class="rl-alert-hint">
                <i class="fa-solid fa-satellite-dish me-1"></i>Want to hear about new rules like these?
            </span>
            <a :href="alertUrl" class="btn btn-sm btn-outline-primary rounded-pill px-3">
                <i class="fa-solid fa-bell me-1"></i>Alert me for this search
            </a>
        </div>

        <!-- ── Select-all-pages banner ── -->
        <div v-if="showSelectBanner" class="rl-select-banner">
            <span v-if="!allPagesSelected">
                All {{ pageSelectableItems.length }} rules on this page are selected.
            </span>
            <span v-else>All {{ selectableTotal }} rules are selected.</span>
            <button v-if="!allPagesSelected" class="rl-select-banner-btn" @click="selectAllPages">
                Select all {{ selectableTotal }} rules
            </button>
            <button class="rl-select-banner-btn" @click="clearSelection">Clear selection</button>
        </div>

        <!-- ── Selected rules panel ── -->
        <!-- (rl-picked-panel--all: every page selected, manage mode — hidden in the classic interface, where the
             bottom bar carries the actions; the v2 one keeps this panel stuck at the top with the actions in it) -->
        <div v-if="(!allPagesSelected && selectedRulesList.length) || (isSelectable && allPagesSelected)" class="rl-picked-panel"
             :class="{ 'rl-picked-panel--all': allPagesSelected, 'rl-picked-panel--manage': mode === 'manage' }">
            <div class="rl-picked-header">
                <span class="rl-picked-title">
                    <i class="fas fa-check-square me-1"></i>
                    {{ allPagesSelected ? selectionCount : selectedRulesList.length }} rule{{ (allPagesSelected ? selectionCount : selectedRulesList.length) !== 1 ? 's' : '' }} selected
                </span>
                <!-- v2 interface only (hidden in the classic one, shown by css/v2/rule/rule_list.css instead of the
                     bottom bar): the bulk actions of manage mode, at the top -->
                <div v-if="showBulkBar" class="rl-picked-bulk d-none">
                    <button v-if="!allPagesSelected && selectableTotal > selectionCount" type="button" class="rl-picked-selall" @click="selectAllPages">
                        Select all {{ selectableTotal }}
                    </button>
                    <button v-for="action in bulkActions" :key="action.key" type="button" class="rl-picked-act"
                            :class="{ 'rl-picked-act--danger': action.variant === 'danger' }" @click="emitBulkAction(action.key)">
                        <i :class="'fa-solid ' + action.icon"></i>{{ action.label }}
                    </button>
                </div>
                <!-- mode="select": what can be done with the picked rules, right here -->
                <div v-if="mode === 'select' && currentUserIsAuthenticated" class="rl-picked-actions">
                    <button type="button" class="rl-picked-act" @click="emitBulkAction('download')"><i class="fa-solid fa-download"></i>Download</button>
                    <button type="button" class="rl-picked-act" @click="emitBulkAction('bundle')"><i class="fa-solid fa-layer-group"></i>Add to bundle</button>
                    <template v-if="currentUserIsAuthenticated">
                        <button type="button" class="rl-picked-act" @click="openPickerFor(Array.from(selectedIds), 'folder')"><i class="fa-solid fa-folder-plus"></i>Add to folder</button>
                        <button type="button" class="rl-picked-act" @click="openPickerFor(Array.from(selectedIds), 'workspace')"><i class="fa-solid fa-briefcase"></i>Add to workspace</button>
                    </template>
                </div>
                <button class="rl-picked-clear" @click="clearSelection">
                    <i class="fas fa-xmark me-1"></i>Clear all
                </button>
            </div>
            <!-- more than 50: one line per format (logo, name, count) instead of every chip; the full list
                 only on demand, in a box that scrolls -->
            <!-- "all matching" selection: which filters it is made of (it follows them) -->
            <div v-if="allPagesSelected" class="rl-picked-filters">
                <span class="rl-picked-filters__label">Every rule matching</span>
                <template v-if="filterSummary.length">
                    <span v-for="c in filterSummary" :key="c.key" class="rl-picked-filter">
                        <b>{{ c.label }}</b> {{ c.values.length ? c.values.map(v => v.label).join(', ') : 'set' }}
                    </span>
                </template>
                <span v-else-if="search && search.trim()" class="rl-picked-filter"><b>Search</b> {{ search.trim() }}</span>
                <span v-else class="rl-picked-filter rl-picked-filter--none">no filter — the whole list</span>
                <span v-if="filterSummary.length && search && search.trim()" class="rl-picked-filter"><b>Search</b> {{ search.trim() }}</span>
            </div>
            <div v-else-if="selectedRulesList.length > 50 && !showAllPicked" class="rl-picked-chips">
                <span v-for="g in pickedByFormat" :key="g.format" class="rl-picked-chip rl-picked-chip--group" :style="{ '--fmt': fmtLook(g.format).color }">
                    <img v-if="fmtLook(g.format).logo" :src="fmtLook(g.format).logo" alt="" class="rl-picked-chip-logo">
                    <span class="rl-picked-chip-fmt">{{ fmtLook(g.format).title }}</span>
                    <span class="rl-picked-chip-n">{{ g.count }}</span>
                </span>
                <button class="rl-picked-more" @click="showAllPicked = true">Show the {{ selectedRulesList.length }} rules</button>
            </div>
            <template v-else-if="!allPagesSelected">
                <div class="rl-picked-chips" :class="{ 'rl-picked-chips--all': showAllPicked && selectedRulesList.length > 12 }">
                    <span v-for="rule in showAllPicked ? selectedRulesList : selectedRulesList.slice(0, 12)"
                          :key="rule.id" class="rl-picked-chip" :style="{ '--fmt': fmtLook(rule.format).color }" :title="rule.title">
                        <img v-if="rule.format && fmtLook(rule.format).logo" :src="fmtLook(rule.format).logo" alt="" class="rl-picked-chip-logo">
                        <span v-if="rule.format" class="rl-picked-chip-fmt">{{ fmtLook(rule.format).title }}</span>
                        <span class="rl-picked-chip-title">{{ rule.title }}</span>
                        <button class="rl-picked-chip-rm" @click="removeFromSelection(rule.id)" title="Remove">
                            <i class="fas fa-xmark"></i>
                        </button>
                    </span>
                </div>
                <button v-if="selectedRulesList.length > 12 && !showAllPicked"
                        class="rl-picked-more" @click="showAllPicked = true">
                    +{{ selectedRulesList.length - 12 }} more
                </button>
                <button v-if="showAllPicked && selectedRulesList.length > 12"
                        class="rl-picked-more" @click="showAllPicked = false">
                    Show less
                </button>
            </template>
        </div>

        <!-- ── Loading ── -->
        <div v-if="loading" class="rl-loading">
            <div class="spinner-border text-primary" role="status">
                <span class="visually-hidden">Loading…</span>
            </div>
            <!-- v2 interface only (hidden in the classic one, shown by css/v2/rule/rule_list.css instead of the spinner):
                 10 placeholder cards / 30 rows shaped like the real ones -->
            <div class="rlsk d-none" aria-hidden="true">
                <template v-if="viewMode === 'card'">
                    <div v-for="n in 10" :key="n" class="rlsk-card">
                        <div class="rlsk-rail"><span class="rlsk-b rlsk-pill"></span><span class="rlsk-b rlsk-votes"></span></div>
                        <div class="rlsk-body">
                            <span class="rlsk-b rlsk-title" :style="{ width: (38 + (n * 17) % 40) + '%' }"></span>
                            <span class="rlsk-b rlsk-meta"></span>
                            <div class="rlsk-code">
                                <span v-for="l in 6" :key="l" class="rlsk-b rlsk-line" :style="{ width: (22 + ((n + 3) * l * 13) % 60) + '%' }"></span>
                            </div>
                            <span class="rlsk-b rlsk-text"></span>
                            <span class="rlsk-b rlsk-text"></span>
                            <span class="rlsk-b rlsk-text" style="width:62%"></span>
                            <div class="rlsk-band">
                                <span class="rlsk-b rlsk-group" :style="{ width: (110 + (n * 23) % 90) + 'px' }"></span>
                                <span class="rlsk-b rlsk-group rlsk-group--grow"></span>
                            </div>
                        </div>
                    </div>
                </template>
                <div v-else class="rlsk-table">
                    <div v-for="n in 30" :key="n" class="rlsk-row">
                        <span class="rlsk-b" style="width:18px"></span>
                        <span class="rlsk-b" :style="{ width: (25 + (n * 11) % 25) + '%' }"></span>
                        <span class="rlsk-b" style="width:70px"></span>
                        <span class="rlsk-b" style="width:12%"></span>
                        <span class="rlsk-b" style="width:18%"></span>
                        <span class="rlsk-b" style="width:60px"></span>
                    </div>
                </div>
            </div>
        </div>

        <!-- ── Empty ── -->
        <div v-else-if="items.length === 0 && !loading" class="rl-empty">
            <div class="rl-empty-icon"><i class="fas fa-search"></i></div>
            <p class="mb-0">No rules found matching your search.</p>
        </div>

        <!-- ══════════════════════════════════════════════
             CARD VIEW
             ══════════════════════════════════════════════ -->
        <div v-else-if="viewMode === 'card'" class="rl-cards">

            <div class="card h-100 shadow-sm border-0 mb-4 rl-rule-card"
                 v-for="rule in items" :key="rule.id"
                 :id="highlightUuid && rule.uuid === highlightUuid ? 'rl-highlight-target' : null"
                 :class="{ 'rl-rule-card--selected': isSelected(rule), 'rl-rule-card--highlighted': highlightUuid && rule.uuid === highlightUuid, 'rl-rule-card--resolved': isResolved(rule) }">

                <div class="premium-accent-line"></div>
                <div class="card-watermark-list" v-show="!expandedIds.has(rule.id)">
                    <i class="fa-solid fa-shield-halved"></i>
                </div>

                <!-- Loud, unmissable "already handled" banner — the small
                     check row further down is easy to miss once the card
                     is also dimmed, this isn't. -->
                <div v-if="isResolved(rule)" class="rl-resolved-banner">
                    <i class="fa-solid fa-circle-check"></i>
                    {{ rule.validation_risk && rule.validation_risk.dismissed ? 'Kept as-is — dismissed' : 'Already reviewed' }}
                </div>

                <!-- Badges top-right -->
                <div data-tour="rl-card-badges" class="position-absolute top-0 end-0 me-3 d-flex gap-2"
                     :style="{ zIndex: 2, marginTop: isResolved(rule) ? '2.5rem' : '.75rem' }">
                    <span v-if="showTestResults && rule.test_result" class="badge shadow-sm pt-1"
                          :class="rule.test_result.matched ? 'bg-success' : (rule.test_result.error ? 'bg-danger' : 'bg-secondary')">
                        <i class="fa-solid me-1" :class="rule.test_result.matched ? 'fa-check' : (rule.test_result.error ? 'fa-triangle-exclamation' : 'fa-xmark')"></i>
                        <template v-if="rule.test_result.score!=null">{{ Math.round((rule.test_result.score||0)*100) }}%</template>
                        <template v-else>{{ rule.test_result.matched ? 'MATCH' : 'NO MATCH' }}</template>
                    </span>
                    <span v-if="showValidationRisk && rule.validation_risk && rule.validation_risk.proposed_level"
                          class="badge rounded-pill shadow-sm pt-1"
                          :class="rule.validation_risk.mismatch ? 'border border-2 border-danger' : ''"
                          :style="{ background: rule.validation_risk.proposed_color || '#adb5bd', color: rlRiskTextColor(rule.validation_risk.proposed_color) }"
                          :title="rlRiskTitle(rule.validation_risk)">
                        <i v-if="rule.validation_risk.mismatch" class="fa-solid fa-triangle-exclamation me-1"></i>
                        {{ rule.validation_risk.proposed_level }}
                    </span>
                    <span v-if="showValidationRisk && rule.validation_risk && rule.validation_risk.mismatch"
                          class="badge rounded-pill shadow-sm pt-1 bg-danger"
                          :title="rlRiskTitle(rule.validation_risk)">
                        <i class="fa-solid fa-triangle-exclamation me-1"></i>Disagrees with rule's own claim
                    </span>
                    <span v-if="hasOrgBadge(rule)" role="button" tabindex="0"
                          class="rz-org-rule-badge rz-org-rule-badge--click" :data-rz-pop-title="orgOwners.label"
                          :data-rz-pop-text="'From a ' + orgOwners.label + ' git repository. Click: show every ' + orgOwners.label + ' rule.'"
                          @click.stop="filterByOrgBadge" @keydown.enter.stop="filterByOrgBadge">
                        <img v-if="orgOwners.logo" :src="orgOwners.logo" alt="">{{ orgOwners.label }}
                    </span>
                    <span v-if="isOwner(rule)" class="rz-role-chip rz-role-chip--owner"
                          data-rz-pop-title="Owner" data-rz-pop-text="You own this rule: you can edit or delete it."
                          data-rz-pop-icon="fa-crown" data-rz-pop-color="#198754">
                        <span class="rz-role-chip__icon"><i class="fa-solid fa-crown"></i></span>Owner
                    </span>
                    <span v-if="currentUserIsAdmin" class="rz-role-chip rz-role-chip--admin rl-badge-admin"
                          data-rz-pop-title="Admin" data-rz-pop-text="You are an admin: you have every right on this rule."
                          data-rz-pop-icon="fa-shield-halved" data-rz-pop-color="#d4a106">
                        <span class="rz-role-chip__icon"><i class="fa-solid fa-shield-halved"></i></span>Admin
                    </span>
                    <span v-if="rule.is_code_format" class="rz-role-chip rz-role-chip--code"
                          data-rz-pop-title="Code" data-rz-pop-text="Executable code, not a declarative detection rule."
                          data-rz-pop-icon="fa-code" data-rz-pop-color="#dc3545">
                        <span class="rz-role-chip__icon"><i class="fa-solid fa-code"></i></span>Code
                    </span>
                    <span v-if="showStatus"><div class="dropdown d-inline-block rl-status-pick" @click.stop>
                        <button type="button" class="rl-status-badge" :class="'rl-status--' + (rule.status || 'draft')"
                                :data-bs-toggle="canChangeStatus(rule) ? 'dropdown' : null" aria-expanded="false"
                                :title="canChangeStatus(rule) ? 'Lifecycle status — click to change' : 'Lifecycle status: ' + statusLabel(rule.status || 'draft')"
                                :aria-label="'Status: ' + statusLabel(rule.status || 'draft')">
                            <i :class="statusIcon(rule.status || 'draft')"></i>
                            {{ statusLabel(rule.status || 'draft') }}
                            <i v-if="canChangeStatus(rule)" class="fa-solid fa-caret-down rl-status-caret"></i>
                        </button>
                        <ul v-if="canChangeStatus(rule)" class="dropdown-menu rl-status-menu">
                            <li v-for="st in STATUS_ORDER" :key="st">
                                <button type="button" class="dropdown-item" :class="{ active: (rule.status || 'draft') === st }" @click="setStatus(rule, st)">
                                    <i :class="statusIcon(st)" class="rl-status-menu__icon" :data-status="st"></i>
                                    <span><b>{{ statusLabel(st) }}</b><small>{{ STATUS_HINTS[st] }}</small></span>
                                </button>
                            </li>
                        </ul>
                    </div></span>
                    <format-chip :format="rule.format" :can-filter="!isFilterHidden('format')"
                                 :active="ruleType === rule.format" @filter="filterByFormat"></format-chip>
                    <span v-if="showRelationType && relationLabels[rule.id]" class="badge rounded-pill shadow-sm pt-1"
                          style="background:rgba(13,110,253,.12); color:#0d6efd; border:1px solid rgba(13,110,253,.25);">
                        <i class="fa-solid fa-diagram-project me-1"></i>{{ relationLabels[rule.id] }}
                    </span>
                    <span v-if="rowNote && rule[rowNote.key]" class="rl-row-note" :title="rowNote.title"><i :class="rowNote.icon"></i>{{ rule[rowNote.key] }}</span>
                    <a v-if="linkedShown && rule.linked_rules_count > 0"
                       :href="'/rule/detail_rule/' + rule.id + '/linked_rules'" @click.stop
                       class="badge rounded-pill shadow-sm pt-1 text-decoration-none"
                       style="background:rgba(13,110,253,.12); color:#0d6efd; border:1px solid rgba(13,110,253,.25);"
                       :title="rule.linked_rules_count + ' linked rule' + (rule.linked_rules_count === 1 ? '' : 's')">
                        <i class="fa-solid fa-diagram-project me-1"></i>{{ rule.linked_rules_count }}
                    </a>
                </div>

                <div class="card-body d-flex flex-column p-4" :style="{ zIndex: 1, paddingTop: isResolved(rule) ? '2.75rem' : '' }">

                    <!-- Selection row — already-reviewed rules (opt-in via
                         showValidationRisk) get a fixed "done" marker
                         instead of a checkbox, so a bulk action can't be
                         re-applied to something already resolved and
                         "select all" doesn't silently re-scoop it up. -->
                    <div v-if="isResolved(rule)" class="rl-card-check-row rl-card-check-row--resolved mb-3">
                        <i class="fa-solid fa-circle-check text-success"></i>
                        <span class="rl-card-check-text text-success fw-semibold">Already tagged — reviewed</span>
                    </div>
                    <div v-else-if="isSelectable"
                         class="rl-card-check-row mb-3"
                         :class="{ 'rl-card-check-row--on': isSelected(rule) }"
                         @click.stop="toggleItem(rule)">
                        <input type="checkbox" class="rl-card-check-input"
                               :checked="isSelected(rule)"
                               @click.stop="toggleItem(rule)"
                               :aria-label="'Select ' + rule.title" />
                        <span class="rl-card-check-text">
                            {{ isSelected(rule) ? 'Selected' : 'Select this rule' }}
                        </span>
                        <i v-if="isSelected(rule)"
                           class="fas fa-check ms-auto text-primary"
                           style="font-size:.78rem;"></i>
                    </div>

                    <!-- Title + editor + date -->
                    <div data-tour="rl-card-title" class="mb-3 pe-5">
                        <h5 class="fw-bold mb-1">
                            <a :href="inert ? null : ruleHref(rule)"
                               class="fw-bold h5 border-start border-primary border-4 ps-3 custom-rule-link text-decoration-none d-block"
                               v-html="highlight(rule.title)">
                            </a>
                        </h5>
                        <div class="d-flex align-items-center gap-2 mt-2">
                            <template v-if="cardShows('editor')">
                                <user-chip
                                    :user-id="rule.user_id"
                                    :username="rule.editor"
                                    :avatar="rule.editor_avatar"
                                    size="xs">
                                </user-chip>
                                <span class="text-muted opacity-50">|</span>
                            </template>
                            <small class="text-muted">{{ fromNow(rule.last_modif) }}</small>
                            <!-- v2 interface only (hidden in the classic one, shown by css/v2/rule/rule_list.css): the quality score by the date -->
                            <small v-if="rule.quality_score !== null && rule.quality_score !== undefined" class="rl-meta-score-v2 d-none"
                                   :class="qualityBadgeClass(rule.quality_score)" :title="'Quality score: ' + rule.quality_score">
                                <i class="fa-solid fa-gauge-high"></i>{{ Math.round(rule.quality_score) }}
                            </small>
                        </div>
                    </div>

                    <!-- Rule preview: its first 4 lines, faded; a click opens the whole rule right here -->
                    <div v-if="!expandedIds.has(rule.id)" class="rl-card-preview mb-2" role="button" tabindex="0"
                         :title="rule.to_string ? 'Click to show the whole rule' : 'No content available'"
                         @click="toggleExpand(rule)" @keydown.enter.prevent="toggleExpand(rule)">
                        <code-viewer :show-meta="false" v-if="rule.to_string" class="rl-card-preview__code"
                            :code="previewOf(rule)"
                            :language="rule.format || 'auto'"
                            :title="rule.title"
                            :initial-search="contentSearch"
                            :extra-highlights="showTestResults ? matchedHighlightTerms(rule) : []"
                            :foldable="false"
                            :word-wrap="false"
                            max-height="none">
                        </code-viewer>
                        <p v-else class="text-muted small mb-0">No content available.</p>
                        <span class="rl-card-preview__more"><i class="fa-solid fa-chevron-down me-1"></i>Show the rule</span>
                    </div>
                    <!-- Rule content, opened from its preview (same place) -->
                    <div v-else class="rl-card-content mb-2">
                        <div v-if="showTestResults && rule.test_result" class="rl-expand-test-report">
                            <div class="rl-expand-test-report__title">
                                <i class="fa-solid fa-flask-vial"></i>
                                <span>Test report</span>
                                <span class="ms-auto badge" :class="rule.test_result.matched ? 'bg-success' : (rule.test_result.error ? 'bg-danger' : 'bg-secondary')">
                                    {{ rule.test_result.matched ? 'MATCHED' : (rule.test_result.error ? 'ERROR' : 'NO MATCH') }}
                                </span>
                                <span v-if="rule.test_result.score!=null" class="badge bg-dark">
                                    {{ Math.round((rule.test_result.score||0)*100) }}%
                                </span>
                                <span v-if="rule.test_result.execution_time_ms!=null" class="badge bg-dark">
                                    {{ rule.test_result.execution_time_ms }}ms
                                </span>
                            </div>
                            <div v-if="rule.test_result.error" class="rtr-hints px-0">
                                <div class="rtr-hint-item">
                                    <i class="fa-solid fa-circle-exclamation rtr-hint-icon" style="color:#dc3545;"></i>
                                    {{ rule.test_result.error }}
                                </div>
                            </div>
                            <yara-match-detail v-if="rule.format==='yara'"
                                :details="rule.test_result.details || {}"
                                :quality-hints="rule.test_result.quality_hints || []"
                                :test-input="testInput">
                            </yara-match-detail>
                            <div v-else-if="rule.test_result.quality_hints && rule.test_result.quality_hints.length" class="rtr-hints px-0">
                                <div v-for="hint in rule.test_result.quality_hints" :key="hint" class="rtr-hint-item">
                                    <i class="fa-solid fa-lightbulb rtr-hint-icon"></i>{{ hint }}
                                </div>
                            </div>
                            <p v-if="matchedHighlightTerms(rule).length" class="mb-0" style="font-size:.72rem;color:var(--subtle-text-color);">
                                <i class="fa-solid fa-arrow-down me-1"></i>The matched bytes are highlighted in blue in the rule content below.
                            </p>
                        </div>
                        <div v-if="showValidationRisk && rule.validation_risk && rule.validation_risk.matched_files && rule.validation_risk.matched_files.length" class="rl-expand-test-report">
                            <div class="rl-expand-test-report__title">
                                <i class="fa-solid fa-file-shield"></i>
                                <span>Fired on {{ rule.validation_risk.matched_files.length }} known-clean binar{{ rule.validation_risk.matched_files.length === 1 ? 'y' : 'ies' }}</span>
                            </div>
                            <div>
                                <span v-for="m in rule.validation_risk.matched_files" :key="m.path || m.file"
                                      class="badge me-1 mb-1" style="background:rgba(220,53,69,.1);color:#dc3545;font-size:.75rem;font-family:monospace;"
                                      :style="binaryBadgeStyle(m.file)"
                                      :title="m.path" @click.stop="toggleBinary(m.file)">
                                    {{ m.path || m.file }}
                                </span>
                            </div>
                        </div>
                        <code-viewer :show-meta="false" v-if="rule.to_string"
                            :code="rule.to_string"
                            :language="rule.format || 'auto'"
                            :title="rule.title"
                            :initial-search="contentSearch"
                            :extra-highlights="showTestResults ? matchedHighlightTerms(rule) : []"
                            :word-wrap="true"
                            max-height="380px">
                        </code-viewer>
                        <p v-else class="text-muted text-center py-3 mb-0 small">No content available.</p>
                        <div class="rl-card-preview__bar">
                            <button type="button" class="rl-card-preview__toggle" title="Show only the first lines again" @click="toggleExpand(rule)">
                                <i class="fa-solid fa-chevron-up me-1"></i>Hide the rule
                            </button>
                            <a v-if="!inert" :href="ruleHref(rule)" class="btn btn-primary btn-sm rounded-pill px-3 fw-semibold"
                               title="Open the page of this rule: its content, history, comments, quality, tests">
                                <i class="fas fa-eye me-1"></i>View details<i class="fas fa-arrow-right ms-1"></i>
                            </a>
                        </div>
                    </div>

                    <!-- Description -->
                    <div v-if="markdownDescriptions && rule.description && descHtml[rule.id] !== undefined"
                         data-tour="rl-card-desc" class="rl-card-desc rl-card-desc--md mb-2"
                         v-html="highlightHtml(descHtml[rule.id])"></div>
                    <p v-else data-tour="rl-card-desc" class="rl-card-desc mb-2"
                       style="-webkit-line-clamp:3;-webkit-box-orient:vertical;display:-webkit-box;overflow:hidden;">
                        <span v-html="highlight(rule.description || 'No description.')"></span>
                    </p>
                    <div v-if="showTestResults && rule.test_result && matchedStringCount(rule) !== null" class="mb-3">
                        <div style="font-size:.65rem;font-weight:700;text-transform:uppercase;letter-spacing:.05em;color:var(--subtle-text-color);margin-bottom:.25rem;">
                            <i class="fa-solid fa-magnifying-glass me-1"></i>Matched Strings
                        </div>
                        <span class="badge" style="background:rgba(13,110,253,.12);color:#0d6efd;font-size:.72rem;">
                            {{ matchedStringCount(rule) }} string{{ matchedStringCount(rule) === 1 ? '' : 's' }} matched
                        </span>
                    </div>
                    <div v-if="showValidationRisk && rule.validation_risk && rule.validation_risk.matched_files && rule.validation_risk.matched_files.length" class="mb-3">
                        <div style="font-size:.65rem;font-weight:700;text-transform:uppercase;letter-spacing:.05em;color:var(--subtle-text-color);margin-bottom:.25rem;">
                            <i class="fa-solid fa-file-shield me-1"></i>Fired on
                        </div>
                        <span v-for="m in rule.validation_risk.matched_files.slice(0, 3)" :key="m.path || m.file"
                              class="badge me-1 mb-1" style="background:rgba(220,53,69,.1);color:#dc3545;font-size:.72rem;font-family:monospace;"
                              :style="binaryBadgeStyle(m.file)"
                              :title="m.path" @click.stop="toggleBinary(m.file)">
                            {{ m.file }}
                        </span>
                        <span v-if="rule.validation_risk.matched_files.length > 3" class="badge me-1 mb-1 bg-secondary-subtle text-secondary-emphasis"
                              style="cursor:pointer;font-size:.72rem;" title="Show all in the expanded view below" @click.stop="toggleExpand(rule)">
                            +{{ rule.validation_risk.matched_files.length - 3 }} more
                        </span>
                    </div>

                    <!-- CVEs -->
                    <div data-tour="rl-card-cves" v-if="colVisible.cves" class="mb-2" @click.stop @click.capture="onCardChipClick($event, 'vulnerabilities')">
                        <vulnerability-displays-list object-type="rule" :object-id="rule.id" :max-visible="cardChipsMax"
                            :initial-vulnerabilities="rule.cves || []">
                        </vulnerability-displays-list>
                    </div>

                    <!-- ATT&CK techniques -->
                    <div data-tour="rl-card-attack" v-if="colVisible.attacks && rule.attacks && rule.attacks.length" class="mb-2" @click.stop @click.capture="onCardChipClick($event, 'attacks')">
                        <attack-display-list :initial-attacks="rule.attacks" :max-visible="cardChipsMax"></attack-display-list>
                    </div>

                    <!-- Platforms (Windows, Linux, AWS…): logo, colour and details (Windows · Sysmon…) -->
                    <div data-tour="rl-card-platforms" v-if="colVisible.platforms && rule.platforms && rule.platforms.length" class="rl-platforms mb-2" @click.stop>
                        <div v-for="p in rule.platforms" :key="p.label" class="dropdown vdl-item d-inline-block">
                            <button type="button" class="rl-platform" data-bs-toggle="dropdown" aria-expanded="false" :style="{ '--brand': p.color }"
                                    :title="(p.details.length ? p.label + ': ' + p.details.join(', ') : p.label) + ' — click for options'">
                                <i :class="p.icon"></i><span>{{ p.label }}</span>
                                <small v-if="p.details.length" class="rl-platform__detail">{{ p.details.join(' · ') }}</small>
                                <i class="fa-solid fa-caret-down rl-platform__caret"></i>
                            </button>
                            <ul class="dropdown-menu vdl-menu">
                                <li>
                                    <button type="button" class="vdl-menu-item w-100 border-0 bg-transparent text-start"
                                            :disabled="selectedPlatforms.includes(p.label)" @click="filterByPlatform(p.label)">
                                        <i class="fas fa-filter"></i>
                                        <span v-if="selectedPlatforms.includes(p.label)">Already filtering on {{ p.label }}</span>
                                        <span v-else>Add {{ p.label }} to filter</span>
                                    </button>
                                </li>
                                <li v-for="d in p.details" :key="d">
                                    <button type="button" class="vdl-menu-item w-100 border-0 bg-transparent text-start"
                                            :disabled="selectedPlatforms.includes(p.label + ':' + d)" @click="filterByPlatform(p.label + ':' + d)">
                                        <i class="fas fa-filter"></i>
                                        <span v-if="selectedPlatforms.includes(p.label + ':' + d)">Already filtering on {{ p.label }} · {{ d }}</span>
                                        <span v-else>Add {{ p.label }} · {{ d }} to filter</span>
                                    </button>
                                </li>
                                <template v-if="chipsAddToFilter">
                                    <li><hr class="dropdown-divider"></li>
                                    <li>
                                        <a class="vdl-menu-item" :href="'/coverage/platforms/' + encodeURIComponent(p.label)">
                                            <i class="fas fa-arrow-right"></i> View {{ p.label }}
                                        </a>
                                    </li>
                                    <li v-for="d in p.details" :key="'v' + d">
                                        <a class="vdl-menu-item" :href="'/coverage/platforms/' + encodeURIComponent(p.label + ':' + d)">
                                            <i class="fas fa-arrow-right"></i> View {{ p.label }} · {{ d }}
                                        </a>
                                    </li>
                                </template>
                            </ul>
                        </div>
                    </div>

                    <!-- Malware & tools (Ransomware · LockBit, Hacktool · Mimikatz…): kind, colour and families -->
                    <div data-tour="rl-card-malware" v-if="colVisible.malware && rule.malware && rule.malware.length" class="rl-platforms mb-2" @click.stop>
                        <div v-for="p in rule.malware" :key="p.label" class="dropdown vdl-item d-inline-block">
                            <button type="button" class="rl-platform" data-bs-toggle="dropdown" aria-expanded="false" :style="{ '--brand': p.color }"
                                    :title="(p.details.length ? p.label + ': ' + p.details.join(', ') : p.label) + ' — click for options'">
                                <i :class="p.icon"></i><span>{{ p.label }}</span>
                                <small v-if="p.details.length" class="rl-platform__detail">{{ p.details.join(' · ') }}</small>
                                <i class="fa-solid fa-caret-down rl-platform__caret"></i>
                            </button>
                            <ul class="dropdown-menu vdl-menu">
                                <li>
                                    <button type="button" class="vdl-menu-item w-100 border-0 bg-transparent text-start"
                                            :disabled="selectedMalware.includes(p.label)" @click="filterByMalware(p.label)">
                                        <i class="fas fa-filter"></i>
                                        <span v-if="selectedMalware.includes(p.label)">Already filtering on {{ p.label }}</span>
                                        <span v-else>Add {{ p.label }} to filter</span>
                                    </button>
                                </li>
                                <li v-for="d in p.details" :key="d">
                                    <button type="button" class="vdl-menu-item w-100 border-0 bg-transparent text-start"
                                            :disabled="selectedMalware.includes(p.label + ':' + d)" @click="filterByMalware(p.label + ':' + d)">
                                        <i class="fas fa-filter"></i>
                                        <span v-if="selectedMalware.includes(p.label + ':' + d)">Already filtering on {{ p.label }} · {{ d }}</span>
                                        <span v-else>Add {{ p.label }} · {{ d }} to filter</span>
                                    </button>
                                </li>
                                <template v-if="chipsAddToFilter">
                                    <li><hr class="dropdown-divider"></li>
                                    <li>
                                        <a class="vdl-menu-item" :href="'/coverage/malware/' + encodeURIComponent(p.label)">
                                            <i class="fas fa-arrow-right"></i> View {{ p.label }}
                                        </a>
                                    </li>
                                    <li v-for="d in p.details" :key="'v' + d">
                                        <a class="vdl-menu-item" :href="'/coverage/malware/' + encodeURIComponent(p.label + ':' + d)">
                                            <i class="fas fa-arrow-right"></i> View {{ p.label }} · {{ d }}
                                        </a>
                                    </li>
                                </template>
                            </ul>
                        </div>
                    </div>

                    <!-- Tags -->
                    <div data-tour="rl-card-tags" class="mb-3" @click.stop @click.capture="onCardChipClick($event, 'tags')">
                        <!-- a card has the room: most tags show, the rest behind "+N" -->
                        <tags-displays-list object-type="rule" :object-id="rule.id" :max-visible="12"
                            :initial-tags="rule.tags || []">
                        </tags-displays-list>
                    </div>

                    <!-- Metadata strip -->
                    <div data-tour="rl-card-meta" class="rl-card-meta">
                        <span class="rl-meta-item rl-meta-item--source" :title="chipsAddToFilter && rule.source ? 'Add to filter: ' + rule.source : rule.source"
                              :class="{ 'rl-meta-item--filter': chipsAddToFilter && rule.source }" @click="chipsAddToFilter && ($event.stopPropagation(), addToFilter('sources', rule.source))">
                            <i class="fas fa-link"></i>
                            <span>{{ rule.source || '—' }}</span>
                        </span>
                        <span class="rl-meta-item" :class="{ 'rl-meta-item--filter': chipsAddToFilter && rule.license && rule.license !== 'Unknown' }"
                              :title="chipsAddToFilter && rule.license && rule.license !== 'Unknown' ? 'Add to filter: ' + rule.license : null"
                              @click="chipsAddToFilter && ($event.stopPropagation(), rule.license !== 'Unknown' && addToFilter('licenses', rule.license))">
                            <i class="fas fa-scale-balanced"></i>
                            <span>{{ rule.license && rule.license !== 'Unknown' ? rule.license : 'No license' }}</span>
                        </span>
                        <span class="rl-meta-item">
                            <i class="fas fa-code-branch"></i>
                            <span>v{{ rule.version && rule.version !== 'Unknown' ? rule.version : '1.0' }}</span>
                        </span>
                        <span v-if="rule.author && rule.author !== 'Unknown'" class="rl-meta-item rl-meta-item--author"
                              :class="{ 'rl-meta-item--filter': chipsAddToFilter }" :title="chipsAddToFilter ? 'Add to filter: ' + rule.author : null"
                              @click="chipsAddToFilter && ($event.stopPropagation(), addToFilter('authors', rule.author))">
                            <i class="fas fa-user"></i>
                            <span>{{ rule.author }}</span>
                        </span>
                        <span class="rl-meta-item" :title="'Rule id: ' + rule.id">
                            <i class="fas fa-hashtag"></i>
                            <span v-html="highlight('' + rule.id)"></span>
                        </span>
                        <span class="rl-meta-item rl-meta-item--uuid" :title="rule.uuid">
                            <i class="fas fa-fingerprint"></i>
                            <span v-html="highlight(rule.uuid)"></span>
                        </span>
                        <span v-if="rule.original_uuid && rule.original_uuid !== 'Unknown' && rule.original_uuid !== rule.uuid"
                              class="rl-meta-item rl-meta-item--uuid" :title="'Original UUID: ' + rule.original_uuid">
                            <i class="fas fa-fingerprint" style="opacity:.6;"></i>
                            <span v-html="highlight(rule.original_uuid)"></span>
                        </span>
                    </div>

                    <!-- Footer: votes + actions -->
                    <div class="d-flex justify-content-between align-items-center pt-3 border-top mt-auto">

                        <!-- Votes -->
                        <div data-tour="rl-card-votes" v-if="colVisible.votes" class="btn-group shadow-sm border rounded-pill overflow-hidden">
                            <button @click="handleVote('up', rule)" :data-pending="rule._votePending === 'up' ? 'vote' : null" :data-fx="rule._voteFx === 'up' ? 'like' : null" :aria-busy="rule._votePending === 'up' || null\"
                                    class="btn btn-sm px-3 border-0 border-end border-light shadow-none btn-animate home-btn"
                                    :class="{ 'rl-vote-disabled': !canVote, 'rl-vote-btn--active-up': rule.user_vote === 'up' }"
                                    :title="canVote ? 'Upvote' : 'Login to vote'">
                                <i class="fas fa-thumbs-up me-1"></i>{{ rule.vote_up }}
                            </button>
                            <button @click="handleVote('down', rule)" :data-pending="rule._votePending === 'down' ? 'vote' : null" :data-fx="rule._voteFx === 'down' ? 'dislike' : null" :aria-busy="rule._votePending === 'down' || null\"
                                    class="btn btn-sm px-3 border-0 shadow-none btn-animate home-btn"
                                    :class="{ 'rl-vote-disabled': !canVote, 'rl-vote-btn--active-down': rule.user_vote === 'down' }"
                                    :title="canVote ? 'Downvote' : 'Login to vote'">
                                <i class="fas fa-thumbs-down me-1"></i>{{ rule.vote_down }}
                            </button>
                        </div>
                        <span v-else></span>

                        <span v-if="rule.quality_score !== null && rule.quality_score !== undefined"
                              class="badge rounded-pill" :class="qualityBadgeClass(rule.quality_score)"
                              style="font-size:.7rem;" :title="'Quality score: ' + rule.quality_score">
                            <i class="fa-solid fa-gauge-high me-1"></i>{{ Math.round(rule.quality_score) }}
                        </span>

                        <div class="d-flex gap-2 align-items-center">

                            <!-- Collapse toggle -->
                            <button data-tour="rl-card-collapse" class="btn btn-sm rounded-circle shadow-sm p-0 d-flex align-items-center justify-content-center home-btn"
                                    style="width:32px;height:32px;border:1px solid #eee;"
                                    :title="expandedIds.has(rule.id) ? 'Hide content' : 'Show content'"
                                    @click="toggleExpand(rule)">
                                <i :class="expandedIds.has(rule.id) ? 'fas fa-eye-slash' : 'fas fa-code'"
                                   style="font-size:.72rem;"></i>
                            </button>

                            <!-- Favorite -->
                            <button data-tour="rl-card-favorite" v-if="canFavorite"
                                    @click="handleFavorite(rule)" :data-pending="rule._favPending ? 'fav' : null" :data-fx="rule._favFx || null" :aria-busy="rule._favPending || null"
                                    class="btn btn-sm rounded-circle shadow-sm p-0 d-flex align-items-center justify-content-center home-btn"
                                    style="width:32px;height:32px;border:1px solid #eee;"
                                    title="Add to favorites">
                                <i class="fa-star" :class="rule.is_favorited ? 'fas text-warning' : 'far'"></i>
                            </button>

                            <!-- inert: the page's own actions as buttons, no ⋮ -->
                            <div v-if="inert" class="d-flex gap-2 rl-card-inert-actions">
                                <button v-for="act in extraRowActions" :key="act.key" type="button" class="btn btn-sm rounded-circle shadow-sm p-0 d-flex align-items-center justify-content-center home-btn rl-extra-action"
                                        style="width:32px;height:32px;border:1px solid #eee;" :title="act.label" @click="$emit('row-action', { action: act.key, rule })"><i :class="act.icon"></i></button>
                            </div>
                            <!-- More dropdown -->
                            <div v-else data-tour="rl-card-more" class="dropup">
                                <button class="btn btn-sm rounded-circle shadow-sm p-0 d-flex align-items-center justify-content-center home-btn"
                                        style="width:32px;height:32px;border:1px solid #eee;"
                                        data-bs-toggle="dropdown" aria-expanded="false">
                                    <i class="fas fa-ellipsis-v text-muted" style="font-size:.75rem;"></i>
                                </button>
                                <ul class="dropdown-menu dropdown-menu-end shadow border-0 mb-2"
                                    style="border-radius:12px;">
                                    <li>
                                        <a class="dropdown-item rounded-2" :href="ruleHref(rule)">
                                            <i class="fas fa-eye me-2 text-muted"></i>View Detail
                                        </a>
                                    </li>
                                    <!-- v2 interface only (hidden in the classic one, shown by css/v2/rule/rule_list.css): download, favorite -->
                                    <li class="rl-menu-v2 d-none">
                                        <a class="dropdown-item rounded-2" :href="'/rule/download_rule?rule_id=' + rule.id + '&format=txt'" download>
                                            <i class="fas fa-download me-2 text-muted"></i>Download
                                        </a>
                                    </li>
                                    <li v-if="canFavorite" class="rl-menu-v2 d-none">
                                        <button class="dropdown-item rounded-2" @click="handleFavorite(rule)" :data-pending="rule._favPending ? 'fav' : null" :data-fx="rule._favFx || null" :aria-busy="rule._favPending || null">
                                            <i class="fa-star me-2" :class="rule.is_favorited ? 'fas text-warning' : 'far text-muted'"></i>{{ rule.is_favorited ? 'Remove from favorites' : 'Add to favorites' }}
                                        </button>
                                    </li>
                                    <template v-if="currentUserIsAuthenticated">
                                        <li><button class="dropdown-item rounded-2" @click="openFolderPicker(rule)"><i class="fa-solid fa-folder-plus me-2 text-muted"></i>Add to folder</button></li>
                                        <li><button class="dropdown-item rounded-2" @click="openWorkspacePicker(rule)"><i class="fa-solid fa-briefcase me-2 text-muted"></i>Add to workspace</button></li>
                                    </template>
                                    <li v-for="act in extraRowActions" :key="act.key">
                                        <button class="dropdown-item rounded-2" @click="$emit('row-action', { action: act.key, rule })">
                                            <i :class="act.icon + ' me-2 text-primary'"></i>{{ act.label }}
                                        </button>
                                    </li>
                                    <template v-if="currentUserIsAuthenticated">
                                        <li>
                                            <report-modal
                                                object-type="rule"
                                                :object-id="rule.id"
                                                :object-label="rule.title"
                                                :csrf-token="csrfToken">
                                                <template #trigger="{ open }">
                                                    <button class="dropdown-item rounded-2" @click.stop="open">
                                                        <i class="fas fa-flag me-2 text-muted"></i>Report Issue
                                                    </button>
                                                </template>
                                            </report-modal>
                                        </li>
                                    </template>
                                    <template v-if="numericCurrentUserId && (isOwner(rule) || currentUserIsAdmin)">
                                        <li><hr class="dropdown-divider"></li>
                                        <li>
                                            <a class="dropdown-item rounded-2"
                                               :href="'/rule/edit_rule/' + rule.id">
                                                <i class="fas fa-pen me-2 text-primary"></i>Edit Rule
                                            </a>
                                        </li>
                                    </template>
                                    <template v-if="numericCurrentUserId && (isOwner(rule) || currentUserIsAdmin)">
                                        <li>
                                            <button class="dropdown-item rounded-2 text-danger"
                                                    @click="$emit('delete', rule)">
                                                <i class="fa-solid fa-trash me-2"></i>Delete Rule
                                            </button>
                                        </li>
                                    </template>
                                </ul>
                            </div>
                        </div>
                    </div>
                </div>

            </div>
        </div>

        <!-- ══════════════════════════════════════════════
             TABLE VIEW
             ══════════════════════════════════════════════ -->
        <div v-else class="dt-table-wrap rl-table-wrap">
            <table class="dt-table" role="grid">
                <thead class="dt-thead">
                    <tr>
                        <th v-if="draggable" class="dt-th dt-th--drag"></th>
                        <th v-if="isSelectable" class="dt-th dt-th--checkbox">
                            <input type="checkbox" class="dt-checkbox"
                                   :checked="allOnPageSelected"
                                   :indeterminate="someOnPageSelected"
                                   @change="togglePageSelection"
                                   aria-label="Select all on page" />
                        </th>
                        <th v-if="showStatus" class="dt-th" style="width:110px;">Status</th>
                        <th class="dt-th dt-th--sortable" style="width:180px;"
                            :class="{ 'dt-th--sorted': sortKey === 'title' }"
                            @click="setSort('title')">
                            <div class="dt-th-inner">
                                Title <i class="fas dt-sort-icon" :class="sortIcon('title')"></i>
                            </div>
                        </th>
                        <th v-if="showTestResults" class="dt-th" style="width:150px;">Result</th>
                        <th v-if="rowNote" class="dt-th" style="width:170px;">{{ rowNote.title }}</th>
                        <th v-if="showRelationType" class="dt-th" style="width:170px;">Relation</th>
                        <th v-if="linkedShown" class="dt-th" style="width:90px;">Linked</th>
                        <th v-if="showValidationRisk" class="dt-th" style="width:130px;">Risk</th>
                        <th v-if="showValidationRisk" class="dt-th" style="width:180px;">Fired on</th>
                        <th v-show="colVisible.id" class="dt-th" :style="{ width: (searchIdKind === 'uuid' || searchField === 'uuid') ? '200px' : '90px' }">ID</th>
                        <th v-show="colVisible.format"
                            class="dt-th dt-th--sortable" style="width:80px;"
                            :class="{ 'dt-th--sorted': sortKey === 'format' }"
                            @click="setSort('format')">
                            <div class="dt-th-inner">
                                Format <i class="fas dt-sort-icon" :class="sortIcon('format')"></i>
                            </div>
                        </th>
                        <th v-show="colVisible.editor" class="dt-th" style="width:64px;" title="Editor">
                            Editor
                        </th>
                        <th v-show="colVisible.description" class="dt-th">Description</th>
                        <th v-show="colVisible.tags" class="dt-th" style="width:160px;">Tags</th>
                        <th v-show="colVisible.cves" class="dt-th" style="width:130px;">CVEs</th>
                        <th v-show="colVisible.attacks" class="dt-th" style="width:160px;">ATT&amp;CK</th>
                        <th v-show="colVisible.platforms" class="dt-th" style="width:150px;">Platforms</th>
                        <th v-show="colVisible.malware" class="dt-th" style="width:170px;">Malware</th>
                        <th v-show="colVisible.created"
                            class="dt-th dt-th--sortable" style="width:110px;"
                            :class="{ 'dt-th--sorted': sortKey === 'creation_date' }"
                            @click="setSort('creation_date')">
                            <div class="dt-th-inner">
                                Created <i class="fas dt-sort-icon" :class="sortIcon('creation_date')"></i>
                            </div>
                        </th>
                        <th v-show="colVisible.votes"
                            class="dt-th dt-th--sortable" style="width:120px;"
                            :class="{ 'dt-th--sorted': sortKey === 'vote_up' }"
                            @click="setSort('vote_up')">
                            <div class="dt-th-inner">
                                Votes <i class="fas dt-sort-icon" :class="sortIcon('vote_up')"></i>
                            </div>
                        </th>
                        <th v-show="colVisible.quality"
                            class="dt-th dt-th--sortable" style="width:110px;"
                            :class="{ 'dt-th--sorted': sortKey === 'quality_score' }"
                            @click="setSort('quality_score')">
                            <div class="dt-th-inner">
                                Quality <i class="fas dt-sort-icon" :class="sortIcon('quality_score')"></i>
                            </div>
                        </th>
                        <th class="dt-th dt-th--actions" style="width:100px;">Actions</th>
                    </tr>
                </thead>

                <tbody>
                    <template v-for="rule in items" :key="rule.id">
                        <tr class="dt-row"
                            :id="highlightUuid && rule.uuid === highlightUuid ? 'rl-highlight-target' : null"
                            :class="{
                                'dt-row--selected':  isSelected(rule),
                                'dt-row--expanded':  expandedIds.has(rule.id),
                                'dt-row--favorited': rule.is_favorited,
                                'dt-row--highlighted': highlightUuid && rule.uuid === highlightUuid,
                                'dt-row--resolved': isResolved(rule),
                            }"
                            :draggable="draggable"
                            @dragstart="draggable && $emit('rule-drag-start', rule)"
                            @dragend="draggable && $emit('rule-drag-end', rule)"
                            @click="inert && !$event.target.closest('a[href], button, input, label') && toggleExpand(rule)"
                            :style="inert ? 'cursor:pointer' : null">

                            <td v-if="draggable" class="dt-td dt-td--drag">
                                <span class="drag-handle" title="Drag to workspace">
                                    <i class="fas fa-grip-vertical"></i>
                                </span>
                            </td>
                            <td v-if="isSelectable" class="dt-td dt-td--checkbox">
                                <i v-if="isResolved(rule)" class="fa-solid fa-circle-check text-success"
                                   title="Already tagged — reviewed"></i>
                                <input v-else type="checkbox" class="dt-checkbox"
                                       :checked="isSelected(rule)"
                                       @change="toggleItem(rule)"
                                       :aria-label="'Select ' + rule.title" />
                            </td>

                            <td v-if="showStatus" class="dt-td">
<div class="dropdown d-inline-block rl-status-pick" @click.stop>
                                    <button type="button" class="rl-status-badge" :class="'rl-status--' + (rule.status || 'draft')"
                                            :data-bs-toggle="canChangeStatus(rule) ? 'dropdown' : null" aria-expanded="false"
                                            :title="canChangeStatus(rule) ? 'Lifecycle status — click to change' : 'Lifecycle status: ' + statusLabel(rule.status || 'draft')"
                                            :aria-label="'Status: ' + statusLabel(rule.status || 'draft')">
                                        <i :class="statusIcon(rule.status || 'draft')"></i>
                                        {{ statusLabel(rule.status || 'draft') }}
                                        <i v-if="canChangeStatus(rule)" class="fa-solid fa-caret-down rl-status-caret"></i>
                                    </button>
                                    <ul v-if="canChangeStatus(rule)" class="dropdown-menu rl-status-menu">
                                        <li v-for="st in STATUS_ORDER" :key="st">
                                            <button type="button" class="dropdown-item" :class="{ active: (rule.status || 'draft') === st }" @click="setStatus(rule, st)">
                                                <i :class="statusIcon(st)" class="rl-status-menu__icon" :data-status="st"></i>
                                                <span><b>{{ statusLabel(st) }}</b><small>{{ STATUS_HINTS[st] }}</small></span>
                                            </button>
                                        </li>
                                    </ul>
                                </div>
                            </td>

                            <td class="dt-td" style="min-width:190px;max-width:260px;word-break:break-word;">
                                <a :href="inert ? null : ruleHref(rule)" class="dt-rule-title"
                                   v-html="highlight(rule.title)">
                                </a>
                            </td>

                            <td v-if="showTestResults" class="dt-td">
                                <div v-if="rule.test_result" class="d-flex align-items-center gap-1">
                                    <i v-if="rule.test_result.matched"    class="fa-solid fa-check text-success" title="Matched"></i>
                                    <i v-else-if="rule.test_result.error" class="fa-solid fa-triangle-exclamation text-danger" :title="rule.test_result.error"></i>
                                    <i v-else                             class="fa-solid fa-xmark text-muted" title="No match"></i>
                                    <div v-if="rule.test_result.score!=null" style="flex:1;min-width:36px;">
                                        <div style="height:5px;border-radius:3px;background:var(--border-color);overflow:hidden;">
                                            <div :style="'width:'+Math.round((rule.test_result.score||0)*100)+'%;height:100%;border-radius:3px;background:'+(rule.test_result.score>=.7?'#198754':rule.test_result.score>=.3?'#ffc107':'#dc3545')+';'"></div>
                                        </div>
                                    </div>
                                    <span style="font-size:.68rem;white-space:nowrap;color:var(--subtle-text-color);">
                                        <template v-if="rule.test_result.score!=null">{{ Math.round((rule.test_result.score||0)*100) }}%</template>
                                        <template v-if="rule.test_result.execution_time_ms!=null"> · {{ rule.test_result.execution_time_ms }}ms</template>
                                    </span>
                                </div>
                            </td>

                            <td v-if="rowNote" class="dt-td rl-row-note-cell">{{ rule[rowNote.key] || '—' }}</td>
                            <td v-if="showRelationType" class="dt-td">
                                <span v-if="relationLabels[rule.id]" class="badge rounded-pill"
                                      style="background:rgba(13,110,253,.12); color:#0d6efd; border:1px solid rgba(13,110,253,.25); font-size:.68rem;">
                                    <i class="fa-solid fa-diagram-project me-1"></i>{{ relationLabels[rule.id] }}
                                </span>
                            </td>

                            <td v-if="linkedShown" class="dt-td">
                                <a v-if="rule.linked_rules_count > 0"
                                   :href="'/rule/detail_rule/' + rule.id + '/linked_rules'" @click.stop
                                   class="badge rounded-pill text-decoration-none"
                                   style="background:rgba(13,110,253,.12); color:#0d6efd; border:1px solid rgba(13,110,253,.25); font-size:.68rem;">
                                    <i class="fa-solid fa-diagram-project me-1"></i>{{ rule.linked_rules_count }}
                                </a>
                            </td>

                            <td v-if="showValidationRisk" class="dt-td">
                                <div class="d-flex flex-column align-items-start gap-1">
                                    <span v-if="rule.validation_risk && rule.validation_risk.proposed_level"
                                          class="badge rounded-pill"
                                          :class="rule.validation_risk.mismatch ? 'border border-2 border-danger' : ''"
                                          :style="{ background: rule.validation_risk.proposed_color || '#adb5bd', color: rlRiskTextColor(rule.validation_risk.proposed_color) }"
                                          :title="rlRiskTitle(rule.validation_risk)">
                                        <i v-if="rule.validation_risk.mismatch" class="fa-solid fa-triangle-exclamation me-1"></i>
                                        {{ rule.validation_risk.proposed_level }}
                                    </span>
                                    <span v-if="rule.validation_risk && rule.validation_risk.mismatch"
                                          class="badge rounded-pill bg-danger" style="font-size:.62rem;"
                                          :title="rlRiskTitle(rule.validation_risk)">
                                        <i class="fa-solid fa-triangle-exclamation me-1"></i>Disagrees with claim
                                    </span>
                                </div>
                            </td>

                            <td v-if="showValidationRisk" class="dt-td">
                                <span v-for="m in ((rule.validation_risk && rule.validation_risk.matched_files) || []).slice(0, 3)" :key="m.path || m.file"
                                      class="badge me-1 mb-1" style="background:rgba(220,53,69,.1);color:#dc3545;font-size:.68rem;font-family:monospace;"
                                      :style="binaryBadgeStyle(m.file)"
                                      :title="m.path" @click.stop="toggleBinary(m.file)">
                                    {{ m.file }}
                                </span>
                                <span v-if="rule.validation_risk && rule.validation_risk.matched_files && rule.validation_risk.matched_files.length > 3"
                                      class="badge me-1 mb-1 bg-secondary-subtle text-secondary-emphasis"
                                      style="cursor:pointer;font-size:.68rem;" title="Show all in the expanded row below" @click="toggleExpand(rule)">
                                    +{{ rule.validation_risk.matched_files.length - 3 }} more
                                </span>
                            </td>

                            <td v-show="colVisible.id" class="dt-td" :title="'Rule id: ' + rule.id + (rule.uuid ? ' · uuid ' + rule.uuid : '')">
                                <span v-html="highlight('' + rule.id)"></span>
                                <span v-if="searchIdKind === 'uuid' || searchField === 'uuid'" class="rl-id-uuid"
                                      v-html="highlight((rule.original_uuid && rule.original_uuid.toLowerCase().includes(search.trim().toLowerCase())) ? rule.original_uuid : (rule.uuid || ''))"></span>
                            </td>

                            <td v-show="colVisible.format" class="dt-td">
                                <span v-if="rule.is_code_format" class="badge bg-danger pt-1 shadow-sm me-1"
                                      title="Executable code, not a declarative detection rule">
                                    <i class="fa-solid fa-code me-1"></i>CODE
                                </span>
                                <format-chip v-if="rule.format" :format="rule.format" :can-filter="!isFilterHidden('format')"
                                             :active="ruleType === rule.format" @filter="filterByFormat"></format-chip>
                            </td>

                            <td v-show="colVisible.editor" class="dt-td" style="max-width:64px;">
                                <!-- profile picture only (room); the name is on hover -->
                                <user-chip data-no-row-toggle
                                    :user-id="rule.user_id"
                                    :username="rule.editor"
                                    :avatar="rule.editor_avatar"
                                    :show-name="false"
                                    size="sm">
                                </user-chip>
                            </td>

                            <td v-show="colVisible.description" class="dt-td dt-td--truncate">
                                <span class="text-muted"
                                      v-html="highlight(rule.description || '—')"></span>
                                <div v-if="showTestResults && rule.test_result && matchedStringCount(rule) !== null" class="mt-1">
                                    <div style="font-size:.6rem;font-weight:700;text-transform:uppercase;letter-spacing:.05em;color:var(--subtle-text-color);">
                                        <i class="fa-solid fa-magnifying-glass me-1"></i>Matched Strings
                                    </div>
                                    <span class="badge" style="background:rgba(13,110,253,.12);color:#0d6efd;font-size:.68rem;">
                                        {{ matchedStringCount(rule) }} string{{ matchedStringCount(rule) === 1 ? '' : 's' }} matched
                                    </span>
                                </div>
                            </td>

                            <td v-show="colVisible.tags" class="dt-td">
                                <tags-displays-list data-no-row-toggle v-if="rule.tags && rule.tags.length"
                                    object-type="rule" :object-id="rule.id" :max-visible="tableChipsMax"
                                    :initial-tags="rule.tags">
                                </tags-displays-list>
                                <span v-else class="text-muted small">—</span>
                            </td>

                            <td v-show="colVisible.cves" class="dt-td">
                                <vulnerability-displays-list data-no-row-toggle v-if="rule.cves && rule.cves.length"
                                    object-type="rule" :object-id="rule.id" :max-visible="tableChipsMax"
                                    :initial-vulnerabilities="rule.cves">
                                </vulnerability-displays-list>
                                <span v-else class="text-muted small">—</span>
                            </td>

                            <td v-show="colVisible.attacks" class="dt-td">
                                <attack-display-list data-no-row-toggle
                                    :initial-attacks="rule.attacks || []"
                                    :max-visible="tableChipsMax">
                                </attack-display-list>
                            </td>

                            <td v-show="colVisible.platforms" class="dt-td">
                                <div class="rl-platforms rl-platforms--table">
                                    <!-- organisation badge (CIRCL) first, then the platforms -->
                                    <span v-if="hasOrgBadge(rule)" role="button" tabindex="0"
                                          class="rz-org-rule-badge rz-org-rule-badge--click" :data-rz-pop-title="orgOwners.label"
                                          :data-rz-pop-text="'From a ' + orgOwners.label + ' repository or written by a ' + orgOwners.label + ' member. Click: show every ' + orgOwners.label + ' rule.'"
                                          @click.stop="filterByOrgBadge" @keydown.enter.stop="filterByOrgBadge">
                                        <img v-if="orgOwners.logo" :src="orgOwners.logo" alt="">{{ orgOwners.label }}
                                    </span>
                                    <div v-for="p in (rule.platforms || [])" :key="p.label" class="dropdown vdl-item d-inline-block" @click.stop>
                                        <button type="button" class="rl-platform rl-platform--logo" data-bs-toggle="dropdown" aria-expanded="false"
                                                data-bs-popper-config='{"strategy":"fixed"}' :style="{ '--brand': p.color }"
                                                :title="(p.details.length ? p.label + ': ' + p.details.join(', ') : p.label) + ' — click for options'">
                                            <i :class="p.icon"></i>
                                            <small v-if="p.details.length">{{ p.details[0] }}<template v-if="p.details.length > 1"> +{{ p.details.length - 1 }}</template></small>
                                        </button>
                                        <ul class="dropdown-menu vdl-menu">
                                <li>
                                    <button type="button" class="vdl-menu-item w-100 border-0 bg-transparent text-start"
                                            :disabled="selectedPlatforms.includes(p.label)" @click="filterByPlatform(p.label)">
                                        <i class="fas fa-filter"></i>
                                        <span v-if="selectedPlatforms.includes(p.label)">Already filtering on {{ p.label }}</span>
                                        <span v-else>Add {{ p.label }} to filter</span>
                                    </button>
                                </li>
                                <li v-for="d in p.details" :key="d">
                                    <button type="button" class="vdl-menu-item w-100 border-0 bg-transparent text-start"
                                            :disabled="selectedPlatforms.includes(p.label + ':' + d)" @click="filterByPlatform(p.label + ':' + d)">
                                        <i class="fas fa-filter"></i>
                                        <span v-if="selectedPlatforms.includes(p.label + ':' + d)">Already filtering on {{ p.label }} · {{ d }}</span>
                                        <span v-else>Add {{ p.label }} · {{ d }} to filter</span>
                                    </button>
                                </li>
                            </ul>
                                    </div>
                                    <span v-if="(!rule.platforms || !rule.platforms.length) && !hasOrgBadge(rule)" class="text-muted small">—</span>
                                </div>
                            </td>

                            <td v-show="colVisible.malware" class="dt-td">
                                <div class="rl-platforms rl-platforms--table">
                                    <div v-for="p in (rule.malware || [])" :key="p.label" class="dropdown vdl-item d-inline-block" @click.stop>
                                        <button type="button" class="rl-platform rl-platform--logo" data-bs-toggle="dropdown" aria-expanded="false"
                                                data-bs-popper-config='{"strategy":"fixed"}' :style="{ '--brand': p.color }"
                                                :title="(p.details.length ? p.label + ': ' + p.details.join(', ') : p.label) + ' — click for options'">
                                            <i :class="p.icon"></i>
                                            <small v-if="p.details.length">{{ p.details[0] }}<template v-if="p.details.length > 1"> +{{ p.details.length - 1 }}</template></small>
                                        </button>
                                        <ul class="dropdown-menu vdl-menu">
                                <li>
                                    <button type="button" class="vdl-menu-item w-100 border-0 bg-transparent text-start"
                                            :disabled="selectedMalware.includes(p.label)" @click="filterByMalware(p.label)">
                                        <i class="fas fa-filter"></i>
                                        <span v-if="selectedMalware.includes(p.label)">Already filtering on {{ p.label }}</span>
                                        <span v-else>Add {{ p.label }} to filter</span>
                                    </button>
                                </li>
                                <li v-for="d in p.details" :key="d">
                                    <button type="button" class="vdl-menu-item w-100 border-0 bg-transparent text-start"
                                            :disabled="selectedMalware.includes(p.label + ':' + d)" @click="filterByMalware(p.label + ':' + d)">
                                        <i class="fas fa-filter"></i>
                                        <span v-if="selectedMalware.includes(p.label + ':' + d)">Already filtering on {{ p.label }} · {{ d }}</span>
                                        <span v-else>Add {{ p.label }} · {{ d }} to filter</span>
                                    </button>
                                </li>
                            </ul>
                                    </div>
                                    <span v-if="!rule.malware || !rule.malware.length" class="text-muted small">—</span>
                                </div>
                            </td>

                            <td v-show="colVisible.created" class="dt-td"
                                style="white-space:nowrap;font-size:.78rem;">
                                {{ formatDate(rule.creation_date) }}
                            </td>

                            <td v-show="colVisible.votes" class="dt-td">
                                <div class="rl-vote-row">
                                    <button class="rl-vote-btn rl-vote-btn--up"
                                            :class="{ 'rl-vote-disabled': !canVote, 'rl-vote-btn--active-up': rule.user_vote === 'up' }"
                                            :title="canVote ? 'Upvote' : 'Login to vote'"
                                            @click.stop="handleVote('up', rule)" :data-pending="rule._votePending === 'up' ? 'vote' : null" :data-fx="rule._voteFx === 'up' ? 'like' : null" :aria-busy="rule._votePending === 'up' || null\">
                                        <i class="fas fa-thumbs-up"></i>
                                        <span>{{ rule.vote_up }}</span>
                                    </button>
                                    <button class="rl-vote-btn rl-vote-btn--down"
                                            :class="{ 'rl-vote-disabled': !canVote, 'rl-vote-btn--active-down': rule.user_vote === 'down' }"
                                            :title="canVote ? 'Downvote' : 'Login to vote'"
                                            @click.stop="handleVote('down', rule)" :data-pending="rule._votePending === 'down' ? 'vote' : null" :data-fx="rule._voteFx === 'down' ? 'dislike' : null" :aria-busy="rule._votePending === 'down' || null\">
                                        <i class="fas fa-thumbs-down"></i>
                                        <span>{{ rule.vote_down }}</span>
                                    </button>
                                </div>
                            </td>

                            <td v-show="colVisible.quality" class="dt-td">
                                <span v-if="rule.quality_score === null || rule.quality_score === undefined"
                                      class="badge rounded-pill bg-secondary-subtle text-secondary" style="font-size:.72rem;"
                                      title="Not analyzed yet">—</span>
                                <span v-else class="badge rounded-pill" :class="qualityBadgeClass(rule.quality_score)"
                                      style="font-size:.72rem;" :title="'Quality score: ' + rule.quality_score">
                                    <i class="fa-solid fa-gauge-high me-1"></i>{{ Math.round(rule.quality_score) }}
                                </span>
                            </td>

                            <td class="dt-td dt-td--actions">
                                <div class="dt-actions">
                                    <button v-for="act in extraRowActions" :key="act.key"
                                            class="dt-action-btn rl-extra-action"
                                            :title="act.label"
                                            @click.stop="$emit('row-action', { action: act.key, rule })">
                                        <i :class="act.icon"></i>
                                    </button>
                                    <!-- Favori : toujours visible -->
                                    <button v-if="canFavorite"
                                            class="dt-action-btn"
                                            :class="{ 'rl-fav-active': rule.is_favorited }"
                                            :title="rule.is_favorited ? 'Remove from favorites' : 'Add to favorites'"
                                            @click.stop="handleFavorite(rule)" :data-pending="rule._favPending ? 'fav' : null" :data-fx="rule._favFx || null" :aria-busy="rule._favPending || null">
                                        <i class="fa-star" :class="rule.is_favorited ? 'fas' : 'far'"></i>
                                    </button>

                                    <!-- Dropdown secondaire -->
                                    <div v-if="!inert" class="rl-action-dropdown" @click.stop>
                                        <button class="dt-action-btn rl-action-dropdown-toggle" title="More actions">
                                            <i class="fas fa-ellipsis-v" style="font-size:.7rem;"></i>
                                        </button>
                                        <div class="rl-action-menu">
                                            <a :href="ruleHref(rule)"
                                               class="rl-action-item">
                                                <i class="fas fa-eye"></i> View
                                            </a>
                                            <template v-if="currentUserIsAuthenticated">
                                                <button class="rl-action-item" @click.stop="openFolderPicker(rule)"><i class="fa-solid fa-folder-plus"></i> Add to folder</button>
                                                <button class="rl-action-item" @click.stop="openWorkspacePicker(rule)"><i class="fa-solid fa-briefcase"></i> Add to workspace</button>
                                            </template>
                                            <button v-if="currentUserIsAdmin" class="rl-action-item" @click.stop="createIssue(rule)"
                                                    title="A Markdown report of this rule (evaluation, errors) to post as an issue on its repository">
                                                <i class="fa-solid fa-file-lines"></i> Create a report
                                            </button>
                                            <template v-if="currentUserIsAuthenticated">
                                                <report-modal
                                                    object-type="rule"
                                                    :object-id="rule.id"
                                                    :object-label="rule.title"
                                                    :csrf-token="csrfToken">
                                                    <template #trigger="{ open }">
                                                        <button class="rl-action-item rl-action-item--muted" @click.stop="open">
                                                            <i class="fas fa-flag"></i> Report
                                                        </button>
                                                    </template>
                                                </report-modal>
                                            </template>
                                            <template v-if="numericCurrentUserId && (isOwner(rule) || currentUserIsAdmin)">
                                                <div class="rl-action-divider"></div>
                                                <a :href="'/rule/edit_rule/' + rule.id"
                                                   class="rl-action-item">
                                                    <i class="fas fa-pencil"></i> Edit
                                                </a>
                                            </template>
                                            <template v-if="numericCurrentUserId && (isOwner(rule) || currentUserIsAdmin)">
                                                <button class="rl-action-item rl-action-item--danger"
                                                        @click="$emit('delete', rule)">
                                                    <i class="fas fa-trash"></i> Delete
                                                </button>
                                            </template>
                                        </div>
                                    </div>

                                    <!-- Expand : toujours en dernier -->
                                    <button v-if="!inert" class="dt-action-btn dt-action-btn--expand"
                                            :class="{ 'is-expanded': expandedIds.has(rule.id) }"
                                            :title="expandedIds.has(rule.id) ? 'Hide the content' : 'Show the content of the rule'" @click="toggleExpand(rule)">
                                        <i class="fas fa-chevron-down dt-expand-chevron"
                                           style="font-size:.65rem;"></i>
                                    </button>
                                </div>
                            </td>
                        </tr>

                        <!-- Expanded row -->
                        <tr v-if="expandedIds.has(rule.id)"
                            :key="'expand-' + rule.id" class="dt-row-expand">
                            <td :colspan="tableColspan" class="dt-expand-cell p-0">
                                <div class="rl-expand-wrap">

                                    <!-- the way to the rule's own page, impossible to miss -->
                                    <div class="rl-expand-head">
                                        <span class="rl-expand-head__title text-truncate">{{ rule.title }}</span>
                                        <a v-if="!inert" :href="ruleHref(rule)" class="btn btn-primary btn-sm rounded-pill px-3 fw-semibold flex-shrink-0"
                                           title="Open the page of this rule: its content, history, comments, quality, tests">
                                            <i class="fas fa-eye me-1"></i>View details<i class="fas fa-arrow-right ms-1"></i>
                                        </a>
                                    </div>

                                    <!-- ⓪ Test report (only when showTestResults) -->
                                    <div v-if="showTestResults && rule.test_result" class="rl-expand-test-report">
                                        <div class="rl-expand-test-report__title">
                                            <i class="fa-solid fa-flask-vial"></i>
                                            <span>Test report</span>
                                            <span class="ms-auto badge" :class="rule.test_result.matched ? 'bg-success' : (rule.test_result.error ? 'bg-danger' : 'bg-secondary')">
                                                {{ rule.test_result.matched ? 'MATCHED' : (rule.test_result.error ? 'ERROR' : 'NO MATCH') }}
                                            </span>
                                            <span v-if="rule.test_result.score!=null" class="badge bg-dark">
                                                {{ Math.round((rule.test_result.score||0)*100) }}%
                                            </span>
                                            <span v-if="rule.test_result.execution_time_ms!=null" class="badge bg-dark">
                                                {{ rule.test_result.execution_time_ms }}ms
                                            </span>
                                        </div>
                                        <div v-if="rule.test_result.error" class="rtr-hints px-0">
                                            <div class="rtr-hint-item">
                                                <i class="fa-solid fa-circle-exclamation rtr-hint-icon" style="color:#dc3545;"></i>
                                                {{ rule.test_result.error }}
                                            </div>
                                        </div>
                                        <yara-match-detail v-if="rule.format==='yara'"
                                            :details="rule.test_result.details || {}"
                                            :quality-hints="rule.test_result.quality_hints || []"
                                            :test-input="testInput">
                                        </yara-match-detail>
                                        <div v-else-if="rule.test_result.quality_hints && rule.test_result.quality_hints.length" class="rtr-hints px-0">
                                            <div v-for="hint in rule.test_result.quality_hints" :key="hint" class="rtr-hint-item">
                                                <i class="fa-solid fa-lightbulb rtr-hint-icon"></i>{{ hint }}
                                            </div>
                                        </div>
                                        <p v-if="matchedHighlightTerms(rule).length" class="mb-0" style="font-size:.72rem;color:var(--subtle-text-color);">
                                            <i class="fa-solid fa-arrow-right me-1"></i>The matched bytes are highlighted in blue in the rule content, on the right.
                                        </p>
                                    </div>
                                    <div v-if="showValidationRisk && rule.validation_risk && rule.validation_risk.matched_files && rule.validation_risk.matched_files.length" class="rl-expand-test-report">
                                        <div class="rl-expand-test-report__title">
                                            <i class="fa-solid fa-file-shield"></i>
                                            <span>Fired on {{ rule.validation_risk.matched_files.length }} known-clean binar{{ rule.validation_risk.matched_files.length === 1 ? 'y' : 'ies' }}</span>
                                        </div>
                                        <div>
                                            <span v-for="m in rule.validation_risk.matched_files" :key="m.path || m.file"
                                                  class="badge me-1 mb-1" style="background:rgba(220,53,69,.1);color:#dc3545;font-size:.75rem;font-family:monospace;"
                                                  :style="binaryBadgeStyle(m.file)"
                                                  :title="m.path" @click.stop="toggleBinary(m.file)">
                                                {{ m.path || m.file }}
                                            </span>
                                        </div>
                                    </div>

                                    <!-- ① Meta strip -->
                                    <div class="rl-expand-meta">
                                        <div class="rl-expand-kv">
                                            <span class="rl-expand-k">Author</span>
                                            <span class="rl-expand-v">{{ rule.author && rule.author !== 'Unknown' ? rule.author : '—' }}</span>
                                        </div>
                                        <div class="rl-expand-kv" @click.stop>
                                            <span class="rl-expand-k">Editor</span>
                                            <span class="rl-expand-v">
                                                <user-chip
                                                    :user-id="rule.user_id"
                                                    :username="rule.editor"
                                                    :avatar="rule.editor_avatar"
                                                    size="xs">
                                                </user-chip>
                                            </span>
                                        </div>
                                        <div class="rl-expand-kv">
                                            <span class="rl-expand-k">Format</span>
                                            <span class="rl-expand-v">
                                                <span v-if="rule.is_code_format" class="badge bg-danger me-1"
                                                      title="Executable code, not a declarative detection rule">
                                                    <i class="fa-solid fa-code me-1"></i>CODE
                                                </span>
                                                <format-chip v-if="rule.format" :format="rule.format" :can-filter="!isFilterHidden('format')"
                                                             :active="ruleType === rule.format" @filter="filterByFormat"></format-chip>
                                                <span v-else>—</span>
                                            </span>
                                        </div>
                                        <div class="rl-expand-kv">
                                            <span class="rl-expand-k">License</span>
                                            <span class="rl-expand-v">
                                                {{ rule.license && rule.license !== 'Unknown' ? rule.license : 'No license' }}
                                            </span>
                                        </div>
                                        <div class="rl-expand-kv">
                                            <span class="rl-expand-k">Version</span>
                                            <span class="rl-expand-v">
                                                <span class="badge text-bg-light border px-1">
                                                    {{ rule.version && rule.version !== 'Unknown' ? rule.version : '1.0' }}
                                                </span>
                                            </span>
                                        </div>
                                        <div class="rl-expand-kv">
                                            <span class="rl-expand-k">Created</span>
                                            <span class="rl-expand-v">{{ formatDate(rule.creation_date) }}</span>
                                        </div>
                                        <div class="rl-expand-kv">
                                            <span class="rl-expand-k">Modified</span>
                                            <span class="rl-expand-v">{{ fromNow(rule.last_modif) }}</span>
                                        </div>
                                        <div class="rl-expand-kv" :title="'Rule id: ' + rule.id">
                                            <span class="rl-expand-k">ID</span>
                                            <span class="rl-expand-v" v-html="highlight('' + rule.id)"></span>
                                        </div>
                                        <div class="rl-expand-kv" :title="rule.uuid">
                                            <span class="rl-expand-k">UUID</span>
                                            <span class="rl-expand-v" v-html="highlight(rule.uuid)"></span>
                                        </div>
                                        <div v-if="rule.original_uuid && rule.original_uuid !== 'Unknown' && rule.original_uuid !== rule.uuid"
                                             class="rl-expand-kv" :title="rule.original_uuid">
                                            <span class="rl-expand-k">Original UUID</span>
                                            <span class="rl-expand-v" v-html="highlight(rule.original_uuid)"></span>
                                        </div>
                                        <div v-if="rule.source" class="rl-expand-kv rl-expand-kv--source">
                                            <span class="rl-expand-k">
                                                <i class="fas fa-link me-1"></i>Source
                                            </span>
                                            <a :href="githubLink(rule)" target="_blank" rel="noreferrer"
                                               class="rl-expand-v text-primary rl-expand-source-link">
                                                {{ rule.source }}
                                            </a>
                                        </div>
                                    </div>

                                    <!-- ② Description -->
                                    <div v-if="rule.description" class="rl-expand-desc">
                                        <span class="rl-expand-k">
                                            <i class="fas fa-quote-left me-1 opacity-50"></i>Description
                                        </span>
                                        <p class="mb-0 text-muted" style="font-size:.83rem;line-height:1.5;">
                                            {{ rule.description }}
                                        </p>
                                    </div>

                                    <!-- ③ Tags + CVEs (left) / Code (right) -->
                                    <div class="rl-expand-bottom">
                                        <div class="rl-expand-taxonomy" @click.stop>
                                            <div class="rl-expand-taxonomy-section">
                                                <span class="rl-expand-k mb-1">
                                                    <i class="fas fa-tags text-primary me-1"></i>Tags
                                                </span>
                                                <tags-displays-list object-type="rule" :object-id="rule.id"
                                                    :max-visible="15"
                                                    :initial-tags="rule.tags || []">
                                                </tags-displays-list>
                                            </div>
                                            <div v-if="rule.cves && rule.cves.length"
                                                 class="rl-expand-taxonomy-section mt-2">
                                                <span class="rl-expand-k mb-1">
                                                    <i class="fas fa-shield-virus text-danger me-1"></i>CVEs
                                                </span>
                                                <vulnerability-displays-list object-type="rule"
                                                    :object-id="rule.id" :max-visible="8"
                                                    :initial-vulnerabilities="rule.cves">
                                                </vulnerability-displays-list>
                                            </div>
                                            <div v-if="rule.attacks && rule.attacks.length"
                                                 class="rl-expand-taxonomy-section mt-2">
                                                <span class="rl-expand-k mb-1">
                                                    <i class="fa-solid fa-crosshairs text-warning me-1"></i>ATT&amp;CK
                                                </span>
                                                <attack-display-list
                                                    :initial-attacks="rule.attacks"
                                                    :max-visible="20">
                                                </attack-display-list>
                                            </div>
                                        </div>

                                        <div class="rl-expand-code">
                                            <code-viewer :show-meta="false" v-if="rule.to_string"
                                                :code="rule.to_string"
                                                :language="rule.format || 'auto'"
                                                :title="rule.title"
                                                :initial-search="contentSearch"
                                                :extra-highlights="showTestResults ? matchedHighlightTerms(rule) : []"
                                                :word-wrap="true"
                                                max-height="300px">
                                            </code-viewer>
                                            <div v-else
                                                 class="rl-expand-no-content text-muted small fst-italic">
                                                No content available.
                                            </div>
                                        </div>
                                    </div>

                                </div>
                            </td>
                        </tr>
                    </template>
                </tbody>
            </table>
        </div>

        <!-- ── Footer: pagination + per-page (card) + count ── -->
        <div v-if="!loading && items.length > 0" class="rl-footer">
            <div v-if="viewMode === 'card'" class="rl-per-page">
                <span>Per page</span>
                <select v-model="perPageModel" aria-label="Items per page">
                    <option v-for="n in [6, 12, 24, 48]" :key="n" :value="n">{{ n }}</option>
                </select>
            </div>
            <div v-else style="width:1px;"></div>

            <div style="flex-grow:1;display:flex;justify-content:center;">
                <pagination-component
                    :current-page="page"
                    :total-pages="totalPages"
                    @change-page="goToPage">
                </pagination-component>
            </div>

            <div class="rl-footer-info">{{ footerInfo }}</div>
        </div>

        <!-- ── Bulk bar (sticky bottom) ── -->
        <transition name="rl-bulk-slide">
            <div v-if="showBulkBar" class="rl-bulk-bar">
                <span class="rl-bulk-count">
                    {{ selectionCount }} {{ selectionCount === 1 ? 'rule' : 'rules' }} selected
                </span>
                <!-- v2 interface only (hidden in the classic one, shown by css/v2/rule/rule_list.css): the selected
                     rules, compact — the count with the formats' logos; a click opens the list just above the bar -->
                <div class="rl-bulk-picked d-none">
                    <button type="button" class="rl-bulk-picked__btn" @click="bulkListOpen = !bulkListOpen" :aria-expanded="bulkListOpen"
                            title="Show the selected rules">
                        <span class="rl-bulk-picked__logos">
                            <template v-for="g in pickedByFormat.slice(0, 4)" :key="g.format">
                                <img v-if="fmtLook(g.format).logo" :src="fmtLook(g.format).logo" alt="" :title="fmtLook(g.format).title + ' ' + g.count">
                                <i v-else class="fa-solid fa-file-code" :style="{ color: fmtLook(g.format).color }"></i>
                            </template>
                        </span>
                        <b>{{ Number(selectionCount).toLocaleString('en-US') }}</b> selected
                        <i class="fa-solid fa-chevron-up rl-bulk-picked__chev" :class="{ 'is-open': bulkListOpen }"></i>
                    </button>
                    <div v-if="bulkListOpen" class="rl-bulk-pop">
                        <div v-if="allPagesSelected" class="rl-bulk-pop__all">
                            Every rule matching
                            <span v-for="c in filterSummary" :key="c.key" class="rl-bulk-pop__f"><b>{{ c.label }}</b> {{ c.values.map(v => v.label).join(', ') }}</span>
                            <span v-if="search && search.trim()" class="rl-bulk-pop__f"><b>Search</b> {{ search.trim() }}</span>
                            <span v-if="!filterSummary.length && !(search && search.trim())" class="rl-bulk-pop__f">the whole list</span>
                        </div>
                        <template v-else>
                            <div v-for="rule in selectedRulesList.slice(0, 200)" :key="rule.id" class="rl-bulk-pop__row">
                                <img v-if="rule.format && fmtLook(rule.format).logo" :src="fmtLook(rule.format).logo" alt="" class="rl-bulk-pop__logo">
                                <span class="rl-bulk-pop__title" :title="rule.title">{{ rule.title }}</span>
                                <button type="button" class="rl-bulk-pop__x" @click="removeFromSelection(rule.id)" title="Remove"><i class="fa-solid fa-xmark"></i></button>
                            </div>
                            <div v-if="selectedRulesList.length > 200" class="rl-bulk-pop__more">+{{ selectedRulesList.length - 200 }} more</div>
                        </template>
                    </div>
                </div>
                <!-- Only what's checked on THIS page is selected until this is
                     clicked — right here, next to the action buttons, so it's
                     impossible to miss and act on "25 selected" while meaning
                     "all 72 matching". -->
                <button v-if="!allPagesSelected && selectableTotal > selectionCount"
                        class="rl-bulk-select-all" @click="selectAllPages">
                    Select all {{ selectableTotal }} matching rules instead
                </button>
                <div class="rl-bulk-actions">
                    <button v-for="action in bulkActions" :key="action.key"
                            class="rl-bulk-btn"
                            :class="{ 'rl-bulk-btn--danger': action.variant === 'danger' }"
                            @click="emitBulkAction(action.key)">
                        <i v-if="action.icon" :class="'fas ' + action.icon"></i>
                        {{ action.label }}
                    </button>
                </div>
                <button class="rl-bulk-clear" @click="clearSelection" title="Clear the selection" aria-label="Clear the selection">
                    <i class="fas fa-xmark"></i> Clear
                </button>
            </div>
        </transition>

        <!-- "Add to folder" / "Add to workspace" of a rule's ⋮ menu: one dialog of each for the whole list,
             mounted on first use (they fetch only when opened) -->
        <collection-picker v-if="pickersUsed" ref="folderPicker" kind="rule" :object-ids="pickRuleIds" :csrf-token="csrfToken" :show-button="false"></collection-picker>
        <workspace-picker v-if="pickersUsed" ref="workspacePicker" :rule-ids="pickRuleIds" :csrf-token="csrfToken" :show-button="false"></workspace-picker>

    </div>
    `,

    setup(props, { emit }) {
        const init = props.initialFilters
        const orgOwners = ref(null)
        loadOrgOwners().then(o => { orgOwners.value = o })
        // the rule carries the organisation badge: from one of its repositories or owned by a member
        const hasOrgBadge = (rule) => !!(orgOwners.value && rule &&
            (orgOwners.value.urls.has(rule.source) || orgOwners.value.users.has(rule.user_id)))

        // ── URL param helpers ─────────────────────────────────────────────
        const _url = new URLSearchParams(window.location.search)
        const _p   = (key, fallback = '') => _url.get(key) ?? fallback
        const _arr = (key, fallback = '') =>
            (_p(key) || fallback).split(',').filter(Boolean)

        // ── Data ─────────────────────────────────────────────────────────
        const items      = ref([])
        const total      = ref(0)
        // Same as total, minus already-resolved rows (showValidationRisk
        // only) — "select all" must never sweep up rows that have no
        // checkbox to begin with.
        const pendingTotal = ref(0)
        const totalPages = ref(1)
        const loading    = ref(false)

        // ── Pagination / sort ─────────────────────────────────────────────
        const page         = ref(Number(_p('page', '1')) || 1)
        const _cardDefault = props.initialPerPage === 12
            ? (Number(localStorage.getItem('rz-per-page-card')) || 12)
            : props.initialPerPage
        const cardPerPage   = ref(Number(_p('per_page', String(_cardDefault))) || _cardDefault)
        const _tableDefault = props.initialPerPage === 12
            ? (Number(localStorage.getItem('rz-per-page-table')) || 25)
            : props.initialPerPage
        const tablePerPage  = ref(_tableDefault)
        const sortKey      = ref(_p('sort', props.initialSort))
        const sortDir      = ref(_p('dir', props.initialDir))

        // Active per-page depends on the current view (set after viewMode is declared)
        const perPage = computed(() =>
            viewMode.value === 'table' ? tablePerPage.value : cardPerPage.value
        )

        const perPageModel = computed({
            get: () => perPage.value,
            set: val => {
                if (viewMode.value === 'table') tablePerPage.value = Number(val)
                else cardPerPage.value = Number(val)
                page.value = 1
                fetchData()
            },
        })

        // ── Filter state ─────────────────────────────────────────────────
        const search           = ref(_p('search', init.search || ''))
        const searchField      = ref(_p('search_field', init.search_field || 'all'))
        // the typed search, when it looks in the rules' content: highlighted in each rule shown below
        // (content preview); the rule's page link stays clean, without the search
        const contentSearch    = computed(() => (['all', 'content'].includes(searchField.value) ? (search.value || '').trim() : ''))
        const ruleHref         = (rule) => '/rule/detail_rule/' + rule.id
        const exactMatch       = ref(_p('exact_match') === 'true' || init.exact_match === 'true' || false)
        const ruleType         = ref(_p('rule_type', init.format || ''))
        const selectedTags     = ref(_arr('tags',            init.tags || ''))
        const selectedSources  = ref(_arr('sources',         init.sources || ''))
        const selectedBranches = ref(_arr('branches',        init.branches || ''))
        const selectedLicenses = ref(_arr('licenses',        init.licenses || ''))
        const selectedPlatforms = ref(_arr('platforms',      init.platforms || ''))
        const selectedMalware  = ref(_arr('malware',         init.malware || ''))
        const selectedVulns    = ref(_arr('vulnerabilities', init.vulnerabilities || ''))
        const selectedAttacks  = ref(_arr('attacks',         init.attacks         || ''))
        const personFilter     = ref({
            mode:   _p('person_mode', 'author'),
            values: _arr(_url.has('editors') ? 'editors' : 'authors'),
        })
        const scopeMine        = ref(_p('scope') === 'mine')
        const cveOnly           = ref(props.hasCveOnly || _p('has_cve') === 'true')
        const aiAnalysisOnly    = ref(_p('has_ai_analysis') === 'true')
        const hasRelationsOnly  = ref(_p('has_relations') === 'true')
        const orgBadgeOnly      = ref(_p('org_badge') === 'true')
        // the "N linked" badge / Linked column: only while "Has linked rules" is on (and the page allows it)
        const linkedShown       = computed(() => props.showRelatedCount && hasRelationsOnly.value)
        const hasTagsOnly       = ref(_p('has_tags') === 'true')
        const hasLicenseOnly    = ref(_p('has_license') === 'true')
        const hasAttackOnly     = ref(_p('has_attack') === 'true')
        const _numOrNull = (key) => {
            const raw = _p(key)
            const n = raw !== '' ? Number(raw) : NaN
            return Number.isFinite(n) ? n : null
        }
        const qualityMin = ref(_numOrNull('quality_min'))
        const qualityMax = ref(_numOrNull('quality_max'))
        function onQualityRangeChange() {
            // Clamp + keep min <= max so the URL/query never carries a nonsensical range.
            if (qualityMin.value !== null && qualityMin.value !== '') qualityMin.value = Math.min(100, Math.max(0, qualityMin.value))
            else qualityMin.value = null
            if (qualityMax.value !== null && qualityMax.value !== '') qualityMax.value = Math.min(100, Math.max(0, qualityMax.value))
            else qualityMax.value = null
            if (qualityMin.value !== null && qualityMax.value !== null && qualityMin.value > qualityMax.value) {
                [qualityMin.value, qualityMax.value] = [qualityMax.value, qualityMin.value]
            }
            onFilterChange()
        }
        // ── Validation risk / binary filters (opt-in via showValidationFilters) ──
        // Owned here exactly like the built-in tags/sources/etc. filters —
        // fetchData() appends them as query params itself when the prop is
        // on. The picker UI itself lives in MultiRiskFilter/MultiBinaryFilter
        // (same dropdown-pill component family as Tags/Vulnerabilities);
        // this only keeps the selection + the "clicking a Fired-on badge"
        // shortcut, which those components have no reason to know about.
        const riskFilter       = ref(_p('mismatch_only') === 'true' ? 'mismatch' : _p('risk_level', ''))
        const selectedBinaries = ref(_arr('binary', ''))
        // Hide already-reviewed rows entirely instead of just dimming them —
        // once most of a run is done, a screen full of greyed-out checkmarks
        // makes the handful still pending harder to spot. Mutually exclusive
        // with resolvedOnly (the parent page's "Reviewed" KPI tile drives
        // that one, e.g. ValidationRunner's report) — turning one on clears
        // the other rather than sending a contradictory pair of params.
        const _resolvedOnlyFromUrl = _p('resolved_only') === 'true'
        const pendingOnly  = ref(
            _resolvedOnlyFromUrl ? false :
            _url.has('pending_only') ? _p('pending_only') === 'true' : !!props.defaultPendingOnly
        )
        const resolvedOnly = ref(_resolvedOnlyFromUrl)
        function setPendingOnly(v)  { pendingOnly.value  = v; if (v) resolvedOnly.value = false; onFilterChange() }
        function setResolvedOnly(v) { resolvedOnly.value = v; if (v) pendingOnly.value  = false; onFilterChange() }
        // Picking a binary is all about seeing which rule fired on it —
        // auto-expand every result instead of making the reviewer click
        // into each card/row to find it.
        function onBinaryFilterChange() {
            onFilterChange()
            if (selectedBinaries.value.length) nextTick(() => expandAll())
        }
        function toggleBinary(b) {
            // Reassign a fresh array (not push/splice in place) — MultiBinaryFilter
            // mirrors this via a plain (non-deep) watch on its modelValue prop,
            // which only fires on a genuine reference change. An in-place mutation
            // would update the actual filter/fetch but leave that picker's own
            // displayed chips stale until something else forced a re-render.
            const i = selectedBinaries.value.indexOf(b)
            selectedBinaries.value = i === -1
                ? [...selectedBinaries.value, b]
                : selectedBinaries.value.filter(x => x !== b)
            onBinaryFilterChange()
        }

        const rulesFormats    = ref([])

        // Card sort shorthand (maps to sortKey/sortDir)
        const cardSort = ref('newest')

        // ── UI state ──────────────────────────────────────────────────────
        // On a phone the table is unreadable: cards, whatever was chosen on a wider screen
        const _isPhone = window.matchMedia && window.matchMedia('(max-width: 640px)').matches
        const _defaultView = _isPhone ? 'card'
            : props.defaultView !== 'card'
            ? props.defaultView
            : (localStorage.getItem('rz-list-view') || 'card')
        const viewMode    = ref(_isPhone ? 'card' : (props.syncUrl ? _p('view', _defaultView) : _defaultView))   // embedded list (bundle…): its own default, not the page's ?view=
        const _hasUrlFilters = ['tags','sources','branches','licenses','platforms','malware','vulnerabilities','attacks','authors','editors',
                                'rule_type','search_field','exact_match','person_mode','scope','org_badge']
                               .some(k => _url.has(k))
        const filtersOpen = ref(_hasUrlFilters)
        const expandedIds = reactive(new Set())

        // ── Column visibility (table mode) ────────────────────────────────
        const TOGGLEABLE_COLS = [
            { key: 'id',          label: 'ID' },
            { key: 'format',      label: 'Format' },
            { key: 'editor',      label: 'Editor' },
            { key: 'description', label: 'Description' },
            { key: 'tags',        label: 'Tags' },
            { key: 'cves',        label: 'CVEs' },
            { key: 'attacks',     label: 'ATT&CK' },
            { key: 'platforms',   label: 'Platforms' },
            { key: 'malware',     label: 'Malware' },
            { key: 'created',     label: 'Created' },
            { key: 'votes',       label: 'Votes' },
            { key: 'quality',     label: 'Quality' },
        ]
        // ID and Created are hidden by default (room for the rest): shown as soon as the list is
        // sorted by creation date, searched by UUID / ID or restricted to given ids
        const HIDDEN_BY_DEFAULT = ['id', 'created']
        const colVisible = Vue.reactive(Object.fromEntries(TOGGLEABLE_COLS.map(c =>
            [c.key, !props.hiddenColumns.includes(c.key) && !HIDDEN_BY_DEFAULT.includes(c.key) && !props.defaultHiddenColumns.includes(c.key)])))
        // the cards follow the column choice, except the columns only the table hides by default (defaultHiddenColumns)
        function cardShows(key) {
            return colVisible[key] || (props.defaultHiddenColumns.includes(key) && !props.hiddenColumns.includes(key))
        }
        function toggleColumn(key) { colVisible[key] = !colVisible[key] }
        // What the search box holds looks like a rule id (a number) or a UUID (hex groups, even partial):
        // the ID column shows, with the matching UUID under the id.
        const searchIdKind = computed(() => {
            const q = (search.value || '').trim()
            if (!q) return null
            if (/^\d{1,10}$/.test(q)) return 'id'
            if (/^[0-9a-f]{8}(-[0-9a-f]{0,12}){0,4}$/i.test(q) || /^[0-9a-f-]{8,36}$/i.test(q) && q.includes('-')) return 'uuid'
            return null
        })
        function revealUsedColumns() {
            if (sortKey.value === 'creation_date' && !props.hiddenColumns.includes('created')) colVisible.created = true
            if (((searchField.value === 'uuid' && search.value.trim()) || searchIdKind.value || props.ids)
                && !props.hiddenColumns.includes('id')) colVisible.id = true
        }
        revealUsedColumns()
        watch([sortKey, searchField, search], revealUsedColumns)

        // ── Column picker panel — teleported to <body>, positioned manually ──
        const showColPicker  = ref(false)
        const colPickerBtnRef = ref(null)
        const colPickerStyle  = ref({})

        function positionColPicker() {
            if (!colPickerBtnRef.value) return
            const rect = colPickerBtnRef.value.getBoundingClientRect()
            colPickerStyle.value = {
                position: 'fixed',
                top: (rect.bottom + 4) + 'px',
                right: (window.innerWidth - rect.right) + 'px',
                zIndex: 1071,
                minWidth: '165px',
                borderRadius: '12px',
            }
        }

        function toggleColPicker() {
            // Position BEFORE showing — the button (and its rect) already
            // exists at click time, so there's no need to wait a tick. Doing
            // it after showing let the panel render for one frame with
            // colPickerStyle still at its initial {} (no position/z-index at
            // all), flashing it unstyled at the top of <body> on first open.
            if (!showColPicker.value) positionColPicker()
            showColPicker.value = !showColPicker.value
        }

        function handleColPickerOutsideClick(e) {
            if (!showColPicker.value) return
            if (colPickerBtnRef.value && colPickerBtnRef.value.contains(e.target)) return
            showColPicker.value = false
        }

        // ── Selection ─────────────────────────────────────────────────────
        const selectedIds       = reactive(new Set())
        const bulkListOpen      = ref(false)   // v2 bottom bar: the compact list of the selected rules
        // ids of an 'all matching' selection, resolved when an action is run on it
        const resolvedAllIds = ref(null)
        const selectedRulesMap  = reactive(new Map()) // id → {id, title, format}
        const showAllPicked     = ref(false)
        const allPagesSelected = ref(false)

        for (const r of props.preSelected) {
            if (r && r.id != null) {
                selectedIds.add(r.id)
                selectedRulesMap.set(r.id, { id: r.id, title: r.title, format: r.format })
            }
        }

        let searchTimer = null

        // ── Helpers ───────────────────────────────────────────────────────
        const numericUserId = computed(() =>
            props.userId !== null && props.userId !== '' ? Number(props.userId) : null
        )

        const numericCurrentUserId = computed(() =>
            props.currentUserId !== null && props.currentUserId !== ''
                ? Number(props.currentUserId) : null
        )

        function isOwner(rule) {
            return numericCurrentUserId.value !== null &&
                   numericCurrentUserId.value === rule.user_id
        }

        // Readable text color against a validation_risk taxonomy swatch —
        // several of those colors (yellow, green) are far too light for white text.
        function rlRiskTextColor(hex) {
            if (!hex) return '#000'
            const h = hex.replace('#', '')
            const r = parseInt(h.slice(0, 2), 16), g = parseInt(h.slice(2, 4), 16), b = parseInt(h.slice(4, 6), 16)
            return (r * 299 + g * 587 + b * 114) / 1000 > 150 ? '#1a1a1a' : '#fff'
        }

        // Not written as a template literal inline in the .vue-style template
        // string below — that string is itself backtick-delimited, and a
        // nested backtick there closes it early (a real bug this caused once).
        function rlRiskTitle(risk) {
            if (!risk) return ''
            let base = 'Fired on ' + risk.hits + ' known-clean binaries'
            if (risk.matched_files && risk.matched_files.length) {
                base += ': ' + risk.matched_files.map(m => m.file).join(', ')
            }
            return risk.mismatch
                ? base + " — disagrees with this rule's own '" + risk.upstream_level + "' claim"
                : base
        }

        // No selection -> every match renders normally. A selection ->
        // only matches NOT picked recede (paler), so the ones the reviewer
        // actually picked keep their normal, full-strength color.
        function binaryBadgeStyle(fileName) {
            const picked = selectedBinaries.value
            const faded = picked.length > 0 && !picked.includes(fileName)
            return { cursor: 'pointer', opacity: faded ? 0.35 : 1 }
        }

        function isFilterHidden(key) {
            return props.hiddenFilters.includes(key)
        }

        // ── Filter browser (ruleFilterBrowser.js): every filter in one panel ──
        // The panel works on a copy of the filters and hands it back on close (onBrowserApply):
        // one reload for all the picks. The toggles ("Has…") are one list of keys.
        const filterBrowser = ref(null)
        const toggleRefs = computed(() => {
            const out = []
            if (!isFilterHidden('presence')) {
                if (!props.hasCveOnly) out.push(['has_cve', 'Has CVE', 'fa-solid fa-shield-virus', cveOnly])
                out.push(['has_tags', 'Has tags', 'fa-solid fa-tags', hasTagsOnly])
                out.push(['has_license', 'Has a real license', 'fa-solid fa-scale-balanced', hasLicenseOnly])
                out.push(['has_attack', 'Has ATT&CK', 'fa-solid fa-crosshairs', hasAttackOnly])
            }
            if (!isFilterHidden('has_relations')) out.push(['has_relations', 'Linked to other rules', 'fa-solid fa-diagram-project', hasRelationsOnly])
            if (!isFilterHidden('org_badge') && orgOwners.value) out.push(['org_badge', 'From ' + orgOwners.value.label, 'fa-solid fa-building', orgBadgeOnly])
            if (props.showValidationFilters) out.push(['pending_only', 'Hide already-tagged', 'fa-solid fa-eye-slash', pendingOnly])
            return out
        })
        // [key, group, label, icon, type, ref, extra]
        const browserDefs = computed(() => {
            const d = []
            if (!isFilterHidden('sources') && !props.source) d.push(['sources', 'Origin', 'Sources', 'fa-solid fa-code-branch text-primary', 'list', selectedSources])
            if (!isFilterHidden('branches') && !props.branch) d.push(['branches', 'Origin', 'Branch', 'fa-solid fa-code-branch text-secondary', 'list', selectedBranches])
            if (!isFilterHidden('person')) d.push(['person', 'Origin', 'Author / Editor', 'fa-solid fa-person-circle-check text-warning', 'person', personFilter])
            if (!isFilterHidden('tags')) d.push(['tags', 'Content', 'Tags', 'fa-solid fa-tags text-primary', 'list', selectedTags])
            if (!isFilterHidden('vulnerabilities')) d.push(['vulnerabilities', 'Content', 'Vulnerabilities', 'fa-solid fa-shield-virus text-danger', 'list', selectedVulns])
            if (!isFilterHidden('attacks')) d.push(['attacks', 'Content', 'ATT&CK', 'fa-solid fa-crosshairs text-warning', 'list', selectedAttacks])
            if (!isFilterHidden('platforms')) d.push(['platforms', 'Content', 'Platforms', 'fa-solid fa-desktop text-primary', 'list', selectedPlatforms])
            if (!isFilterHidden('malware')) d.push(['malware', 'Content', 'Malware & tools', 'fa-solid fa-virus text-danger', 'list', selectedMalware])
            if (!isFilterHidden('licenses')) d.push(['licenses', 'Content', 'Licenses', 'fa-solid fa-scale-balanced text-info', 'list', selectedLicenses])
            if (!isFilterHidden('quality')) d.push(['quality', 'Quality', 'Quality score', 'fa-solid fa-gauge-high text-success', 'range', null])
            if (toggleRefs.value.length) d.push(['has', 'Quality', 'Has…', 'fa-solid fa-circle-check text-success', 'list', null,
                toggleRefs.value.map(([value, label, icon]) => ({ value, label, icon, img: value === 'org_badge' ? orgOwners.value?.logo : null }))])
            if (props.showValidationFilters) {
                d.push(['risk', 'Validation', 'Risk level', 'fa-solid fa-triangle-exclamation text-danger', 'single', riskFilter,
                    [...(props.validationRiskLevels || []).map(l => ({ value: l.level, label: l.label, icon: 'fa-solid fa-circle', color: l.color })),
                     { value: 'mismatch', label: "Disagrees with rule's own claim", icon: 'fa-solid fa-circle', color: '#dc3545' }]])
                d.push(['binaries', 'Validation', 'Binary', 'fa-solid fa-microchip text-danger', 'list', selectedBinaries,
                    (props.validationBinaryOptions || []).map(o => (typeof o === 'string' ? { value: o, label: o, icon: 'fa-solid fa-microchip' } : { value: o.value ?? o.name, label: o.label ?? o.name ?? o.value, icon: 'fa-solid fa-microchip' }))])
            }
            return d
        })
        const browserKinds = computed(() => browserDefs.value.map(([key, group, label, icon, type, , values]) =>
            values ? { key, group, label, icon, type, values } : { key, group, label, icon, type }))
        const browserValue = computed(() => {
            const v = {}
            for (const [key, , , , type, r] of browserDefs.value) {
                if (key === 'quality') v.quality = [qualityMin.value, qualityMax.value]
                else if (key === 'has') v.has = toggleRefs.value.filter(t => t[3].value).map(t => t[0])
                else if (type === 'person') v.person = { mode: r.value.mode, values: [...r.value.values] }
                else if (type === 'single') v[key] = r.value || ''
                else v[key] = [...r.value]
            }
            return v
        })
        const browserCount = computed(() => {
            let n = 0
            for (const [key, val] of Object.entries(browserValue.value)) {
                if (key === 'quality') n += val[0] !== null || val[1] !== null ? 1 : 0
                else if (key === 'person') n += val.values.length
                else if (Array.isArray(val)) n += val.length
                else if (val) n += 1
            }
            return n
        })
        function onBrowserApply(v) {
            let binariesChanged = false
            for (const [key, , , , type, r] of browserDefs.value) {
                if (!(key in v)) continue
                if (key === 'quality') { qualityMin.value = v.quality[0]; qualityMax.value = v.quality[1] }
                else if (key === 'has') {
                    for (const [k, , , tr] of toggleRefs.value) {
                        const on = v.has.includes(k)
                        if (k === 'pending_only' && on) resolvedOnly.value = false
                        tr.value = on
                    }
                }
                else if (type === 'person') r.value = { mode: v.person.mode, values: [...v.person.values] }
                else if (type === 'single') r.value = v[key] || ''
                else {
                    if (key === 'binaries' && JSON.stringify(r.value) !== JSON.stringify(v[key])) binariesChanged = true
                    r.value = [...v[key]]
                }
            }
            if (binariesChanged) onBinaryFilterChange()
            else onFilterChange()
        }
        function openFilterBrowser(anchor, kindKey = null) {
            filtersOpen.value = true
            const key = kindKey && toggleRefs.value.some(t => t[0] === kindKey) ? 'has' : kindKey
            filterBrowser.value && filterBrowser.value.open(anchor, key)
        }
        // the chips under the bar: one per filter in use (each toggle on its own)
        const shortSourceName = (n) => { const m = String(n).match(/^https?:\/\/[^/]+\/(.+?)\/?$/); return m ? m[1] : n }
        const looksReady = ref(0)
        // the filters in use under the bar: [{ key, label, icon, values: [{ value, label, title, look }] }]
        // (a value's look — tag colour / icon, logo — comes from the filter browser, which saw it)
        const filterSummary = computed(() => {
            const out = []
            const val = browserValue.value
            looksReady.value   // re-read once the looks of URL picks are known
            const lookOf = (key, value) => (filterBrowser.value && filterBrowser.value.lookFor(key, value)) || {}
            const one = (key, value, label) => ({ value, label, title: value, look: lookOf(key, value) })
            for (const [key, , label, icon, type] of browserDefs.value) {
                const v = val[key]
                if (key === 'has') {
                    for (const [k, l, ic] of toggleRefs.value) if (v.includes(k)) out.push({ key: k, label: l, icon: ic + ' text-success', values: [],
                        logo: k === 'org_badge' ? orgOwners.value?.logo : null })
                } else if (key === 'quality') {
                    if (v[0] !== null || v[1] !== null) out.push({ key, label: 'Quality', icon, values: [{ value: 'q', label: (v[0] ?? 0) + ' – ' + (v[1] ?? 100), title: 'Quality score', look: {} }] })
                } else if (type === 'person') {
                    if (v.values.length) out.push({ key, label: v.mode === 'editor' ? 'Editor' : 'Author', icon, values: v.values.map(x => one(key, x, x)) })
                } else if (type === 'single') {
                    if (v) { const k = browserKinds.value.find(x => x.key === key); const f = k && k.values && k.values.find(x => x.value === v)
                        out.push({ key, label, icon, values: [{ value: v, label: f ? f.label : v, title: v, look: f ? { icon: f.icon, color: f.color } : {} }] }) }
                } else if (v.length) {
                    const fmt = key === 'sources' ? shortSourceName : key === 'tags' ? tagShort : key === 'platforms' || key === 'malware' ? x => x.replace(':', ' · ') : x => x
                    out.push({ key, label, icon, values: v.map(x => one(key, x, fmt(x))) })
                }
            }
            return out
        })
        // × on one value of a filter
        function removeFilterValue(key, value) {
            const def = browserDefs.value.find(d => d[0] === key)
            if (!def) return
            const [, , , , type, r] = def
            if (key === 'quality' || type === 'single') { removeFilter(key); return }
            if (type === 'person') r.value = { mode: r.value.mode, values: r.value.values.filter(x => x !== value) }
            else r.value = r.value.filter(x => x !== value)
            if (key === 'binaries') onBinaryFilterChange()
            else onFilterChange()
        }
        // the sticky head sits right under the site's navbar — which slides away when scrolling
        // down: follow where its bottom edge really is (0 once it is hidden)
        const stickyTop = ref(0)
        let stickyFrame = 0
        function measureSticky() {
            cancelAnimationFrame(stickyFrame)
            stickyFrame = requestAnimationFrame(() => {
                const nav = document.querySelector('.main-navbar.sticky-top, nav.sticky-top')
                stickyTop.value = nav ? Math.max(0, Math.round(nav.getBoundingClientRect().bottom)) : 0
            })
        }
        onMounted(() => {
            // chips of filters coming from the URL: their tag colours / logos
            nextTick(() => filterBrowser.value && filterBrowser.value.primeLooks(browserValue.value).then(() => { looksReady.value++ }))
            if (!props.syncUrl) return      // the head is sticky on a page of its own only
            measureSticky()
            window.addEventListener('resize', measureSticky)
            window.addEventListener('scroll', measureSticky, { passive: true })
            // the navbar slides with a CSS transition: measure again when it ends
            document.querySelector('.main-navbar')?.addEventListener('transitionend', measureSticky)
        })
        onUnmounted(() => {
            window.removeEventListener('resize', measureSticky)
            window.removeEventListener('scroll', measureSticky)
            document.querySelector('.main-navbar')?.removeEventListener('transitionend', measureSticky)
        })
        function removeFilter(key) {
            const toggle = toggleRefs.value.find(t => t[0] === key)
            if (toggle) {
                if (key === 'pending_only') { setPendingOnly(false); return }
                toggle[3].value = false
                onFilterChange()
                return
            }
            const def = browserDefs.value.find(d => d[0] === key)
            if (!def) return
            const [, , , , type, r] = def
            if (key === 'quality') { qualityMin.value = null; qualityMax.value = null }
            else if (type === 'person') r.value = { mode: r.value.mode, values: [] }
            else if (type === 'single') r.value = ''
            else r.value = []
            if (key === 'binaries') onBinaryFilterChange()
            else onFilterChange()
        }

        function onPersonFilterChange(payload) {
            personFilter.value = payload
            onFilterChange()
        }

        const activeFilterCount = computed(() =>
            (!isFilterHidden('format') && ruleType.value ? 1 : 0) +
            (!isFilterHidden('exact_match') && exactMatch.value ? 1 : 0) +
            (!isFilterHidden('has_relations') && hasRelationsOnly.value ? 1 : 0) +
            (!isFilterHidden('org_badge') && orgBadgeOnly.value ? 1 : 0) +
            (!isFilterHidden('presence') && !props.hasCveOnly && cveOnly.value ? 1 : 0) +
            (!isFilterHidden('presence') && hasTagsOnly.value ? 1 : 0) +
            (!isFilterHidden('presence') && hasLicenseOnly.value ? 1 : 0) +
            (!isFilterHidden('presence') && hasAttackOnly.value ? 1 : 0) +
            (!isFilterHidden('search_field') && searchField.value !== 'all' ? 1 : 0) +
            (scopeMine.value ? 1 : 0) +
            (isFilterHidden('tags') ? 0 : selectedTags.value.length) +
            (isFilterHidden('sources') ? 0 : selectedSources.value.length) +
            (isFilterHidden('branches') ? 0 : selectedBranches.value.length) +
            (isFilterHidden('licenses') ? 0 : selectedLicenses.value.length) +
            (isFilterHidden('platforms') ? 0 : selectedPlatforms.value.length) +
            (isFilterHidden('malware') ? 0 : selectedMalware.value.length) +
            (isFilterHidden('vulnerabilities') ? 0 : selectedVulns.value.length) +
            (isFilterHidden('attacks') ? 0 : selectedAttacks.value.length) +
            (isFilterHidden('person') ? 0 : personFilter.value.values.length) +
            (!isFilterHidden('quality') && (qualityMin.value !== null || qualityMax.value !== null) ? 1 : 0) +
            (props.showValidationFilters && riskFilter.value ? 1 : 0) +
            (props.showValidationFilters ? selectedBinaries.value.length : 0) +
            (props.showValidationFilters && pendingOnly.value ? 1 : 0) +
            (props.showValidationFilters && resolvedOnly.value ? 1 : 0)
        )

        // ── URL sync ──────────────────────────────────────────────────────
        // Start from the current params so external ones (e.g. ?url=...) are preserved.
        function syncToUrl() {
            if (!props.syncUrl) return
            const p = new URLSearchParams(window.location.search)

            const _upd = (key, val) => val ? p.set(key, val) : p.delete(key)

            _upd('search',       search.value || null)
            _upd('page',         page.value > 1 ? page.value : null)
            _upd('search_field', searchField.value !== 'all' ? searchField.value : null)
            _upd('exact_match',  exactMatch.value ? 'true' : null)
            _upd('quality_min',  qualityMin.value !== null ? qualityMin.value : null)
            _upd('quality_max',  qualityMax.value !== null ? qualityMax.value : null)
            _upd('rule_type',    ruleType.value || null)
            if (sortKey.value) { p.set('sort', sortKey.value); p.set('dir', sortDir.value) }
            else               { p.delete('sort'); p.delete('dir') }
            _upd('view',    viewMode.value !== props.defaultView ? viewMode.value : null)
            _upd('tags',            selectedTags.value.join(',')    || null)
            _upd('sources',         selectedSources.value.join(',') || null)
            _upd('branches',        selectedBranches.value.join(',')|| null)
            _upd('licenses',        selectedLicenses.value.join(',')|| null)
            _upd('platforms',       selectedPlatforms.value.join(',')|| null)
            _upd('malware',         selectedMalware.value.join(',')  || null)
            _upd('vulnerabilities', selectedVulns.value.join(',')   || null)
            _upd('attacks',         selectedAttacks.value.join(',') || null)
            if (personFilter.value.values.length) {
                const pKey = personFilter.value.mode === 'editor' ? 'editors' : 'authors'
                p.set(pKey, personFilter.value.values.join(','))
                _upd('person_mode', personFilter.value.mode !== 'author' ? personFilter.value.mode : null)
            } else {
                p.delete('authors'); p.delete('editors'); p.delete('person_mode')
            }
            _upd('scope', scopeMine.value ? 'mine' : null)
            _upd('has_ai_analysis', aiAnalysisOnly.value ? 'true' : null)
            _upd('has_relations', hasRelationsOnly.value ? 'true' : null)
            _upd('org_badge', orgBadgeOnly.value ? 'true' : null)
            // A parent-pinned CVE listing (hasCveOnly) never writes it — it's not a user choice.
            _upd('has_cve',     !props.hasCveOnly && cveOnly.value ? 'true' : null)
            _upd('has_tags',    hasTagsOnly.value ? 'true' : null)
            _upd('has_license', hasLicenseOnly.value ? 'true' : null)
            _upd('has_attack',  hasAttackOnly.value ? 'true' : null)
            if (props.showValidationFilters) {
                _upd('mismatch_only', riskFilter.value === 'mismatch' ? 'true' : null)
                _upd('risk_level',    riskFilter.value !== 'mismatch' ? riskFilter.value || null : null)
                _upd('binary',        selectedBinaries.value.join(',') || null)
                _upd('resolved_only', resolvedOnly.value ? 'true' : null)
                // Only written when it actually diverges from the default —
                // pending-only is now the opening state (defaultPendingOnly),
                // so writing "true" every single time just clutters every
                // URL with the state it would open in anyway. Explicitly
                // false still gets written, so turning it off (e.g. the
                // "Quarantined" KPI tile) survives a reload instead of
                // snapping back to the default. resolved_only=true already
                // implies pending_only=false on its own — no need for both.
                _upd('pending_only', resolvedOnly.value
                    ? null
                    : (pendingOnly.value !== props.defaultPendingOnly ? String(pendingOnly.value) : null))
            }

            const qs = p.toString()
            history.replaceState(null, '', qs ? `?${qs}` : window.location.pathname)
        }

        // ── Fetch ─────────────────────────────────────────────────────────
        // Guards against two fetchData() calls overlapping (no in-flight
        // check here previously) — a caller that mutates more than one
        // filter ref in a row, each independently calling onFilterChange(),
        // fired requests back to back and whichever response landed last
        // silently won, occasionally leaving the list empty even though
        // the "correct" response was actually already in and then overwritten.
        let fetchSeq = 0
        // Every filter the list sends to its fetch endpoint — shared with the
        // export / bundle-from-filters action so both scope to exactly the
        // rules on screen (anything missing here used to make the bundle
        // endpoint think no filter was active → 400).
        function buildFilterParams() {
            const params = new URLSearchParams()
            if (search.value)                    params.set('search', search.value)
            if (searchField.value !== 'all')     params.set('search_field', searchField.value)
            if (exactMatch.value)                params.set('exact_match', 'true')
            if (ruleType.value)                  params.set('rule_type', ruleType.value)
            if (sortKey.value)                   params.set('sort', sortKey.value)
            if (sortKey.value)                   params.set('dir', sortDir.value)
            if (props.source)                    params.set('source', props.source)
            if (props.branch)                    params.set('branch', props.branch)
            if (props.ids)                        params.set('ids', Array.isArray(props.ids) ? props.ids.join(',') : props.ids)
            if (numericUserId.value)             params.set('user_id', numericUserId.value)
            else if (scopeMine.value && numericCurrentUserId.value) params.set('user_id', numericCurrentUserId.value)
            if (selectedTags.value.length)       params.set('tags', selectedTags.value.join(','))
            if (selectedSources.value.length)    params.set('sources', selectedSources.value.join(','))
            if (selectedBranches.value.length)   params.set('branches', selectedBranches.value.join(','))
            if (selectedLicenses.value.length)   params.set('licenses', selectedLicenses.value.join(','))
            if (selectedPlatforms.value.length)  params.set('platforms', selectedPlatforms.value.join(','))
            if (selectedMalware.value.length)    params.set('malware', selectedMalware.value.join(','))
            if (selectedVulns.value.length)      params.set('vulnerabilities', selectedVulns.value.join(','))
            if (selectedAttacks.value.length)    params.set('attacks', selectedAttacks.value.join(','))
            if (cveOnly.value)                    params.set('has_cve', 'true')
            if (aiAnalysisOnly.value)             params.set('has_ai_analysis', 'true')
            if (hasRelationsOnly.value)            params.set('has_relations', 'true')
            if (orgBadgeOnly.value)                params.set('org_badge', 'true')
            if (hasTagsOnly.value)                 params.set('has_tags', 'true')
            if (hasLicenseOnly.value)              params.set('has_license', 'true')
            if (hasAttackOnly.value)               params.set('has_attack', 'true')
            if (qualityMin.value !== null)        params.set('quality_score_min', qualityMin.value)
            if (qualityMax.value !== null)        params.set('quality_score_max', qualityMax.value)
            if (personFilter.value.values.length) {
                const pKey = personFilter.value.mode === 'editor' ? 'editors' : 'authors'
                params.set(pKey, personFilter.value.values.join(','))
            }
            if (props.showValidationFilters) {
                if (riskFilter.value === 'mismatch') params.set('mismatch_only', 'true')
                else if (riskFilter.value) params.set('risk_level', riskFilter.value)
                for (const b of selectedBinaries.value) params.append('binary', b)
                if (pendingOnly.value) params.set('pending_only', 'true')
                if (resolvedOnly.value) params.set('resolved_only', 'true')
            }
            return params
        }

        const exportFilterQuery = computed(() => buildFilterParams().toString())

        // every rule id the current filters match (?ids_only=1 of the list endpoint) — turns an "all matching"
        // selection into ids for actions that need them (More actions…, Add to folder / workspace)
        async function allMatchingIds() {
            const params = buildFilterParams()
            params.set('ids_only', '1')
            const sep = props.fetchUrl.includes('?') ? '&' : '?'
            try {
                const res = await fetch(`${props.fetchUrl}${sep}${params}`)
                if (!res.ok) return null
                const d = await res.json()
                if (!Array.isArray(d.ids)) return null
                if (d.truncated) create_message(`Only the first ${d.ids.length.toLocaleString('en-US')} rules are taken.`, 'warning')
                return d.ids
            } catch (e) { return null }
        }

        async function fetchData() {
            const mySeq = ++fetchSeq
            loading.value = true
            try {
                const params = buildFilterParams()
                params.set('page', page.value)
                params.set('per_page', perPage.value)

                const sep = props.fetchUrl.includes('?') ? '&' : '?'
                const res = await fetch(`${props.fetchUrl}${sep}${params}`)
                if (mySeq !== fetchSeq) return // a newer fetchData() already superseded this one
                if (!res.ok) return
                const data = await res.json()
                if (mySeq !== fetchSeq) return
                items.value      = data.items ?? []
                total.value      = data.total ?? 0
                // Only the validation quarantine endpoint sends this — every
                // other consumer falls back to total (nothing to exclude).
                pendingTotal.value = data.pending_total ?? data.total ?? 0
                totalPages.value = data.total_pages ?? 1
                if (page.value > totalPages.value && totalPages.value > 0) {
                    page.value = totalPages.value
                }
                syncToUrl()
                if (props.highlightUuid) {
                    const target = items.value.find(r => r.uuid === props.highlightUuid)
                    if (target) expandedIds.add(target.id)
                    nextTick(() => {
                        const el = document.getElementById('rl-highlight-target')
                        if (el) el.scrollIntoView({ behavior: 'smooth', block: 'center' })
                    })
                }
            } finally {
                if (mySeq === fetchSeq) loading.value = false
            }
        }

        async function fetchFormats() {
            try {
                const res = await fetch('/rule/get_rules_formats')
                const data = await res.json()
                rulesFormats.value = data.formats || []
            } catch { /* silently skip */ }
        }

        // ── Filter change handlers ────────────────────────────────────────
        // Format chip "Add to filter" (formatChip.js): filter this list on it.
        // Platform chip "Add to filter": the platform ("Windows") or one detail ("Windows:Sysmon")
        function filterByMalware(value) {
            if (!value || selectedMalware.value.includes(value)) return
            selectedMalware.value = [...selectedMalware.value, value]
            filtersOpen.value = true
            onFilterChange()
        }
        function filterByPlatform(value) {
            if (!value || selectedPlatforms.value.includes(value)) return
            selectedPlatforms.value = [...selectedPlatforms.value, value]
            filtersOpen.value = true
            onFilterChange()
        }

        // a click on the organisation badge (CIRCL): only that organisation's rules, like a format badge
        function filterByOrgBadge() {
            if (orgBadgeOnly.value || isFilterHidden('org_badge')) return
            orgBadgeOnly.value = true
            onFilterChange()
        }

        // "Add to filter" from a card (prop chipsAddToFilter): kind = tags | attacks | vulnerabilities | sources | licenses | authors
        function addToFilter(kind, value) {
            value = (value || '').trim()
            if (!value || isFilterHidden(kind === 'authors' ? 'person' : kind)) return
            if (kind === 'authors') {
                const cur = personFilter.value.mode === 'author' ? personFilter.value.values : []
                if (cur.includes(value)) return
                personFilter.value = { mode: 'author', values: [...cur, value] }
            } else {
                const r = { tags: selectedTags, attacks: selectedAttacks, vulnerabilities: selectedVulns,
                            sources: selectedSources, licenses: selectedLicenses }[kind]
                if (!r || r.value.some(v => v.toLowerCase() === value.toLowerCase())) return
                r.value = [...r.value, value]
            }
            filtersOpen.value = true
            onFilterChange()
        }
        // a click on a chip of the card (capture phase, before the chip's own link / tooltip / dropdown)
        function onCardChipClick(ev, kind) {
            if (!props.chipsAddToFilter) return
            const t = ev.target
            let value = ''
            if (kind === 'tags') {
                const chip = t.closest('.tag-split'); if (!chip) return
                value = chip.querySelector('.tag-right')?.getAttribute('title') || ''
            } else if (kind === 'attacks') {
                const chip = t.closest('.adl-chip'); if (!chip) return
                value = chip.querySelector('.adl-tid')?.textContent || ''
            } else if (kind === 'vulnerabilities') {
                const chip = t.closest('.vdl-chip'); if (!chip) return
                value = (chip.querySelector('.vdl-chip-label')?.textContent || '').replace(/\s+/g, '')
            }
            if (!value) return
            ev.preventDefault(); ev.stopPropagation()
            openChipMenu(ev, kind, value)
        }

        const chipMenu = ref(null)
        const _selectedOf = kind => ({ tags: selectedTags, attacks: selectedAttacks, vulnerabilities: selectedVulns }[kind]?.value || [])
        const _has = (kind, v) => _selectedOf(kind).some(x => x.toLowerCase() === v.toLowerCase())
        function _filterItem(kind, value, label) {
            const on = _has(kind, value)
            return { icon: 'fas fa-filter', label: on ? 'Already filtering on ' + label : 'Add ' + label + ' to filter',
                     disabled: on, run: () => addToFilter(kind, value) }
        }
        function openChipMenu(ev, kind, value) {
            const items = []
            let title = value
            if (kind === 'tags') {
                title = 'Tag · ' + value
                items.push(_filterItem('tags', value, value))
                if (selectedTags.value.length && !(selectedTags.value.length === 1 && _has('tags', value)))
                    items.push({ icon: 'fas fa-crosshairs', label: 'Only this tag', run: () => { selectedTags.value = [value]; filtersOpen.value = true; onFilterChange() } })
                items.push({ icon: 'fas fa-arrow-right', label: 'View every rule with this tag', href: '/rule/rules_list?tags=' + encodeURIComponent(value) })
            } else if (kind === 'attacks') {
                const id = value.toUpperCase()
                title = 'ATT&CK · ' + id
                items.push(_filterItem('attacks', id, id))
                // a sub-technique (T1053.005): its parent technique, broader
                if (id.includes('.')) {
                    const parent = id.split('.')[0]
                    items.push(_filterItem('attacks', parent, parent + ' (parent technique)'))
                }
                items.push({ icon: 'fas fa-arrow-right', label: 'View technique ' + id, href: '/attack/technique/' + encodeURIComponent(id) })
                if (id.includes('.')) items.push({ icon: 'fas fa-arrow-right', label: 'View technique ' + id.split('.')[0], href: '/attack/technique/' + encodeURIComponent(id.split('.')[0]) })
            } else if (kind === 'vulnerabilities') {
                const id = value.toUpperCase()
                title = 'Vulnerability · ' + id
                items.push(_filterItem('vulnerabilities', id, id))
                items.push({ icon: 'fas fa-arrow-right', label: 'View the ' + id + ' kit', href: '/vulnerability/' + encodeURIComponent(id) })
                if (id.startsWith('CVE')) items.push({ icon: 'fas fa-arrow-up-right-from-square', label: 'View on vulnerability lookup',
                    href: 'https://vulnerability.circl.lu/vuln/' + id.toLowerCase(), external: true })
            }
            const r = ev.target.closest('.tag-split, .adl-chip, .vdl-chip').getBoundingClientRect()
            const left = Math.min(r.left, window.innerWidth - 300)
            chipMenu.value = { title, items, style: { position: 'fixed', left: left + 'px', top: (r.bottom + 6) + 'px', zIndex: 2000, minWidth: '240px' } }
        }
        function runChipMenuItem(it) { chipMenu.value = null; if (!it.disabled && it.run) it.run() }
        // the menu's listeners only where it can open (prop chipsAddToFilter), removed with the list
        const _closeChipMenu = () => { chipMenu.value = null }
        const _escChipMenu = e => { if (e.key === 'Escape') _closeChipMenu() }
        if (props.chipsAddToFilter) {
            document.addEventListener('click', _closeChipMenu)
            document.addEventListener('keydown', _escChipMenu)
            window.addEventListener('scroll', _closeChipMenu, { passive: true })
            onUnmounted(() => {
                document.removeEventListener('click', _closeChipMenu)
                document.removeEventListener('keydown', _escChipMenu)
                window.removeEventListener('scroll', _closeChipMenu)
            })
        }

        // ⋮ menu → "Add to folder" / "Add to workspace" (CollectionPicker / WorkspacePicker, opened through a ref)
        const pickersUsed     = ref(false)
        const pickRuleIds     = ref([])
        const folderPicker    = ref(null)
        const workspacePicker = ref(null)
        function _pickerCss() {
            // their dialog chrome (.cp-*), loaded only when first needed — most pages of the list never use it
            if (document.querySelector('link[data-cp-css]') || [...document.styleSheets].some(x => (x.href || '').includes('collection-picker.css'))) return
            const l = document.createElement('link'); l.rel = 'stylesheet'; l.dataset.cpCss = '1'
            l.href = '/static/css/components/collection-picker.css'; document.head.appendChild(l)
        }
        async function openPickerFor(ids, which) {
            if (!ids.length) return
            _pickerCss()
            pickRuleIds.value = ids
            pickersUsed.value = true
            await nextTick()
            const p = which === 'folder' ? folderPicker.value : workspacePicker.value
            if (p) p.open()
        }
        async function _openPicker(rule, which) {
            _pickerCss()
            pickRuleIds.value = [rule.id]
            pickersUsed.value = true
            await nextTick()
            const p = which === 'folder' ? folderPicker.value : workspacePicker.value
            if (p) p.open()
        }
        const openFolderPicker    = rule => _openPicker(rule, 'folder')
        const openWorkspacePicker = rule => _openPicker(rule, 'workspace')

        function filterByFormat(fmt) {
            if (!fmt || ruleType.value === fmt) return
            ruleType.value = fmt
            onFilterChange()
        }

        function onFilterChange() {
            page.value = 1
            // only reset "select all pages" — individual picks survive the filter change
            allPagesSelected.value = false
            resolvedAllIds.value = null
            fetchData()
        }

        function resetFilters() {
            // Hidden filters are locked by the parent (e.g. a fixed format) — never clear those.
            if (!isFilterHidden('format'))          ruleType.value       = ''
            if (!isFilterHidden('search_field'))    searchField.value    = 'all'
            if (!isFilterHidden('exact_match'))     exactMatch.value     = false
            if (!isFilterHidden('has_relations'))   hasRelationsOnly.value = false
            if (!isFilterHidden('org_badge'))       orgBadgeOnly.value = false
            if (!isFilterHidden('presence')) {
                if (!props.hasCveOnly) cveOnly.value = false
                hasTagsOnly.value = false; hasLicenseOnly.value = false; hasAttackOnly.value = false
            }
            scopeMine.value      = false
            if (!isFilterHidden('tags'))            selectedTags.value   = []
            if (!isFilterHidden('sources'))         selectedSources.value = []
            if (!isFilterHidden('branches'))        selectedBranches.value = []
            if (!isFilterHidden('licenses'))        selectedLicenses.value = []
            if (!isFilterHidden('platforms'))       selectedPlatforms.value = []
            if (!isFilterHidden('malware'))         selectedMalware.value = []
            if (!isFilterHidden('vulnerabilities')) selectedVulns.value   = []
            if (!isFilterHidden('attacks'))         selectedAttacks.value = []
            if (!isFilterHidden('person'))          personFilter.value    = { mode: 'author', values: [] }
            if (!isFilterHidden('quality')) { qualityMin.value = null; qualityMax.value = null }
            if (props.showValidationFilters) { riskFilter.value = ''; selectedBinaries.value = []; pendingOnly.value = false; resolvedOnly.value = false }
            onFilterChange()
        }

        // ── Search ────────────────────────────────────────────────────────
        function onSearchInput() {
            clearTimeout(searchTimer)
            searchTimer = setTimeout(() => { page.value = 1; fetchData() }, 450)
        }

        function clearSearch() {
            search.value = ''
            page.value = 1
            fetchData()
        }

        // ── Sort ─────────────────────────────────────────────────────────
        function setSort(key) {
            if (sortKey.value === key) {
                sortDir.value = sortDir.value === 'asc' ? 'desc' : 'asc'
            } else {
                sortKey.value = key
                sortDir.value = 'asc'
            }
            page.value = 1
            fetchData()
        }

        function sortIcon(key) {
            if (sortKey.value !== key) return 'fa-sort'
            return sortDir.value === 'asc' ? 'fa-sort-up' : 'fa-sort-down'
        }

        function onCardSortChange() {
            const map = {
                newest:     { key: 'creation_date', dir: 'desc' },
                oldest:     { key: 'creation_date', dir: 'asc'  },
                most_likes: { key: 'vote_up',        dir: 'desc' },
                title_asc:  { key: 'title',           dir: 'asc'  },
            }
            const s = map[cardSort.value]
            if (s) { sortKey.value = s.key; sortDir.value = s.dir }
            else   { sortKey.value = ''; sortDir.value = 'asc' }
            page.value = 1
            fetchData()
        }

        // ── Pagination ────────────────────────────────────────────────────
        function goToPage(p) {
            page.value = p
            fetchData()
        }

        // ── Selection ────────────────────────────────────────────────────
        const isSelectable = computed(() =>
            props.mode === 'select' || props.mode === 'manage'
        )

        function isSelected(rule) {
            return allPagesSelected.value || selectedIds.has(rule.id)
        }

        // Opt-in (showValidationRisk): a rule already carrying the reviewer's
        // verdict is done, not pending — it gets a fixed marker instead of a
        // checkbox everywhere below, so it can't be silently re-swept into a
        // "select all" and re-actioned.
        function isResolved(rule) {
            return !!(props.showValidationRisk && rule.validation_risk && rule.validation_risk.resolved)
        }

        function _mapAdd(rule) {
            selectedRulesMap.set(rule.id, { id: rule.id, title: rule.title, format: rule.format })
        }
        function _mapDel(id) { selectedRulesMap.delete(id) }

        function toggleItem(rule) {
            if (allPagesSelected.value) {
                allPagesSelected.value = false
                items.value.forEach(r => {
                    if (r.id !== rule.id) { selectedIds.add(r.id); _mapAdd(r) }
                })
                return
            }
            if (selectedIds.has(rule.id)) { selectedIds.delete(rule.id); _mapDel(rule.id) }
            else                           { selectedIds.add(rule.id);    _mapAdd(rule) }
            // Per-toggle signal, separate from the batch 'send' emitted by the
            // Confirm button — lets a consumer that wants live add/remove
            // (no "pick several then confirm" step) react immediately, e.g.
            // RelatedRuleInput persisting each pick/unpick as it happens
            // instead of only on an explicit confirm. Existing consumers
            // that don't listen for this are unaffected.
            emit('toggle-select', rule, selectedIds.has(rule.id))
        }

        function removeFromSelection(id) {
            const rule = selectedRulesMap.get(id)
            selectedIds.delete(id)
            _mapDel(id)
            if (rule) emit('toggle-select', rule, false)
        }

        // Resolved rows have no checkbox at all — "every"/"some" and the
        // page-select toggle only ever consider the rows that can actually
        // be checked.
        const pageSelectableItems = computed(() => items.value.filter(r => !isResolved(r)))

        const allOnPageSelected = computed(() => {
            if (!isSelectable.value || !pageSelectableItems.value.length) return false
            return pageSelectableItems.value.every(r => selectedIds.has(r.id))
        })

        const someOnPageSelected = computed(() => {
            if (!isSelectable.value) return false
            const n = pageSelectableItems.value.filter(r => selectedIds.has(r.id)).length
            return n > 0 && n < pageSelectableItems.value.length
        })

        function togglePageSelection() {
            if (allPagesSelected.value) { clearSelection(); return }
            if (allOnPageSelected.value) {
                pageSelectableItems.value.forEach(r => { selectedIds.delete(r.id); _mapDel(r.id) })
            } else {
                pageSelectableItems.value.forEach(r => { selectedIds.add(r.id); _mapAdd(r) })
            }
        }

        function selectAllPages() {
            allPagesSelected.value = true
            // don't populate map — "all" mode doesn't track individually
        }

        function clearSelection() {
            selectedIds.clear()
            selectedRulesMap.clear()
            allPagesSelected.value = false
            showAllPicked.value = false
            resolvedAllIds.value = null
            bulkListOpen.value = false
        }

        const selectedRulesList = computed(() => [...selectedRulesMap.values()])
        // the picked rules counted per format (shown instead of the chips past 50)
        const pickedByFormat = computed(() => {
            const n = new Map()
            for (const r of selectedRulesList.value) { const f = r.format || '?'; n.set(f, (n.get(f) || 0) + 1) }
            return [...n].map(([format, count]) => ({ format, count })).sort((x, y) => y.count - x.count)
        })
        const fmtLook = f => formatLook(f)

        // What "select all" actually means — every OTHER RuleList consumer
        // has nothing to exclude, so this is just `total` there.
        const selectableTotal = computed(() => props.showValidationRisk ? pendingTotal.value : total.value)

        const selectionCount = computed(() =>
            allPagesSelected.value ? selectableTotal.value : selectedIds.size
        )

        const showSelectBanner = computed(() =>
            isSelectable.value && allOnPageSelected.value && selectableTotal.value > pageSelectableItems.value.length
        )

        const showBulkBar = computed(() =>
            props.mode === 'manage' && (selectedIds.size > 0 || allPagesSelected.value)
        )

        // ── Expand / collapse ─────────────────────────────────────────────

        // first lines of the rule (leading blank lines skipped) for the card preview
        const previewOf = (rule) => {
            const lines = String(rule.to_string || '').replace(/\r/g, '').split('\n')
            while (lines.length && !lines[0].trim()) lines.shift()
            return lines.slice(0, 6).join('\n')   // 4 readable lines + 2 that fade out under the buttons
        }

        function toggleExpand(rule) {
            if (expandedIds.has(rule.id)) {
                expandedIds.delete(rule.id)
            } else {
                expandedIds.add(rule.id)
            }
        }

        const allExpanded = computed(() => items.value.length > 0 && items.value.every(r => expandedIds.has(r.id)))

        function expandAll() {
            items.value.forEach(r => expandedIds.add(r.id))
        }

        function collapseAll() {
            expandedIds.clear()
        }

        // ── Vote / favorite ───────────────────────────────────────────────
        function _csrf() { return document.getElementById('csrf_token')?.value ?? '' }

        // Votes and favorites: the button pulses while the server answers (data-pending), a second click
        // meanwhile is ignored, and a toast says what happened (or that it failed).
        // the "done" animation (data-fx) plays once, then the attribute goes away
        function _fx(rule, key, value) {
            rule[key] = null
            if (!value) return
            requestAnimationFrame(() => { rule[key] = value; setTimeout(() => { if (rule[key] === value) rule[key] = null }, 750) })
        }
        async function handleVote(type, rule) {
            if (!props.canVote || rule._votePending) return
            rule._votePending = type
            const before = rule.user_vote
            try {
                const res = await fetch('/rule/vote_rule', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': _csrf() },
                    body: JSON.stringify({ id: rule.id, vote_type: type }),
                })
                if (!res.ok) throw new Error(res.status)
                const data = await res.json()
                rule.vote_up   = data.vote_up
                rule.vote_down = data.vote_down
                rule.user_vote = data.user_vote ?? null
                emit('vote', { ruleId: rule.id, type })
                _fx(rule, '_voteFx', rule.user_vote ? type : null)
                const msg = !rule.user_vote ? 'Vote removed'
                          : rule.user_vote === 'up' ? (before === 'down' ? 'Vote changed to a like' : 'Liked')
                          : (before === 'up' ? 'Vote changed to a dislike' : 'Disliked')
                create_message(msg, 'success-subtle')
            } catch {
                create_message('The vote could not be saved, try again.', 'danger-subtle')
            } finally {
                rule._votePending = null
            }
        }

        async function handleFavorite(rule) {
            if (!props.canFavorite || rule._favPending) return
            rule._favPending = true
            try {
                const res = await fetch(`/rule/favorite/${rule.id}`, {
                    method: 'POST',
                    headers: { 'X-CSRFToken': _csrf() },
                })
                const data = await res.json()
                if (!res.ok) throw new Error(res.status)
                rule.is_favorited = data.is_favorited
                emit('favorite', { ruleId: rule.id, isFavorited: data.is_favorited })
                _fx(rule, '_favFx', data.is_favorited ? 'fav' : 'unfav')
                create_message(data.is_favorited ? 'Added to your favorites' : 'Removed from your favorites', 'success-subtle')
            } catch {
                create_message('The favorite could not be saved, try again.', 'danger-subtle')
            } finally {
                rule._favPending = false
            }
        }

        // ── Bulk ──────────────────────────────────────────────────────────
        // ── Export modal view ──────────────────────────────────────────────
        const exportActionView = ref('main')

        async function _openExportModal(view) {
            exportActionView.value = view
            await nextTick()
            const el = document.getElementById('rl-export-modal')
            if (el) bootstrap.Modal.getOrCreateInstance(el).show()
        }

        async function _bulkDelete(ids) {
            if (ids === 'ALL') {
                create_message('Select specific rules to delete (ALL not supported here).', 'warning')
                return
            }
            if (ids.length > 1 && window.rzConfirm
                && !(await window.rzConfirm(`Delete ${ids.length.toLocaleString('en-US')} rules? They go to the trash.`))) return
            try {
                const res  = await fetch('/rule/delete_rule_list', {
                    method:  'POST',
                    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': props.csrfToken },
                    body:    JSON.stringify({ ids }),
                })
                const data = await res.json()
                create_message(data.message, data.toast_class)
                if (res.ok) { clearSelection(); fetchData() }
            } catch (e) {
                create_message('Delete failed.', 'danger')
            }
        }

        async function emitBulkAction(action) {
            let ids   = allPagesSelected.value ? 'ALL' : Array.from(selectedIds)
            // these need the rules themselves: an "all matching" selection is resolved to its ids first
            // (download / bundle too: the export window would otherwise rebuild the set from the generic
            // rule filters, wrong for a favorites / votes list; delete: only ever on explicit ids)
            if (ids === 'ALL' && ['actions', 'folder', 'workspace', 'download', 'bundle', 'export', 'delete'].includes(action)) {
                const all = await allMatchingIds()
                if (!all) { create_message('Could not read the matching rules.', 'danger'); return }
                if (!all.length) { create_message('No rule matches these filters.', 'warning'); return }
                ids = all
                resolvedAllIds.value = all
            }
            const count = selectionCount.value

            if (action === 'delete') {
                _bulkDelete(ids)
            } else if (action === 'download') {
                _openExportModal('download')
            } else if (action === 'workspace') {
                // "Add to workspace": WorkspacePicker on the picked rules (needs explicit ids)
                if (ids === 'ALL') { create_message('Select the rules to put in a workspace.', 'warning'); return }
                openPickerFor(ids, 'workspace')
            } else if (action === 'bundle' || action === 'export') {
                _openExportModal(action === 'bundle' ? 'bundle' : 'main')
            } else {
                // query: the list's own filters, to apply "every rule matching" on the server
                emit('bulk-action', { action, ids, count, query: buildFilterParams().toString() })
                clearSelection()
            }
        }

        function emitSend() {
            const ids = allPagesSelected.value ? 'ALL' : Array.from(selectedIds)
            // Full active filter set — not just format — so "select all matching"
            // actually scopes to what's on screen (search/tags/sources/etc.),
            // not every rule in the database. `format` is kept (not renamed to
            // rule_type) for consumers already reading filters.format.
            // Mirrors _build_rule_query's accepted field names.
            const filters = {
                format:          ruleType.value || null,
                search:          search.value.trim() || null,
                search_field:    searchField.value !== 'all' ? searchField.value : null,
                exact_match:     exactMatch.value || null,
                sources:         selectedSources.value.length  ? selectedSources.value.join(',')  : null,
                licenses:        selectedLicenses.value.length ? selectedLicenses.value.join(',') : null,
                vulnerabilities: selectedVulns.value.length    ? selectedVulns.value.join(',')    : null,
                tags:            selectedTags.value.length     ? selectedTags.value.join(',')     : null,
                editors:         personFilter.value.mode === 'editor' && personFilter.value.values.length
                                     ? personFilter.value.values.join(',') : null,
                authors:         personFilter.value.mode === 'author' && personFilter.value.values.length
                                     ? personFilter.value.values.join(',') : null,
                has_cve:         cveOnly.value || null,
                has_tags:        hasTagsOnly.value || null,
                has_license:     hasLicenseOnly.value || null,
                has_attack:      hasAttackOnly.value || null,
            }
            emit('send', ids, filters)
        }

        // ── Table colspan ─────────────────────────────────────────────────
        const tableColspan = computed(() => {
            let n = 2 // title + actions always visible
            if (isSelectable.value) n++
            if (props.draggable) n++
            if (props.showStatus) n++
            if (props.showTestResults) n++
            if (props.showRelationType) n++
            if (props.rowNote) n++
            if (linkedShown.value) n++
            for (const col of TOGGLEABLE_COLS) if (colVisible[col.key]) n++
            return n
        })

        // ── Status helpers ────────────────────────────────────────────────
        const STATUS_ORDER  = ['draft', 'testing', 'production', 'deprecated']
        const STATUS_ICONS  = { draft: 'fa-solid fa-pencil', testing: 'fa-solid fa-flask', production: 'fa-solid fa-circle-check', deprecated: 'fa-solid fa-ban' }
        const STATUS_LABELS = { draft: 'Draft', testing: 'Testing', production: 'Production', deprecated: 'Deprecated' }

        function statusIcon(s)  { return STATUS_ICONS[s]  || STATUS_ICONS.draft }
        function statusLabel(s) { return STATUS_LABELS[s] || 'Draft' }

        function canChangeStatus(rule) {
            return numericCurrentUserId.value !== null &&
                   (numericCurrentUserId.value === rule.user_id || props.currentUserIsAdmin)
        }

        // What each lifecycle status means — shown in the status menu (card and table)
        const STATUS_HINTS = { draft: 'Being written', testing: 'Being tried out', production: 'Deployed and in use',
                               deprecated: 'No longer used' }

        // Lifecycle status of the rule itself (PATCH /rule/<id>/status: owner or admin) — the same value
        // everywhere: My Rules, workspaces, any list with show-status
        async function setStatus(rule, next) {
            if ((rule.status || 'draft') === next) return
            try {
                const res  = await fetch(`/rule/${rule.id}/status`, {
                    method:  'PATCH',
                    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': _csrf() },
                    body:    JSON.stringify({ status: next }),
                })
                const data = await res.json().catch(() => ({}))
                if (res.ok && data.success) {
                    rule.status = next
                    emit('status-change', { ruleId: rule.id, status: next })
                    create_message(`Status: ${statusLabel(next)}`, 'success-subtle')
                } else {
                    create_message(data.message || 'The status could not be changed.', 'danger-subtle')
                }
            } catch { create_message('The status could not be changed.', 'danger-subtle') }
        }

        // ── Footer info ───────────────────────────────────────────────────
        const footerInfo = computed(() => {
            if (total.value === 0) return 'No results'
            const start = (page.value - 1) * perPage.value + 1
            const end   = Math.min(page.value * perPage.value, total.value)
            return `${start}–${end} of ${total.value}`
        })

        // ── Search highlight ──────────────────────────────────────────────
        // ── Markdown descriptions (prop markdownDescriptions): rendered once per description, sanitized ──
        const descHtml = reactive({})
        const _descSrc = {}
        async function _renderDescs(list) {
            for (const r of list || []) {
                if (!r.description || _descSrc[r.id] === r.description) continue
                _descSrc[r.id] = r.description
                try { descHtml[r.id] = hardenUserHtml(await renderMarkdown(r.description)) }
                catch { delete descHtml[r.id] }
            }
        }
        if (props.markdownDescriptions) watch(items, l => _renderDescs(l), { immediate: true })
        // the search term marked in rendered HTML: only in the text between tags
        function highlightHtml(html) {
            const q = search.value.trim()
            if (!html || !q || q.length < 2) return html
            const re = new RegExp(_esc(q).replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gi')
            return html.replace(/>([^<]+)</g, (all, txt) => '>' + txt.replace(re, m => `<mark class="rl-highlight">${m}</mark>`) + '<')
        }
        function highlight(text) {
            if (!text) return ''
            const q = search.value.trim()
            if (!q || q.length < 2) return _esc(text)
            const escaped = q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
            return _esc(text).replace(
                new RegExp(escaped.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gi'),
                m => `<mark class="rl-highlight">${m}</mark>`
            )
        }
        function _esc(s) {
            return String(s)
                .replace(/&/g, '&amp;')
                .replace(/</g, '&lt;')
                .replace(/>/g, '&gt;')
                .replace(/"/g, '&quot;')
        }

        // ── Git source link (branch/file-aware when available, any host) ──
        function githubLink(rule) {
            if (!rule || !rule.source) return rule ? rule.source : ''
            if (rule.github_path) return gitBlobUrl(rule.source, rule.branch, rule.github_path)
            if (rule.branch) return gitTreeUrl(rule.source, rule.branch)
            return rule.source
        }

        // ── Date formatting ───────────────────────────────────────────────
        function fromNow(dateStr) {
            if (!dateStr) return ''
            try {
                if (window.dayjs) return window.dayjs.utc(dateStr).fromNow()
                return formatDate(dateStr)
            } catch { return dateStr }
        }

        function formatDate(val) {
            if (!val) return '—'
            try {
                return new Date(val).toLocaleDateString(undefined, {
                    year: 'numeric', month: 'short', day: 'numeric',
                })
            } catch { return val }
        }

        // ── Quality score badge color (red <40 / orange 40-70 / green >70) ──
        function qualityBadgeClass(score) {
            if (score > 70) return 'bg-success-subtle text-success'
            if (score >= 40) return 'bg-warning-subtle text-warning-emphasis'
            return 'bg-danger-subtle text-danger'
        }

        // Highlighting: <code-viewer> is given the raw rule format string
        // directly (:language="rule.format || 'auto'") and resolves it
        // itself via its own LANG_ALIASES map — same convention as the
        // rule detail page — instead of duplicating a second, incomplete
        // format->language table here (this one was missing kunai).

        // ── Test result: matched bytes → highlight terms for CodeViewer ────
        // Reconstructs "31 F7 40 88 ..." the same way the rule source spells a
        // hex string, so CodeViewer can find and blue-highlight it verbatim.
        function matchedHighlightTerms(rule) {
            const tr = rule.test_result
            const strings = tr && tr.details && tr.details.strings_matched
            if (!strings || !strings.length) return []
            return strings
                .map(s => (s.value_hex ? s.value_hex.match(/.{1,2}/g).join(' ').toUpperCase() : ''))
                .filter(Boolean)
        }

        // Number of strings matched, for the compact badge shown next to Description
        // (card view) and in the Description column (table view) — null when the
        // test result predates per-string tracking (nothing to count).
        function matchedStringCount(rule) {
            const tr = rule.test_result
            const strings = tr && tr.details && tr.details.strings_matched
            return Array.isArray(strings) ? strings.length : null
        }

        // ── Faceted filter context ──────────────────────────────────────────
        // Every sidebar count widget (tags, sources, licenses, CVEs, ATT&CK,
        // author/editor) needs to know about every OTHER currently active
        // filter, so its own counts stay scoped to what's actually visible —
        // otherwise picking format=suricata wouldn't narrow the ATT&CK counts.
        // The backend excludes each widget's own dimension from this context
        // server-side (see parse_facet_filters), so we can safely send the
        // exact same string to all of them.
        const facetContextParams = computed(() => {
            const p = new URLSearchParams()
            if (ruleType.value)               p.set('rule_type', ruleType.value)
            if (search.value.trim())          p.set('search', search.value.trim())
            if (searchField.value !== 'all')  p.set('search_field', searchField.value)
            if (exactMatch.value)             p.set('exact_match', 'true')
            if (selectedTags.value.length)     p.set('tags', selectedTags.value.join(','))
            if (selectedSources.value.length)  p.set('sources', selectedSources.value.join(','))
            else if (props.source)             p.set('sources', props.source)
            if (selectedBranches.value.length) p.set('branches', selectedBranches.value.join(','))
            else if (props.branch)             p.set('branches', props.branch)
            if (selectedLicenses.value.length) p.set('licenses', selectedLicenses.value.join(','))
            if (selectedPlatforms.value.length) p.set('platforms', selectedPlatforms.value.join(','))
            if (selectedMalware.value.length)   p.set('malware', selectedMalware.value.join(','))
            if (selectedVulns.value.length)    p.set('vulnerabilities', selectedVulns.value.join(','))
            if (selectedAttacks.value.length)  p.set('attacks', selectedAttacks.value.join(','))
            if (personFilter.value.values.length) {
                const pKey = personFilter.value.mode === 'editor' ? 'editors' : 'authors'
                p.set(pKey, personFilter.value.values.join(','))
            } else if (props.authorContext) {
                p.set('authors', props.authorContext)
            }
            return p.toString()
        })

        // ── Export bar ────────────────────────────────────────────────────
        const hasActiveFilters = computed(() =>
            search.value.trim() !== '' ||
            ruleType.value !== '' ||
            selectedTags.value.length > 0 ||
            selectedSources.value.length > 0 ||
            selectedBranches.value.length > 0 ||
            selectedLicenses.value.length > 0 ||
            selectedPlatforms.value.length > 0 ||
            selectedMalware.value.length > 0 ||
            selectedVulns.value.length > 0 ||
            selectedAttacks.value.length > 0 ||
            personFilter.value.values.length > 0 ||
            cveOnly.value || aiAnalysisOnly.value || hasRelationsOnly.value || orgBadgeOnly.value ||
            qualityMin.value !== null || qualityMax.value !== null
        )

        // /alert/new prefill built from the active filters — only the filters
        // an alert can watch are carried over; null when none of them is set.
        const alertUrl = computed(() => {
            const p = new URLSearchParams()
            const q = search.value.trim()
            if (q.length >= 3 && q.length <= 60 && searchField.value !== 'uuid') p.set('keywords', q)
            if (ruleType.value) p.set('formats', ruleType.value)
            if (selectedTags.value.length) p.set('tags', selectedTags.value.join(','))
            if (selectedVulns.value.length) p.set('cves', selectedVulns.value.join(','))
            if (selectedAttacks.value.length) p.set('attacks', selectedAttacks.value.join(','))
            const repos = selectedSources.value
                .map(s => (s.match(/github\.com\/([^/\s]+\/[^/\s#?]+)/i) || [])[1])
                .filter(Boolean).map(r => r.replace(/\.git$/, '').toLowerCase())
            if (repos.length) p.set('github_repos', repos.join(','))
            if (cveOnly.value && !props.hasCveOnly) p.set('cve_any', 'true')
            if (hasTagsOnly.value) p.set('tag_any', 'true')
            if (hasAttackOnly.value) p.set('attack_any', 'true')
            if (![...p.keys()].length) return null
            const name = [q, ...selectedVulns.value, ...selectedTags.value, ...selectedAttacks.value, ruleType.value]
                .filter(Boolean).slice(0, 3).join(', ')
            p.set('name', (name || 'My search').slice(0, 120))
            return `/alert/new?${p.toString()}`
        })

        // IDs to pass to RuleExportAction:
        //   - null → filter-based export (all pages selected, or filters active but no manual pick)
        //   - array → export exactly those IDs
        const exportRuleIds = computed(() => {
            if (allPagesSelected.value) return resolvedAllIds.value
            if (selectedIds.size > 0) return [...selectedIds]
            return null
        })

        const showExportBar = computed(() =>
            hasActiveFilters.value || selectedIds.size > 0
        )

        const exportTotalRules = computed(() =>
            allPagesSelected.value ? total.value : selectedIds.size || total.value
        )

        // ── Lifecycle ─────────────────────────────────────────────────────
        onMounted(() => {
            fetchData()
            fetchFormats()
            document.addEventListener('click', handleColPickerOutsideClick)
        })

        onUnmounted(() => {
            clearTimeout(searchTimer)
            document.removeEventListener('click', handleColPickerOutsideClick)
        })

        // Re-fetch when switching views (per-page may have changed)
        watch(viewMode, () => { page.value = 1; fetchData() })
        watch(aiAnalysisOnly, () => { page.value = 1; fetchData() })

        // `source`/`branch` are normally static for a given page (set once by
        // the parent and never touched again), so this never used to matter
        // — but the GitHub repo detail page's branch picker changes `branch`
        // on the same mounted <rule-list> after the fact (no full reload),
        // and without this the list silently kept showing the old branch's
        // rules until the page was manually reloaded.
        watch(() => props.source, () => { page.value = 1; fetchData() })
        watch(() => props.branch, () => { page.value = 1; fetchData() })
        watch(() => props.ids, () => { page.value = 1; fetchData() })

        // Auto-expand all items when search field is "content"
        watch(items, (newItems) => {
            if (searchField.value === 'content') {
                newItems.forEach(r => expandedIds.add(r.id))
            }
        })

        watch(searchField, (val) => {
            if (val !== 'content') collapseAll()
        })

        const createIssue = (rule) => openIssueReport('/rule/' + rule.id + '/issue_report')

        return {
            cardShows,
            descHtml, highlightHtml,
            createIssue, previewOf,
            searchIdKind,
            orgOwners, hasOrgBadge, filterByOrgBadge,
            contentSearch, ruleHref, filterByPlatform, filterByMalware, linkedShown,
            // Data
            items, total, totalPages, loading, page, perPage, perPageModel,
            sortKey, sortDir, search,
            // Filters
            filtersOpen, ruleType, searchField, exactMatch, cardSort, qualityMin, qualityMax, onQualityRangeChange,
            selectedTags, selectedSources, selectedBranches, selectedLicenses, selectedPlatforms, selectedMalware, selectedVulns, selectedAttacks,
            personFilter, onPersonFilterChange,
            scopeMine, aiAnalysisOnly, hasRelationsOnly, orgBadgeOnly, cveOnly, hasTagsOnly, hasLicenseOnly, hasAttackOnly, MASCOT_ENABLED,
            rulesFormats, activeFilterCount,
            // UI
            viewMode, expandedIds,
            allExpanded, expandAll, collapseAll,
            // Columns
            TOGGLEABLE_COLS, colVisible, toggleColumn,
            showColPicker, colPickerBtnRef, colPickerStyle, toggleColPicker,
            // Selection
            selectedIds, allPagesSelected, isSelectable, pageSelectableItems, selectableTotal,
            allOnPageSelected, someOnPageSelected,
            selectionCount, showSelectBanner, showBulkBar,
            selectedRulesList, pickedByFormat, fmtLook, bulkListOpen, showAllPicked, removeFromSelection,
            // Computed
            numericUserId, numericCurrentUserId, tableColspan, footerInfo,
            // Methods
            isOwner, isFilterHidden, rlRiskTextColor, rlRiskTitle, binaryBadgeStyle, isResolved,
            riskFilter, selectedBinaries, toggleBinary, pendingOnly, resolvedOnly, setPendingOnly, setResolvedOnly,
            pickersUsed, pickRuleIds, folderPicker, workspacePicker, openFolderPicker, openWorkspacePicker, openPickerFor,
            fetchData, onFilterChange, filterByFormat, resetFilters, addToFilter, onCardChipClick, chipMenu, runChipMenuItem,
            filterBrowser, browserKinds, browserValue, browserCount, onBrowserApply, openFilterBrowser, filterSummary, removeFilter,
            removeFilterValue, stickyTop, mapIcon, getTextColor,
            onSearchInput, clearSearch,
            setSort, sortIcon, onCardSortChange,
            goToPage,
            isSelected, toggleItem, togglePageSelection, selectAllPages, clearSelection,
            toggleExpand,
            handleVote, handleFavorite,
            emitBulkAction, emitSend,
            fromNow, formatDate, qualityBadgeClass, highlight, githubLink, matchedHighlightTerms, matchedStringCount,
            // Status
            statusIcon, statusLabel, canChangeStatus, setStatus, STATUS_ORDER, STATUS_HINTS,
            // Export
            hasActiveFilters, alertUrl, exportRuleIds, exportFilterQuery, showExportBar, exportTotalRules, facetContextParams,
            exportActionView,
        }
    },
}
