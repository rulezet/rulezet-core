// JsonTree — read-only JSON shown folded by bracket: every { } and [ ] can be opened / closed,
// closed at first below `openDepth`. Long strings wrap (or not, prop `wrap`).
// Props: value (any JSON value, already parsed), openDepth (Number, default 1: only the root open),
//        wrap (Boolean, default true).
// Used by the v2 create page (rule from JSON). CSS: css/components/json-tree.css.
const { ref, computed, watch } = Vue;

const JsonNode = {
    name: 'JsonNode',
    props: { k: { type: [String, Number], default: null }, v: { default: null }, depth: { type: Number, default: 0 },
             openDepth: { type: Number, default: 1 }, last: { type: Boolean, default: true }, version: { type: Number, default: 0 },
             force: { type: String, default: '' } },
    setup(props) {
        const isObj = computed(() => props.v !== null && typeof props.v === 'object');
        const isArr = computed(() => Array.isArray(props.v));
        const entries = computed(() => !isObj.value ? [] : (isArr.value ? props.v.map((x, i) => [i, x]) : Object.entries(props.v)));
        // a node shown after "Open all" / "Close all" follows it too
        const open = ref(props.force === 'open' ? true : props.force === 'close' ? props.depth < 1 : props.depth < props.openDepth);
        watch(() => props.version, () => {
            if (props.force === 'open') open.value = true;
            else if (props.force === 'close') open.value = props.depth < 1;
        });
        return { isObj, isArr, entries, open };
    },
    methods: {
        fmt(v) {
            if (typeof v === 'string') return JSON.stringify(v);
            return String(v);
        },
        cls(v) {
            if (v === null) return 'jt-null';
            return 'jt-' + typeof v;
        },
    },
    template: `
<div class="jt-node">
  <template v-if="isObj">
    <span class="jt-line">
      <button type="button" class="jt-tog" :aria-expanded="open ? 'true' : 'false'" @click="open = !open">[[ open ? '▾' : '▸' ]]</button>
      <span v-if="k !== null" class="jt-key">[[ typeof k === 'number' ? k : JSON.stringify(k) ]]</span><span v-if="k !== null" class="jt-p">: </span>
      <span class="jt-p">[[ isArr ? '[' : '{' ]]</span>
      <template v-if="!open"><button type="button" class="jt-more" @click="open = true">[[ entries.length ]] [[ isArr ? (entries.length === 1 ? 'item' : 'items') : (entries.length === 1 ? 'key' : 'keys') ]]</button><span class="jt-p">[[ isArr ? ']' : '}' ]][[ last ? '' : ',' ]]</span></template>
    </span>
    <div v-if="open" class="jt-kids">
      <json-node v-for="([ck, cv], i) in entries" :key="ck" :k="isArr ? null : ck" :v="cv" :depth="depth + 1" :open-depth="openDepth"
                 :last="i === entries.length - 1" :version="version" :force="force"></json-node>
    </div>
    <span v-if="open" class="jt-line"><span class="jt-p">[[ isArr ? ']' : '}' ]][[ last ? '' : ',' ]]</span></span>
  </template>
  <span v-else class="jt-line jt-leaf">
    <span v-if="k !== null" class="jt-key">[[ JSON.stringify(k) ]]</span><span v-if="k !== null" class="jt-p">: </span><span :class="cls(v)">[[ fmt(v) ]]</span><span class="jt-p">[[ last ? '' : ',' ]]</span>
  </span>
</div>`,
};
JsonNode.components = { 'json-node': JsonNode };
JsonNode.delimiters = ['[[', ']]'];

export default {
    name: 'JsonTree',
    delimiters: ['[[', ']]'],
    components: { 'json-node': JsonNode },
    props: { value: { default: null }, openDepth: { type: Number, default: 1 }, wrap: { type: Boolean, default: true } },
    setup() {
        const version = ref(0), force = ref('');
        function all(how) { force.value = how; version.value++; }
        return { version, force, all };
    },
    template: `
<div class="jt" :class="{ 'jt--wrap': wrap }">
  <div class="jt-bar">
    <button type="button" class="jt-btn" @click="all('open')"><i class="fas fa-angles-down"></i>Open all</button>
    <button type="button" class="jt-btn" @click="all('close')"><i class="fas fa-angles-up"></i>Close all</button>
  </div>
  <div class="jt-body"><json-node :v="value" :depth="0" :open-depth="openDepth" :version="version" :force="force"></json-node></div>
</div>`,
};
