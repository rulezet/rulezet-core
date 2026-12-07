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


def module_allowed(user, key: str) -> bool:
    """May this user run this module now (exists, switched on, right role)?"""
    m = get_module(key)
    return bool(m) and _user_may(user, m)


def modules_for(user) -> list[dict]:
    """The modules this user may use, in the setting's order — only what the page shows."""
    keep = ('key', 'group', 'scope', 'label', 'icon', 'color', 'text', 'help')
    return [{k: m.get(k) for k in keep} for m in _modules() if _user_may(user, m)]


MAX_RULES = 50_000      # one action on more rules than that is an admin job ("All rules"), not a list of ids


def resolve_rule_ids(user, key: str, rule_ids) -> tuple[list[int] | None, int, str | None]:
    """The rules module `key` may act on for this user: (ids, refused, error).

    rule_ids: a list of ids, or "MINE" (every active rule the user owns).
    A module with scope "own" keeps only the user's own rules (admins: all of them) and
    counts the others in `refused`. "ALL" is never resolved here: the modules that take
    every rule (admin jobs) are sent "ALL" as it is.
    """
    from app.core.db_class.rule import Rule
    from app.features.rule.rule_core import _active

    m = get_module(key)
    if not m or not _user_may(user, m):
        return None, 0, 'This module is switched off or not available to you.'
    if rule_ids == 'MINE':
        q = _active().filter(Rule.user_id == user.id)
    elif isinstance(rule_ids, list) and rule_ids and all(isinstance(i, int) and not isinstance(i, bool) for i in rule_ids):
        if len(rule_ids) > MAX_RULES:
            return None, 0, f'At most {MAX_RULES:,} rules at once.'
        q = _active().filter(Rule.id.in_(set(rule_ids)))
    else:
        return None, 0, 'Pick the rules first.'
    if m.get('scope') == 'own' and not user.is_admin():
        total = q.count() if rule_ids != 'MINE' else None
        q = q.filter(Rule.user_id == user.id)
    else:
        total = None
    ids = [i for (i,) in q.with_entities(Rule.id).order_by(Rule.id).limit(MAX_RULES + 1).all()]
    if len(ids) > MAX_RULES:
        if rule_ids == 'MINE':
            return None, 0, (f'You own more than {MAX_RULES:,} rules: use Choose rules to narrow them down'
                             ' (or All rules for the administrator modules).')
        return None, 0, f'At most {MAX_RULES:,} rules at once.'
    refused = (total - len(ids)) if total is not None else 0
    return ids, refused, None
