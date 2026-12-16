/**
 * Rulezet v2 — Server page (templates/v2/admin/settings.html). Same routes as the classic page (admin/settings.html):
 *   /admin/settings/system · /submodules · /config · /instance (+ /instance/init) · /update_env · /generate_key ·
 *   /sso (+ /sso/test) · /test_email · /test_matrix, and /jobs/create for the submodule updates (update_submodule_bg).
 * The tab is in the address (?tab=modules|access|messages|cache, none = overview); the classic tab names still open
 * the right one (system, submodules, config, instance, vulns).
 * Secrets are never sent to the page: a key field shows "set" / "not set" and is write-only.
 */
import HelpTip from '/static/js/components/help-tip.js'
import ServerCache from '/static/js/v2/admin/ServerCache.js'
import { create_message } from '/static/js/toaster.js'

const { createApp, ref, reactive, computed, onMounted } = Vue

const TABS = [
    { key: 'overview', label: 'Overview', icon: 'fa-solid fa-gauge' },
    { key: 'modules', label: 'Modules', icon: 'fa-solid fa-code-branch' },
    { key: 'access', label: 'Access & secrets', icon: 'fa-solid fa-key' },
    { key: 'messages', label: 'Messages', icon: 'fa-solid fa-envelope' },
    { key: 'cache', label: 'Cache', icon: 'fa-solid fa-bolt' },
]
// the classic page's tab names (old links, the Admin menu of the classic interface)
const OLD_TABS = { system: 'overview', instance: 'overview', vulns: 'overview', submodules: 'modules', config: 'access' }

const GITHUB_TOKEN_HELP = 'Lets Rulezet call the GitHub API: the branches of a repository on import, and the issues an admin files from a comment.\n'
    + 'Recommended: a fine-grained token (github.com/settings/personal-access-tokens/new) — resource owner the rulezet organisation, '
    + 'repository rulezet-core only, permission Issues: read and write, an expiry date (every admin is warned before it expires).\n'
    + 'Simpler: a classic token with the public_repo scope.'

