"""The trash as the v2 page shows it (/rule/trash): RuleList on the deleted rules. Its search and filters are the rules
list's own (rule_core.build_rules_data_table_query, deleted=True); the trash adds where a rule came from (fmt, src), when
and by whom it was deleted, and the rules deleted together (batch). What a filter matches can be restored or deleted as a
whole: rule.py's bulk routes read the same query string. Admins only (rule.py)."""
import datetime

from sqlalchemy import func

from app import db
from app.core.db_class.rule import Rule
from app.core.db_class.user import User
from app.core.utils.utils import as_db_id
from app.features.rule import rule_core as RuleModel

WHEN = [('1', 'Today', 1), ('7', 'In the last 7 days', 7), ('30', 'In the last 30 days', 30), ('older', 'More than 30 days ago', None)]
FACETS = ('fmt', 'src', 'when', 'by', 'batch')


def _extra(query, args, skip=''):
    get = lambda k: '' if k == skip else (args.get(k) or '').strip()
    if get('fmt'):
        query = query.filter(func.lower(func.trim(Rule.format)) == get('fmt').lower())
    if get('src') == 'none':
        query = query.filter(func.coalesce(Rule.source, '') == '')
    elif get('src'):
        query = query.filter(Rule.source == get('src'))
    if as_db_id(get('by')):
        query = query.filter(Rule.deleted_by_id == as_db_id(get('by')))
    if get('batch'):
        query = query.filter(Rule.delete_batch_uuid == get('batch'))
    when = get('when')
    if when:
        now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        days = next((d for v, _, d in WHEN if v == when), None)
        if days:
            query = query.filter(Rule.deleted_at >= now - datetime.timedelta(days=days))
        elif when == 'older':
            query = query.filter(Rule.deleted_at < now - datetime.timedelta(days=30))
    return query


def query(kwargs, args, skip=''):
    """Deleted rules matching both sets of filters; last deleted first unless the list asks for a sort."""
    q = _extra(RuleModel.build_rules_data_table_query(deleted=True, **kwargs), args, skip)
    if not kwargs.get('sort'):
        q = q.order_by(None).order_by(Rule.deleted_at.desc(), Rule.id.desc())
    return q


def page(kwargs, args, number, per_page, user):
    p = query(kwargs, args).paginate(page=max(1, number), per_page=max(1, min(100, per_page)), error_out=False)
    items = RuleModel.serialize_rules_for_data_table(p.items, user)
    names = {u.id: u.get_username() for u in User.query.filter(User.id.in_({r.deleted_by_id for r in p.items if r.deleted_by_id})).all()}
    for item, r in zip(items, p.items):
        when = r.deleted_at.strftime('%Y-%m-%d %H:%M') if r.deleted_at else ''
        item['deleted_note'] = ' by '.join(x for x in (when, names.get(r.deleted_by_id)) if x)
    return {'items': items, 'total': p.total, 'total_pages': p.pages}


def ids(kwargs, args):
    return [i for (i,) in query(kwargs, args).order_by(None).with_entities(Rule.id).all()]


def facet(field, kwargs, args):
    """[{value, label, count}] of one filter menu among what the others keep, or None."""
    if field not in FACETS:
        return None
    if field == 'when':
        base = {k: args.get(k) for k in FACETS}
        out = [{'value': v, 'label': label, 'count': query(kwargs, {**base, 'when': v}).order_by(None).count()} for v, label, _ in WHEN]
        return [o for o in out if o['count']]
    q = query(kwargs, args, skip=field).order_by(None)
    count = func.count(Rule.id)
    if field == 'fmt':
        col = func.lower(func.trim(Rule.format))
        return [{'value': v, 'label': v, 'count': n} for v, n in q.with_entities(col, count).group_by(col).order_by(count.desc()).all() if v]
    if field == 'src':
        rows = q.with_entities(Rule.source, count).group_by(Rule.source).order_by(count.desc()).limit(200).all()
        none = sum(n for s, n in rows if not s)
        out = [{'value': s, 'label': s.replace('https://', '').replace('http://', '').removesuffix('.git'), 'count': n} for s, n in rows if s]
        term = (args.get('term') or '').strip().lower()
        return [o for o in out if term in o['label'].lower()] + ([{'value': 'none', 'label': 'No source', 'count': none}] if none and not term else [])
    if field == 'by':
        rows = q.with_entities(Rule.deleted_by_id, count).group_by(Rule.deleted_by_id).order_by(count.desc()).all()
        users = {u.id: u.get_username() for u in User.query.filter(User.id.in_([i for i, _ in rows if i])).all()}
        return [{'value': str(i), 'label': users.get(i, f'User {i}'), 'count': n} for i, n in rows if i]
    rows = (q.filter(Rule.delete_batch_uuid.isnot(None))
            .with_entities(Rule.delete_batch_uuid, func.min(Rule.deleted_at), func.min(Rule.source), func.count(func.distinct(Rule.source)), count)
            .group_by(Rule.delete_batch_uuid).order_by(func.min(Rule.deleted_at).desc()).limit(100).all())
    out = []
    for b, at, source, sources, n in rows:
        where = (source or '').rstrip('/').removesuffix('.git').split('/')[-1] if sources == 1 else ''
        out.append({'value': b, 'label': ' '.join(x for x in (at.strftime('%Y-%m-%d %H:%M') if at else '', where) if x), 'count': n})
    return out
