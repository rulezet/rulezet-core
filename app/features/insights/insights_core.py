"""insights_core.py — the figures of the v2 Insights page (/platform/insights, route in home.py).

Public content only (active rules, public bundles, public git sources, people who shared rules), never
anyone's private data, so the result is the same for every visitor: computed once, kept in the shared
cache for `cache.insights_seconds` (6 h by default, Admin → Cache), refreshed by an admin from the page.
Every query groups in the database (or reads one small column), never one object per rule.

    insights() · refresh()
"""
from __future__ import annotations

import datetime
import json
from collections import Counter

from sqlalchemy import func

from app import db

CACHE_KEY = 'rz:insights:v2b'   # change the suffix when the shape of the data changes
RECENT_DAYS = 30


def _now():
    return datetime.datetime.utcnow()


def _months(n: int):
    """The last n months as 'YYYY-MM', oldest first."""
    d = _now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    out = []
    for _ in range(n):
        out.append(d.strftime('%Y-%m'))
        d = (d - datetime.timedelta(days=1)).replace(day=1)
    return out[::-1]


def _per_month(rows) -> Counter:
    c = Counter()
    for (dt,) in rows:
        if isinstance(dt, str):
            try:
                dt = datetime.datetime.fromisoformat(dt)
            except ValueError:
                continue
        if dt:
            c[dt.strftime('%Y-%m')] += 1
    return c


def _source_label(url: str) -> str:
    return (url or '').split('://', 1)[-1].removeprefix('www.').rstrip('/').removesuffix('.git')


