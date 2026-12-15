// V2Window — the window (modal) of the v2 pages: what it is about in plain words, its content, its buttons.
//   <v2-window v-if="open" kind="ok" icon="fa-check" title="Your rule is ready" text="…" @close="open = false">
//       …content…
//       <template #foot> <button class="cr-btn">Close</button> <button class="cr-btn cr-btn--main">Add</button> </template>
//   </v2-window>
// Props: title, text, icon (Font Awesome name), kind (ok | bad | warn | todo: the colour of the icon), width (px).
// Emits: close (cross, Esc, click outside). The first button of the foot goes left, the others right.
// The page moves the focus where it wants; by default the window takes it, so Esc works at once.
// CSS: css/components/v2-window.css.
const { ref, onMounted, onBeforeUnmount } = Vue;
let count = 0;

export default {
    name: 'V2Window',
    props: {
        title: { type: String, required: true },
        text: { type: String, default: '' },
        icon: { type: String, default: '' },
        kind: { type: String, default: 'todo' },
        width: { type: Number, default: 860 },
    },
    emits: ['close'],
    setup() {
        const box = ref(null), id = 'v2w-' + (++count), before = document.activeElement;
        onMounted(() => { if (box.value && !box.value.contains(document.activeElement)) box.value.focus({ preventScroll: true }); });
        // back where the user was, if that place still exists
        onBeforeUnmount(() => { if (before && document.contains(before) && before.focus) before.focus({ preventScroll: true }); });
        return { box, id };
    },
    template: `
<div class="v2w" @mousedown.self="$emit('close')" @keydown.esc.stop="$emit('close')">
  <div ref="box" class="v2w-box" :style="{ maxWidth: width + 'px' }" role="dialog" aria-modal="true" :aria-labelledby="id" tabindex="-1">
    <header class="v2w-head" :class="'is-' + kind">
      <span v-if="icon" class="v2w-icon"><i class="fas" :class="icon"></i></span>
      <div><h3 :id="id" class="v2w-title">{{ title }}</h3><p v-if="text" class="v2w-text">{{ text }}</p></div>
      <button type="button" class="btn-close" aria-label="Close" @click="$emit('close')"></button>
    </header>
    <div v-if="$slots.default" class="v2w-body"><slot></slot></div>
    <footer v-if="$slots.foot" class="v2w-foot"><slot name="foot"></slot></footer>
  </div>
</div>`,
};
