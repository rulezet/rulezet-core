"""coverage_kit_core.py — the page of one platform or malware family / kind
(/coverage/<platforms|malware>/<item>), built like the CVE and ATT&CK kits: what it is,
every rule for it, coverage per format with the gaps, charts, a zip, a bundle.

An item is the token stored on the rules ("|Windows|Windows:Sysmon|", "|Ransomware|Ransomware:LockBit|"):
a kind ("Windows", "Ransomware") or one of its details ("Windows:Sysmon", "Ransomware:LockBit").
Shared kit logic in features/rule/kit_core.py; expected formats in app/config/<malware|platform>_kit.expected_formats.json.
"""
from sqlalchemy import func

from app import db
from app.core.db_class.rule import Rule
from app.core.utils.app_settings import setting
from app.features.rule import kit_core
from app.features.rule.rule_core import _active

KINDS = {
    'platforms': {'column': Rule.platforms, 'filter': 'platforms', 'label': 'Platforms', 'one': 'platform',
                  'expected': setting('platform_kit.expected_formats')},
    'malware':   {'column': Rule.malware, 'filter': 'malware', 'label': 'Malware & tools', 'one': 'malware family or tool',
                  'expected': setting('malware_kit.expected_formats')},
}
MAX_ITEM_LEN = 120


def clean_item(item: str) -> str | None:
    item = (item or '').replace('|', ' ').strip()
    if not item or len(item) > MAX_ITEM_LEN:
        return None
    name, sep, detail = item.partition(':')
    return f'{name.strip()}:{detail.strip()}' if sep and detail.strip() else name.strip()


def rules_query(kind: str, item: str):
    return _active().filter(KINDS[kind]['column'].like(f'%|{item}|%'))


def rules_for(kind: str, item: str) -> list:
    return rules_query(kind, item).order_by(Rule.creation_date.desc()).all()


def _badge(kind: str, name: str) -> dict:
    """Icon and colour of a kind (Windows, Ransomware), from the same settings as the badges."""
    if kind == 'platforms':
        from app.features.rule.rule_metadata_core import platform_badges
        b = platform_badges(f'|{name}|')
    else:
        from app.features.rule.malware_core import malware_badges
        b = malware_badges(f'|{name}|')
    return b[0] if b else {'icon': 'fa-solid fa-circle', 'color': '#0d6efd'}


def _details_of(kind: str, name: str) -> list:
    """The details of a kind (Windows → Sysmon, Security…) with their rules."""
    column = KINDS[kind]['column']
    rows = (db.session.query(column, func.count(Rule.id))
            .filter(Rule.is_deleted == False, column.like(f'%|{name}:%'))  # noqa: E712
            .group_by(column).all())
    counts = {}
    for value, n in rows:
        for t in {t for t in (value or '').split('|') if t.startswith(name + ':')}:
            counts[t] = counts.get(t, 0) + n
    return [{'item': t, 'label': t.split(':', 1)[1], 'rules': c}
            for t, c in sorted(counts.items(), key=lambda x: -x[1])]


def top_sources(kind: str, item: str, limit: int = 8) -> list:
    """The sources (Git repositories, feeds…) with the most rules for it."""
    rows = (rules_query(kind, item).filter(Rule.source.isnot(None), Rule.source != '')
            .with_entities(Rule.source, func.count(Rule.id)).group_by(Rule.source)
            .order_by(func.count(Rule.id).desc()).limit(limit).all())
    out = []
    for source, n in rows:
        url = source if source.startswith(('http://', 'https://')) else None
        label = source.split('://', 1)[-1].removeprefix('www.').removeprefix('github.com/').rstrip('/') if url else source
        out.append({'source': source, 'label': label[:80], 'url': url, 'rules': n})
    return out


def item_exists(kind: str, item: str) -> bool:
    return rules_query(kind, item).limit(1).count() > 0


KIT_CACHE_SECONDS = 60 * 60


def build_kit(kind: str, item: str) -> dict:
    """The page's data: the part the same for everyone from the shared cache (an hour), the
    bundles per viewer (a private bundle only shows to its owner)."""
    from app.core.utils.page_cache import cached_value
    data = dict(cached_value(f'coverage_kit:{kind}:{item}', lambda: _public_kit(kind, item), timeout=KIT_CACHE_SECONDS))
    data['bundles'] = _bundles(kind, item)
    return data


