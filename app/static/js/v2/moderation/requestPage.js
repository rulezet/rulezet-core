/**
 * requestPage.js — one ownership request (v2/account/request_detail.html): who asks, for what, and the decision.
 * One rule: accept or refuse. A source: the rules to give are chosen in the rules list, then confirmed
 * (/update_request, or the background job /update_request_bulk above 500 rules). A gift from an admin: read only.
 */
import { PersonAvatar, ago, num, call } from '/static/js/v2/people/peopleParts.js'
import { gitProviderIcon } from '/static/js/components/git-links.js'
import { formatLook } from '/static/js/rule/formatChip.js'
import { statusOf, decide } from '/static/js/v2/moderation/requestParts.js'
import RuleList from '/static/js/rule/ruleList.js'
import TagsDisplaysList from '/static/js/tags/tagsDisplaysList.js'
import VulnerabilityDisplaysList from '/static/js/vulnerability/vulnerabilityDisplayList.js'
import { create_message } from '/static/js/toaster.js'

const { createApp, ref, computed, onMounted } = Vue
const JOB_FROM = 500

export function mountRequest(el, { requestId, isAdmin, csrf, currentUserId }) {
    createApp({
        delimiters: ['[[', ']]'],
        components: { 'person-avatar': PersonAvatar, 'rule-list': RuleList, 'tags-displays-list': TagsDisplaysList, 'vulnerability-displays-list': VulnerabilityDisplaysList },
        setup() {
            const r = ref(null), missing = ref(false), busy = ref(false)
            async function load() {
                const d = await call('/requests/data/' + requestId)
                if (d) r.value = d.request; else missing.value = true
            }
            const title = computed(() => !r.value ? 'Ownership request' : r.value.kind === 'rule' ? (r.value.rule ? r.value.rule.title : 'A deleted rule')
                : r.value.kind === 'source' ? r.value.source.replace(/^https?:\/\/(www\.)?/, '').replace(/\.git$/, '') : `${num(r.value.count)} rules given by an admin`)
            const who = computed(() => r.value?.requester?.username || 'this person')
            async function accept() {
                busy.value = true
                if (await decide(requestId, true, [r.value.rule.id], `Give this rule to ${who.value}?\n\n${title.value}`)) await load()
                busy.value = false
            }
            async function refuse() {
                busy.value = true
                if (await decide(requestId, false, [], `Refuse the request of ${who.value}?\n\nNothing changes owner.`)) await load()
                busy.value = false
            }
            // the rules chosen in the list (its Confirm button): ids, or 'ALL' = every rule of the request
            async function give(ids) {
                busy.value = true
                try {
                    if (ids === 'ALL') ids = ((await call('/get_all_concerned_rules?request_id=' + requestId)) || {}).all_concerned_rules?.map(x => x.id) || []
                    if (!ids.length) { create_message('Choose at least one rule.', 'warning-subtle'); return }
                    const question = `Give ${num(ids.length)} rule${ids.length === 1 ? '' : 's'} to ${who.value}?\n\nThe request is then closed: the rules you did not choose keep their owner.`
                    if (ids.length <= JOB_FROM) { if (await decide(requestId, true, ids, question)) await load(); return }
                    if (!(await window.rzConfirm(question + '\nIt runs as a background job.'))) return
                    const d = await call('/update_request_bulk', { request_id: requestId, rule_ids: ids })
                    if (d) location.href = '/jobs/detail/' + d.job_uuid
                } finally { busy.value = false }
            }
            onMounted(load)
            return { r, missing, busy, title, who, accept, refuse, give, ago, num, statusOf, gitProviderIcon, formatLook, isAdmin, csrf, currentUserId }
        },
    }).mount(el)
}
