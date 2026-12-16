/**
 * rolePage.js — one role (v2/roles/role_detail.html), the built-in Admin included (role.id null: no permission to
 * choose, its people are the admins — User.admin, through /account/promote_remove_admin).
 * Name, description and permissions are edited in place and saved together by the bar that shows up when something
 * changed; people are added and removed at once.
 */
import PaginationComponent from '/static/js/rule/paginationComponent.js'
import { PersonAvatar, PersonPicker, permissionLook, call } from '/static/js/v2/people/peopleParts.js'
import { create_message } from '/static/js/toaster.js'

const { createApp, ref, reactive, computed, onMounted, onBeforeUnmount } = Vue

export function mountRole(el, { role: given, currentUserId }) {
    createApp({
        delimiters: ['[[', ']]'],
        components: { 'person-avatar': PersonAvatar, 'person-picker': PersonPicker, 'pagination-component': PaginationComponent },
        setup() {
            const isAdmin = given.id === null
            const role = reactive({ ...given })
            const ids = list => new Set((list || []).map(p => p.id))
            const form = reactive({ name: role.name, description: role.description || '', permissions: ids(role.permissions) })
            const permissions = ref(null), saving = ref(false)

            const groups = computed(() => {
                const out = []
                for (const p of permissions.value || []) {
                    const look = permissionLook(p.key)
                    let g = out.find(x => x.name === look.group)
                    if (!g) out.push(g = { name: look.group, ...look, items: [] })
                    g.items.push(p)
                }
                return out
            })
            const allowed = p => isAdmin || form.permissions.has(p.id)
            function toggle(p) { if (isAdmin) return; if (form.permissions.has(p.id)) form.permissions.delete(p.id); else form.permissions.add(p.id) }

            const samePermissions = () => { const a = ids(role.permissions); return a.size === form.permissions.size && [...a].every(x => form.permissions.has(x)) }
            const infoChanged = computed(() => form.name.trim() !== role.name || form.description.trim() !== (role.description || ''))
            const permissionsChanged = computed(() => !samePermissions())
            const changed = computed(() => !isAdmin && (infoChanged.value || permissionsChanged.value))
            function undo() { Object.assign(form, { name: role.name, description: role.description || '', permissions: ids(role.permissions) }) }
            async function save() {
                if (!form.name.trim()) { create_message('A role needs a name.', 'warning-subtle'); return }
                saving.value = true
                let ok = true
                if (infoChanged.value) {
                    const d = await call(`/admin/roles/${role.id}/update`, { name: form.name.trim(), description: form.description.trim() })
                    if (d) { role.name = d.role.name; role.description = d.role.description; form.name = role.name; document.title = role.name + ' — Roles — Rulezet' } else ok = false
                }
                if (ok && permissionsChanged.value) {
                    const d = await call(`/admin/roles/${role.id}/set_permissions`, { permission_ids: [...form.permissions] })
                    if (d) role.permissions = d.role.permissions; else ok = false
                }
                saving.value = false
                if (ok) create_message('Role saved.', 'success-subtle')
            }
            const leave = e => { if (changed.value) { e.preventDefault(); e.returnValue = '' } }

            // ── people ──
            const people = ref(null), total = ref(role.user_count), page = ref(1), pages = ref(1), busy = ref(false)
            const base = isAdmin ? '/admin/roles/admin/users' : `/admin/roles/${role.id}/users`
            async function loadPeople() {
                const d = await call(`${base}?page=${page.value}&per_page=20`)
                if (!d) { people.value = people.value || []; return }
                people.value = d.items; total.value = d.total; pages.value = d.total_pages
            }
            function goToPage(n) { page.value = n; loadPeople() }
            const search = async q => ((await call(`${base}/search?search=${encodeURIComponent(q)}`)) || {}).users || []
            async function add(p) {
                if (isAdmin && !(await window.rzConfirm(`Make ${p.username} an admin?\n\nAdmins can do everything: users, rules, settings, every admin page.`))) return
                busy.value = true
                const d = isAdmin ? await call('/account/promote_remove_admin', { userId: p.id, action: 'promote' }) : await call(base + '/add', { user_id: p.id })
                busy.value = false
                if (d) { create_message(isAdmin ? `${p.username} is now an admin.` : `${p.username} has this role.`, 'success-subtle'); loadPeople() }
            }
            async function remove(p) {
                if (!(await window.rzConfirm(isAdmin ? `Remove the admin rights of ${p.username}?` : `Remove ${p.username} from ${role.name}?`))) return
                busy.value = true
                const d = isAdmin ? await call('/account/promote_remove_admin', { userId: p.id, action: 'remove' }) : await call(base + '/remove', { user_id: p.id })
                busy.value = false
                if (!d) return
                create_message(isAdmin ? `${p.username} is no longer an admin.` : `${p.username} no longer has this role.`, 'success-subtle')
                if (people.value.length === 1 && page.value > 1) page.value--
                loadPeople()
            }

            async function removeRole() {
                if (!(await window.rzConfirm(`Delete the role ${role.name}?\n\n${total.value ? total.value + (total.value === 1 ? ' person loses' : ' people lose') + ' what it allows.' : 'Nobody has it.'}`))) return
                if (!await call(`/admin/roles/${role.id}/delete`, {})) return
                window.removeEventListener('beforeunload', leave)
                location.href = '/admin/roles/list'
            }

            onMounted(async () => {
                window.addEventListener('beforeunload', leave)
                loadPeople()
                permissions.value = ((await call('/admin/roles/get_all_permissions')) || {}).permissions || []
            })
            onBeforeUnmount(() => window.removeEventListener('beforeunload', leave))
            return { isAdmin, role, form, permissions, groups, allowed, toggle, changed, undo, save, saving, people, total, page, pages, goToPage, search, add, remove, busy, removeRole, currentUserId }
        },
    }).mount(el)
}
