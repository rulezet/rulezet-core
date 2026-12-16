/**
 * peopleParts.js — what the v2 People pages share (users, roles, one role, organisations): an avatar, a few faces,
 * an organisation's badge, the search that picks a person, dates, the look of the permissions.
 * Styles: css/v2/people/people.css (pp-*).
 */
import { apiFetch } from '/static/js/constants.js'
import { create_message } from '/static/js/toaster.js'

const { ref, computed, onBeforeUnmount } = Vue

const TINTS = ['#4f7be0', '#14a3b8', '#2fb36f', '#d98a1f', '#ef6c4a', '#8b6fe0', '#d14f92', '#64748b']
export const displayName = u => [u.first_name, u.last_name].map(x => (x || '').trim()).filter(Boolean).join(' ') || u.username || 'User ' + u.id
const initials = n => (n || '?').trim().split(/\s+/).slice(0, 2).map(w => w[0]).join('').toUpperCase()

/** '2026-12-07 09:15' (UTC, as the API gives it) → '9 days ago' */
export function ago(iso) {
    if (!iso) return 'Never'
    const s = (Date.now() - new Date(iso.replace(' ', 'T') + 'Z').getTime()) / 1000
    if (s < 60) return 'Just now'
    for (const [sec, name] of [[31536000, 'year'], [2592000, 'month'], [604800, 'week'], [86400, 'day'], [3600, 'hour'], [60, 'minute']]) {
        if (s >= sec) { const v = Math.floor(s / sec); return `${v} ${name}${v === 1 ? '' : 's'} ago` }
    }
}
/** signed in and active in the last 15 minutes (is_connected alone stays on when a session is simply closed) */
export const isOnline = u => !!u.is_connected && !!u.last_seen && Date.now() - new Date(u.last_seen.replace(' ', 'T') + 'Z') < 15 * 60000
export const num = n => Number(n || 0).toLocaleString('en-US')

/** POST (or GET without body): the answer's data, or null after a toast with the reason. */
export async function call(url, body) {
    try {
        const r = await apiFetch(url, body === undefined ? 'GET' : 'POST', body === undefined ? null : body)
        const d = await r.json()
        if (r.ok && d.success !== false) return d
        create_message(d.message || 'This could not be saved.', 'danger-subtle')
    } catch (e) { create_message('Network error.', 'danger-subtle') }
    return null
}

// what each permission looks like, by the part before the dot (its key is app/features/roles/roles_core.py)
const PERMISSION_LOOK = {
    ai: { icon: 'fa-solid fa-robot', color: '#8b6fe0', group: 'AI' },
    rule: { icon: 'fa-solid fa-shield-halved', color: '#4f7be0', group: 'Rules' },
    github: { icon: 'fa-brands fa-git-alt', color: '#ef6c4a', group: 'Git' },
}
export const permissionLook = key => PERMISSION_LOOK[(key || '').split('.')[0]] || { icon: 'fa-solid fa-key', color: '#64748b', group: 'Other' }

export const PersonAvatar = {
    name: 'PersonAvatar',
    props: { person: { type: Object, required: true }, size: { type: Number, default: 34 }, online: Boolean },
    setup(props) {
        const broken = ref(false)
        const name = computed(() => props.person.username || displayName(props.person))
        const tint = computed(() => TINTS[(props.person.id || 0) % TINTS.length])
        return { broken, name, tint, initials }
    },
    template: `<span class="pp-ava" :style="{ '--s': size + 'px', '--t': tint }" :title="name">
        <img v-if="person.profile_picture && !broken" :src="person.profile_picture" alt="" loading="lazy" @error="broken = true"><b v-else>{{ initials(name) }}</b>
        <i v-if="online" class="pp-ava-on" title="Online"></i></span>`,
}

/** The first people of a group, then how many there are in all. */
export const PeopleFaces = {
    name: 'PeopleFaces',
    components: { 'person-avatar': PersonAvatar },
    props: { people: { type: Array, default: () => [] }, total: { type: Number, default: 0 }, empty: { type: String, default: 'Nobody yet' } },
    template: `<span class="pp-faces"><template v-if="total"><person-avatar v-for="p in people" :key="p.id" :person="p" :size="26"></person-avatar>
        <span class="pp-faces-n">{{ total }} {{ total === 1 ? 'person' : 'people' }}</span></template><span v-else class="pp-faces-n">{{ empty }}</span></span>`,
}

export const OrgBadge = {
    name: 'OrgBadge',
    props: { org: { type: Object, required: true } },
    template: `<span class="pp-org" :style="{ background: org.color, color: org.text_color }" :title="org.name"><i class="fa-solid" :class="org.icon"></i>{{ org.text }}</span>`,
}

/** Search a person and pick them. search(q) => Promise<[{id, username, profile_picture}]>; emits pick(person). */
export const PersonPicker = {
    name: 'PersonPicker',
    components: { 'person-avatar': PersonAvatar },
    props: { search: { type: Function, required: true }, placeholder: { type: String, default: 'Add a person: name or email…' }, busy: Boolean },
    emits: ['pick'],
    setup(props, { emit }) {
        const q = ref(''), found = ref(null), at = ref(0)
        let timer = null, seq = 0
        function onInput() {
            clearTimeout(timer)
            const my = ++seq, v = q.value.trim()
            if (!v) { found.value = null; return }
            timer = setTimeout(async () => { const r = await props.search(v).catch(() => []); if (my === seq) { found.value = r; at.value = 0 } }, 250)
        }
        function pick(p) { if (!p || props.busy) return; emit('pick', p); q.value = ''; found.value = null; seq++ }
        function move(d) { if (found.value?.length) at.value = (at.value + d + found.value.length) % found.value.length }
        onBeforeUnmount(() => clearTimeout(timer))
        return { q, found, at, onInput, pick, move }
    },
    template: `<div class="pp-pick">
        <i class="fa-solid fa-user-plus"></i>
        <input v-model="q" type="text" :placeholder="placeholder" :aria-label="placeholder" autocomplete="off" @input="onInput"
            @keydown.enter.prevent="pick(found && found[at])" @keydown.down.prevent="move(1)" @keydown.up.prevent="move(-1)">
        <div v-if="found" class="pp-pick-list">
            <button v-for="(p, i) in found" :key="p.id" type="button" :class="{ 'is-at': i === at }" :disabled="busy" @mouseenter="at = i" @click="pick(p)">
                <person-avatar :person="p" :size="26"></person-avatar><span>{{ p.username }}</span><em>Add</em></button>
            <p v-if="!found.length">Nobody found.</p>
        </div>
    </div>`,
}
