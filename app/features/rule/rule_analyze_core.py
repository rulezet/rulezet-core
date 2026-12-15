"""
rule_analyze_core.py — read a pasted rule without saving anything: which format it is, whether it is
valid (with the validator's errors), what its text says (title, description, author, license,
version, uuid, references, CVEs, ATT&CK techniques) and whether Rulezet already has it.

Used by the create page (POST /rule/analyze_content) so a user only pastes a rule: the form fills
itself and shows the problems before anything is created. Same engines as the import
(rule_format/*: validate + parse_metadata) — no new validation rule here.
Detection order: setting `rule.format_detection` (prefer / fallback).
"""
import json
import re

from app.core.utils.app_settings import get_setting

EMPTY = {'', 'unknown', 'none', 'n/a', 'no description', 'no description provided', '[]', 'null'}


def known_formats():
    from app.features.rule.rule_format.abstract_rule_type.rule_type_abstract import RuleType, load_all_rule_formats
    load_all_rule_formats()
    out = {}
    for cls in RuleType.__subclasses__():
        try:
            inst = cls()
            out[inst.format.lower()] = inst
        except Exception:
            continue
    return out


def _clean(value):
    if value is None:
        return None
    s = str(value).strip()
    return None if s.lower() in EMPTY else s


# Titles the format readers invent when the rule has no name ("Untitled KQL Query", "unknown_rule"…):
# fine for a mass import, but here the user is asked for a real one.
_PARSE_NOTE = re.compile(r'\s*\((?:metadata error|parsing error|partial parse|no <rule> element)\)\s*$', re.I)
_INVENTED_TITLE = re.compile(r'(?:untitled\b.*|unknown(?:_rule(?:_name)?)?|error_unknown|invalid rule|zeekrule-[0-9a-f-]{36}|(?:crs|wazuh) rule|no title)', re.I | re.S)


def _title(value):
    s = _PARSE_NOTE.sub('', _clean(value) or '').strip()
    return None if not s or _INVENTED_TITLE.fullmatch(s) else s


def _errors(result):
    errs = getattr(result, 'errors', None) or []
    if isinstance(errs, str):
        errs = [errs]
    return [str(e)[:500] for e in errs][:20]


def detect(content: str, formats: dict):
    """(chosen format or None, every format that accepts it, certain?)"""
    conf = get_setting('rule.format_detection') or {}
    prefer = [f.lower() for f in conf.get('prefer', [])]
    fallback = [f.lower() for f in conf.get('fallback', [])]
    ok = []
    for name, inst in formats.items():
        try:
            if inst.validate(content).ok:
                ok.append(name)
        except Exception:
            continue
    strict = [f for f in ok if f not in fallback]
    if not strict:
        # nothing strict accepts it: a broken rule? recognise it by its shape so its own
        # validator reports what is wrong (instead of a lax one calling it valid)
        shaped = []
        for name, pattern in (conf.get('shapes') or {}).items():
            try:
                if name in formats and re.search(pattern, content[:20000], re.I | re.M):
                    shaped.append(name)
            except re.error:
                continue
        shaped_strict = [f for f in shaped if f not in fallback]
        if shaped_strict:   # several: the first in the setting's order (most specific shapes first)
            return shaped_strict[0], shaped_strict + [f for f in fallback if f in ok], False
        if len(shaped) == 1:
            return shaped[0], shaped, False
    if strict:
        strict.sort(key=lambda f: (prefer.index(f) if f in prefer else len(prefer), f))
        return strict[0], strict + [f for f in fallback if f in ok], len(strict) == 1 or strict[0] in prefer
    # only the lax validators accept it and it looks like none of the formats: any text would do,
    # so nothing is recognised (the formats stay proposed, the user picks one)
    return None, [f for f in fallback if f in ok], False


def same_titles(title, user=None, exclude_id=None, limit=3):
    """Active rules with this title (case ignored), newest first. ILIKE and not lower(title) = …:
    only ILIKE uses the trigram index on rule.title (ten times faster on 380 000 rules)."""
    from app.core.db_class.rule import Rule
    from app.features.rule.rule_core import _active
    title = (title or '').strip()
    if not title:
        return []
    exact = title.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
    q = _active().filter(Rule.title.ilike(exact, escape='\\'))
    if exclude_id:
        q = q.filter(Rule.id != exclude_id)
    rows = q.with_entities(Rule.id, Rule.title, Rule.format, Rule.user_id).order_by(Rule.id.desc()).limit(limit).all()
    uid = getattr(user, 'id', None)
    return [{'id': r.id, 'title': r.title, 'format': r.format, 'mine': uid is not None and r.user_id == uid} for r in rows]


