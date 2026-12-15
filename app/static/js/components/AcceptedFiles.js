// AcceptedFiles — which files Rulezet reads as rules: each format with its logo and its extensions.
//   <accepted-files :formats="[{ name, title, logo, extensions: ['.yar', …] }]" />
// Shown in RuleDrop's "Choose a file" window and under a refused file.
// The extensions come from the setting formats.catalog (GET /api/config/formats), never from here.
// CSS: css/components/accepted-files.css.
export default {
    name: 'AcceptedFiles',
    delimiters: ['[[', ']]'],
    props: { formats: { type: Array, default: () => [] } },
    computed: {
        shown() { return this.formats.filter(f => (f.extensions || []).length) },
    },
    template: `
<div v-if="shown.length" class="af">
    <ul>
        <li v-for="f in shown" :key="f.name"><img v-if="f.logo" :src="f.logo" alt=""><b>[[ f.title ]]</b><span>[[ f.extensions.join(' ') ]]</span></li>
        <li><i class="fas fa-file-zipper" aria-hidden="true"></i><b>Several files</b><span>.zip</span></li>
        <li><i class="fas fa-code" aria-hidden="true"></i><b>Rule exported from Rulezet</b><span>.json</span></li>
    </ul>
    <p>Formats that share an extension (.yml, .rules) are told apart by the content of the file. Any other file (.txt, .md…) is refused: copy its text and paste it in the box.</p>
</div>`,
}
