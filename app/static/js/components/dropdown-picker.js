/**
 * dropdown-picker.js — shared behaviour of the filter pickers built on a Bootstrap dropdown
 * (multi-tag / source / license / platform / ATT&CK / CVE / person / branch filters).
 *
 *   import { useLazyLoad, installPickerKeys } from '/static/js/components/dropdown-picker.js'
 *
 * useLazyLoad(load, deps)   — in a picker's setup()
 *   Calls load() only when the dropdown opens, never on mount. When deps() changes
 *   (the other filters), the open picker reloads at once, a closed one only marks
 *   its data stale and reloads on its next opening. So a list of 10 pickers costs
 *   no request until the user opens one.
 *
 * installPickerKeys()       — once per page (idempotent)
 *   Keyboard for every `.mf-dropdown`:
 *     trigger (.mf-trigger, focusable): Enter / Space / ↓ open it
 *     open menu: the search input gets the focus; ↓ / ↑ move over the rows marked
 *     data-kb-item (Home / End), Enter or → picks / opens the highlighted row,
 *     ← or Backspace in an empty search goes back a level (data-kb-back),
 *     Escape closes and gives the focus back to the trigger.
 */

export function useLazyLoad(load, deps) {
    const inst = Vue.getCurrentInstance()
    let stale = true
    let open = false
    const run = () => { stale = false; return load() }
    Vue.onMounted(() => {
        const el = inst.proxy.$el
        if (!el || !el.addEventListener) { run(); return }
        el.addEventListener('show.bs.dropdown', () => { open = true; if (stale) run() })
        el.addEventListener('hidden.bs.dropdown', () => { open = false })
    })
    if (deps) Vue.watch(deps, () => { if (open) run(); else stale = true })
    return { reload: run }
}

const ACTIVE = 'kb-active'

function rows(menu) {
    return [...menu.querySelectorAll('[data-kb-item]')].filter(el => el.offsetParent !== null)
}

function highlight(menu, index) {
    const all = rows(menu)
    all.forEach(el => el.classList.remove(ACTIVE))
    if (!all.length) return
    const i = (index + all.length) % all.length
    all[i].classList.add(ACTIVE)
    all[i].scrollIntoView({ block: 'nearest' })
}

function current(menu) {
    return rows(menu).findIndex(el => el.classList.contains(ACTIVE))
}

function triggerOf(dropdown) {
    return dropdown.querySelector(':scope > [data-bs-toggle="dropdown"]')
}

function focusSearch(menu) {
    const input = menu.querySelector('input[type="text"], input[type="search"], input:not([type])')
    if (input) input.focus({ preventScroll: true })
    else menu.setAttribute('tabindex', '-1'), menu.focus({ preventScroll: true })
}

let installed = false

export function installPickerKeys() {
    if (installed) return
    installed = true

    // trigger: open from the keyboard
    document.addEventListener('keydown', (e) => {
        const trigger = e.target.closest && e.target.closest('.mf-dropdown > .mf-trigger')
        if (!trigger || !['Enter', ' ', 'ArrowDown'].includes(e.key)) return
        e.preventDefault()
        window.bootstrap?.Dropdown.getOrCreateInstance(trigger).show()
    })

    // the menu opened: focus its search, first row highlighted
    document.addEventListener('shown.bs.dropdown', (e) => {
        const dd = e.target.closest && e.target.closest('.mf-dropdown')
        if (!dd) return
        const menu = dd.querySelector('.dropdown-menu')
        if (!menu) return
        focusSearch(menu)
        setTimeout(() => highlight(menu, 0), 0)
    })

    // rows change (search typed, folder opened, data loaded): highlight the first one again
    document.addEventListener('input', (e) => {
        const menu = e.target.closest && e.target.closest('.mf-dropdown .dropdown-menu')
        if (menu) setTimeout(() => highlight(menu, 0), 50)
    })

    document.addEventListener('keydown', (e) => {
        const menu = e.target.closest && e.target.closest('.mf-dropdown .dropdown-menu.show')
        if (!menu) return
        const dd = menu.closest('.mf-dropdown')
        const inInput = e.target.tagName === 'INPUT' && e.target.type !== 'checkbox'
        const empty = !inInput || !e.target.value
        const i = current(menu)
        switch (e.key) {
            case 'ArrowDown': e.preventDefault(); highlight(menu, i + 1); break
            case 'ArrowUp':   e.preventDefault(); highlight(menu, i <= 0 ? -1 : i - 1); break
            case 'Home': if (!inInput) { e.preventDefault(); highlight(menu, 0) } break
            case 'End':  if (!inInput) { e.preventDefault(); highlight(menu, -1) } break
            case 'Enter':
            case 'ArrowRight': {
                if (e.key === 'ArrowRight' && !empty) break
                const all = rows(menu)
                const row = all[i >= 0 ? i : 0]
                if (!row) break
                e.preventDefault()
                row.click()
                setTimeout(() => { focusSearch(menu); highlight(menu, all.length === rows(menu).length ? i : 0) }, 30)
                break
            }
            case 'ArrowLeft':
            case 'Backspace': {
                if (!empty) break
                const back = [...menu.querySelectorAll('[data-kb-back]')].find(el => el.offsetParent !== null)
                if (!back) break
                e.preventDefault()
                back.click()
                setTimeout(() => { focusSearch(menu); highlight(menu, 0) }, 30)
                break
            }
            case 'Escape': {
                e.preventDefault()
                e.stopPropagation()
                const trigger = triggerOf(dd)
                if (trigger) { window.bootstrap?.Dropdown.getOrCreateInstance(trigger).hide(); trigger.focus() }
                break
            }
        }
    })
}
