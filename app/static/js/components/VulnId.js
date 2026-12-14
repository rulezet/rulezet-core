/**
 * VulnId — a vulnerability identifier shown with its kind: a coloured badge (CVE, GHSA, PYSEC…, or "ID"),
 * the rest of the id in Space Mono, and for a CVE its year in small (CVE-2006 and CVE-2026 are not the same urgency).
 *
 * Props: id (String, required) · href (String, optional: renders a link) · year (Boolean, default true)
 * Helper export: vulnKind(id) → 'cve' | 'ghsa' | 'other'   (the filter key)
 * CSS: css/components/vuln-id.css
 */
export function vulnKind(id) {
    const p = String(id || '').split('-')[0].toUpperCase();
    return p === 'CVE' ? 'cve' : p === 'GHSA' ? 'ghsa' : 'other';
}

const VulnId = {
    name: 'VulnId',
    props: {
        id:   { type: String, required: true },
        href: { type: String, default: '' },
        year: { type: Boolean, default: true },
    },
    computed: {
        kind() { return vulnKind(this.id); },
        prefix() { const i = this.id.indexOf('-'); return i > 0 ? this.id.slice(0, i).toUpperCase() : 'ID'; },
        body() { const i = this.id.indexOf('-'); return i > 0 ? this.id.slice(i + 1) : this.id; },
        cveYear() { const m = /^CVE-(\d{4})-/i.exec(this.id); return m ? m[1] : ''; },
        shownBody() { return this.kind === 'cve' && this.cveYear ? this.body.slice(5) : this.body; },
    },
    template: `
<component :is="href ? 'a' : 'span'" :href="href || null" class="vid" :class="'vid--' + kind" :title="id">
    <span class="vid__kind">{{ prefix }}</span>
    <span v-if="kind === 'cve' && cveYear" class="vid__year">{{ cveYear }}</span>
    <span class="vid__body">{{ shownBody }}</span>
</component>`,
};
export default VulnId;
