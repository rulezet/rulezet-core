"""Ownership requests, v2 list (/requests): server-side views, search and filters, and who may decide.

Views: pending (waiting for a decision), decided, mine (sent by the user); none = all of them. An admin sees every request; anybody else
only the ones sent to them, about a rule they own, or sent by them. `can_decide` is the rule of the /update_request
route: an admin, or the owner of the single rule asked for — a whole source is always decided by an admin."""
from sqlalchemy import and_, func, or_

from app import db
from app.core.db_class.rule import RequestOwnerRule as Req
from app.core.db_class.rule import Rule
from app.core.db_class.user import User
from app.features.account.people_core import person

VIEWS = ('pending', 'decided', 'mine')


def _scope(user, view):
    """What this user may see, in one view; '' = everything."""
    q = Req.query
    if view == 'mine':
        return q.filter(Req.user_id == user.id)
    if not user.is_admin():
        owned = db.session.query(Rule.id).filter(Rule.user_id == user.id, Rule.is_deleted.is_(False))
        theirs = or_(Req.user_id_to_send == user.id, and_(Req.rule_source.is_(None), Req.rule_id.in_(owned)))
        q = q.filter(and_(theirs, Req.user_id != user.id) if view else or_(theirs, Req.user_id == user.id))
    if view:
        q = q.filter(Req.status == 'pending') if view == 'pending' else q.filter(Req.status != 'pending')
    return q


def _filtered(user, args, skip=''):
    get = lambda k: '' if k == skip else (args.get(k) or '')
    q = _scope(user, get('view') if get('view') in VIEWS else '')
    search = get('search').strip()[:100]
    if search:
        like = f'%{search}%'
        people = db.session.query(User.id).filter(or_(User.first_name.ilike(like), User.last_name.ilike(like), User.username.ilike(like)))
        rules = db.session.query(Rule.id).filter(Rule.title.ilike(like))
        q = q.filter(or_(Req.title.ilike(like), Req.content.ilike(like), Req.rule_source.ilike(like),
                         Req.user_id.in_(people), Req.user_id_to_send.in_(people), Req.rule_id.in_(rules)))
    kind = get('kind')
    if kind == 'source':
        q = q.filter(Req.rule_source.isnot(None))
    elif kind == 'rule':
        q = q.filter(Req.rule_source.is_(None), Req.rule_id.isnot(None))
    elif kind == 'manual':
        q = q.filter(Req.rule_source.is_(None), Req.rule_id.is_(None))
    if get('status') in ('pending', 'approved', 'rejected'):
        q = q.filter(Req.status == get('status'))
    return q


FACETS = {'view': [('pending', 'To decide'), ('decided', 'Decided'), ('mine', 'Sent by me')],
          'kind': [('rule', 'One rule'), ('source', 'A whole source'), ('manual', 'Given by an admin')],
          'status': [('pending', 'Waiting'), ('approved', 'Accepted'), ('rejected', 'Refused')]}


def facet(user, field, args):
    """[{value, label, count}] of one filter menu, or None. The three views are always offered, even empty."""
    if field not in FACETS:
        return None
    base = {k: args.get(k) for k in ('view', 'kind', 'status', 'search')}
    items = [{'value': v, 'label': label, 'count': _filtered(user, {**base, field: v}).count()} for v, label in FACETS[field]]
    return [i for i in items if i['count'] or field == 'view']


def can_decide(req, user):
    if req.status != 'pending':
        return False
    if user.is_admin():
        return True
    return req.rule_source is None and bool(req.rule) and not req.rule.is_deleted and req.rule.user_id == user.id


def _json(req, user):
    rule = req.rule
    kind = 'source' if req.rule_source else ('rule' if req.rule_id else 'manual')
    count = 1 if kind == 'rule' else len(req.rule_ids or [])
    if kind == 'source':
        count = db.session.query(func.count(Rule.id)).filter(
            Rule.source == req.rule_source, Rule.is_deleted.is_(False),
            Rule.user_id == (req.user_id if req.status == 'approved' else req.user_id_to_send)).scalar()
    return {
        'id': req.id, 'kind': kind, 'status': req.status, 'source': req.rule_source, 'count': count,
        'rule': {'id': rule.id, 'title': rule.title, 'format': rule.format, 'deleted': bool(rule.is_deleted)} if rule else None,
        'requester': person(req.user) if req.user else None,
        'owner': person(req.user_owner_rule) if req.user_owner_rule else None,
        'content': req.content,
        'created_at': req.created_at.strftime('%Y-%m-%d %H:%M') if req.created_at else None,
        'updated_at': req.updated_at.strftime('%Y-%m-%d %H:%M') if req.updated_at else None,
        'can_decide': can_decide(req, user),
        'waits_admin': req.status == 'pending' and kind == 'source' and not user.is_admin(),
    }


def page(user, args):
    q = _filtered(user, args)
    q = q.order_by(Req.updated_at.asc() if args.get('dir') == 'asc' else Req.updated_at.desc(), Req.id.desc())
    number = lambda k, d: max(1, int(args.get(k))) if str(args.get(k) or '').isdigit() else d
    p = q.paginate(page=min(number('page', 1), 10 ** 6), per_page=min(number('per_page', 20), 100), error_out=False)
    return {'items': [_json(r, user) for r in p.items], 'total': p.total, 'total_pages': max(1, p.pages)}


def one(user, request_id):
    """One request for its page (with the rules it covers), or None when this user may not see it: the rule of
    /get_request — an admin, the person asked, the person who asked — plus the owner of the rule today."""
    req = db.session.get(Req, request_id)
    if not req or not (user.is_admin() or user.id in (req.user_id, req.user_id_to_send) or can_decide(req, user)):
        return None
    rule_ids = list(req.rule_ids or [])
    if not req.rule_source and req.rule and not req.rule.is_deleted:
        rule_ids = [req.rule.id]
    return {**_json(req, user), 'rule_ids': rule_ids}
