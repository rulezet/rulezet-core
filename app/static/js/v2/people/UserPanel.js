/**
 * UserPanel.js — everything an admin does with one user, in the side panel of the v2 user list (and nowhere else:
 * the table and the cards only open it). Replaces the classic row of icons and its four modals.
 * Each choice is saved when made, on the classic routes: roles /admin/roles/<id>/users/add|remove, admin rights
 * /account/promote_remove_admin, organisations /account/organisations/<id>/members, email /account/toggle_user_verified,
 * identity /account/identity_verification (reason required, history kept), /account/delete_user.
 * Props: user (changed in place, so the list follows), roles, orgs, currentUserId. Emits close, deleted(user).
 */
import { V2Drawer } from '/static/js/v2/components/popup.js'
import { PersonAvatar, OrgBadge, displayName, ago, isOnline, num, call } from '/static/js/v2/people/peopleParts.js'
import { create_message } from '/static/js/toaster.js'

const { ref, computed, watch } = Vue

export default {
    name: 'UserPanel',
    components: { 'v2-drawer': V2Drawer, 'person-avatar': PersonAvatar, 'org-badge': OrgBadge },
    props: { user: { type: Object, required: true }, roles: { type: Array, default: () => [] }, orgs: { type: Array, default: () => [] }, currentUserId: { type: Number, required: true } },
    emits: ['close', 'deleted'],
    setup(props, { emit }) {
        const busy = ref('')                         // what is being saved: 'role:3', 'org:1', 'admin', 'email', 'identity', 'delete'
        const showEmail = ref(false)
        const self = computed(() => props.user.id === props.currentUserId)
        const name = computed(() => displayName(props.user))
        const sso = computed(() => props.user.auth_provider && props.user.auth_provider !== 'local')
        async function save(what, url, body) { busy.value = what; const d = await call(url, body); busy.value = ''; return d }

        const hasRole = r => (props.user.roles || []).some(x => x.id === r.id)
        async function toggleRole(r) {
            const has = hasRole(r)
            if (!await save('role:' + r.id, `/admin/roles/${r.id}/users/${has ? 'remove' : 'add'}`, { user_id: props.user.id })) return
            props.user.roles = has ? props.user.roles.filter(x => x.id !== r.id) : [...(props.user.roles || []), { id: r.id, name: r.name }]
            create_message(has ? `${name.value} no longer has the role ${r.name}.` : `${name.value} has the role ${r.name}.`, 'success-subtle')
        }
        async function toggleAdmin() {
            const on = !props.user.admin
            if (!(await window.rzConfirm(on ? `Make ${name.value} an admin?\n\nAdmins can do everything: users, rules, settings, every admin page.` : `Remove the admin rights of ${name.value}?`))) return
            const d = await save('admin', '/account/promote_remove_admin', { userId: props.user.id, action: on ? 'promote' : 'remove' })
            if (!d) return
            props.user.admin = d.admin
            create_message(d.admin ? `${name.value} is now an admin.` : `${name.value} is no longer an admin.`, 'success-subtle')
        }
        const inOrg = o => (props.user.organisations || []).some(x => x.id === o.id)
        async function toggleOrg(o) {
            const has = inOrg(o)
            if (!await save('org:' + o.id, `/account/organisations/${o.id}/members`, { userId: props.user.id, member: !has })) return
            props.user.organisations = has ? props.user.organisations.filter(x => x.id !== o.id) : [...(props.user.organisations || []), o]
            create_message(has ? `${name.value} left ${o.name}.` : `${name.value} is in ${o.name}.`, 'success-subtle')
        }
        async function toggleEmail() {
            const d = await save('email', '/account/toggle_user_verified', { userId: props.user.id })
            if (!d) return
            props.user.is_verified = d.verified
            create_message(d.verified ? 'Email marked as verified.' : 'Email marked as not verified.', 'success-subtle')
        }

        // ── identity: an admin checked who this person is ──
        const history = ref(null), reason = ref(''), asking = ref(false)
        async function loadHistory() {
            history.value = null; asking.value = false; reason.value = ''; showEmail.value = false
            const id = props.user.id, d = await call('/account/identity_verification/' + id)
            if (d && id === props.user.id) history.value = d.history
        }
        watch(() => props.user.id, loadHistory, { immediate: true })
        async function saveIdentity() {
            const d = await save('identity', '/account/identity_verification', { userId: props.user.id, verified: !props.user.identity_verified, justification: reason.value.trim() })
            if (!d) return
            props.user.identity_verified = d.identity_verified
            create_message(d.identity_verified ? `The identity of ${name.value} is verified.` : 'Verification withdrawn.', 'success-subtle')
            loadHistory()
        }

        async function remove() {
            if (!(await window.rzConfirm(`Delete ${name.value}?\n\nThe account is deleted for good. Its rules are kept, owned by the platform's default account.`))) return
            const d = await save('delete', '/account/delete_user', { id: props.user.id })
            if (!d) return
            create_message(`${name.value} was deleted.`, 'success-subtle')
            emit('deleted', props.user)
        }
        const logs = computed(() => '/admin/logs?' + new URLSearchParams({ user_id: props.user.id, username: props.user.username || props.user.first_name || '' }))
        return { busy, showEmail, self, name, sso, hasRole, toggleRole, toggleAdmin, inOrg, toggleOrg, toggleEmail, history, reason, asking, saveIdentity, remove, logs, ago, isOnline, num }
    },
    template: `
<v2-drawer :label="'Manage ' + name" @close="$emit('close')">
    <template #head>
        <person-avatar :person="user" :size="54" :online="isOnline(user)"></person-avatar>
        <div class="pp-who"><h2>{{ name }}<i v-if="user.identity_verified" class="fa-solid fa-circle-check pp-tick" title="Identity verified by an admin"></i></h2>
            <p>@{{ user.username }}<span v-if="self" class="pp-tag">You</span><span v-if="user.admin" class="pp-tag is-admin"><i class="fa-solid fa-crown"></i>Admin</span></p>
            <div class="pp-who-links"><a :href="'/account/detail_user/' + user.id"><i class="fa-regular fa-user"></i>Profile</a><a :href="logs"><i class="fa-solid fa-list-ul"></i>Activity</a></div></div>
    </template>

    <section class="pp-sec">
        <dl class="pp-facts">
            <div><dt>Email</dt><dd><button type="button" class="pp-mail" :class="{ 'is-hidden': !showEmail }" :title="showEmail ? 'Hide' : 'Show the email'" @click="showEmail = !showEmail">{{ user.email }}</button></dd></div>
            <div><dt>Signs in with</dt><dd>{{ sso ? 'Single sign-on (' + user.auth_provider.toUpperCase() + ')' : 'Password' }}</dd></div>
            <div><dt>Joined</dt><dd>{{ user.created_at || '—' }}</dd></div>
            <div><dt>Last active</dt><dd>{{ isOnline(user) ? 'Online' : ago(user.last_seen) }}</dd></div>
            <div><dt>Owns</dt><dd>{{ num(user.rule_count) }} rule{{ user.rule_count === 1 ? '' : 's' }}, {{ num(user.bundle_count) }} bundle{{ user.bundle_count === 1 ? '' : 's' }}</dd></div>
        </dl>
    </section>

    <section class="pp-sec">
        <header class="v2-sec"><h2>Rights</h2><a class="v2-sec__note pp-link" href="/admin/roles/list">All the roles</a></header>
        <label class="pp-row" :class="{ 'is-on': user.admin }" :title="self ? 'You cannot change your own admin rights' : ''">
            <span class="pp-row-ico" style="--c:#d98a1f"><i class="fa-solid fa-crown"></i></span>
            <span class="pp-row-txt"><b>Admin</b><small>Everything, on every page</small></span>
            <input type="checkbox" class="pp-switch" :checked="user.admin" :disabled="self || !!busy" @click.prevent="toggleAdmin"></label>
        <p v-if="user.admin" class="pp-note">An admin already has every right: roles add nothing.</p>
        <label v-for="r in roles" v-else :key="r.id" class="pp-row" :class="{ 'is-on': hasRole(r) }">
            <span class="pp-row-ico" style="--c:#4f7be0"><i class="fa-solid fa-user-shield"></i></span>
            <span class="pp-row-txt"><b>{{ r.name }}</b><small v-if="r.description">{{ r.description }}</small></span>
            <input type="checkbox" class="pp-switch" :checked="hasRole(r)" :disabled="!!busy" @click.prevent="toggleRole(r)"></label>
    </section>

    <section class="pp-sec">
        <header class="v2-sec"><h2>Organisations</h2><a class="v2-sec__note pp-link" href="/account/admin/organisations">Manage them</a></header>
        <div v-if="orgs.length" class="pp-orgs">
            <button v-for="o in orgs" :key="o.id" type="button" class="pp-org-pick" :class="{ 'is-on': inOrg(o) }" :aria-pressed="inOrg(o)" :disabled="!!busy" @click="toggleOrg(o)">
                <i :class="inOrg(o) ? 'fa-solid fa-check' : 'fa-solid fa-plus'"></i><org-badge :org="o"></org-badge><span v-if="o.text !== o.name">{{ o.name }}</span></button>
        </div>
        <p v-else class="pp-note">No organisation exists yet.</p>
        <p class="pp-note">A badge on the profile. It gives no right.</p>
    </section>

    <section class="pp-sec">
        <header class="v2-sec"><h2>Verification</h2></header>
        <label class="pp-row" :class="{ 'is-on': user.is_verified }">
            <span class="pp-row-ico" style="--c:#2fb36f"><i class="fa-solid fa-envelope-circle-check"></i></span>
            <span class="pp-row-txt"><b>Email verified</b><small>Set by the link in the sign-up email, or here</small></span>
            <input type="checkbox" class="pp-switch" :checked="user.is_verified" :disabled="!!busy" @click.prevent="toggleEmail"></label>
        <div class="pp-row pp-row--open" :class="{ 'is-on': user.identity_verified }">
            <span class="pp-row-ico" style="--c:#14a3b8"><i class="fa-solid fa-id-card"></i></span>
            <span class="pp-row-txt"><b>{{ user.identity_verified ? 'Identity verified' : 'Identity not verified' }}</b><small>An admin checked this person is who they say they are</small></span>
            <button v-if="!asking" type="button" class="imp-btn pp-btn-s" @click="asking = true">{{ user.identity_verified ? 'Withdraw' : 'Verify' }}</button>
            <form v-if="asking" class="pp-reason" @submit.prevent="saveIdentity">
                <label :for="'pp-why-' + user.id">{{ user.identity_verified ? 'Why withdraw it?' : 'How did you check who they are?' }}</label>
                <textarea :id="'pp-why-' + user.id" v-model="reason" rows="3" maxlength="2000" :placeholder="user.identity_verified ? 'The account was handed over to someone else' : 'Met at the conference, confirmed from their company email'"></textarea>
                <div><small>{{ reason.trim().length < 10 ? '10 characters at least. Kept in the history.' : 'Kept in the history.' }}</small>
                    <button type="button" class="imp-btn pp-btn-s" @click="asking = false">Cancel</button>
                    <button type="submit" class="imp-btn pp-btn-s" :class="user.identity_verified ? 'imp-btn--danger' : 'imp-btn--main'" :disabled="reason.trim().length < 10 || !!busy">{{ user.identity_verified ? 'Withdraw' : 'Verify' }}</button></div>
            </form>
        </div>
        <ol v-if="history && history.length" class="pp-history">
            <li v-for="h in history" :key="h.id" :class="h.verified ? 'is-yes' : 'is-no'"><b>{{ h.verified ? 'Verified' : 'Withdrawn' }}</b> by {{ h.by ? h.by.username : 'a deleted admin' }}, {{ (h.created_at || '').slice(0, 10) }}<q>{{ h.justification }}</q></li>
        </ol>
    </section>

    <section v-if="!self" class="pp-sec pp-sec--end">
        <p v-if="user.is_protected_system_user" class="pp-note"><i class="fa-solid fa-lock"></i> System account of a connector: it owns the synced rules and cannot be deleted.</p>
        <template v-else><p class="pp-note">Deleting the account is final. Its rules are kept, owned by the platform's default account.</p>
            <button type="button" class="imp-btn pp-del" :disabled="!!busy" @click="remove"><i class="fa-solid fa-trash"></i>Delete the account</button></template>
    </section>
</v2-drawer>`,
}
