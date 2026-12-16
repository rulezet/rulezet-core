"""Admin → Moderation → Reports, v2 page: the counts of its filter menus and what a report is about, so an admin can
decide without leaving the list. The list itself is report_core.get_combined_page. Admins only (report.py)."""
from sqlalchemy import func, or_

from app import db
from app.core.db_class.bundle import Bundle, BundleRuleAssociation
from app.core.db_class.comment import UnifiedComment
from app.core.db_class.report import RepportRule, Report
from app.core.db_class.rule import Rule
from app.core.db_class.user import User
from app.features.account.people_core import person

EXCERPT = 1200
CODE = 60000                 # a rule is read whole, short of a huge one
LABELS = {'pending': 'To review', 'checked': 'Seen', 'resolved': 'Resolved', 'dismissed': 'Dismissed',
          'rule': 'Rule', 'bundle': 'Bundle', 'comment': 'Comment'}


def facet(field, args):
    """[{value, label, count}] of one filter (status, object_type, reason) among what the others keep, or None."""
    if field not in ('status', 'object_type', 'reason'):
        return None
    get = lambda k: '' if k == field else (args.get(k) or '')
    col = getattr(Report, field)
    q = db.session.query(col, func.count(Report.id))
    for k in ('status', 'object_type', 'reason'):
        if get(k):
            q = q.filter(getattr(Report, k) == get(k))
    search = get('search').strip()[:100]
    like = f'%{search}%'
    if search:
        q = q.join(User, User.id == Report.user_id).filter(or_(
            User.first_name.ilike(like), User.username.ilike(like), Report.reason.ilike(like), Report.message.ilike(like)))
    counts = dict(q.group_by(col).all())
    # reports made before the Report table: rules, always to review
    if get('object_type') in ('', 'rule') and get('status') in ('', 'pending'):
        old = RepportRule.query.filter(~RepportRule.rule_id.in_(
            db.session.query(Report.object_id).filter(Report.object_type == 'rule')))
        if get('reason'):
            old = old.filter(RepportRule.reason == get('reason'))
        if search:
            old = old.filter(or_(RepportRule.reason.ilike(like), RepportRule.message.ilike(like)))
        for r in old.all():
            value = {'status': 'pending', 'object_type': 'rule', 'reason': r.reason or ''}[field]
            counts[value] = counts.get(value, 0) + 1
    order = {v: i for i, v in enumerate(LABELS)}
    return [{'value': v, 'label': LABELS.get(v, v), 'count': n}
            for v, n in sorted(counts.items(), key=lambda kv: (order.get(kv[0], 99), -kv[1])) if v]


def _cut(text, limit=EXCERPT):
    text = text or ''
    return text[:limit] + ('…' if len(text) > limit else '')


def _user(user_id):
    u = db.session.get(User, user_id) if user_id else None
    return person(u) if u else None


def _day(d):
    return d.strftime('%Y-%m-%d') if hasattr(d, 'strftime') else (str(d)[:10] if d else None)


def _rule(rule_id):
    r = db.session.get(Rule, rule_id)
    if not r:
        return {}
    code = r.to_string or ''
    return {'exists': not r.is_deleted, 'title': r.title, 'owner': _user(r.user_id), 'format': r.format, 'link': f'/rule/detail_rule/{r.id}',
            'code': code[:CODE], 'cut': len(code) > CODE, 'text': _cut(r.description), 'author': r.author, 'license': r.license,
            'source': r.source, 'created': _day(r.creation_date), 'votes': [r.vote_up or 0, r.vote_down or 0],
            'deletion': 'It goes to the trash, where it can be restored.'}


