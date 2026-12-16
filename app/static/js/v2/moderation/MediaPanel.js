/**
 * MediaPanel.js — one file of the v2 Media page, in the side panel: seen large, where it is used or whom it belongs to
 * (read now: /admin/media/file.json), replaced under the same name, renamed, restored, edited (background, square,
 * size — previewed before it is saved), deleted. The routes are the classic manager's (features/admin/media).
 * Props: source ('lib:images' | 'up:avatars'), rel. Emits close, changed (the list must be read again), renamed(rel).
 */
import { V2Drawer } from '/static/js/v2/components/popup.js'
import { call } from '/static/js/v2/people/peopleParts.js'
import { size, fileIcon, scope, isLibrary, sendFile } from '/static/js/v2/moderation/mediaParts.js'
import { create_message } from '/static/js/toaster.js'

const { ref, reactive, computed, watch, onMounted, onBeforeUnmount } = Vue

const EDITABLE = ['.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp']
const SQUARE = [{ key: 'none', label: 'No', title: 'Keep the proportions' }, { key: 'fit', label: 'Fit', title: 'The whole image, centred on a transparent square' }, { key: 'crop', label: 'Crop', title: 'Cut the centre square' }]

export default {
    name: 'MediaPanel',
    components: { 'v2-drawer': V2Drawer },
    props: { source: { type: String, required: true }, rel: { type: String, required: true } },
    emits: ['close', 'changed', 'renamed'],
    setup(props, { emit }) {
        const file = ref(null), busy = ref(''), full = ref(null), actual = ref(false), name = ref('')
        const lib = computed(() => isLibrary(props.source))
        const target = () => ({ ...scope(props.source), rel: props.rel })
        const base = () => '/admin/media/' + (lib.value ? 'library' : 'upload')
        async function load() {
            const was = props.source + props.rel
            file.value = null; preview.value = null; editing.value = false
            const d = await call('/admin/media/file.json?' + new URLSearchParams({ source: props.source, rel: props.rel }))
            if (was !== props.source + props.rel) return
            if (!d) { emit('close'); return }
            file.value = d.file; name.value = d.file.name; copyName.value = d.file.name.replace(/\.[^.]+$/, '') + '-edited.png'
        }
        const hint = computed(() => {
            const f = file.value
            if (!f) return ''
            if (!lib.value) return f.owner ? `It also goes from: ${f.owner.label}.` : 'Nothing uses it.'
            return f.ref_count ? `It is used in ${f.ref_count} place${f.ref_count === 1 ? '' : 's'}, which will show a broken image (blog covers are cleared).` : 'Nothing uses it.'
        })
        async function copyUrl() {
            try { await navigator.clipboard.writeText(location.origin + file.value.url.split('?')[0]); create_message('Address copied.', 'success-subtle') }
            catch (e) { create_message('The address could not be copied.', 'warning-subtle') }
        }
        async function replace(e) {
            const f = e.target.files[0]
            e.target.value = ''
            if (!f) return
            busy.value = 'replace'
            const d = await sendFile(base() + '/replace', target(), f)
            busy.value = ''
            if (d) { create_message('Replaced under the same name: nothing else to change.', 'success-subtle'); emit('changed'); load() }
        }
        async function rename() {
            const to = name.value.trim()
            if (!to || to === file.value.name) return
            busy.value = 'rename'
            const d = await call('/admin/media/library/rename', { ...target(), name: to })
            busy.value = ''
            if (!d) return
            const n = d.code_refs.length
            create_message(`Renamed.${n ? ` ${n} place${n === 1 ? '' : 's'} in the code still use the old name.` : ''}`, n ? 'warning-subtle' : 'success-subtle')
            emit('changed'); emit('renamed', d.rel)
        }
        async function restore() {
            if (!(await window.rzConfirm('Put back the original image?\n\nThe version of this instance is dropped.'))) return
            busy.value = 'restore'
            const d = await call('/admin/media/library/restore', target())
            busy.value = ''
            if (d) { create_message('Original restored.', 'success-subtle'); emit('changed'); load() }
        }
        async function remove() {
            if (!(await window.rzConfirm(`Delete ${file.value.name}?\n\n${hint.value}${lib.value && file.value.status !== 'added' ? ' The original stays in git: it can be restored.' : ''}`))) return
            busy.value = 'delete'
            const d = await call(base() + '/delete', target())
            busy.value = ''
            if (d) { create_message(`${file.value.name} deleted.`, 'success-subtle'); emit('changed'); emit('close') }
        }

        // ── edit ──
        const editing = ref(false), preview = ref(null), copyName = ref('')
        const opts = reactive({ remove_bg: true, tolerance: 18, square: 'fit', padding: 6, size: 0 })
        const editTarget = () => ({ scope: lib.value ? 'library' : 'uploads', ...target(), ...opts })
        async function tryEdit() {
            busy.value = 'preview'
            const d = await call('/admin/media/edit/preview', editTarget())
            busy.value = ''
            if (d) preview.value = { image: d.image, size: d.size }
        }
        watch(opts, () => { preview.value = null })
        async function saveEdit(mode) {
            busy.value = 'edit'
            const d = await call('/admin/media/edit/save', { ...editTarget(), mode, name: mode === 'copy' ? copyName.value.trim() : null })
            busy.value = ''
            if (d) { create_message(d.message, 'success-subtle'); emit('changed'); load() }
        }

        const key = e => { if (e.key === 'Escape' && full.value) { full.value = null } }
        watch(() => props.source + props.rel, load, { immediate: false })
        onMounted(() => { load(); document.addEventListener('keydown', key) })
        onBeforeUnmount(() => document.removeEventListener('keydown', key))
        const day = t => new Date(t * 1000).toLocaleDateString(undefined, { dateStyle: 'medium' })
        const editable = computed(() => file.value && EDITABLE.includes(file.value.ext))
        return { file, busy, lib, full, actual, name, hint, copyUrl, replace, rename, restore, remove, editing, preview, opts, copyName, tryEdit, saveEdit, editable, SQUARE, size, fileIcon, day }
    },
    template: `
<v2-drawer :label="rel" @close="$emit('close')">
    <template #head><div class="pp-who"><h2>{{ rel.split('/').pop() }}</h2><p class="md2-path">{{ rel.includes('/') ? rel.slice(0, rel.lastIndexOf('/')) : 'Top folder' }}</p></div></template>
    <template v-if="!file"><span class="v2-sk" style="width:100%;height:220px;border-radius:12px"></span><span class="v2-sk" style="width:60%;margin-top:1rem"></span><span class="v2-sk" style="width:45%"></span></template>
    <template v-else>
    <button v-if="file.is_image" type="button" class="md2-big" title="See it full screen" @click="full = file.url; actual = false"><img :src="file.url" :alt="file.name"><i class="fa-solid fa-expand"></i></button>
    <div v-else class="md2-big is-file"><i class="fa-solid" :class="fileIcon(file.ext)"></i></div>
    <div class="md2-do">
        <label v-if="file.is_image" class="imp-btn" :class="{ 'is-busy': busy === 'replace' }" title="Another image, under the same name"><i class="fa-solid fa-arrows-rotate"></i>{{ busy === 'replace' ? 'Sending…' : 'Replace' }}<input type="file" :accept="file.ext" :disabled="!!busy" @change="replace"></label>
        <button v-if="lib && file.status === 'changed'" type="button" class="imp-btn" :disabled="!!busy" @click="restore"><i class="fa-solid fa-clock-rotate-left"></i>Restore the original</button>
        <a :href="file.url" target="_blank" rel="noopener" class="imp-btn"><i class="fa-solid fa-arrow-up-right-from-square"></i>Open</a>
        <button type="button" class="imp-btn" @click="copyUrl"><i class="fa-regular fa-copy"></i>Copy address</button>
    </div>

    <section class="pp-sec">
        <dl class="pp-facts">
            <div v-if="file.width"><dt>Dimensions</dt><dd>{{ file.width }} × {{ file.height }} px</dd></div>
            <div><dt>Weight</dt><dd>{{ size(file.size) }}</dd></div>
            <div><dt>Changed on</dt><dd>{{ day(file.mtime) }}</dd></div>
            <div v-if="lib && file.status"><dt>On this instance</dt><dd>{{ file.status === 'changed' ? 'Replaced: the original stays in git' : 'Added here, not in git' }}</dd></div>
            <div v-if="!lib"><dt>Belongs to</dt><dd><a v-if="file.owner && file.owner.link" :href="file.owner.link" target="_blank" rel="noopener">{{ file.owner.label }}</a><template v-else>{{ file.owner ? file.owner.label : 'Nothing any more' }}</template></dd></div>
        </dl>
    </section>

    <section v-if="lib" class="pp-sec">
        <header class="v2-sec"><h2>Used in</h2><span class="v2-sec__note">{{ file.ref_count }} place{{ file.ref_count === 1 ? '' : 's' }}</span></header>
        <p v-if="!file.ref_count" class="pp-note">Nothing in the code nor the blog uses it.</p>
        <ul v-else class="md2-refs"><li v-for="p in file.refs.posts" :key="p.uuid"><i class="fa-solid fa-newspaper"></i>Cover of <a :href="'/blog/post/' + p.uuid" target="_blank" rel="noopener">{{ p.title }}</a></li><li v-for="p in file.refs.code" :key="p"><code>{{ p }}</code></li></ul>
    </section>

    <section v-if="editable" class="pp-sec">
        <header class="v2-sec"><h2>Edit</h2></header>
        <button v-if="!editing" type="button" class="imp-btn" @click="editing = true"><i class="fa-solid fa-wand-magic-sparkles"></i>Remove the background, make it square…</button>
        <div v-else class="md2-edit">
            <label class="pp-row" :class="{ 'is-on': opts.remove_bg }"><span class="pp-row-txt"><b>Remove the background</b><small>The flat colour around the image</small></span><input v-model="opts.remove_bg" type="checkbox" class="pp-switch"></label>
            <label v-if="opts.remove_bg" class="md2-range"><span>Tolerance</span><input v-model.number="opts.tolerance" type="range" min="0" max="100"><b>{{ opts.tolerance }}</b></label>
            <div class="md2-range"><span>Square</span><div class="v2-seg"><button v-for="o in SQUARE" :key="o.key" type="button" :class="{ 'is-on': opts.square === o.key }" :title="o.title" @click="opts.square = o.key">{{ o.label }}</button></div></div>
            <label v-if="opts.square === 'fit'" class="md2-range"><span>Margin</span><input v-model.number="opts.padding" type="range" min="0" max="30"><b>{{ opts.padding }}%</b></label>
            <label class="md2-range"><span>Size</span><select v-model.number="opts.size"><option :value="0">Keep</option><option v-for="s in [128, 256, 512, 1024]" :key="s" :value="s">{{ s }} px</option></select></label>
            <button v-if="!preview" type="button" class="imp-btn" :disabled="!!busy" @click="tryEdit"><i class="fa-regular fa-eye"></i>{{ busy === 'preview' ? 'Working…' : 'See the result' }}</button>
            <template v-else>
                <button type="button" class="md2-big is-result" title="See it full screen" @click="full = preview.image; actual = false"><img :src="preview.image" alt="The edited image"><i class="fa-solid fa-expand"></i></button>
                <p class="pp-note">PNG, {{ size(preview.size) }}<template v-if="file.ext !== '.png'">. Only a PNG can take its place: save it as a copy.</template></p>
                <div class="md2-do"><button type="button" class="imp-btn imp-btn--main" :disabled="!!busy || file.ext !== '.png'" @click="saveEdit('replace')">Replace the image</button></div>
                <form v-if="lib" class="md2-line" @submit.prevent="saveEdit('copy')"><input v-model="copyName" type="text" aria-label="Name of the copy"><button type="submit" class="imp-btn" :disabled="!!busy || !copyName.trim()">Save as a copy</button></form>
            </template>
        </div>
    </section>

    <section v-if="lib" class="pp-sec">
        <header class="v2-sec"><h2>Name</h2></header>
        <form class="md2-line" @submit.prevent="rename"><input v-model="name" type="text" aria-label="Name of the file"><button type="submit" class="imp-btn" :disabled="!!busy || !name.trim() || name.trim() === file.name">Rename</button></form>
        <p class="pp-note">Blog covers follow. The places in the code listed above have to be changed by hand.</p>
    </section>
    <section class="pp-sec pp-sec--end"><p class="pp-note">{{ hint }}</p><button type="button" class="imp-btn pp-del" :disabled="!!busy" @click="remove"><i class="fa-solid fa-trash"></i>Delete the file</button></section>
    </template>
</v2-drawer>
<teleport to="body"><div v-if="full" class="v2-overlay md2-full" :class="{ 'is-actual': actual }" role="dialog" aria-modal="true" :aria-label="rel" @click.self="full = null">
    <img :src="full" :alt="rel" :title="actual ? 'Fit to the screen' : 'Actual size'" @click="actual = !actual"><button type="button" aria-label="Close" @click="full = null"><i class="fa-solid fa-xmark"></i></button></div></teleport>`,
}
