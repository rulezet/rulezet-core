// TypingDemo — short texts typed on their own, one after the other, as someone would: written letter by
// letter, left a moment, erased. To show what an empty field is for; decorative, hidden from screen readers.
//   <typing-demo setting="rule.paste_examples"></typing-demo>      texts from a public setting (a list of strings)
//   <typing-demo :texts="['…', '…']"></typing-demo>
// Nothing moves when the tab is hidden; with reduced motion the first text is shown, still.
// CSS: css/components/typing-demo.css.
const { ref, onMounted, onBeforeUnmount } = Vue;
const TYPE_MS = 38, LINE_MS = 260, HOLD_MS = 2600, ERASE_MS = 9, GAP_MS = 500, START_MS = 700;
const settings = {};      // one request per setting for the whole page

export default {
    name: 'TypingDemo',
    props: { texts: { type: Array, default: () => [] }, setting: { type: String, default: '' } },
    setup(props) {
        const shown = ref(''), still = ref(false);
        let timer = null, gone = false;
        const later = (fn, ms) => { if (!gone) timer = setTimeout(() => (document.hidden ? later(fn, 500) : fn()), ms); };

        function play(list, i = 0) {
            const text = list[i % list.length];
            const type = k => {
                shown.value = text.slice(0, k);
                if (k < text.length) later(() => type(k + 1), text[k - 1] === '\n' ? LINE_MS : TYPE_MS + Math.random() * 40);
                else if (list.length > 1) later(() => erase(text.length), HOLD_MS);
            };
            const erase = k => {
                shown.value = text.slice(0, k);
                if (k > 0) later(() => erase(Math.max(0, k - 2)), ERASE_MS); else later(() => play(list, i + 1), GAP_MS);
            };
            type(1);
        }
        onMounted(async () => {
            let list = props.texts;
            if (props.setting) {
                settings[props.setting] = settings[props.setting] || fetch('/api/config/settings/' + props.setting).then(r => (r.ok ? r.json() : null)).then(d => (d && d.value) || []).catch(() => []);
                list = await settings[props.setting];
            }
            list = (Array.isArray(list) ? list : []).filter(t => typeof t === 'string' && t);
            if (!list.length || gone) return;
            if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) { shown.value = list[0]; still.value = true; return; }
            later(() => play(list), START_MS);
        });
        onBeforeUnmount(() => { gone = true; clearTimeout(timer); });
        return { shown, still };
    },
    template: `<pre class="tdemo" aria-hidden="true">{{ shown }}<span v-if="!still" class="tdemo-caret"></span></pre>`,
};
