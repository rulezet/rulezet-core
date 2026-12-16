/**
 * messagesPage.js — the v2 Messages oversight (v2/messages/admin_oversight.html): the conversations, then, under the
 * one opened, who wrote when and how much — never the text. Revealing one message is asked, and written to the activity log
 * with the admin's name by the server (/admin/messages/api/messages/<id>/reveal).
 */
import { useList, listComponents } from '/static/js/v2/components/listPage.js'
import { PersonAvatar, PeopleFaces, num, call } from '/static/js/v2/people/peopleParts.js'
import MessageText from '/static/js/components/chat/message-text.js'

const { createApp, ref, reactive, onMounted } = Vue

const KIND = [{ value: 'public', label: 'Public channels' }, { value: 'private', label: 'Private channels' }, { value: 'direct', label: 'Direct conversations' }]
const person = u => ({ id: u.id, username: u.name, profile_picture: u.avatar })
// the dates of the messages are ISO (…Z)
const when = iso => iso ? new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : 'Never'

export function mountMessages(el) {
    createApp({
        delimiters: ['[[', ']]'],
        components: { ...listComponents, 'person-avatar': PersonAvatar, 'people-faces': PeopleFaces, 'message-text': MessageText },
        setup() {
            const list = useList({
                url: '/admin/messages/api/conversations', searchParam: 'q', perPage: 30, keep: ['c'], viewKey: 'rz-oversight-view', idKey: 'uuid',
                filters: [{ key: 'kind', label: 'Kind', options: KIND }],
                read: d => ({ items: d.conversations, total: d.total, pages: d.pages }),
            })
            const columns = [{ key: 'name', label: 'Conversation', main: true }, { key: 'members', label: 'Members' }, { key: 'messages', label: 'Messages', cls: 'is-num' }, { key: 'last', label: 'Last message', cls: 'is-small' }]
            const look = c => c.kind === 'direct' ? { icon: 'fa-solid fa-user-group', color: '#8b6fe0', label: 'Direct conversation' }
                : c.is_private ? { icon: 'fa-solid fa-lock', color: '#d98a1f', label: 'Private channel' } : { icon: 'fa-solid fa-hashtag', color: '#4f7be0', label: 'Public channel' }
            const title = c => c.kind === 'direct' ? c.members.map(m => m.name).join(' and ') || 'Direct conversation' : c.name

            const current = ref(null), messages = ref(null), more = ref(false), loading = ref(false)
            const shown = reactive({})
            const setUrl = id => { const u = new URL(location); if (id) u.searchParams.set('c', id); else u.searchParams.delete('c'); history.replaceState(null, '', u) }
            async function fetchMessages(c, before) {
                loading.value = true
                const d = await call(`/admin/messages/api/conversations/${c.uuid}${before ? '?before=' + before : ''}`)
                loading.value = false
                if (current.value?.uuid !== c.uuid) return
                messages.value = [...(before ? messages.value : []), ...((d || {}).messages || [])]
                more.value = !!(d || {}).has_more
            }
            function open(c) { if (current.value?.uuid === c.uuid) { close(); return } current.value = c; messages.value = null; setUrl(c.uuid); fetchMessages(c) }
            function close() { current.value = null; setUrl(null) }
            const older = () => fetchMessages(current.value, messages.value[messages.value.length - 1].id)
            async function reveal(m) {
                if (!(await window.rzConfirm(`Read this message of ${m.author?.name || 'a deleted user'}?\n\nOnly to check a misuse. It is written to the activity log with your name.`))) return
                const d = await call(`/admin/messages/api/messages/${m.id}/reveal`, {})
                if (d) shown[m.id] = d.content
            }
            const marks = m => [m.image && 'image', m.reply && 'reply', m.edited && 'edited', m.pinned && 'pinned', m.deleted && 'deleted', m.reactions && `${m.reactions} reaction${m.reactions === 1 ? '' : 's'}`].filter(Boolean)
            onMounted(async () => {
                await list.load()
                const id = new URLSearchParams(location.search).get('c'), c = id && list.items.find(x => x.uuid === id)
                if (c) open(c); else if (id) setUrl(null)
            })
            return { list, columns, look, title, person, when, num, current, messages, more, loading, shown, open, close, older, reveal, marks }
        },
    }).mount(el)
}
