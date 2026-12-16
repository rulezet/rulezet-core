/**
 * rolesPage.js — the v2 Roles page (v2/roles/role_list.html): /admin/roles/overview. One card per role (what it allows,
 * who has it), the same thing as a grid (permissions × roles), and the creation of a role, which opens its page.
 */
import { V2Dialog } from '/static/js/v2/components/popup.js'
import { PeopleFaces, permissionLook, call } from '/static/js/v2/people/peopleParts.js'

const { createApp, ref, reactive, computed, onMounted } = Vue

export function mountRoles(el) {
    createApp({
        delimiters: ['[[', ']]'],
        components: { 'v2-dialog': V2Dialog, 'people-faces': PeopleFaces },
        setup() {
            const data = ref(null), creating = ref(false), busy = ref(false)
            const form = reactive({ name: '', description: '' })
            const can = (r, p) => r.permissions.some(x => x.id === p.id)
            function ask() { Object.assign(form, { name: '', description: '' }); creating.value = true }
            async function create() {
                if (!form.name.trim()) return
                busy.value = true
                const d = await call('/admin/roles/create', { name: form.name.trim(), description: form.description.trim() })
                if (d) location.href = '/admin/roles/detail/' + d.role.id
                else busy.value = false
            }
            const roles = computed(() => data.value?.roles || [])
            onMounted(async () => { data.value = await call('/admin/roles/overview') || { roles: [], permissions: [], admin: { user_count: 0, people: [] } } })
            return { data, roles, creating, busy, form, can, ask, create, permissionLook }
        },
    }).mount(el)
}