def _bundles(kind: str, item: str) -> list:
    from app.core.db_class.bundle import Bundle, BundleRuleAssociation
    sub = rules_query(kind, item).with_entities(Rule.id).order_by(None).subquery()
    rows = (db.session.query(Bundle, func.count(BundleRuleAssociation.id))
            .join(BundleRuleAssociation, BundleRuleAssociation.bundle_id == Bundle.id)
            .filter(BundleRuleAssociation.rule_id.in_(db.session.query(sub)), kit_core.visible_bundles_filter())
            .group_by(Bundle.id).order_by(func.count(BundleRuleAssociation.id).desc()).limit(10).all())
    return [{'id': b.id, 'uuid': b.uuid, 'name': b.name, 'rule_count': n, 'private': not b.access} for b, n in rows]


def _public_kit(kind: str, item: str) -> dict:
    conf = KINDS[kind]
    name, _, detail = item.partition(':')
    rules = rules_for(kind, item)
    coverage = kit_core.format_coverage(rules, conf['expected'])
    badge = _badge(kind, name)

    details = _details_of(kind, name)
    info = {
        'kind': name, 'detail': detail or None,
        'title': detail or name,
        'icon': badge.get('icon'), 'color': badge.get('color'),
        'parent': None if not detail else {'item': name, 'label': name},
        'children': [] if detail else details,
        'siblings': [d for d in details if d['item'] != item] if detail else [],
        'doc': None, 'match_words': [],
    }
    if kind == 'malware' and detail:
        from .coverage_doc import family_doc
        info['doc'] = family_doc(detail)
        if info['doc']:
            # related families: a link to their own page when the detection knows their kind
            from app.features.rule.malware_core import _defs, words
            index = _defs()['index']
            linked = []
            for fam in info['doc']['families']:
                hit = index.get(words(fam))
                linked.append({'name': fam, 'item': f"{hit[0]['kind']}:{hit[0]['name']}" if hit else None})
            info['doc']['families'] = linked
    if kind == 'platforms':
        from app.features.rule.rule_metadata_core import _platform_defs
        for _, p in _platform_defs():
            if p.get('label') == name:
                info['match_words'] = sorted({str(w) for w in p.get('match') or []})[:40]

    return {
        'sources': top_sources(kind, item),
        'kind': kind, 'item': item, 'filter': conf['filter'], 'section': conf['label'], 'one': conf['one'],
        'info': info,
        'total_rules': len(rules),
        'formats': coverage['formats'],
        'covered_formats': coverage['covered_formats'],
        'gaps': coverage['gaps'],
        'covered_expected': coverage['covered_expected'],
        'expected_total': coverage['expected_total'],
    }


def build_stats(kind: str, item: str) -> dict:
    return kit_core.format_coverage(rules_for(kind, item), KINDS[kind]['expected'], with_stats=True)['stats']


def _title(item: str) -> str:
    name, _, detail = item.partition(':')
    return f'{detail} ({name})' if detail else name


def build_zip(kind: str, item: str):
    rules = rules_for(kind, item)
    cov = kit_core.format_coverage(rules, KINDS[kind]['expected'])
    lines = [_title(item), '',
             f"{len(rules)} rule(s): " + ', '.join(f"{f['format']} ({f['count']})" for f in cov['formats'] if f['count']),
             f"Missing formats: {', '.join(cov['gaps']) or 'none'}"]
    return kit_core.zip_rules(rules, f'{_title(item)} — Rulezet detection kit', lines), len(rules)


def create_kit_bundle(kind: str, item: str, user, public: bool = True):
    rules = rules_for(kind, item)
    if not rules:
        return None, 'There is no rule for it yet.'
    description = f"Every Rulezet rule for {_title(item)} ({KINDS[kind]['one']})."
    bundle = kit_core.bundle_from_rules(_title(item)[:200], description, rules, user, public=public)
    return bundle, f'Bundle created with {len(rules)} rule(s).'
