"""coverage_doc.py — what a malware family page says about the family, from the MISP galaxies
the malware detection already reads (setting rule.malware_families → galaxies,
app/modules/misp-galaxy/clusters): description, aliases, references, and its relations —
ATT&CK techniques it uses, threat actors, related families.

The galaxies are ~56 MB of JSON: they are read once per process (and again only when the
setting changes), keeping only what the pages show.
"""
import json
import os
import re

from app.features.rule import malware_core

_STATE = {'key': None, 'families': {}, 'uuids': {}, 'used_by': {}}
_EXTRA_GALAXIES = ('mitre-attack-pattern', 'threat-actor', 'mitre-intrusion-set')
_MD_LINK = re.compile(r'\[([^\]]+)\]\((?:https?://)[^)]*\)')
_CITATION = re.compile(r'\s*\(Citation:[^)]*\)')
_TECHNIQUE = re.compile(r'\s+-\s+(T\d{4}(?:\.\d{3})?)\s*$')


def _clean_name(raw: str) -> str:
    """The same cleaning as the detection (malware_core._galaxy_names): "LockBit 3.0 Ransomware" →
    "LockBit 3.0", "win.emotet" → "emotet", "Emotet - S0367" → "Emotet"."""
    n = malware_core._PAREN.sub(' ', malware_core._MITRE_ID.sub('', str(raw))).strip()
    n = malware_core._MALPEDIA_ID.sub('', n)
    stripped = malware_core._SUFFIX.sub('', n).strip()
    return stripped if len(stripped) >= 4 else n


def _clean_text(text: str | None) -> str:
    text = _CITATION.sub('', text or '')
    return re.sub(r'[ \t]+', ' ', _MD_LINK.sub(r'\1', text)).strip()


def _load_galaxy(name):
    try:
        with open(os.path.join(malware_core.GALAXY_DIR, f'{name}.json'), encoding='utf-8') as fh:
            return json.load(fh).get('values') or []
    except (OSError, ValueError):
        return []


def _index():
    try:
        conf = malware_core.cached_setting(malware_core.SETTING) or {}
    except Exception:
        conf = {}
    galaxies = {g: k for g, k in (conf.get('galaxies') or {}).items() if re.fullmatch(r'[a-z0-9-]{1,60}', str(g))}
    key = json.dumps(galaxies, sort_keys=True)
    if _STATE['key'] == key:
        return _STATE
    families, uuids, used_by = {}, {}, {}
    # techniques and actors: only their names, to resolve the relations
    for g in _EXTRA_GALAXIES:
        for v in _load_galaxy(g):
            value = str(v.get('value') or '')
            m = _TECHNIQUE.search(value)
            if g == 'mitre-attack-pattern' and m:
                uuids[v.get('uuid')] = {'type': 'technique', 'id': m.group(1), 'name': _TECHNIQUE.sub('', value)}
            elif g != 'mitre-attack-pattern':
                actor = re.sub(r'\s+-\s+G\d{4}\s*$', '', value)
                uuids[v.get('uuid')] = {'type': 'actor', 'name': actor}
                # "actor uses malware" is written on the actor's side
                for r in v.get('related') or []:
                    if r.get('dest-uuid'):
                        used_by.setdefault(r['dest-uuid'], set()).add(actor)
    for g, kind in galaxies.items():
        for v in _load_galaxy(g):
            meta = v.get('meta') or {}
            names = [_clean_name(v.get('value') or '')] + [_clean_name(s) for s in meta.get('synonyms') or []]
            names = [n for n in names if n]
            if not names:
                continue
            uuids[v.get('uuid')] = {'type': 'malware', 'name': names[0]}
            entry = {'uuid': v.get('uuid'), 'galaxy': g, 'name': names[0], 'description': _clean_text(v.get('description')),
                     'synonyms': names[1:], 'refs': [r for r in meta.get('refs') or [] if isinstance(r, str)][:30],
                     'related': [r.get('dest-uuid') for r in v.get('related') or [] if r.get('dest-uuid')]}
            for n in names:
                families.setdefault(n.lower(), []).append(entry)
    _STATE.update(key=key, families=families, uuids=uuids, used_by=used_by)
    return _STATE


def family_doc(name: str) -> dict | None:
    """Everything the galaxies say about a family (merged when several galaxies know it), or None."""
    state = _index()
    entries = state['families'].get((name or '').strip().lower())
    if not entries:
        return None
    desc = max((e['description'] for e in entries), key=len, default='')
    synonyms, refs, related = [], [], []
    for e in entries:
        for s in [e['name'], *e['synonyms']]:
            if s.lower() != name.lower() and s.lower() not in (x.lower() for x in synonyms):
                synonyms.append(s)
        refs += [r for r in e['refs'] if r not in refs]
        related += [u for u in e['related'] if u not in related]
    techniques, actors, families = {}, {}, {}
    for u in related:
        r = state['uuids'].get(u)
        if not r:
            continue
        if r['type'] == 'technique':
            techniques[r['id']] = r['name']
        elif r['type'] == 'actor':
            actors[r['name']] = True
        elif r['name'].lower() != name.lower():
            families[r['name']] = True
    for e in entries:
        for a in state['used_by'].get(e['uuid'], ()):
            actors[a] = True
    return {
        'description': desc,
        'synonyms': synonyms[:40],
        'refs': refs[:30],
        'galaxies': sorted({e['galaxy'] for e in entries}),
        'techniques': [{'id': t, 'name': n} for t, n in sorted(techniques.items())],
        'actors': sorted(actors)[:40],
        'families': sorted(families)[:40],
    }
