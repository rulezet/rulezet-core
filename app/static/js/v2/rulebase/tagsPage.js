/**
 * tagsPage.js — v2 Admin › Tags (v2/tags/list.html): two sections, the tags (TagList.js) and "Add from MISP"
 * (MispLibrary.js, ?tab=add), and one window to create or edit a tag, with the fields of My tags (TagFields.js).
 */
import TagList from '/static/js/v2/rulebase/TagList.js'
import MispLibrary from '/static/js/v2/rulebase/MispLibrary.js'
import TagFields from '/static/js/tags/TagFields.js'
import { V2Dialog } from '/static/js/v2/components/popup.js'
import { call } from '/static/js/v2/people/peopleParts.js'
import { create_message } from '/static/js/toaster.js'

const { createApp, ref } = Vue

export function mountTags(el, { isAdmin, userId }) {
    createApp({
        delimiters: ['[[', ']]'],
        components: { 'tag-list': TagList, 'misp-library': MispLibrary, 'tag-fields': TagFields, 'v2-dialog': V2Dialog },
        setup() {
            // ?tab=taxonomy | galaxy | update: the sections of the classic page
            const asked = new URLSearchParams(location.search).get('tab')
            const tab = ref(['add', 'taxonomy', 'galaxy', 'update'].includes(asked) ? 'add' : 'list')
            if (asked && asked !== 'add') history.replaceState(null, '', location.pathname + (tab.value === 'add' ? '?tab=add' + (asked === 'update' ? '' : '&kind=' + asked) : ''))
            function go(t) { history.replaceState(null, '', location.pathname + (t === 'add' ? '?tab=add' : '')); tab.value = t }

            const tag = ref(null), busy = ref(false), reload = ref(0)
            function create() { tag.value = { id: null, name: '', description: '', color: '#1d4ed8', icon: 'fa-tag', visibility: 'public' } }
            function edit(t) { tag.value = { id: t.id, name: t.name, description: t.description || '', color: t.color || '#64748b', icon: t.icon || 'fa-tag', external_id: t.external_id } }
            async function save() {
                const { id, ...body } = tag.value
                busy.value = true
                const d = await call(id ? '/tags/edit_tag/' + id : '/tags/create_tag', body)
                busy.value = false
                if (!d) return
                create_message(id ? 'Tag saved.' : `${body.name} created.`, 'success-subtle')
                tag.value = null
                if (tab.value === 'add') go('list'); else reload.value++
            }
            return { tab, go, tag, busy, reload, create, edit, save, isAdmin, userId }
        },
    }).mount(el)
}
