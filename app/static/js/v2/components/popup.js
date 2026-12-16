/**
 * popup.js — the small windows of the v2 pages: usePopup() (a menu under a button), V2Dialog (centred) and
 * V2Drawer (a panel sliding in from the right: one object's details and actions next to its list).
 * Styles: css/v2/dialog.css (to link in the page) + css/v2/rule/imports.css for the buttons (imp-btn).
 */
const { ref, nextTick, onMounted, onBeforeUnmount } = Vue

/** A popup opened by a button, fixed under it (cards clip what overflows them), closed by a click elsewhere, Esc or a scroll. */
export function usePopup() {
    const open = ref(false), btn = ref(null), pop = ref(null), style = ref({})
    async function toggle() {
        open.value = !open.value
        if (!open.value) return
        await nextTick()
        const r = btn.value.getBoundingClientRect(), w = pop.value.offsetWidth, h = pop.value.offsetHeight
        const below = r.bottom + 6 + h <= window.innerHeight
        style.value = { left: Math.max(8, Math.min(r.right - w, window.innerWidth - w - 8)) + 'px', top: (below ? r.bottom + 6 : Math.max(8, r.top - h - 6)) + 'px' }
        pop.value.querySelector('a, button')?.focus({ preventScroll: true })
    }
    const close = () => { open.value = false }
    const outside = e => { if (open.value && !btn.value?.contains(e.target) && !pop.value?.contains(e.target)) close() }
    const key = e => { if (open.value && e.key === 'Escape') { close(); btn.value?.focus() } }
    onMounted(() => { document.addEventListener('click', outside); document.addEventListener('keydown', key); window.addEventListener('scroll', close, { passive: true }) })
    onBeforeUnmount(() => { document.removeEventListener('click', outside); document.removeEventListener('keydown', key); window.removeEventListener('scroll', close) })
    return { open, btn, pop, style, toggle, close }
}

/** A dialog: title, sub, icon, danger; default slot = its content, #actions = its buttons. Esc / click outside closes. */
export const V2Dialog = {
    name: 'V2Dialog',
    props: { title: String, sub: String, icon: String, danger: Boolean },
    emits: ['close'],
    setup(props, { emit }) {
        const key = e => { if (e.key === 'Escape') emit('close') }
        onMounted(() => document.addEventListener('keydown', key))
        onBeforeUnmount(() => document.removeEventListener('keydown', key))
    },
    template: `
<teleport to="body">
    <div class="v2-overlay" @mousedown.self="$emit('close')">
        <section class="v2-dialog" role="dialog" aria-modal="true" :aria-label="title">
            <header><span class="v2-dialog-ico" :class="{ 'is-danger': danger }"><i :class="icon"></i></span>
                <div><h2>{{ title }}</h2><p>{{ sub }}</p></div>
                <button type="button" class="v2-dialog-x" @click="$emit('close')" aria-label="Close"><i class="fa-solid fa-xmark"></i></button></header>
            <div class="v2-dialog-body"><slot></slot></div>
            <footer><slot name="actions"></slot></footer>
        </section>
    </div>
</teleport>`,
}

/** A side panel. Slots: #head (who / what), default (its sections), #foot (optional, stays at the bottom). */
export const V2Drawer = {
    name: 'V2Drawer',
    props: { label: { type: String, required: true } },
    emits: ['close'],
    setup(props, { emit }) {
        const panel = ref(null)
        let before = null
        // a question (rzConfirm), an icon picker or a dialog opened above the panel keeps its own Esc
        const key = e => {
            if (e.defaultPrevented) return
            if (e.key === 'Escape' && !document.querySelector('.rzd-backdrop, .v2-overlay')) emit('close')
            if (e.key === 'Tab' && panel.value?.contains(document.activeElement)) {
                const f = [...panel.value.querySelectorAll('a[href], button:not(:disabled), input:not(:disabled), textarea, select')].filter(x => x.offsetParent)
                if (!f.length) return
                if (e.shiftKey && document.activeElement === f[0]) { e.preventDefault(); f[f.length - 1].focus() }
                else if (!e.shiftKey && document.activeElement === f[f.length - 1]) { e.preventDefault(); f[0].focus() }
            }
        }
        onMounted(() => {
            before = document.activeElement
            document.addEventListener('keydown', key)
            document.documentElement.style.setProperty('--v2-scrollbar', window.innerWidth - document.documentElement.clientWidth + 'px')
            document.documentElement.classList.add('v2-has-drawer')
            nextTick(() => panel.value?.focus({ preventScroll: true }))
        })
        onBeforeUnmount(() => {
            document.removeEventListener('keydown', key)
            document.documentElement.classList.remove('v2-has-drawer')
            before?.focus?.({ preventScroll: true })
        })
        return { panel }
    },
    template: `
<teleport to="body">
    <div class="v2-drawer-back" @mousedown="$emit('close')"></div>
    <aside ref="panel" class="v2-drawer" role="dialog" aria-modal="true" :aria-label="label" tabindex="-1">
        <header class="v2-drawer-head"><slot name="head"></slot>
            <button type="button" class="v2-dialog-x" @click="$emit('close')" aria-label="Close"><i class="fa-solid fa-xmark"></i></button></header>
        <div class="v2-drawer-body"><slot></slot></div>
        <footer v-if="$slots.foot" class="v2-drawer-foot"><slot name="foot"></slot></footer>
    </aside>
</teleport>`,
}
