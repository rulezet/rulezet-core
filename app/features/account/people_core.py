"""Admin → People: the users list (filters, the counts of its filter menus, sorts) and the members of the
organisations. Every route using it checks the admin right (account.py)."""
import datetime

from sqlalchemy import func, or_

from app import db
from app.core.db_class.role import Role, UserRole
from app.core.db_class.rule import Rule
from app.core.db_class.user import Organisation, User, user_organisation
from app.core.utils.utils import as_db_id

MAX_SEARCH = 100
FACES = 5                     # faces shown on an organisation / a role
# last activity: value -> days (None: never)
SEEN = [('1', 'Today', 1), ('7', 'In the last 7 days', 7), ('30', 'In the last 30 days', 30),
        ('older', 'Not for 30 days', None), ('never', 'Never', None)]


def person(u):
    """What the admin pickers and member lists show of a user."""
    return {'id': u.id, 'username': u.get_username(), 'profile_picture': u.get_avatar_url()}


def _seen(query, value):
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    if value == 'never':
        return query.filter(User.last_seen.is_(None))
    if value == 'older':
        return query.filter(User.last_seen < now - datetime.timedelta(days=30))
    days = next((d for v, _, d in SEEN if v == value and d), None)
    return query.filter(User.last_seen >= now - datetime.timedelta(days=days)) if days else query


def _has_role():
    return db.session.query(UserRole.id).filter(UserRole.user_id == User.id).exists()


def filter_users(query, args, skip=''):
    """The filters of /account/users_data_table. `skip`: leave one out (a menu counts its own values)."""
    get = lambda k: '' if k == skip else (args.get(k) or '')
    search = get('search').strip()[:MAX_SEARCH]
    if search:
        like = f'%{search}%'
        query = query.filter(or_(User.first_name.ilike(like), User.last_name.ilike(like),
                                 User.email.ilike(like), User.username.ilike(like)))
    for key, col in (('admin', User.admin), ('connected', User.is_connected),
                     ('verified', User.is_verified), ('identity', User.identity_verified)):
        v = get(key)
        if v in ('true', 'false'):
            query = query.filter(col.is_(v == 'true'))
    org = get('org')
    if org == 'none':
        query = query.filter(~User.organisations.any())
    elif as_db_id(org):
        query = query.filter(User.organisations.any(id=as_db_id(org)))
    # v2 filters
    role = get('role')
    if role == 'admin':
        query = query.filter(User.admin.is_(True))
    elif role == 'none':
        query = query.filter(User.admin.is_(False), ~_has_role())
    elif as_db_id(role):
        query = query.filter(db.session.query(UserRole.id)
                             .filter(UserRole.user_id == User.id, UserRole.role_id == as_db_id(role)).exists())
    provider = get('provider')
    if provider == 'local':
        query = query.filter(User.auth_provider == 'local')
    elif provider == 'sso':
        query = query.filter(User.auth_provider != 'local')
    if get('seen'):
        query = _seen(query, get('seen'))
    if as_db_id(get('id')):
        query = query.filter(User.id == as_db_id(get('id')))
    return query


SORTS = ('seen', 'rules')


def sort_users(query, sort, direction):
    if sort == 'rules':
        col = (db.session.query(func.count(Rule.id)).filter(Rule.user_id == User.id, Rule.is_deleted.is_(False))
               .correlate(User).scalar_subquery())
    else:
        col = User.last_seen
    return query.order_by((col.desc() if direction == 'desc' else col.asc()).nulls_last(), User.id)


def facet(field, args):
    """[{value, label, count}] of one filter, None for an unknown field. Values nobody has are left out."""
    if field not in ('role', 'org', 'verified', 'identity', 'provider', 'seen'):
        return None
    count = lambda value: filter_users(User.query, {**args.to_dict(), field: value}).count()
    if field == 'role':
        options = [('admin', 'Admin')] + [(str(r.id), r.name) for r in Role.query.order_by(Role.name)] + [('none', 'No role')]
    elif field == 'org':
        options = [(str(o.id), o.name) for o in Organisation.query.order_by(func.lower(Organisation.name))] + [('none', 'No organisation')]
    elif field == 'verified':
        options = [('true', 'Verified email'), ('false', 'Email not verified')]
    elif field == 'identity':
        options = [('true', 'Identity verified'), ('false', 'Identity not verified')]
    elif field == 'provider':
        options = [('local', 'Password'), ('sso', 'Single sign-on')]
    else:
        options = [(v, label) for v, label, _ in SEEN]
    items = [{'value': v, 'label': label, 'count': count(v)} for v, label in options]
    return [i for i in items if i['count']]


def organisation_people(org_id):
    return [person(u) for u in User.query.filter(User.organisations.any(id=org_id)).order_by(User.first_name, User.id)]


def people_by_organisation():
    """{organisation id: its first members}, one query."""
    out = {}
    rows = (db.session.query(user_organisation.c.organisation_id, User)
            .join(User, User.id == user_organisation.c.user_id).order_by(User.first_name, User.id))
    for org_id, u in rows:
        faces = out.setdefault(org_id, [])
        if len(faces) < FACES:
            faces.append(person(u))
    return out


def set_member(org, user, member):
    """Add / remove one person; False when nothing changed."""
    has = any(o.id == org.id for o in user.organisations)
    if has == member:
        return False
    if member:
        user.organisations.append(org)
    else:
        user.organisations = [o for o in user.organisations if o.id != org.id]
    db.session.commit()
    from app.features.rule.rule_core import reset_org_badge_owners
    reset_org_badge_owners()
    return True
