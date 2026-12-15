// CopyButton — copies a text; its icon turns into a tick for a moment.
//   <copy-button class="grc-sq" :text="repo.url" title="Copy the repository link"></copy-button>
// The look is the page's: give the class of its other small buttons. While done: .is-copied.
// Prop said: what the toast says, when there is one to show.
import { create_message } from '/static/js/toaster.js';
const { ref, onBeforeUnmount } = Vue;

async function copy(text) {
    if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(text); return; }
    // plain http (an instance on a local network): the clipboard API is not there
    const box = document.createElement('textarea');
    box.value = text;
    box.style.cssText = 'position:fixed;opacity:0';
    document.body.appendChild(box);
    box.select();
    const ok = document.execCommand('copy');
    box.remove();
    if (!ok) throw new Error('refused');
}

export default {
    name: 'CopyButton',
    props: { text: { type: String, required: true }, title: { type: String, default: 'Copy' }, said: { type: String, default: '' } },
    setup(props) {
        const done = ref(false);
        let timer = null;
        async function run() {
            try {
                await copy(props.text);
                done.value = true;
                clearTimeout(timer);
                timer = setTimeout(() => { done.value = false; }, 1600);
                if (props.said) create_message(props.said, 'success-subtle');
            } catch (e) { create_message('The browser refused to copy. Select the text and copy it yourself: ' + props.text, 'warning-subtle'); }
        }
        onBeforeUnmount(() => clearTimeout(timer));
        return { done, run };
    },
    template: `<button type="button" :class="{ 'is-copied': done }" :title="done ? 'Copied' : title" :aria-label="title" @click.stop.prevent="run"><i :class="done ? 'fas fa-check' : 'fa-regular fa-copy'"></i></button>`,
};
