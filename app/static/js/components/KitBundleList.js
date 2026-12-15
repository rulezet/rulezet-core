/**
 * KitBundleList — the bundles of a kit page (CVE, ATT&CK technique, platform / malware), shown like the
 * rule page's Bundles tab (templates/rule/detail_rule/detail_rule_bundles.html, rb-* classes of
 * css/rule/base/detail_rule_bundles.css): name, verified / private / yours / fork of, author, date,
 * description, how many of the kit's rules it holds, its rules / downloads / upvotes, formats, tags.
 *
 * Props: bundles (kit_core.bundle_cards(), or Bundle.to_json() + tags), currentUserId (Number|null), ruleWord ('rules of this kit' label)
 * The "Holds N …" line shows only when a bundle has rule_count (the kit's rules in it). "Private" reads
 * b.private, else !b.access.
 * Slots (scoped, { bundle }): badges (after the title's badges), actions (before "Open bundle") — e.g. the
 * workspace page's "Exported here" badge and "Remove from workspace" button.
 */
import { getTextColor } from '/static/js/tags/utils/galaxie.js';

const KitBundleList = {
    name: 'KitBundleList',
    props: {
        bundles:       { type: Array,  default: () => [] },
        currentUserId: { type: Number, default: null },
        ruleWord:      { type: String, default: 'of these rules' },
    },
    setup() { return { getTextColor }; },  // a tag in its own colour, text readable on it (white tags too)
    template: `
<div class="d-flex flex-column gap-3 kbl">
    <article v-for="b in bundles" :key="b.id" class="rb-item">
        <div class="rb-item__main">
            <div class="rb-item__icon" :class="{ 'rb-item__icon--fork': b.is_fork }"><i class="fa-solid" :class="b.is_fork ? 'fa-code-fork' : 'fa-layer-group'"></i></div>
            <div class="flex-grow-1" style="min-width:0;">
                <div class="d-flex flex-wrap align-items-center gap-2">
                    <a :href="'/bundle/detail/' + b.id" class="rb-item__title">{{ b.name }}</a>
                    <span v-if="b.is_verified" class="rb-badge rb-badge--verified"><i class="fa-solid fa-circle-check"></i>Verified</span>
                    <span v-if="b.private != null ? b.private : b.access === false" class="rb-badge"><i class="fa-solid fa-lock"></i>Private</span>
                    <span v-if="currentUserId !== null && b.user_id === currentUserId" class="rb-badge rb-badge--own"><i class="fa-solid fa-user"></i>Yours</span>
                    <span v-if="b.is_fork" class="rb-badge rb-badge--fork" title="This bundle is a fork (a copy that can propose its changes back)">
                        <i class="fa-solid fa-code-fork"></i>Fork<template v-if="b.forked_from && b.forked_from.visible"> of
                        <a :href="'/bundle/detail/' + b.forked_from.id" class="rb-badge__link">{{ b.forked_from.name }}</a></template>
                    </span>
                    <slot name="badges" :bundle="b"></slot>
                </div>
                <div class="rb-item__meta">
                    <a v-if="b.user_id" :href="'/account/detail_user/' + b.user_id" class="rb-item__author">
                        <img v-if="b.author_avatar" :src="b.author_avatar" alt="">
                        <span>{{ b.user_name || b.author }}</span>
                    </a>
                    <span v-if="b.updated_at">·</span>
                    <span v-if="b.updated_at" title="Last updated"><i class="fa-regular fa-clock me-1"></i>{{ (b.updated_at || '').slice(0, 10) }}</span>
                </div>
                <p v-if="b.description" class="rb-item__desc">{{ b.description }}</p>
                <div v-if="b.rule_count != null" class="rb-location">
                    <span class="rb-location__label"><i class="fa-solid fa-shield-halved me-1"></i>Holds</span>
                    <span><b>{{ b.rule_count }}</b> {{ ruleWord }}</span>
                </div>
            </div>
        </div>
        <div class="rb-item__side">
            <div class="rb-item__nums">
                <div title="Rules in this bundle"><strong>{{ b.number_of_rules != null ? b.number_of_rules : b.rule_count }}</strong><span>rules</span></div>
                <div title="Downloads"><strong>{{ b.download_count || 0 }}</strong><span>downloads</span></div>
                <div title="Upvotes"><strong>{{ b.vote_up || 0 }}</strong><span>upvotes</span></div>
            </div>
            <div class="d-flex flex-wrap gap-1 justify-content-end">
                <span v-for="fmt in (b.list_of_format_of_rules || []).filter(Boolean).slice(0, 4)" :key="fmt" class="rb-fmt">{{ fmt }}</span>
            </div>
            <div class="d-flex flex-wrap gap-1 justify-content-end" v-if="b.tags && b.tags.length">
                <span v-for="t in b.tags.slice(0, 3)" :key="t.id || t.name" class="rb-tag"
                      :style="t.color ? { background: t.color, borderColor: t.color, color: getTextColor(t.color) } : {}">{{ t.name }}</span>
            </div>
            <div class="d-flex flex-wrap gap-2 justify-content-end mt-auto">
                <slot name="actions" :bundle="b"></slot>
                <a :href="'/bundle/detail/' + b.id" class="btn btn-sm rounded-pill px-3 rb-open"><i class="fa-solid fa-layer-group me-1"></i>Open bundle</a>
            </div>
        </div>
    </article>
</div>`,
};
export default KitBundleList;
