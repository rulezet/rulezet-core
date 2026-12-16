/**
 * phoneView.js — the view a list opens with: on a phone, in the v2 interface, always the cards, whatever was chosen or
 * linked (the table stays one tap away). Elsewhere: `normal`, the list's own choice. The rule and bundle lists
 * (ruleList.js, bundleList.js) already did it, in both interfaces.
 */
export const isPhone = () => window.matchMedia('(max-width: 640px)').matches
const isV2 = () => !!document.querySelector('.v2-top')

export function startView(normal, cards = 'card') {
    return isPhone() && isV2() ? cards : normal
}
