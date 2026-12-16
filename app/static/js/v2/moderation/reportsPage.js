/**
 * reportsPage.js — the v2 Reports page (v2/report/admin_reports.html): /report/admin/data + /report/admin/facet (counts).
 * Opens on what is to review. A click opens the report under its row: the reported content itself (ReportedContent.js, one view per type), the other reports
 * about it (/report/admin/<id>/context), and the decision. Rows can be ticked to decide on several (/report/admin/bulk).
 * Reports from before the Report table (id "legacy-…") can only be deleted, or have their rule deleted.
 */
import { useList, listComponents } from '/static/js/v2/components/listPage.js'
import { PersonAvatar, ago, call } from '/static/js/v2/people/peopleParts.js'
import ReportedContent from '/static/js/v2/moderation/ReportedContent.js'
import { create_message } from '/static/js/toaster.js'

const { createApp, ref, onMounted } = Vue

const TYPES = {
    rule: { icon: 'fa-solid fa-shield-halved', color: '#4f7be0', label: 'Rule' },
    bundle: { icon: 'fa-solid fa-layer-group', color: '#14a3b8', label: 'Bundle' },
    comment: { icon: 'fa-regular fa-comment', color: '#8b6fe0', label: 'Comment' },
}
const STATUS = {
    pending: { cls: 'is-wait', icon: 'fa-solid fa-hourglass-half', label: 'To review' },
    checked: { cls: 'is-seen', icon: 'fa-solid fa-eye', label: 'Seen' },
    resolved: { cls: 'is-yes', icon: 'fa-solid fa-circle-check', label: 'Resolved' },
    dismissed: { cls: 'is-off', icon: 'fa-solid fa-ban', label: 'Dismissed' },
}

export function mountReports(el) {
    createApp({
        delimiters: ['[[', ']]'],
        components: { ...listComponents, 'person-avatar': PersonAvatar, 'reported-content': ReportedContent },
        setup() {
            const list = useList({
                url: '/report/admin/data', keep: ['report'], viewKey: 'rz-reports-view',
                filters: [
                    { key: 'status', label: 'Status', facet: '/report/admin/facet', initial: 'pending', name: v => STATUS[v]?.label },
                    { key: 'object_type', label: 'About', facet: '/report/admin/facet', name: v => TYPES[v]?.label },
                    { key: 'reason', label: 'Reason', facet: '/report/admin/facet' },
                ],
                sorts: [{ value: 'created_at:desc', label: 'Newest' }, { value: 'created_at:asc', label: 'Oldest' }, { value: 'reason:asc', label: 'Reason' }, { value: 'reporter_name:asc', label: 'Reporter' }],
            })
            const columns = [{ key: 'about', label: 'About', main: true }, { key: 'reason', label: 'Reason', sort: 'reason' }, { key: 'by', label: 'Reported by', sort: 'reporter_name' },
                             { key: 'date', label: 'Date', sort: 'created_at', cls: 'is-small' }, { key: 'status', label: 'Status', sort: 'status', cls: 'is-small' }]
            const person = r => ({ id: r.user_id, username: r.reporter_name, profile_picture: r.user_avatar })

            // ── the report open under its row ──
            const current = ref(null), about = ref(null), busy = ref(false)
            const setUrl = id => { const u = new URL(location); if (id) u.searchParams.set('report', id); else u.searchParams.delete('report'); history.replaceState(null, '', u) }
            async function open(r) {
                if (current.value?.id === r.id) { close(); return }
                current.value = r; about.value = null; setUrl(r.id)
                const d = await call(`/report/admin/${r.id}/context`)
                if (current.value?.id === r.id) about.value = d || { object: { exists: false }, others: [] }
            }
            function close() { current.value = null; setUrl(null) }

            const DONE = { resolve: ['resolved', 'Report resolved.'], dismiss: ['dismissed', 'Report dismissed.'], check: ['checked', 'Marked as seen.'], uncheck: ['pending', 'Back in "To review".'] }
            async function decide(action) {
                const r = current.value
                busy.value = true
                const d = await call(`/report/admin/${r.id}/${action}`, {})
                busy.value = false
                if (!d) return
                r.status = DONE[action][0]
                create_message(DONE[action][1], 'success-subtle')
                await list.load(true)
                const same = list.items.find(x => x.id === r.id)
                if (same && current.value?.id === r.id) current.value = same
                else if (action === 'resolve' || action === 'dismiss') close()
            }
            async function deleteReport() {
                if (!(await window.rzConfirm('Delete this report?\n\nOnly the report: what it is about stays.'))) return
                busy.value = true
                const d = await call(`/report/admin/${current.value.id}/delete`, {})
                busy.value = false
                if (d) { create_message('Report deleted.', 'success-subtle'); close(); list.load(true) }
            }
            async function deleteTarget() {
                const r = current.value, o = about.value?.object
                if (!(await window.rzConfirm(`Delete this ${r.object_type}?\n\n${o?.title || r.object_label}\n${o?.deletion || ''} Every report about it goes too.`))) return
                busy.value = true
                const d = await call(`/report/admin/${r.id}/delete_target`, {})
                busy.value = false
                if (d) { create_message(`${TYPES[r.object_type]?.label || 'Content'} deleted.`, 'success-subtle'); close(); list.load(true) }
            }

            // ── several at once ──
            const ASK = { delete: n => `Delete ${n} report${n === 1 ? '' : 's'}?\n\nOnly the reports: what they are about stays.`,
                          delete_target: n => `Delete what these ${n} report${n === 1 ? ' is' : 's are'} about?\n\nRules go to the trash, comments are hidden, bundles are deleted for good. Their reports go too.` }
            async function bulk(action) {
                const ids = [...list.ticked]
                if (ASK[action] && !(await window.rzConfirm(ASK[action](ids.length)))) return
                busy.value = true
                const d = await call('/report/admin/bulk', { action, ids })
                busy.value = false
                if (d) { create_message(d.message, 'success-subtle'); list.ticked.clear(); list.load(true) }
            }
            onMounted(async () => {
                await list.load()
                const id = new URLSearchParams(location.search).get('report'), r = id && list.items.find(x => String(x.id) === id)
                if (r) open(r); else if (id) setUrl(null)
            })
            return { list, columns, TYPES, STATUS, person, current, about, busy, open, close, decide, deleteReport, deleteTarget, bulk, ago }
        },
    }).mount(el)
}
