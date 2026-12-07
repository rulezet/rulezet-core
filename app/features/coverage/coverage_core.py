"""Coverage pages: what the rules cover, per platform and per malware family / tool.

Read from the columns every rule keeps (Rule.platforms, Rule.malware: "|Windows|Windows:Sysmon|"),
grouped on the stored value — a few hundred distinct values, never one row per rule. The same
for every visitor (no user, no request argument), so the routes cache the result.
"""
from sqlalchemy import func

from app import db
from app.core.db_class.rule import Rule
from app.features.rule.rule_core import _active, get_malware_usage_with_filter, get_platforms_usage_with_filter

KINDS = {
    'platforms': {'column': Rule.platforms, 'usage': get_platforms_usage_with_filter, 'filter': 'platforms'},
    'malware':   {'column': Rule.malware,   'usage': get_malware_usage_with_filter,   'filter': 'malware'},
}


def _formats_per_item(column) -> dict:
    """{top-level name: {format: rule count}} — "Windows:Sysmon" counts under "Windows"."""
    rows = (db.session.query(column, Rule.format, func.count(Rule.id))
            .filter(Rule.is_deleted == False, column.isnot(None))  # noqa: E712
            .group_by(column, Rule.format).all())
    out = {}
    for value, fmt, n in rows:
        for name in {t.split(':', 1)[0] for t in (value or '').split('|') if t}:
            per = out.setdefault(name, {})
            per[fmt or 'other'] = per.get(fmt or 'other', 0) + n
    return out


def coverage_data(kind: str) -> dict:
    """Totals, then every item (platform or malware family / tool) with its rules, its details
    (Windows → Sysmon, Security…) and its rules per format."""
    conf = KINDS[kind]
    items = conf['usage']({})
    formats = _formats_per_item(conf['column'])
    for item in items:
        per = formats.get(item['name'], {})
        item['formats'] = [{'name': f, 'count': c} for f, c in sorted(per.items(), key=lambda x: -x[1])]
    total = _active().count()
    covered = _active().filter(conf['column'].isnot(None)).count()
    rows = (_active().filter(conf['column'].isnot(None), Rule.source.isnot(None), Rule.source != '')
            .with_entities(Rule.source, func.count(Rule.id)).group_by(Rule.source)
            .order_by(func.count(Rule.id).desc()).limit(10).all())
    sources = []
    for source, n in rows:
        url = source if source.startswith(('http://', 'https://')) else None
        label = source.split('://', 1)[-1].removeprefix('www.').removeprefix('github.com/').rstrip('/') if url else source
        sources.append({'source': source, 'label': label[:80], 'url': url, 'rules': n})
    return {
        'sources': sources,
        'kind': kind,
        'filter': conf['filter'],
        'rules_total': total,
        'rules_covered': covered,
        'items': items,
        'details_total': sum(len(i['details']) for i in items),
    }
