/**
 * organisationsPage.js — the v2 Organisations page (v2/admin/organisations.html): one card per organisation, and a
 * side panel to create or edit one — its badge (live preview), its website, its people — /account/organisations*.
 * An organisation is only a badge on profiles: it gives no right.
 */
import { V2Drawer } from '/static/js/v2/components/popup.js'
import IconPicker from '/static/js/tags/utils/iconPicker.js'
import { readableTextColor } from '/static/js/utils/color.js'
import { PersonAvatar, PeopleFaces, PersonPicker, OrgBadge, call } from '/static/js/v2/people/peopleParts.js'
import { create_message } from '/static/js/toaster.js'

const { createApp, ref, reactive, computed, onMounted } = Vue

const COLORS = ['#1d4ed8', '#0f766e', '#15803d', '#b45309', '#dc2626', '#be185d', '#6f42c1', '#334155']
const BLANK = { id: null, name: '', label: '', website: '', icon: 'fa-building', color: COLORS[0] }

export function mountOrganisations(el) {
    createApp({
        delimiters: ['[[', ']]'],
        components: { 'v2-drawer': V2Drawer, 'icon-picker': IconPicker, 'person-avatar': PersonAvatar, 'people-faces': PeopleFaces, 'person-picker': PersonPicker, 'org-badge': OrgBadge },
        setup() {
            const orgs = ref(null), q = ref('')
            const shown = computed(() => {
                const t = q.value.trim().toLowerCase()
                return (orgs.value || []).filter(o => !t || [o.name, o.label, o.website].some(x => (x || '').toLowerCase().includes(t)))
            })
            async function load() { const d = await call('/account/organisations?people=1'); orgs.value = d ? d.organisations : orgs.value || [] }

            // ── the panel ──
            const form = reactive({ ...BLANK }), open = ref(false), saved = ref(''), busy = ref(false), members = ref(null)
            const pick = o => ({ id: o.id, name: o.name, label: o.label || '', website: o.website || '', icon: o.icon, color: o.color })
            const changed = computed(() => JSON.stringify(form) !== saved.value)
            const validColor = computed(() => /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.test(form.color))
            const preview = computed(() => {
                const color = validColor.value ? form.color : '#64748b'
                return { name: form.name || 'Organisation', text: form.label.trim() || form.name.trim() || 'Organisation', icon: form.icon || 'fa-building', color, text_color: readableTextColor(color) }
            })
            async function loadMembers(id) { members.value = null; const d = await call(`/account/organisations/${id}/members`); if (d && form.id === id) members.value = d.members }
            function setForm(o) { Object.assign(form, pick(o)); saved.value = JSON.stringify(form) }
            function edit(o) { setForm(o); open.value = true; loadMembers(o.id); setUrl(o.id) }
            function create() { Object.assign(form, BLANK); saved.value = JSON.stringify(form); members.value = null; open.value = true }
            function setUrl(id) { history.replaceState(null, '', location.pathname + (id ? '?org=' + id : '')) }
            async function close() {
                if (changed.value && !(await window.rzConfirm('Close without saving?\n\nYour changes to this organisation are lost.'))) return
                open.value = false; setUrl(null)
            }
            async function save() {
                busy.value = true
                const fresh = !form.id
                const d = await call(fresh ? '/account/organisations' : '/account/organisations/' + form.id,
                    { name: form.name.trim(), label: form.label.trim(), website: form.website.trim(), icon: form.icon, color: form.color })
                busy.value = false
                if (!d) return
                setForm(d.organisation)
                create_message(fresh ? `${d.organisation.name} is created. Add its people.` : `${d.organisation.name} is saved.`, 'success-subtle')
                if (fresh) { loadMembers(form.id); setUrl(form.id) }
                load()
            }
            async function remove() {
                const n = members.value ? members.value.length : 0
                if (!(await window.rzConfirm(`Delete ${form.name}?\n\n${n ? n + (n === 1 ? ' person loses' : ' people lose') + ' its badge and keep their account.' : 'Nobody is in it.'}`))) return
                busy.value = true
                const d = await call(`/account/organisations/${form.id}/delete`, {})
                busy.value = false
                if (!d) return
                create_message('Organisation deleted.', 'success-subtle')
                open.value = false; setUrl(null); load()
            }
            const search = async t => {
                const d = await call('/account/users_data_table?per_page=8&sort=first_name&dir=asc&search=' + encodeURIComponent(t))
                const inIt = new Set((members.value || []).map(m => m.id))
                return ((d || {}).items || []).filter(x => !inIt.has(x.id))
            }
            async function setMember(p, member) {
                busy.value = true
                const d = await call(`/account/organisations/${form.id}/members`, { userId: p.id, member })
                busy.value = false
                if (!d) return
                members.value = d.members
                create_message(member ? `${p.username} is in ${form.name}.` : `${p.username} left ${form.name}.`, 'success-subtle')
                load()
            }
            onMounted(async () => {
                await load()
                const id = Number(new URLSearchParams(location.search).get('org')), o = id && orgs.value.find(x => x.id === id)
                if (o) edit(o)
            })
            const host = w => { try { return new URL(w).hostname.replace(/^www\./, '') } catch (e) { return w } }
            return { orgs, shown, q, form, open, busy, members, changed, validColor, preview, edit, create, close, save, remove, search, setMember, host, COLORS }
        },
    }).mount(el)
}
