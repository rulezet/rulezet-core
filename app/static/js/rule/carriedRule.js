/**
 * carriedRule.js — a rule text taken from one page to the editor of another, in the same tab: the create
 * page finds a rule with the same title and opens its edit / proposal page with the pasted text in it.
 * Read once, only by the page of that rule; nothing is saved until the user submits there.
 */
const KEY = 'rz-carried-rule';

export function carryRule(ruleId, text) {
    try { sessionStorage.setItem(KEY, JSON.stringify({ id: Number(ruleId), text })); } catch (e) { /* no storage: the page opens as usual */ }
}

/** The text carried for this rule, or null. Forgotten as soon as it is read. */
export function takeCarriedRule(ruleId) {
    try {
        const c = JSON.parse(sessionStorage.getItem(KEY) || 'null');
        sessionStorage.removeItem(KEY);
        return c && c.id === Number(ruleId) && c.text ? c.text : null;
    } catch (e) { return null; }
}
