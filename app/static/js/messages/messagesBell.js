/**
 * messagesBell.js — the Messages icon of the v2 top bar (templates/v2/_topbar.html): the number of unread
 * messages, and on click the latest conversations in a side panel (the same as the notification bell's),
 * one click away from the conversation. Conversations are read from /messages/api/conversations when the
 * panel opens; the number starts from the page (window.RZ_NAV.messages_unread), then a light request
 * every 30 s, and when the tab comes back into view.
 * The total is announced (event rz:messages-unread) so notificationBell.js adds it to the tab's title.
 */
const { createApp, ref, reactive, watch, onMounted } = Vue

const POLL_MS = 30000
const MAX_SHOWN = 15

async function getJson(url) {
    try { const r = await fetch(url); return r.ok ? await r.json() : null } catch (e) { return null }
}

function when(iso) {
    if (!iso) return ''
    const d = new Date(iso), now = new Date()
    if (d.toDateString() === now.toDateString()) return d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })
    if (now - d < 6 * 864e5) return d.toLocaleDateString(undefined, { weekday: 'short' })
    return d.toLocaleDateString(undefined, { day: 'numeric', month: 'short' })
}

const MessagesBell = {
    delimiters: ['[[', ']]'],
    setup() {
        const unread = ref((window.RZ_NAV && window.RZ_NAV.messages_unread) || 0)
        const items = ref([])
        const loading = ref(true)
        const failed = ref(false)
        const me = window.RZ_ME
        let panel = null

        async function refresh() {
            const d = await getJson('/messages/api/unread')
            const n = d && (d.unread ?? d.count ?? d.total)
            if (typeof n === 'number') unread.value = n
        }
        async function load() {
            const d = await getJson('/messages/api/conversations')
            failed.value = !d
            // unread first (muted ones keep their place), then the latest
            if (d) items.value = [...d.conversations].sort((a, b) => (b.unread && !b.is_muted ? 1 : 0) - (a.unread && !a.is_muted ? 1 : 0)).slice(0, MAX_SHOWN)
            loading.value = false
        }
        // a picture whose file is gone: the initial / icon instead of a broken image
        const broken = reactive({})
        const picture = c => (broken[c.uuid] ? null : (c.kind === 'direct' ? c.other && c.other.avatar : c.avatar))
        function open() { if (panel) { panel.show(); load(); refresh() } else window.location.href = '/messages/' }

        watch(unread, n => {
            window.RZ_MESSAGES_UNREAD = n
            window.dispatchEvent(new CustomEvent('rz:messages-unread', { detail: n }))
        }, { immediate: true })
        onMounted(() => {
            const el = document.getElementById('msgOffcanvas')
            if (el && window.bootstrap?.Offcanvas) panel = new bootstrap.Offcanvas(el)
            setInterval(refresh, POLL_MS)
            document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') refresh() })
        })
        return { unread, items, loading, failed, me, open, when, picture, broken }
    },
    template: `
<button type="button" class="v2-icon-btn" title="Messages" :aria-label="unread ? unread + ' unread messages' : 'Messages'" @click="open">
    <i class="fa-regular fa-envelope"></i><span v-if="unread > 0" class="v2-count">[[ unread > 99 ? '99+' : unread ]]</span>
</button>
<teleport to="#msg-panel-body">
    <div class="d-flex flex-column h-100">
        <div class="notif-offcanvas-header">
            <div class="notif-offcanvas-header__left">
                <div class="notif-offcanvas-header__icon"><i class="fa-regular fa-envelope"></i></div>
                <div><div class="notif-offcanvas-header__title">Messages</div>
                    <div class="notif-offcanvas-header__sub"><template v-if="unread"><span class="notif-offcanvas-header__badge">[[ unread ]]</span> unread</template><template v-else>[[ loading ? 'Loading…' : 'All caught up' ]]</template></div></div>
            </div>
            <button type="button" class="notif-offcanvas-header__close" data-bs-dismiss="offcanvas" title="Close"><i class="fa-solid fa-xmark"></i></button>
        </div>
        <div class="notif-list-wrap">
            <template v-if="loading"><div v-for="i in 16" :key="i" class="notif-skeleton"><div class="notif-skeleton__bubble"></div>
                <div class="notif-skeleton__lines"><div class="notif-skeleton__line"></div><div class="notif-skeleton__line"></div></div></div></template>
            <div v-else-if="failed || !items.length" class="notif-empty">
                <div class="notif-empty__icon"><i class="fa-regular fa-envelope"></i></div>
                <div class="notif-empty__title">[[ failed ? 'The conversations could not be loaded' : 'No conversation yet' ]]</div>
                <div class="notif-empty__sub">[[ failed ? 'Try again in a moment.' : 'Your messages will show here.' ]]</div></div>
            <a v-else v-for="c in items" :key="c.uuid" :href="'/messages/c/' + c.uuid" class="notif-item" :class="{ unread: c.unread && !c.is_muted }">
                <span class="v2-msg-avatar"><img v-if="picture(c)" :src="picture(c)" alt="" @error="broken[c.uuid] = true">
                    <template v-else-if="c.kind === 'direct'">[[ c.other ? c.other.initial : '?' ]]</template><i v-else class="fa-solid" :class="c.is_private ? 'fa-lock' : 'fa-hashtag'"></i></span>
                <span class="notif-content"><span class="notif-title">[[ c.name ]]</span>
                    <span class="notif-body"><template v-if="c.last"><b v-if="c.last.author_id === me">You: </b><b v-else-if="c.kind !== 'direct'">[[ c.last.author ]]: </b>[[ c.last.text ]]</template><template v-else>[[ c.topic || 'No message yet' ]]</template></span></span>
                <span class="v2-msg-side"><span class="notif-time">[[ when(c.last_message_at) ]]</span><span v-if="c.unread" class="v2-msg-count">[[ c.unread ]]</span></span>
            </a>
        </div>
        <div class="notif-footer"><a href="/messages/" class="notif-footer__all"><i class="fa-solid fa-arrow-right me-1"></i>See all messages</a></div>
    </div>
</teleport>`,
}

document.addEventListener('DOMContentLoaded', () => {
    if (document.getElementById('msg-bell-app')) createApp(MessagesBell).mount('#msg-bell-app')
})
