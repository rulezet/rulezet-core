"""Admin → Server → Cache (v2): what Rulezet keeps in its caches, one area at a time, each with
"Empty" (forget the copy) and, when it can be built without a visitor, "Rebuild" (empty then build it again now,
as an anonymous visitor would, so the next real visitor does not wait).

An area names the keys / cached views / memoized functions it owns. `store` says where the copy lives:
'shared' (the app cache: Redis or files, every process sees it) or 'process' (memory_cache, one per process:
emptying it from the admin page reaches the process that answers, the others drop their copy on time).
The routes are in cache_routes.py (actions empty_area / rebuild_area), admins only.
"""
from flask import current_app


def _cache():
    from app import cache
    return cache


def _memory():
    from app import memory_cache
    return memory_cache


# ── cached views (@cache.cached on a route): their key is the one the decorator builds for that path ──

def _view_key(path):
    """The key @cache.cached stores `path` under (no query string), or None when it is not a cached view."""
    adapter = current_app.url_map.bind('localhost')
    endpoint, args = adapter.match(path)
    view = current_app.view_functions.get(endpoint)
    make = getattr(view, 'make_cache_key', None)
    if not make:
        return None
    with current_app.test_request_context(path):
        return make(use_request=True, **args)


def _empty_views(paths, store='shared'):
    c = _cache() if store == 'shared' else _memory()
    for p in paths:
        try:
            key = _view_key(p)
            if key:
                c.delete(key)
        except Exception:
            current_app.logger.exception('cache: could not empty %s', p)


def _fetch(paths):
    """Builds the copies again: the page asked as an anonymous visitor. Returns the paths that failed."""
    client = current_app.test_client()
    failed = []
    for p in paths:
        try:
            if client.get(p).status_code >= 400:
                failed.append(p)
        except Exception:
            failed.append(p)
    return failed


# ── the areas ──

def _home_paths():
    return ['/home_charts/' + t for t in ('total', 'timeline', 'formats', 'top_cve', 'activity_calendar', 'top_atk')] \
        + ['/history_logo/rules_growth']


def _empty_home():
    _cache().delete('home_platform_stats_v4')
    _empty_views(_home_paths())


def _rebuild_home():
    _empty_home()
    return _fetch(['/'] + _home_paths())


def _empty_attack():
    _empty_views(['/attack/heatmap_data', '/attack/gaps_data'])


def _rebuild_attack():
    _empty_attack()
    return _fetch(['/attack/heatmap_data', '/attack/gaps_data'])


_COVERAGE = ['/coverage/platforms/data', '/coverage/malware/data']


def _empty_coverage():
    _empty_views(_COVERAGE)


def _rebuild_coverage():
    _empty_coverage()
    return _fetch(_COVERAGE)


def _empty_insights():
    from app.features.insights.insights_core import CACHE_KEY
    _cache().delete(CACHE_KEY)
    _empty_views(['/platform/insights_data'])


def _rebuild_insights():
    from app.features.insights.insights_core import refresh
    _empty_views(['/platform/insights_data'])
    refresh()
    return _fetch(['/platform/insights_data'])


def _empty_cve():
    from app.features.vulnerability import vulnerability_core as V, detection_material as D
    m = _memory()
    for fn in (V.fetch_vulnerability, V.most_covered, V.recently_covered, V._kev_catalog, V._recent_published,
               V._covered_ids, D.community_stats, D.build_material):
        try:
            m.delete_memoized(fn)
        except Exception:
            current_app.logger.exception('cache: could not empty %s', fn.__name__)


def _empty_leaderboard():
    from app.features.account.account_core import reset_leaderboard_cache
    reset_leaderboard_cache()


def _empty_tags():
    m = _memory()
    m.delete('all_tags_snapshot')
    # the per-filter tag counts ('tag_usage_snapshot:<filters>') live 60 s: only the plain one is named here
    m.delete('tag_usage_snapshot:{}')


def _empty_suricata():
    _empty_views(['/rule/feed/suricata.rules'])


def _rebuild_suricata():
    _empty_suricata()
    return _fetch(['/rule/feed/suricata.rules'])