def compute() -> dict:
    from app.core.db_class.bundle import Bundle
    from app.core.db_class.comment import Comment
    from app.core.db_class.git import GithubRepo
    from app.core.db_class.rule import Rule
    from app.core.db_class.rule_proposal import RuleEditProposal
    from app.core.db_class.user import User
    from app.features.rule.rule_core import _active, get_malware_usage_with_filter, get_platforms_usage_with_filter

    now = _now()
    since = now - datetime.timedelta(days=RECENT_DAYS)
    before = since - datetime.timedelta(days=RECENT_DAYS)
    active = Rule.is_deleted == False  # noqa: E712

    def between(col, a, b=None):
        q = [col >= a]
        if b is not None:
            q.append(col < b)
        return q

    # ── totals ──
    rules = _active().count()
    public_bundles = Bundle.query.filter(Bundle.access.is_(True))
    repos = GithubRepo.query.filter(GithubRepo.is_private.is_(False), GithubRepo.rule_count > 0)
    contributors = db.session.query(func.count(func.distinct(Rule.user_id))).filter(active).scalar() or 0

    cve_rules = Counter()
    for (raw,) in db.session.query(Rule.cve_id).filter(active, Rule.cve_id.isnot(None),
                                                       Rule.cve_id != '[]', Rule.cve_id != ''):
        try:
            for c in set(json.loads(raw) or []):
                if isinstance(c, str) and c.strip():
                    cve_rules[c.strip().upper()] += 1
        except (ValueError, TypeError):
            continue

    platforms = get_platforms_usage_with_filter({})
    malware = get_malware_usage_with_filter({})

    attack = {'top_techniques': [], 'tactic_coverage': []}
    try:
        from app.features.attack.attack_core import get_analytics_data
        attack = get_analytics_data()
    except Exception:
        pass
    tactics = attack.get('tactic_coverage') or []
    try:
        from app.core.db_class.attack import AttackTechnique, RuleAttackAssociation
        from app.features.attack.attack_core import active_assocs
        tech_total = AttackTechnique.query.filter(AttackTechnique.deprecated == False).count()  # noqa: E712
        tech_covered = active_assocs(RuleAttackAssociation.technique_id).distinct().count()
    except Exception:
        tech_total, tech_covered = 0, 0

    # ── last 30 days, against the 30 before ──
    def pair(col, *extra):
        cur = db.session.query(func.count()).select_from(col.class_).filter(*extra, *between(col, since)).scalar() or 0
        prev = db.session.query(func.count()).select_from(col.class_).filter(*extra, *between(col, before, since)).scalar() or 0
        return {'now': cur, 'before': prev}

    recent = {
        'days': RECENT_DAYS,
        'rules': pair(Rule.creation_date, active),
        'updated': pair(Rule.last_modif, active),
        'bundles': pair(Bundle.created_at, Bundle.access.is_(True)),
        'users': pair(User.created_at),
        'comments': pair(Comment.created_at),
        'proposals': pair(RuleEditProposal.timestamp),
    }

    # ── growth, 24 months ──
    months = _months(24)
    start = datetime.datetime.strptime(months[0], '%Y-%m')
    r_month = _per_month(db.session.query(Rule.creation_date).filter(active, Rule.creation_date >= start))
    b_month = _per_month(db.session.query(Bundle.created_at).filter(Bundle.access.is_(True), Bundle.created_at >= start))
    before_start = _active().filter(Rule.creation_date < start).count()
    cumul, run = [], before_start
    for m in months:
        run += r_month.get(m, 0)
        cumul.append(run)
    # rules added per month, split by format: the top 6 formats of the period, the rest as "other"
    per_fmt = {}
    for fmt, dt in db.session.query(Rule.format, Rule.creation_date).filter(active, Rule.creation_date >= start):
        if isinstance(dt, str):
            try:
                dt = datetime.datetime.fromisoformat(dt)
            except ValueError:
                continue
        if dt:
            per_fmt.setdefault(fmt or 'other', Counter())[dt.strftime('%Y-%m')] += 1
    top_fmt = sorted(per_fmt, key=lambda f: -sum(per_fmt[f].values()))[:6]
    by_format = [{'name': f, 'values': [per_fmt[f].get(m, 0) for m in months]} for f in top_fmt]
    rest = [f for f in per_fmt if f not in top_fmt]
    if rest:
        by_format.append({'name': 'other', 'values': [sum(per_fmt[f].get(m, 0) for f in rest) for m in months]})
    growth = {
        'by_format': by_format,
        'months': [datetime.datetime.strptime(m, '%Y-%m').strftime('%b %Y') for m in months],
        'rules': [r_month.get(m, 0) for m in months],
        'bundles': [b_month.get(m, 0) for m in months],
        'total': cumul,
    }

    # ── formats (with what came in lately) ──
    fmt_all = dict(db.session.query(Rule.format, func.count(Rule.id)).filter(active).group_by(Rule.format).all())
    fmt_new = dict(db.session.query(Rule.format, func.count(Rule.id)).filter(active, Rule.creation_date >= since)
                   .group_by(Rule.format).all())
    formats = sorted(({'name': f or 'other', 'count': n, 'recent': fmt_new.get(f, 0)} for f, n in fmt_all.items()),
                     key=lambda x: -x['count'])

    # ── people who share rules ──
    top_users = (db.session.query(Rule.user_id, func.count(Rule.id)).filter(active, Rule.user_id.isnot(None))
                 .group_by(Rule.user_id).order_by(func.count(Rule.id).desc()).limit(10).all())
    users = {u.id: u for u in User.query.filter(User.id.in_([u for u, _ in top_users])).all()} if top_users else {}
    new_by = dict(db.session.query(Rule.user_id, func.count(Rule.id))
                  .filter(active, Rule.creation_date >= since, Rule.user_id.in_(list(users) or [0]))
                  .group_by(Rule.user_id).all())
    contrib = [{'id': uid, 'name': users[uid].get_username() if uid in users else 'Unknown', 'rules': n,
                'avatar': users[uid].get_avatar_url() if uid in users else None,
                'recent': new_by.get(uid, 0)} for uid, n in top_users]

    # ── public git sources ──
    sources = [{'id': r.id, 'label': _source_label(r.url), 'url': r.url, 'provider': r.git_provider or 'generic',
                'rules': r.rule_count, 'quality': r.quality_score,
                'avatar': f'/static/uploads/git_avatars/{r.avatar_file}' if r.avatar_file else None,
                'synced': r.last_synced_at.isoformat() if r.last_synced_at else None}
               for r in repos.order_by(GithubRepo.rule_count.desc()).limit(10).all()]

    # ── most liked rules ──
    top_rules = [{'id': r.id, 'title': r.title, 'format': r.format, 'up': r.vote_up or 0}
                 for r in _active().filter(Rule.vote_up > 0).order_by(Rule.vote_up.desc(), Rule.id.desc()).limit(8).all()]

    licenses = (db.session.query(Rule.license, func.count(Rule.id)).filter(active, Rule.license.isnot(None), Rule.license != '')
                .group_by(Rule.license).order_by(func.count(Rule.id).desc()).limit(8).all())

    return {
        'generated_at': now.replace(tzinfo=datetime.timezone.utc).isoformat(),
        'totals': {
            'rules': rules,
            'bundles': public_bundles.count(),
            'contributors': contributors,
            'sources': repos.count(),
            'cves': len(cve_rules),
            'techniques_covered': tech_covered,
            'techniques_total': tech_total,
            'platforms': len(platforms),
            'malware': len(malware),
            'formats': len(formats),
        },
        'recent': recent,
        'growth': growth,
        'formats': formats,
        'contributors': contrib,
        'sources': sources,
        'cves': [{'id': c, 'rules': n} for c, n in cve_rules.most_common(10)],
        'techniques': (attack.get('top_techniques') or [])[:10],
        'tactics': tactics,
        'platforms': [{'name': p['name'], 'count': p['count'], 'icon': p.get('icon'), 'color': p.get('color')} for p in platforms[:8]],
        'malware': [{'name': m['name'], 'count': m['count'], 'icon': m.get('icon'), 'color': m.get('color')} for m in malware[:8]],
        'top_rules': top_rules,
        'licenses': [{'name': l, 'count': n} for l, n in licenses],
    }


def insights() -> dict:
    from app.core.utils.page_cache import cached_value, seconds
    return cached_value(CACHE_KEY, compute, timeout=seconds('cache.insights_seconds', 21600))


def refresh() -> dict:
    """Compute again now (admin button) and keep the new figures in the cache."""
    from app import cache
    try:
        cache.delete(CACHE_KEY)
    except Exception:
        pass
    return insights()
