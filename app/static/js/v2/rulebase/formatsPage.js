/**
 * formatsPage.js — v2 Admin › Formats (v2/admin/format.html). The cards come from the server (the same as Explore ›
 * Formats); this adds their ⋮ menu (see the rules, move them to another format, delete the format), the creation of a
 * format, and the checks under "Maintenance" (FormatMaintenance.js), loaded when opened.
 */
import { usePopup, V2Dialog } from '/static/js/v2/components/popup.js'
import { call, num } from '/static/js/v2/people/peopleParts.js'
import FormatMaintenance from '/static/js/v2/rulebase/FormatMaintenance.js'
import { create_message } from '/static/js/toaster.js'

const { createApp, ref, reactive, computed, inject, provide } = Vue

const FormatMenu = {
    name: 'FormatMenu',
    props: { format: { type: Object, required: true } },
    setup(props) {
        const popup = usePopup(), actions = inject('formatActions')
        const go = f => { popup.close(); f(props.format) }
        return { ...popup, actions, go }
    },
    template: `<span><button ref="btn" type="button" class="v2-more" :aria-expanded="open" :aria-label="'Manage ' + format.title" title="Manage" @click="toggle"><i class="fa-solid fa-ellipsis-vertical"></i></button>
    <teleport to="body"><div v-if="open" ref="pop" class="v2-pop" :style="style" role="menu">
        <button v-if="format.rules" type="button" role="menuitem" @click="go(actions.move)"><i class="fa-solid fa-right-left"></i>Move its rules…</button>
        <button type="button" role="menuitem" class="is-danger" @click="go(actions.remove)"><i class="fa-solid fa-trash"></i>Delete the format</button></div></teleport></span>`,
}

export function mountFormats(el, { keys }) {
    createApp({
        delimiters: ['[[', ']]'],
        components: { 'format-menu': FormatMenu, 'v2-dialog': V2Dialog, 'format-maintenance': FormatMaintenance },
        setup() {
            const dialog = ref(''), busy = ref(false), target = ref(null), maintenance = ref(false)
            const form = reactive({ name: '', runs: false, to: '' })
            function ask(what) { Object.assign(form, { name: '', runs: false, to: '' }); dialog.value = what }
            const others = computed(() => keys.filter(k => k !== target.value?.key && k !== 'no format').sort())
            async function run(promise, text) {
                busy.value = true
                const d = await promise
                busy.value = false
                if (!d) return
                create_message(d.message || text, 'success-subtle')
                setTimeout(() => location.reload(), 700)                  // the cards and their counts come from the server
            }
            const create = () => run(call('/rule/create_format_json', { name: form.name.trim(), can_be_execute: form.runs }), 'Format created.')
            const move = () => run(call('/rule/rename_format_json', { current_format: target.value.key, new_format: form.to }), 'Rules moved.')
            provide('formatActions', {
                move: f => { target.value = f; ask('move') },
                remove: async f => {
                    const n = num(f.rules)
                    if (!(await window.rzConfirm(`Delete the format ${f.title}?\n\n${f.rules ? `Its ${n} rule${f.rules === 1 ? '' : 's'} stay${f.rules === 1 ? 's' : ''}, marked "No format". To keep them together, move them to another format first.` : 'No rule uses it.'}`))) return
                    run(call('/rule/delete_format_rule?id=' + f.id, {}), 'Format deleted.')
                },
            })
            return { dialog, busy, target, form, ask, others, create, move, num, maintenance }
        },
    }).mount(el)
    import('/static/js/rule/formats.js')                                  // the search, on the cards Vue has just drawn
}