def _empty_rules():
    from app.features.admin.cache import cache_core
    cache_core.refresh_all_rules()


# key: label, what (one line), kept (setting key or a fixed text), store, empty, rebuild ('job' = the warm job)
AREAS = [
    {'key': 'rules', 'label': 'Rule pages', 'what': 'Rule pages, their parts, rule lists and public API answers',
     'kept': 'cache.rule_page_seconds', 'store': 'shared', 'empty': _empty_rules, 'rebuild': 'job'},
    {'key': 'home', 'label': 'Home page figures', 'what': 'Counts, formats, platforms and the home charts',
     'kept': '6 h – 24 h', 'store': 'shared', 'empty': _empty_home, 'rebuild': _rebuild_home},
    {'key': 'attack', 'label': 'ATT&CK', 'what': 'The heatmap and the techniques without a rule',
     'kept': '6 h', 'store': 'shared', 'empty': _empty_attack, 'rebuild': _rebuild_attack},
    {'key': 'coverage', 'label': 'Coverage', 'what': 'The Platforms and Malware overviews',
     'kept': '6 h', 'store': 'shared', 'empty': _empty_coverage, 'rebuild': _rebuild_coverage},
    {'key': 'insights', 'label': 'Insights', 'what': 'The statistics page',
     'kept': 'cache.insights_seconds', 'store': 'shared', 'empty': _empty_insights, 'rebuild': _rebuild_insights},
    {'key': 'cve', 'label': 'Vulnerabilities', 'what': 'CVE details from vulnerability-lookup, KEV list, most / recently covered',
     'kept': '10 min – 6 h', 'store': 'process', 'empty': _empty_cve, 'rebuild': None},
    {'key': 'leaderboard', 'label': 'Leaderboard', 'what': 'The rankings, until the next recompute',
     'kept': 'until emptied', 'store': 'shared', 'empty': _empty_leaderboard, 'rebuild': None},
    {'key': 'tags', 'label': 'Tags', 'what': 'The tag list and the tag counts of the rule filters',
     'kept': '1 – 5 min', 'store': 'process', 'empty': _empty_tags, 'rebuild': None},
    {'key': 'suricata', 'label': 'Suricata feed', 'what': 'The /rule/feed/suricata.rules download',
     'kept': '1 h', 'store': 'shared', 'empty': _empty_suricata, 'rebuild': _rebuild_suricata},
]
_BY_KEY = {a['key']: a for a in AREAS}


def describe():
    """The areas for the page (no functions)."""
    from app.core.utils.app_settings import get_setting
    out = []
    for a in AREAS:
        kept = a['kept']
        if kept.startswith('cache.'):
            try:
                sec = int(get_setting(kept) or 0)
                kept = 'off' if not sec else (f'{sec // 3600} h' if sec % 3600 == 0 else f'{sec // 60} min' if sec % 60 == 0 else f'{sec} s')
            except Exception:
                kept = '—'
        out.append({'key': a['key'], 'label': a['label'], 'what': a['what'], 'kept': kept, 'store': a['store'],
                    'can_rebuild': bool(a['rebuild'])})
    return out


def get(key):
    return _BY_KEY.get(key)


def empty(key):
    a = _BY_KEY[key]
    a['empty']()
    return f"{a['label']}: copy emptied."


def rebuild(key, user_id=None):
    """(message, job or None). Rule pages: queues the warm job (200 most voted pages, can take minutes)."""
    a = _BY_KEY[key]
    if a['rebuild'] == 'job':
        from app.features.jobs import jobs_core
        a['empty']()
        job = jobs_core.create_job(job_type='cache_warm_rules', payload={'limit': 200, 'user_id': user_id},
                                   label='Caches — warm the most voted rule pages', created_by=user_id)
        return 'Rule pages emptied; the 200 most voted are being built again (My jobs).', job
    failed = a['rebuild']()
    if failed:
        return f"{a['label']}: rebuilt, except {', '.join(failed)}.", None
    return f"{a['label']}: rebuilt.", None
