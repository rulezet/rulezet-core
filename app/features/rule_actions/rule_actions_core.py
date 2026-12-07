"""Rule actions: one page to pick rules and run a module on them (docs/future/rule_actions.md).

The modules are the setting rule_actions.modules — each one says who may use it:
    access      "all" | "admins" | "off"   (switched globally by an admin on /admin/configuration)
    permission  "admin" | a role permission key (rule.tag_any, github.manage, ai.use…) | null (any logged-in user)
    scope       "any" (every rule) | "own" (only the user's own rules; admins: every rule)
The page only lists the modules the user may use, and every module's endpoint checks again
with module_allowed() — the list is never trusted from the browser.
"""
from __future__ import annotations

from app.core.utils.app_settings import cached_setting

SETTING = 'rule_actions.modules'
ACCESS = ('all', 'admins', 'off')


def _modules() -> list[dict]:
    try:
        value = cached_setting(SETTING) or []
    except Exception:
        value = []
    return [m for m in value if isinstance(m, dict) and m.get('key')]


def get_module(key: str) -> dict | None:
    return next((m for m in _modules() if m['key'] == key), None)


def _user_may(user, m: dict) -> bool:
    if not getattr(user, 'is_authenticated', False):
        return False
    access = m.get('access') if m.get('access') in ACCESS else 'all'
    if access == 'off':
        return False
    if user.is_admin():
        return True
    if access == 'admins':
        return False
    perm = m.get('permission')
    if perm == 'admin':
        return False
    return not perm or user.has_permission(perm)


def own_only(user, m: dict) -> bool:
    """Is this module limited to the user's own rules? (scope "own", not an admin, and not holding
    the module's scope_any_permission — e.g. rule.tag_any lets a Tag manager tag any rule)"""
    if m.get('scope') != 'own' or user.is_admin():
        return False
    lift = m.get('scope_any_permission')
    return not (lift and user.has_permission(lift))


def module_allowed(user, key: str) -> bool:
    """May this user run this module now (exists, switched on, right role)?"""
    m = get_module(key)
    return bool(m) and _user_may(user, m)


def modules_for(user) -> list[dict]:
    """The modules this user may use, in the setting's order — only what the page shows."""
    keep = ('key', 'group', 'scope', 'label', 'icon', 'color', 'text', 'help', 'job_types', 'link')  # link: opens that page instead
    return [{k: m.get(k) for k in keep} for m in _modules() if _user_may(user, m)]


MAX_RULES = 50_000      # most ids handed to the browser / acted on synchronously at once

_FILTER_KEYS = ('format', 'search', 'search_field', 'exact_match', 'sources', 'licenses', 'vulnerabilities',
                'tags', 'editors', 'authors', 'has_cve', 'has_tags', 'has_license', 'has_attack')


def clean_filters(filters) -> dict:
    """The rules-list filters ("all matching" of the picker) kept for the job query builder."""
    if not isinstance(filters, dict):
        return {}
    return {k: v for k, v in filters.items() if k in _FILTER_KEYS and v not in (None, '', [], False)}


def scope_filters(user, key: str, rule_ids, filters=None) -> tuple[dict | None, str | None]:
    """The job filter payload (jobs' _build_rule_query) for what the user picked, limited to
    their own rules for a module with scope "own":
        a list of ids → {'rule_ids': […]} (checked: only the user's own kept, see resolve_rule_ids)
        "MINE"        → {'user_id': me}
        "ALL"         → the picker's filters (+ user_id for an "own" module, non-admin)."""
    m = get_module(key)
    if not m or not _user_may(user, m):
        return None, 'This module is switched off or not available to you.'
    own = own_only(user, m)
    if rule_ids == 'MINE':
        return {'user_id': user.id}, None
    if rule_ids == 'ALL':
        f = clean_filters(filters)
        if own:
            f['user_id'] = user.id
        return f, None
    ids, _refused, error = resolve_rule_ids(user, key, rule_ids)
    if error:
        return None, error
    return {'rule_ids': ids}, None


def count_scope(user, key, rule_ids, filters=None) -> tuple[int, int, list | None, str | None]:
    """(count, refused, ids or None when more than MAX_RULES, error) — what the page shows."""
    if isinstance(rule_ids, list):
        ids, refused, error = resolve_rule_ids(user, key, rule_ids)
        return (len(ids) if ids is not None else 0), refused, ids, error
    f, error = scope_filters(user, key, rule_ids, filters)
    if error:
        return 0, 0, None, error
    from app.features.jobs.job_handlers import _build_rule_query
    from app.core.db_class.rule import Rule
    q = _build_rule_query(f)
    count = q.count()
    refused = 0
    if rule_ids == 'ALL' and 'user_id' in f:
        refused = _build_rule_query({k: v for k, v in f.items() if k != 'user_id'}).count() - count
    ids = None
    if count <= MAX_RULES:
        ids = [i for (i,) in q.with_entities(Rule.id).order_by(Rule.id).all()]
    return count, refused, ids, None


def resolve_rule_ids(user, key: str, rule_ids) -> tuple[list[int] | None, int, str | None]:
    """The rules module `key` may act on for this user, from a list of ids: (ids, refused, error).
    A module with scope "own" keeps only the user's own rules (admins: all) and counts the others."""
    from app.core.db_class.rule import Rule
    from app.features.rule.rule_core import _active

    m = get_module(key)
    if not m or not _user_may(user, m):
        return None, 0, 'This module is switched off or not available to you.'
    if not (isinstance(rule_ids, list) and rule_ids and all(isinstance(i, int) and not isinstance(i, bool) for i in rule_ids)):
        return None, 0, 'Pick the rules first.'
    if len(rule_ids) > MAX_RULES:
        return None, 0, f'At most {MAX_RULES:,} rules at once.'
    q = _active().filter(Rule.id.in_(set(rule_ids)))
    total = None
    if own_only(user, m):
        total = q.count()
        q = q.filter(Rule.user_id == user.id)
    ids = [i for (i,) in q.with_entities(Rule.id).order_by(Rule.id).all()]
    return ids, (total - len(ids)) if total is not None else 0, None