def _bundle(bundle_id):
    b = db.session.get(Bundle, bundle_id)
    if not b:
        return {}
    inside = (db.session.query(Rule).join(BundleRuleAssociation, BundleRuleAssociation.rule_id == Rule.id)
              .filter(BundleRuleAssociation.bundle_id == b.id, Rule.is_deleted.is_(False)))
    formats = inside.with_entities(Rule.format, func.count(Rule.id)).group_by(Rule.format).order_by(func.count(Rule.id).desc()).all()
    return {'exists': True, 'title': b.name, 'owner': _user(b.user_id), 'link': f'/bundle/detail/{b.id}', 'text': _cut(b.description, CODE),
            'private': not b.access, 'created': _day(b.created_at), 'count': sum(n for _, n in formats),
            'formats': [{'format': f, 'count': n} for f, n in formats],
            'rules': [{'id': r.id, 'title': r.title, 'format': r.format} for r in inside.order_by(Rule.title).limit(6)],
            'deletion': 'It is deleted for good. Its rules are kept.'}


def _where(comment):
    """What a comment was written on: {type, title, link}."""
    from app.core.db_class.blog import BlogPost
    from app.core.db_class.bundle_fork import BundleMergeRequest
    from app.core.db_class.rule_proposal import RuleEditProposal
    from app.features.community.community_core import comment_deep_link, object_context_path
    kind, oid, title, slug = comment.object_type, comment.object_id, None, None
    if kind == 'rule':
        o = db.session.get(Rule, oid)
        title = o.title if o else None
    elif kind == 'bundle':
        o = db.session.get(Bundle, oid)
        title = o.name if o else None
    elif kind == 'blog_post':
        o = db.session.get(BlogPost, oid)
        title, slug = (o.title, o.uuid) if o else (None, None)
    elif kind == 'proposal':
        o = db.session.get(RuleEditProposal, oid)
        rule = db.session.get(Rule, o.rule_id) if o else None
        title = rule.title if rule else None
    elif kind == 'bundle_mr':
        o = db.session.get(BundleMergeRequest, oid)
        title = o.title if o else None
    if not title:
        return {'type': kind, 'title': None, 'link': None}
    return {'type': kind, 'title': title, 'link': comment_deep_link(object_context_path(kind, oid, blog_slug=slug), comment.id)}


def _comment(comment_id):
    c = db.session.get(UnifiedComment, comment_id)
    if not c:
        return {}
    where = _where(c)
    parent = db.session.get(UnifiedComment, c.parent_id) if c.parent_id else None
    return {'exists': bool(c.is_active), 'title': 'Comment', 'owner': _user(c.created_by), 'text': _cut(c.content, CODE), 'link': where['link'],
            'created': _day(c.created_at), 'edited': bool(c.content_original), 'where': where,
            'answers_to': {'by': _user(parent.created_by), 'text': _cut(parent.content, 400)} if parent and parent.is_active else None,
            'replies': UnifiedComment.query.filter_by(parent_id=c.id, is_active=True).count(),
            'deletion': 'It is hidden from everyone.'}


def context(object_type, object_id, report_id):
    """What the report is about — what matters for its type — and the other reports on the same thing."""
    out = {'exists': False, 'type': object_type, 'title': None, 'owner': None, 'text': '', 'link': None, 'deletion': '',
           **{'rule': _rule, 'bundle': _bundle, 'comment': _comment}.get(object_type, lambda _id: {})(object_id)}
    others = [{'id': r.id, 'by': _user(r.user_id), 'reason': r.reason, 'message': r.message, 'status': r.status,
               'created_at': r.created_at.strftime('%Y-%m-%d') if r.created_at else None}
              for r in Report.query.filter_by(object_type=object_type, object_id=object_id).order_by(Report.created_at.desc()).limit(50)
              if str(r.id) != str(report_id)]
    if object_type == 'rule':
        others += [{'id': f'legacy-{r.id}', 'by': _user(r.user_id), 'reason': r.reason, 'message': r.message, 'status': 'pending',
                    'created_at': r.created_at.strftime('%Y-%m-%d') if r.created_at else None}
                   for r in RepportRule.query.filter_by(rule_id=object_id).limit(50) if f'legacy-{r.id}' != str(report_id)]
    return {'object': out, 'others': others}