// field: key (.env), label, show(config) → what is shown, secret (write-only), placeholder, help, check(value) → error
const GIT_FIELDS = [
    { key: 'GITHUB_TOKEN', label: 'GitHub token', secret: true, show: c => c.app.github_token_set, placeholder: 'github_pat_… or ghp_…', help: GITHUB_TOKEN_HELP },
    { key: 'GITHUB_HOST', label: 'GitHub host', show: c => c.app.github_host, placeholder: 'github.com',
      help: 'The host treated as GitHub (its API is used for branches and metadata). Leave github.com unless you import from a GitHub Enterprise Server: its API is expected at https://<host>/api/v3.' },
    { key: 'GIT_HOSTS', label: 'Other git hosts', show: c => c.app.git_hosts || 'Recognised on their own only', placeholder: 'git.corp.lan=gitlab, code.example.org=gitea',
      help: 'github.com, gitlab.com, codeberg.org, bitbucket.org and host names containing gitlab / gitea / forgejo are recognised on their own. List any other host, comma separated, with its type when the name does not say it: gitlab, gitea, bitbucket, github or generic (plain git, no API).' },
    { key: 'GIT_HOST_TOKENS', label: 'Git host tokens', show: c => c.app.git_token_hosts.length ? c.app.git_token_hosts.join(', ') + ' (tokens set)' : 'Not set', placeholder: 'gitlab.com=glpat-…, git.corp.lan=…', secretInput: true,
      help: 'One host=token per host, comma separated: it replaces the whole list. Used to clone private repositories and to read their metadata. GitLab: read_repository + read_api. Gitea / Forgejo: repository read access. The GitHub token is the field above.' },
]
const KEY_FIELDS = [
    { key: 'SECRET_KEY', label: 'Secret key', secret: true, show: c => c.app.secret_key_set, generate: true, placeholder: 'A long random value',
      help: 'Signs the sessions and the forms. Applied at the next restart, and every signed-in user is signed out then.' },
    { key: 'MALWAREBAZAAR_API_KEY', label: 'MalwareBazaar API key', secret: true, show: c => c.app.malwarebazaar_key_preview !== 'not set', placeholder: 'Your Auth-Key',
      help: 'The CVE pages list the MalwareBazaar samples tagged with the CVE. Free key: bazaar.abuse.ch → your account → Auth-Key.' },
]
const MAIL_FIELDS = [
    { key: 'MAIL_SERVER', label: 'SMTP server', show: c => c.mail.server || '—', placeholder: 'smtp.example.org' },
    { key: 'MAIL_PORT', label: 'Port', show: c => String(c.mail.port || '—'), placeholder: '587', check: v => /^\d{1,5}$/.test(v) ? '' : 'A port is a number, like 587.' },
    { key: 'MAIL_USERNAME', label: 'User name', show: c => c.mail.username || '—', placeholder: 'rulezet@example.org' },
    { key: 'MAIL_PASSWORD', label: 'Password', secret: true, show: c => c.mail.password_set, placeholder: 'The SMTP password' },
]
const MATRIX_FIELDS = [
    { key: 'MATRIX_HOMESERVER', label: 'Homeserver', show: c => c.matrix.homeserver || '—', placeholder: 'https://matrix.org',
      check: v => /^https?:\/\//.test(v) ? '' : 'The homeserver is an address like https://matrix.org.',
      help: 'The server of the bot account, with https:// — the part after ":" in its Matrix ID: @rulezet-bot:matrix.org → https://matrix.org.' },
    { key: 'MATRIX_ROOM_ID', label: 'Room', show: c => c.matrix.room_id || '—', placeholder: '!abcdef:matrix.org',
      check: v => /^[!#][^:\s]+:[^\s]+$/.test(v) ? '' : 'A room looks like !abcdef:matrix.org (or #alias:matrix.org).',
      help: 'In Element: the room → Room settings → Advanced → Internal room ID (starts with !). An alias like #ops:matrix.org works too. Invite the bot first and accept with it.' },
    { key: 'MATRIX_ACCESS_TOKEN', label: 'Access token', secret: true, show: c => c.matrix.token_set, placeholder: 'syt_…',
      help: 'Log in to Element with the bot account, then Settings → Help & About → Access token (starts with syt_). Logging that session out stops the token.' },
]

// one .env value: shown, a pencil, a form under it — a secret is never shown, only "Set" / "Not set"
const EnvRow = {
    name: 'EnvRow',
    delimiters: ['[[', ']]'],
    components: { HelpTip },
    props: { field: Object, config: Object, busy: Boolean },
    emits: ['save', 'generate'],
    setup(props, { emit }) {
        const editing = ref(false), value = ref(''), error = ref('')
        const shown = computed(() => props.field.show(props.config))
        function open() { editing.value = !editing.value; value.value = ''; error.value = '' }
        function save() {
            const v = value.value.trim()
            if (!v) return
            error.value = props.field.check ? props.field.check(v) : ''
            if (error.value) return
            emit('save', props.field.key, v, () => { editing.value = false; value.value = '' })
        }
        function generate() { emit('generate', k => { value.value = k }) }
        return { editing, value, error, shown, open, save, generate }
    },
    template: `
<div><dt>[[ field.label ]] <help-tip v-if="field.help" :title="field.label" :text="field.help" :width="320"></help-tip></dt>
    <dd><template v-if="field.secret"><span class="srv-state" :class="shown ? 'is-on' : 'is-off'">[[ shown ? 'Set' : 'Not set' ]]</span></template>
        <span v-else class="srv-mono">[[ shown ]]</span>
        <button type="button" class="srv-icon srv-edit" :class="{ 'is-on': editing }" :aria-label="'Change ' + field.label" title="Change" @click="open"><i class="fa-solid fa-pen"></i></button></dd></div>
<div v-if="editing" class="srv-form-row">
    <form class="srv-inline-form" @submit.prevent="save">
        <input v-model="value" :type="field.secret || field.secretInput ? 'password' : 'text'" autocomplete="off" :placeholder="field.placeholder" :aria-label="field.label">
        <button v-if="field.generate" type="button" class="imp-btn pp-btn-s" :disabled="busy" @click="generate"><i class="fa-solid fa-dice"></i>Generate</button>
        <button type="submit" class="imp-btn imp-btn--main pp-btn-s" :disabled="busy || !value.trim()">Save</button>
        <button type="button" class="imp-btn pp-btn-s" @click="open">Cancel</button>
    </form>
    <p v-if="error" class="srv-result is-bad"><i class="fa-solid fa-circle-xmark"></i>[[ error ]]</p>
    <p v-else-if="field.secret" class="srv-note">Write-only: the current value is never shown. Saved in .env, applied at once[[ field.key === 'SECRET_KEY' ? ' — this one at the next restart' : '' ]].</p>
</div>`,
}

export function mountServer(selector) {
    createApp({
        delimiters: ['[[', ']]'],
        components: { HelpTip, ServerCache, EnvRow },
        setup() {
            const csrf = () => document.getElementById('csrf_token')?.value || ''
            const post = (url, body) => fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf() }, body: JSON.stringify(body || {}) })
                .then(r => r.json().catch(() => ({ success: false, message: 'Unexpected answer (' + r.status + ').' })))
            const getJson = url => fetch(url).then(r => r.ok ? r.json() : Promise.reject(r.status))
            const busy = ref(false)

            // ── tab, in the address ──
            const wanted = new URLSearchParams(location.search).get('tab') || 'overview'
            const tab = ref(TABS.some(t => t.key === wanted) ? wanted : (OLD_TABS[wanted] || 'overview'))
            function go(key) {
                tab.value = key
                const url = new URL(location.href)
                if (key === 'overview') url.searchParams.delete('tab'); else url.searchParams.set('tab', key)
                history.replaceState(null, '', url)
                load(key)
            }

            // ── overview ──
            const system = ref(null), instance = ref(undefined), instanceBusy = ref(false)
            async function loadSystem(again) {
                if (again) system.value = null
                try { system.value = await getJson('/admin/settings/system') } catch { create_message('Could not read the machine.', 'danger-subtle') }
            }
            async function loadInstance() {
                try { const d = await getJson('/admin/settings/instance'); instance.value = d.exists ? d : null }
                catch { instance.value = null }
            }
            async function initInstance() {
                instanceBusy.value = true
                try {
                    const d = await post('/admin/settings/instance/init')
                    if (d.success) { instance.value = undefined; await loadInstance(); create_message('Instance information refreshed.', 'success-subtle') }
                    else create_message(d.error || 'Not done.', 'danger-subtle')
                } finally { instanceBusy.value = false }
            }

            // ── modules ──
            const modules = ref(null), picked = ref([]), openModule = ref(null), modFilter = ref('all')
            const stateLook = s => {
                const k = String(s || '').toLowerCase()
                if (k.includes('not init')) return { cls: 'is-bad', icon: 'fa-solid fa-circle-xmark', label: 'Not initialised' }
                if (k.includes('modif')) return { cls: 'is-warn', icon: 'fa-solid fa-circle-exclamation', label: 'Other commit' }
                if (k.includes('conflict')) return { cls: 'is-bad', icon: 'fa-solid fa-triangle-exclamation', label: 'Conflict' }
                if (k === 'up-to-date') return { cls: 'is-on', icon: 'fa-solid fa-circle-check', label: 'Up to date' }
                return { cls: 'is-warn', icon: 'fa-solid fa-circle-question', label: 'Unknown' }
            }
            const groupOf = m => ({ 'is-on': 'ok', 'is-warn': 'changed', 'is-bad': 'missing' })[stateLook(m.status).cls]
            const moduleFilters = computed(() => {
                const all = modules.value || [], n = g => all.filter(m => groupOf(m) === g).length
                return [{ key: 'all', label: 'All', n: all.length }, { key: 'ok', label: 'Up to date', n: n('ok') },
                        { key: 'changed', label: 'Other commit', n: n('changed') }, { key: 'missing', label: 'Not initialised', n: n('missing') }].filter(f => f.key === 'all' || f.n)
            })
            const shownModules = computed(() => (modules.value || []).filter(m => modFilter.value === 'all' || groupOf(m) === modFilter.value))
            const modulesToSee = computed(() => (modules.value || []).filter(m => groupOf(m) !== 'ok').length)
            async function loadModules() {
                try { modules.value = await getJson('/admin/settings/submodules') } catch { modules.value = []; create_message('Could not read the submodules.', 'danger-subtle') }
            }
            async function updateModules(paths) {
                if (!paths.length) return
                busy.value = true
                let queued = 0
                try {
                    for (const path of paths) {
                        const m = (modules.value || []).find(x => x.path === path)
                        const d = await post('/jobs/create', { job_type: 'update_submodule_bg', label: 'Update ' + (m ? m.name : path), payload: { path } })
                        if (d.job) queued++
                        else create_message(d.error || ('Could not queue ' + path), 'danger-subtle')
                    }
                } finally { busy.value = false }
                if (queued) {
                    window.dispatchEvent(new Event('rz:job-created'))
                    create_message(queued === 1 ? 'Update queued — follow it in My jobs.' : queued + ' updates queued — follow them in My jobs.', 'success-subtle')
                    picked.value = []
                }
            }
            const webUrl = u => String(u || '').replace(/^git@([^:]+):/, 'https://$1/').replace(/\.git$/, '')

            // ── access & messages (.env, never a secret in the page) ──
            const config = ref(null)
            async function loadConfig(again) {
                if (config.value && !again) return
                try { config.value = await getJson('/admin/settings/config') } catch { create_message('Could not read the settings.', 'danger-subtle') }
            }
            async function saveEnv(key, value, done) {
                busy.value = true
                try {
                    const d = await post('/admin/settings/update_env', { key, value })
                    create_message(d.message || (d.success ? 'Saved.' : 'Not saved.'), d.success ? 'success-subtle' : 'danger-subtle')
                    if (d.success) { done && done(); await loadConfig(true) }
                } finally { busy.value = false }
            }
            async function generateKey(fill) {
                const d = await post('/admin/settings/generate_key')
                if (d.success) fill(d.key); else create_message('Could not generate a key.', 'danger-subtle')
            }
            const ssoForm = ref(null), ssoSecret = ref(''), ssoTest = ref(null)
            function toggleSso() {
                if (ssoForm.value) { ssoForm.value = null; return }
                const c = config.value.sso || {}
                // no sign_up_enabled here: it is in Configuration, and the route leaves it alone without it
                ssoForm.value = { oidc_enabled: !!c.oidc_enabled, oidc_discovery_endpoint: c.oidc_discovery_endpoint || '', oidc_client_id: c.oidc_client_id || '',
                                  oidc_scope: c.oidc_scope || 'openid email profile', oidc_group_admin: c.oidc_group_admin || 'RulezetAdmin', oidc_group_editor: c.oidc_group_editor || 'RulezetEditor' }
                ssoSecret.value = ''; ssoTest.value = null
            }
            async function testSso() {
                busy.value = true
                try { ssoTest.value = await post('/admin/settings/sso/test', { oidc_discovery_endpoint: ssoForm.value.oidc_discovery_endpoint }) } finally { busy.value = false }
            }
            async function saveSso() {
                busy.value = true
                try {
                    const d = await post('/admin/settings/sso', { ...ssoForm.value, oidc_client_secret: ssoSecret.value })
                    create_message(d.message || (d.success ? 'Saved.' : 'Not saved.'), d.success ? 'success-subtle' : 'danger-subtle')
                    if (d.success) { ssoForm.value = null; ssoSecret.value = ''; await loadConfig(true) }
                } finally { busy.value = false }
            }
            const testTo = ref(''), mailResult = ref(null), matrixResult = ref(null)
            async function testEmail() {
                busy.value = true; mailResult.value = null
                try { mailResult.value = await post('/admin/settings/test_email', { recipient: testTo.value }) } finally { busy.value = false }
            }
            async function testMatrix() {
                busy.value = true; matrixResult.value = null
                try { matrixResult.value = await post('/admin/settings/test_matrix') } finally { busy.value = false }
            }
            const matrixSet = computed(() => !!(config.value && config.value.matrix.homeserver && config.value.matrix.room_id && config.value.matrix.token_set))

            // ── loading: what the open tab needs, once ──
            function load(key) {
                if (key === 'overview') { if (!system.value) loadSystem(); if (instance.value === undefined) loadInstance() }
                if (key === 'access' || key === 'messages') loadConfig()
            }
            onMounted(() => { load(tab.value); loadModules() })   // modules: their count is on the tab

            // ── small helpers ──
            const round = n => Math.round(n * 10) / 10
            const cap = s => s ? String(s).charAt(0).toUpperCase() + String(s).slice(1) : '—'
            const barClass = p => p >= 90 ? 'is-bad' : p >= 75 ? 'is-warn' : ''
            const host = u => { try { return new URL(u).host } catch { return u || '' } }
            function ago(ts) {
                const t = Date.parse(ts); if (!t) return 'now'
                const s = Math.max(0, Math.round((Date.now() - t) / 1000))
                return s < 60 ? 'just now' : s < 3600 ? Math.round(s / 60) + ' min ago' : Math.round(s / 3600) + ' h ago'
            }
            const copy = text => navigator.clipboard.writeText(text).then(() => create_message('Copied.', 'success-subtle'))

            return { TABS, GIT_FIELDS, KEY_FIELDS, MAIL_FIELDS, MATRIX_FIELDS, tab, go, busy,
                     system, loadSystem, instance, instanceBusy, initInstance,
                     modules, picked, openModule, modFilter, moduleFilters, shownModules, modulesToSee, stateLook, updateModules, webUrl,
                     config, saveEnv, generateKey, ssoForm, ssoSecret, ssoTest, toggleSso, testSso, saveSso,
                     testTo, mailResult, matrixResult, testEmail, testMatrix, matrixSet,
                     round, cap, barClass, host, ago, copy }
        },
    }).mount(selector)
}
