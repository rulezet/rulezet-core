/** requestParts.js — what the list of ownership requests and the page of one share: their look and the decision. */
import { call } from '/static/js/v2/people/peopleParts.js'
import { create_message } from '/static/js/toaster.js'

export const REQUEST_STATUS = {
    pending: { cls: 'is-wait', icon: 'fa-solid fa-hourglass-half', label: 'Waiting' },
    approved: { cls: 'is-yes', icon: 'fa-solid fa-circle-check', label: 'Accepted' },
    rejected: { cls: 'is-no', icon: 'fa-solid fa-circle-xmark', label: 'Refused' },
}
export const statusOf = s => REQUEST_STATUS[s] || { cls: 'is-off', icon: 'fa-solid fa-circle', label: s }

/** Accept (the rules go to the person who asked) or refuse, after a question. true once done. */
export async function decide(requestId, accept, ruleIds, question) {
    if (!(await window.rzConfirm(question))) return false
    const d = await call('/update_request', { request_id: requestId, status: accept ? 'approved' : 'rejected', rule_list: accept ? ruleIds : [] })
    if (!d) return false
    create_message(accept ? 'Accepted: the rules changed owner.' : 'Request refused.', 'success-subtle')
    return true
}
