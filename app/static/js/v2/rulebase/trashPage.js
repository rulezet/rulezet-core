/**
 * trashPage.js — v2 Admin › Trash (v2/rule/trash.html): RuleList on /rule/trash/data_table, the trash's own filters
 * (format, source, when, by whom, deleted together: /rule/trash/facet) and what is done with the rules — one, the ticked
 * ones, every rule matching the filters, or the whole trash. A filter is sent as a query string with the number of rules
 * shown: the server refuses if another number matches by then. Above 50 rules it runs as a job (JobLine).
 */
import RuleList from '/static/js/rule/ruleList.js'
import FilterMenu from '/static/js/components/FilterMenu.js'
import JobLine from '/static/js/v2/components/JobLine.js'
import { V2Dialog } from '/static/js/v2/components/popup.js'
import { call, num } from '/static/js/v2/people/peopleParts.js'
import { formatLook } from '/static/js/rule/formatChip.js'
import { create_message } from '/static/js/toaster.js'

const { createApp, ref, reactive, computed, watch, nextTick, onMounted } = Vue
const FILTERS = [['fmt', 'Format'], ['src', 'Source'], ['when', 'Deleted'], ['by', 'By'], ['batch', 'Deleted together']]
const s = n => n === 1 ? '' : 's'

export function mountTrash(el, { csrf }) {
    createApp({
        delimiters: ['[[', ']]'],
        components: { 'rule-list': RuleList, 'filter-menu': FilterMenu, 'job-line': JobLine, 'v2-dialog': V2Dialog },
        setup() {
            const u = new URLSearchParams(location.search)
            const f = reactive(Object.fromEntries(FILTERS.map(([k]) => [k, u.get(k) || ''])))
            const only = ref(/^\d+$/.test(u.get('highlight') || '') ? u.get('highlight') : '')         // from the page of a deleted rule
            const labels = reactive({}), list = ref(null), busy = ref(false), whole = ref(0), jobs = ref([]), conflict = ref(null)
            const own = () => { const p = new URLSearchParams(); for (const [k] of FILTERS) if (f[k]) p.set(k, f[k]); if (only.value) p.set('ids', only.value); return p }
            const feed = computed(() => { const p = own().toString(); return '/rule/trash/data_table' + (p ? '?' + p : '') })

            const menus = FILTERS.map(([key, label]) => ({
                key, label, search: key === 'src',
                load: async (term = '') => {
                    const p = own(), q = new URLSearchParams(location.search).get('search')
                    p.set('field', key); if (term) p.set('term', term); if (q) p.set('search', q)
                    const r = await fetch('/rule/trash/facet?' + p), items = r.ok ? (await r.json()).items : []
                    for (const i of items) { if (key === 'fmt') i.label = formatLook(i.value).title || i.value; labels[key + ':' + i.value] = i.label }
                    return { has_more: false, items }
                },
            }))
            const chips = computed(() => [...FILTERS.filter(([k]) => f[k]).map(([key, label]) => ({ key, label, text: labels[key + ':' + f[key]] || '…' })), ...(only.value ? [{ key: 'only', label: 'Rule', text: '#' + only.value }] : [])])
            function setFilter(k, v) { if (k === 'only') only.value = ''; else f[k] = v || '' }
            function clearFilters() { for (const [k] of FILTERS) f[k] = ''; only.value = '' }
            watch(feed, async () => {
                const x = new URL(location); x.searchParams.delete('highlight')
                for (const [k] of FILTERS) if (f[k]) x.searchParams.set(k, f[k]); else x.searchParams.delete(k)
                history.replaceState(null, '', x)
                await nextTick()
                list.value?.onFilterChange()
            })
            async function count() { const d = await call('/rule/trash/data_table?per_page=1'); if (d) whole.value = d.total }
            function refresh() { list.value?.onFilterChange(); count() }

            // ── restore · delete ──
            const URLS = { restore: '/rule/restore_bulk', purge: '/rule/permanent_delete_bulk' }
            async function act(what, on, n = whole.value, body = { [what === 'restore' ? 'restore_all' : 'delete_all']: true }) {
                const rules = on === 'everything' ? `the whole trash (${num(n)} rule${s(n)})` : `${num(n)} rule${s(n)}`
                if (!(await window.rzConfirm(what === 'restore' ? `Restore ${rules}?\n\nEveryone sees ${n === 1 ? 'it' : 'them'} again.`
                    : `Delete ${rules} for good?\n\n${on === 'filter' ? 'Every rule matching the filters, on all the pages. ' : ''}Their comments, votes and history go too. This cannot be undone.`))) return
                busy.value = true
                const d = await call(URLS[what], body)
                busy.value = false
                if (!d) { refresh(); return }
                if (d.job_uuid) { jobs.value = [d.job_uuid, ...jobs.value]; return }
                const done = what === 'restore' ? d.restored : d.deleted
                create_message(`${num(done)} rule${s(done)} ${what === 'restore' ? 'restored' : 'deleted for good'}.`, 'success-subtle')
                refresh()
            }
            function onBulk({ action, ids, count: n, query }) {
                if (ids !== 'ALL') { act(action, 'picked', ids.length, { ids }); return }
                const p = own()
                for (const [k, v] of new URLSearchParams(query)) if (k !== 'sort' && k !== 'dir') p.set(k, v)
                act(action, 'filter', n, { matching: p.toString(), expected: n })
            }
            async function onRow({ action, rule }) {
                if (action === 'purge') { act('purge', 'picked', 1, { ids: [rule.id] }); return }
                busy.value = true
                let d = null
                try { d = await (await fetch('/rule/restore/' + rule.id, { method: 'POST', headers: { 'X-CSRFToken': csrf } })).json() } catch (e) { /* said below */ }
                busy.value = false
                if (d?.success) { create_message(`${rule.title} is back.`, 'success-subtle'); refresh() }
                else if (d?.conflict) conflict.value = d
                else create_message('This rule could not be restored.', 'danger-subtle')
            }
            async function resolve(action) {
                busy.value = true
                const d = await call('/rule/resolve_conflict', { action, trash_id: conflict.value.trash_id, active_id: conflict.value.active_id })
                busy.value = false
                if (!d) return
                conflict.value = null
                create_message(action === 'keep_active' ? 'The copy in the trash was deleted.' : 'Restored: it replaces the other one.', 'success-subtle')
                refresh()
            }
            onMounted(() => { count(); for (const m of menus) if (f[m.key]) m.load() })
            return {
                f, menus, chips, setFilter, clearFilters, feed, list, busy, whole, jobs, refresh, act, onBulk, onRow, conflict, resolve, csrf,
                // 'purge', not 'delete': RuleList answers to 'delete' itself (it sends active rules to the trash)
                BULK: [{ key: 'restore', label: 'Restore', icon: 'fa-rotate-left' }, { key: 'purge', label: 'Delete for good', icon: 'fa-fire', variant: 'danger' }],
                ROW: [{ key: 'restore', label: 'Restore', icon: 'fa-solid fa-rotate-left' }, { key: 'purge', label: 'Delete for good', icon: 'fa-solid fa-fire' }],
            }
        },
    }).mount(el)
}
