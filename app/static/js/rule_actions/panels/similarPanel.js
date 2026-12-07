/**
 * similarPanel.js — Rule actions › Similar rules: scans running now, the duplicate pairs found
 * (filters, search) and the scan history (was the Admin → Duplicates page). Comparing chosen
 * rules is the module itself (jobModules.js SimilarModule); "Scan new rules only" stays here.
 */
import { create_message } from '/static/js/toaster.js'
import PaginationComponent from '/static/js/rule/paginationComponent.js'
import DuplicateTable from '/static/js/rule/similarity/duplicateTable.js'
import SimilarRulesFilter from '/static/js/rule/similarity/similarRulesFilter.js'

const { ref, onMounted } = Vue;

export default {
    name: 'SimilarPanel',
    delimiters: ['[[', ']]'],
    components: { PaginationComponent, DuplicateTable, SimilarRulesFilter },
    props: { csrfToken: { type: String, required: true } },
    setup(props) {
            const tab = ref('pairs');
            const history_list = ref([]);
            const current_page = ref(1);
            const total_pages = ref(1);
            const history_per_page = ref(20);

            async function fetchHistory(page) {
                const res = await fetch(`/rule/history_updater/list?page=${page}&per_page=${history_per_page.value}`);
                const data = await res.json();
                if (res.status === 200) {
                    history_list.value = data.history || [];
                    total_pages.value = data.total_pages || 1;
                    current_page.value = page;
                } else {
                    history_list.value = [];
                    total_pages.value = 1;
                    current_page.value = 1;
                    create_message("Error fetching history", "danger-subtle");
                }
            }

            function handleHistoryPerPageChange(n) {
                history_per_page.value = n;
                fetchHistory(1);
            }

            // In progress

            const running_sessions = ref({});

            async function fetchInProgress() {
                const res = await fetch(`/rule/history_updater/list_in_progress`);
                const data = await res.json();
                if (res.status === 200) {
                    running_sessions.value = data.history || {};
                }
            }

            /**
             * ##################
             * # Action History #
             * ##################
             * */

            async function handleBulkDeleteHistory(uuids) {
                if (!uuids.length) return;
                if (!(await window.rzConfirm(`Delete ${uuids.length} selected history record(s)?`))) return;
                const results = await Promise.all(uuids.map(uuid =>
                    fetch(`/rule/history_updater/delete/${uuid}`).then(res => res.ok)
                ));
                const deletedCount = results.filter(Boolean).length;
                if (deletedCount === uuids.length) {
                    create_message(`${deletedCount} history record(s) deleted`, "success-subtle");
                } else {
                    create_message(`${deletedCount}/${uuids.length} deleted — some failed`, "warning-subtle");
                }
                await fetchHistory(current_page.value);
            };

            /**
             * #################
             * # Global Update #
             * #################
             * */

            const global_duplicates = ref([]);
            const global_page = ref(1);
            const global_total_pages = ref(1);
            const loading_global = ref(false);
            const global_per_page = ref(20);

            const global_min_score = ref(0.80);
            const global_format = ref('');
            const global_source_mode = ref('all');
            const global_author_mode = ref('all');
            const global_search = ref('');

            function handleGlobalPerPageChange(n) {
                global_per_page.value = n;
                fetchGlobalDuplicates(1);
            }

            function handleGlobalSearch(term) {
                global_search.value = term;
                fetchGlobalDuplicates(1);
            }

            async function fetchGlobalDuplicates(page = 1) {
                loading_global.value = true;
                const params = new URLSearchParams({
                    page: page,
                    per_page: global_per_page.value,
                    min_score: global_min_score.value,
                    format: global_format.value,
                    source_mode: global_source_mode.value,
                    author_mode: global_author_mode.value,
                    search: global_search.value
                });
                const res = await fetch(`/rule/similar_global_duplicates?${params.toString()}`);
                if (res.ok) {
                    const data = await res.json();

                    global_duplicates.value = data.items;
                    global_page.value = data.current_page || page;
                    global_total_pages.value = data.total_pages || 1;
                }
                loading_global.value = false;
            }


            /**
             * ################
             * # Utilities    #
             * ################
             * */

            const changePage = (p) => fetchHistory(p);
            const goto = (uuid) => window.location.href = `/rule/similar_loading/${uuid}`;
            const formatDate = (d) => new Date(d).toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' });
            const formatTime = (d) => new Date(d).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });

            async function _launchSimilarity(payload) {
                const res = await fetch('/rule/similar_rules/update', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': props.csrfToken },
                    body: JSON.stringify(payload),
                })
                const data = await res.json()
                if (res.status === 201 && data.session_uuid) {
                    window.location.href = `/rule/similar_loading/${data.session_uuid}`
                } else {
                    create_message(data.message || 'Error launching analysis', data.toast_class || 'danger-subtle')
                }
            }

            async function runNewOnlyScan() {
                await _launchSimilarity({ mode: 'new_only' })
            }


            onMounted(() => { fetchHistory(1); fetchInProgress(); fetchGlobalDuplicates(1) });
            return {
                tab, history_list, current_page, total_pages, history_per_page,
                formatDate, formatTime, fetchHistory, changePage, goto,
                handleBulkDeleteHistory, handleHistoryPerPageChange, running_sessions, fetchInProgress, runNewOnlyScan,
                global_duplicates, global_page, global_total_pages, loading_global, fetchGlobalDuplicates,
                global_min_score, global_format, global_source_mode, global_author_mode,
                global_per_page, handleGlobalPerPageChange, global_search, handleGlobalSearch,
            };
    },
    template: `<div>
        <!-- Running sessions — inline live panel, only shown when something is actually running -->
        <div v-if="running_sessions.length > 0" class="card border-0 shadow-sm rounded-3 mb-4 sim-running-card position-relative">
            <div class="premium-accent-line"></div>
            <div class="card-body p-3 p-md-4">
                <div class="d-flex align-items-center gap-2 mb-3">
                    <span class="sim-live-dot"></span>
                    <h6 class="fw-bold mb-0">Running now</h6>
                    <span class="badge rounded-pill sim-running-count">[[ running_sessions.length ]]</span>
                </div>
                <div class="sim-running-list">
                    <div v-for="(running, index) in running_sessions" :key="'sim-' + index"
                         class="sim-running-row" @click="goto(running.uuid)">
                        <div class="spinner-border spinner-border-sm text-primary" role="status"></div>
                        <div class="sim-running-info">
                            <div class="sim-running-name">[[ running.info || 'Similarity scan' ]]</div>
                            <div class="sim-running-sub">
                                [[ formatDate(running.date_time) || running.date_time || '' ]] · [[ running.step || '—' ]]
                            </div>
                        </div>
                        <span :class="['dup-mode-badge', running.mode === 'global' ? 'dup-mode-badge--global' : 'dup-mode-badge--filter']">
                            [[ (running.mode || '').toUpperCase() ]]
                        </span>
                        <span class="sim-running-pct">[[ running.percentage || 0 ]]%</span>
                        <i class="fa-solid fa-chevron-right sim-running-arrow"></i>
                    </div>
                </div>
            </div>
        </div>


  <div class="d-flex align-items-center gap-2 mb-3 flex-wrap">
    <button type="button" class="bpf-scope-btn" :class="{ 'bpf-scope-btn--on': tab === 'pairs' }" @click="tab = 'pairs'">
      <i class="fa-solid fa-globe"></i>Duplicates found
    </button>
    <button type="button" class="bpf-scope-btn" :class="{ 'bpf-scope-btn--on': tab === 'history' }" @click="tab = 'history'">
      <i class="fa-solid fa-clock-rotate-left"></i>History
    </button>
    <button type="button" class="btn btn-success btn-sm rounded-pill px-3 ms-auto"
            title="Scan only rules that have never been compared before — fast, and never touches existing pairs"
            @click="runNewOnlyScan">
      <i class="fa-solid fa-bolt me-1"></i> Scan new rules only
    </button>
  </div>
  <div v-show="tab === 'pairs'">
                        <duplicate-table
                            item-type="pair"
                            :items="global_duplicates"
                            :loading="loading_global"
                            default-view="table"
                            remote-search
                            :is-admin="true"
                            :per-page="global_per_page"
                            @update:per-page="handleGlobalPerPageChange"
                            @search="handleGlobalSearch"
                            @refresh="fetchGlobalDuplicates(global_page)">
                            <template #filters>
                                <similar-rules-filter v-model:score="global_min_score" v-model:format="global_format"
                                    v-model:source-mode="global_source_mode" v-model:author-mode="global_author_mode"
                                    @filter="fetchGlobalDuplicates(1)">
                                </similar-rules-filter>
                            </template>
                        </duplicate-table>

                        <pagination-component v-if="global_total_pages > 1" :current-page="global_page"
                            :total-pages="global_total_pages" @change-page="(p) => fetchGlobalDuplicates(p)">
                        </pagination-component>
                    </div>
  </div>
  <div v-show="tab === 'history'">
                    <duplicate-table
                        item-type="history"
                        :items="history_list"
                        default-view="table"
                        selectable
                        :bulk-actions="[{ key: 'delete', label: 'Delete selected', icon: 'fa-trash', variant: 'danger' }]"
                        :is-admin="true"
                        :per-page="history_per_page"
                        @update:per-page="handleHistoryPerPageChange"
                        @refresh="fetchHistory(current_page)"
                        @bulk-delete="handleBulkDeleteHistory">
                    </duplicate-table>

                    <div v-if="total_pages > 1" class="mt-4">
                        <pagination-component :current-page="current_page" :total-pages="total_pages"
                            @change-page="changePage"></pagination-component>
  </div>
</div>`,
}