def _ownership(rule, user):
    """Who owns the existing copy, for the "Claim ownership" button: mine, or already asked for."""
    from app.core.db_class.rule import RequestOwnerRule
    from app.core.db_class.user import User
    owner = User.query.get(rule.user_id) if rule.user_id else None
    uid = getattr(user, 'id', None)
    return {
        'owner': f"{owner.first_name or ''} {owner.last_name or ''}".strip() if owner else '',
        'mine': uid is not None and rule.user_id == uid,
        'claimed': uid is not None and RequestOwnerRule.query.filter_by(
            rule_id=rule.id, user_id=uid, status='pending').first() is not None,
    }


def analyze(content: str, fmt: str = None, user=None, original_uuid: str = None, title: str = None) -> dict:
    conf = get_setting('rule.format_detection') or {}
    content = (content or '')[: int(conf.get('max_chars') or 500000)]
    out = {'format': None, 'candidates': [], 'certain': False, 'valid': False, 'errors': [],
           'metadata': {}, 'existing': None, 'same_title': []}
    if not content.strip():
        out['errors'] = ['Paste a rule first.']
        return out
    formats = known_formats()
    if fmt and fmt.lower() in formats:
        out['format'], out['certain'] = fmt.lower(), True
        out['candidates'] = [fmt.lower()]
    else:
        out['format'], out['candidates'], out['certain'] = detect(content, formats)
    if not out['format']:
        out['errors'] = ['Rulezet does not recognise this format — pick it in the list, the validator will then say what is wrong.']
        return out

    inst = formats[out['format']]
    try:
        result = inst.validate(content)
    except Exception as e:
        out['errors'] = [f'The {out["format"]} validator failed: {e}']
        return out
    out['valid'] = bool(result.ok)
    out['errors'] = [] if result.ok else (_errors(result) or ['The rule is not valid for this format.'])

    info = {'license': None, 'author': None, 'repo_url': None, 'source': None, 'filepath': None}
    try:
        meta = inst.parse_metadata(content, info, result) or {}
    except Exception:
        meta = {}
    cves = meta.get('cve_id')
    if isinstance(cves, str):
        try:
            cves = json.loads(cves)
        except ValueError:
            cves = [c for c in cves.replace(',', ' ').split() if c]
    md = {
        'title': _title(meta.get('title')),
        'description': _clean(meta.get('description')),
        'author': _clean(meta.get('author')),
        'license': _clean(meta.get('license')),
        'version': _clean(meta.get('version')),
        'source': _clean(meta.get('source')),
        'original_uuid': _clean(meta.get('original_uuid')),
        'cves': [str(c).upper() for c in (cves or []) if c][:50],
        'references': [], 'attacks': [],
    }
    try:
        from app.features.rule.rule_metadata_core import extract_rule_metadata
        md['references'] = extract_rule_metadata(out['format'], content).get('references', [])[:50]
    except Exception:
        pass
    try:
        from app.features.attack.attack_core import _extract_technique_ids
        from app.core.db_class.attack import AttackTechnique
        ids = _extract_technique_ids(out['format'], content)[:50]
        known = {t.technique_id: t for t in AttackTechnique.query.filter(AttackTechnique.technique_id.in_(ids)).all()} if ids else {}
        md['attacks'] = [{'technique_id': i, 'name': known[i].name, 'tactic_keys': known[i].tactic_keys or []}
                         for i in ids if i in known]
    except Exception:
        pass
    out['metadata'] = md

    try:
        from app.features.rule.rule_core import rule_exists, get_rule, get_rule_by_content
        # the form's values win over the rule's (the user may have typed an original UUID)
        exists, rid = rule_exists({'original_uuid': (original_uuid if original_uuid is not None else md['original_uuid']) or '',
                                   'to_string': content})
        if not exists:   # rule_exists stops at the UUID when there is one: the same text is a copy too
            same_text = get_rule_by_content(content.strip())
            exists, rid = bool(same_text), same_text.id if same_text else None
        if exists and rid:
            r = get_rule(rid)
            if r is not None and not getattr(r, 'is_deleted', False):
                out['existing'] = {'id': r.id, 'title': r.title, **_ownership(r, user)}
    except Exception:
        pass
    # rules with the same title (not a duplicate for sure, but worth a look before creating)
    name = (title if title is not None else md.get('title')) or ''
    if name.strip():
        try:
            out['same_title'] = same_titles(name, user, exclude_id=(out['existing'] or {}).get('id'))
        except Exception:
            pass
    return out
