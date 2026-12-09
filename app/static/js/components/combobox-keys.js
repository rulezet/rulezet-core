/**
 * Shared helpers for search pickers (license, tags, ATT&CK…): how matches are
 * ranked, and the keyboard of the list under the input.
 *
 *   import { rankMatches, useListKeyboard } from '/static/js/components/combobox-keys.js';
 *
 * rankMatches(items, query, text = x => x)
 *   text may return one string or several (an id and a name): the best counts.
 *   Keeps the items matching the query, best first: exact match, then starts
 *   with the query, then a word of it starts with it (after - _ . / space or
 *   a parenthesis), then contains it anywhere. Ties: shorter first, then
 *   alphabetical. So "mit" gives MIT before MIT-0 and before "Commit…".
 *
 * useListKeyboard({ count, onPick, onClose, listEl })
 *   Returns { active, onKeydown, reset }. Bind onKeydown on the input:
 *   ↓ / ↑ move (wraps), Home / End, Enter picks the highlighted row, Escape
 *   closes, Tab picks the highlighted row when a query was typed then lets
 *   the focus move on as usual. listEl (a ref) is scrolled so the highlighted
 *   row (marked data-cb-index="<i>") stays visible.
 */

const { ref, nextTick } = Vue;

const WORD_START = /[\s\-_.\/(\[:,]/;

function score(t, q) {
    if (t === q) return 0;
    if (t.startsWith(q)) return 1;
    const i = t.indexOf(q);
    if (i < 0) return -1;
    // A word of the text starts with the query ("gpl" in "LGPL"? no; in "AGPL-3.0"? no;
    // in "GNU GPL"? yes)
    let at = i;
    while (at >= 0) {
        if (at > 0 && WORD_START.test(t[at - 1])) return 2;
        at = t.indexOf(q, at + 1);
    }
    return 3;
}

export function rankMatches(items, query, text = (x) => x) {
    const q = String(query || '').trim().toLowerCase();
    if (!q) return items.slice();
    const scored = [];
    for (const item of items) {
        const texts = [].concat(text(item)).map((v) => String(v ?? '').toLowerCase());
        let best = null;
        for (const t of texts) {
            const s = score(t, q);
            if (s >= 0 && (!best || s < best.s || (s === best.s && t.length < best.t.length))) best = { item, s, t };
        }
        if (best) scored.push(best);
    }
    scored.sort((a, b) => a.s - b.s || a.t.length - b.t.length || a.t.localeCompare(b.t));
    return scored.map((x) => x.item);
}

export function useListKeyboard({ count, onPick, onClose, listEl = null, typed = () => true }) {
    const active = ref(0);

    function reset() { active.value = 0; }

    function scrollToActive() {
        nextTick(() => {
            const root = listEl && listEl.value;
            const row = root && root.querySelector(`[data-cb-index="${active.value}"]`);
            if (row && row.scrollIntoView) row.scrollIntoView({ block: 'nearest' });
        });
    }

    function move(to) {
        const n = count();
        if (!n) return;
        active.value = (to + n) % n;
        scrollToActive();
    }

    function onKeydown(e) {
        const n = count();
        switch (e.key) {
            case 'ArrowDown': e.preventDefault(); move(active.value + 1); break;
            case 'ArrowUp':   e.preventDefault(); move(active.value - 1); break;
            case 'Home':      if (n) { e.preventDefault(); move(0); } break;
            case 'End':       if (n) { e.preventDefault(); move(n - 1); } break;
            case 'Enter':
                e.preventDefault();
                if (n) onPick(Math.min(active.value, n - 1));
                break;
            case 'Escape':
                if (onClose) { e.preventDefault(); onClose(); }
                break;
            case 'Tab':
                // Autocomplete habit: Tab keeps the highlighted match, then moves on.
                if (n && typed()) onPick(Math.min(active.value, n - 1));
                else if (onClose) onClose();
                break;
        }
    }

    return { active, onKeydown, reset };
}

/** Focus-out handler for a picker root: closes it once the focus has really
 * left it (checked after the event, so a part of the picker swapping for
 * another — the chip for the input — does not count as leaving). */
export function closeWhenFocusLeaves(rootGetter, close) {
    return () => setTimeout(() => {
        const root = rootGetter();
        if (root && !root.contains(document.activeElement)) close();
    }, 0);
}

/** Moves the focus to the first focusable element after `root` in the page,
 * as Tab would — for a picker whose input is replaced on pick. */
export function focusNextAfter(root) {
    if (!root) return;
    const sel = 'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
    const all = [...document.querySelectorAll(sel)].filter((el) => el.offsetParent !== null || el === document.activeElement);
    const next = all.find((el) => !root.contains(el) && (root.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING));
    if (next) next.focus();
}
