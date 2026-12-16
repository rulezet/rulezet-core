/**
 * requestsPage.js — the v2 list of ownership requests (v2/admin/request.html): /requests/data, what this user may see:
 * to decide, decided, sent by me (the three buttons). A request on one rule is decided from the list, one on a source (several rules to
 * choose) on its page, /requests/<id>. Who may decide comes from the server (can_decide).
 */
import { useList, listComponents } from '/static/js/v2/components/listPage.js'
import { PersonAvatar, ago, num } from '/static/js/v2/people/peopleParts.js'
import { gitProviderIcon } from '/static/js/components/git-links.js'
import { statusOf, decide } from '/static/js/v2/moderation/requestParts.js'

const { createApp, ref, onMounted } = Vue
const VIEWS = [{ value: 'pending', label: 'To decide' }, { value: 'decided', label: 'Decided' }, { value: 'mine', label: 'Sent by me' }]

export function mountRequests(el) {
    createApp({
        delimiters: ['[[', ']]'],
        components: { ...listComponents, 'person-avatar': PersonAvatar },
        setup() {
            // ?tab=mine | history: older links (the create page, notifications)
            const address = new URL(location), old = { mine: 'mine', history: 'decided' }[address.searchParams.get('tab')]
            if (address.searchParams.has('tab')) { address.searchParams.delete('tab'); if (old) address.searchParams.set('view', old); history.replaceState(null, '', address) }
            const list = useList({
                url: '/requests/data', viewKey: 'rz-requests-view',
                filters: [{ key: 'view', quick: true, facet: '/requests/facet', initial: 'pending', options: VIEWS }, { key: 'kind', label: 'About', facet: '/requests/facet' }, { key: 'status', label: 'Status', facet: '/requests/facet' }],
                sorts: [{ value: 'date:desc', label: 'Newest' }, { value: 'date:asc', label: 'Oldest' }],
            })
            const columns = [{ key: 'about', label: 'About', main: true }, { key: 'owner', label: 'Owner' }, { key: 'asker', label: 'Asked by' },
                             { key: 'count', label: 'Rules', cls: 'is-num' }, { key: 'date', label: 'Date', sort: 'date', cls: 'is-small' }, { key: 'status', label: 'Status', cls: 'is-small' }]
            const title = r => r.kind === 'rule' ? (r.rule ? r.rule.title : 'A deleted rule')
                : r.kind === 'source' ? r.source.replace(/^https?:\/\/(www\.)?/, '').replace(/\.git$/, '') : `${num(r.count)} rule${r.count === 1 ? '' : 's'} given by an admin`
            const icon = r => r.kind === 'rule' ? 'fa-solid fa-shield-halved' : r.kind === 'source' ? gitProviderIcon(r.source) : 'fa-solid fa-user-shield'
            const busy = ref(0)
            async function answer(r, accept) {
                busy.value = r.id
                const done = await decide(r.id, accept, [r.rule?.id], accept
                    ? `Give this rule to ${r.requester?.username}?\n\n${title(r)}\n${r.requester?.username} becomes its owner; ${r.owner?.username || 'its owner'} stays listed as a contributor.`
                    : `Refuse the request of ${r.requester?.username}?\n\n${title(r)} keeps its owner.`)
                busy.value = 0
                if (done) list.load(true)
            }
            onMounted(() => list.load())
            return { list, columns, title, icon, statusOf, answer, busy, ago, num }
        },
    }).mount(el)
}
