/**
 * ReportedContent.js — what a report is about, shown for what it is (features/report/moderation_core.context):
 * a rule in the code viewer, with the colours of its format; a bundle with its description, its formats and its first
 * rules; a comment as in its thread, with what it was written on and the comment it answers.
 * Text written by people goes through MessageText (Markdown, sanitized, @mentions).
 */
import CodeViewer from '/static/js/components/code-viewer.js'
import MessageText from '/static/js/components/chat/message-text.js'
import { PersonAvatar, num } from '/static/js/v2/people/peopleParts.js'
import { formatLook } from '/static/js/rule/formatChip.js'

const { ref } = Vue
const PLACES = {
    rule: ['fa-solid fa-shield-halved', 'the rule'], bundle: ['fa-solid fa-layer-group', 'the bundle'], blog_post: ['fa-solid fa-newspaper', 'the blog post'],
    proposal: ['fa-solid fa-code-pull-request', 'an edit suggested on'], bundle_mr: ['fa-solid fa-code-merge', 'the merge request'],
}

export default {
    name: 'ReportedContent',
    components: { 'code-viewer': CodeViewer, 'message-text': MessageText, 'person-avatar': PersonAvatar },
    props: { object: { type: Object, required: true } },
    setup() {
        const all = ref(false)                                  // the whole description
        const place = t => PLACES[t] || ['fa-regular fa-comment', t]
        const user = id => '/account/admin/all_users?user=' + id
        return { all, place, user, formatLook, num }
    },
    template: `
<!-- a rule -->
<div v-if="object.type === 'rule'" class="mo-rule">
    <div class="mo-owner"><span class="mo-format"><img v-if="formatLook(object.format).logo" :src="formatLook(object.format).logo" alt="">{{ formatLook(object.format).title || object.format }}</span>
        <span v-if="object.owner" class="mo-by-line"><person-avatar :person="object.owner" :size="24"></person-avatar><a :href="user(object.owner.id)">{{ object.owner.username }}</a></span>
        <span v-if="object.created">{{ object.created }}</span><span v-if="object.license">{{ object.license }}</span>
        <span class="mo-votes"><i class="fa-regular fa-thumbs-up"></i>{{ object.votes[0] }}<i class="fa-regular fa-thumbs-down"></i>{{ object.votes[1] }}</span></div>
    <p v-if="object.text" class="mo-desc" :class="{ 'is-all': all }" @click="all = !all">{{ object.text }}</p>
    <code-viewer v-if="object.code" :key="object.link" :code="object.code" :language="object.format || 'auto'" :title="object.title" :show-meta="false" :foldable="false" :word-wrap="false" max-height="420px"></code-viewer>
    <p v-else class="pp-note">This rule has no content.</p>
    <p v-if="object.cut" class="pp-note">Only the beginning is shown: open its page for the rest.</p>
</div>

<!-- a bundle -->
<div v-else-if="object.type === 'bundle'" class="mo-bundle">
    <div class="mo-owner"><span v-if="object.owner" class="mo-by-line"><person-avatar :person="object.owner" :size="24"></person-avatar><a :href="user(object.owner.id)">{{ object.owner.username }}</a></span>
        <span v-if="object.created">{{ object.created }}</span><span v-if="object.private"><i class="fa-solid fa-lock"></i> Private</span></div>
    <div v-if="object.text" class="mo-prose"><message-text :text="object.text" :previews="false"></message-text></div><p v-else class="pp-note">No description.</p>
    <h3 class="mo-h3">{{ num(object.count) }} rule{{ object.count === 1 ? '' : 's' }} inside</h3>
    <div v-if="object.formats.length" class="mo-formats"><span v-for="f in object.formats" :key="f.format" class="mo-format"><img v-if="formatLook(f.format).logo" :src="formatLook(f.format).logo" alt="">{{ formatLook(f.format).title || f.format }}<b>{{ num(f.count) }}</b></span></div>
    <ul v-if="object.rules.length" class="mo-inside"><li v-for="r in object.rules" :key="r.id"><img v-if="formatLook(r.format).logo" :src="formatLook(r.format).logo" alt=""><a :href="'/rule/detail_rule/' + r.id" target="_blank" rel="noopener">{{ r.title }}</a></li>
        <li v-if="object.count > object.rules.length"><a :href="object.link" target="_blank" rel="noopener">See the {{ num(object.count - object.rules.length) }} others</a></li></ul>
</div>

<!-- a comment -->
<div v-else class="mo-comment">
    <p v-if="object.where && object.where.title" class="mo-owner"><i :class="place(object.where.type)[0]"></i>On {{ place(object.where.type)[1] }} <a :href="object.link" target="_blank" rel="noopener">{{ object.where.title }}</a></p>
    <div v-if="object.answers_to" class="mo-parent"><b>{{ object.answers_to.by ? object.answers_to.by.username : 'Deleted user' }}</b><message-text :text="object.answers_to.text" :previews="false"></message-text></div>
    <div class="mo-bubble" :class="{ 'is-answer': object.answers_to }"><person-avatar v-if="object.owner" :person="object.owner" :size="36"></person-avatar>
        <div><p class="mo-bubble-who"><a v-if="object.owner" :href="user(object.owner.id)">{{ object.owner.username }}</a><b v-else>Deleted user</b> {{ object.created }}<template v-if="object.edited">, edited</template></p>
            <message-text :text="object.text" :previews="false"></message-text>
            <p v-if="object.replies" class="pp-note">{{ object.replies }} {{ object.replies === 1 ? 'reply' : 'replies' }}</p></div></div>
</div>`,
}
