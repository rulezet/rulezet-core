"""Names in a rule export (the ZIP of /rule/export/download).

File names are always unique: <title>_<rulezet uuid>.<ext> — two rules with the same title no longer overwrite each other
in the archive.

The names *inside* the rules can clash too: two YARA rules called `nemesis` in one folder do not compile together, nor two
Suricata rules with the same sid. `dedupe` finds them and, on_duplicate:
  rename  the clashing names become <name>_<rulezet uuid> (YARA: without its dashes, not allowed in a name);
          a clashing Suricata / Snort / Sagan sid gets a free number from 9000000 — a sid is a number
  skip    the first rule of each name is kept, the next ones are left out of the archive
  keep    the contents as they are (the JSON export always: it is what an import reads back)
Formats whose ids are referenced by other rules (Wazuh, CRS) are reported, never rewritten. Everything done is listed in
the report written to metadata.json. Searching `<name>_<uuid>` finds the rule again (rule_core.export_name_uuid).
"""
import re
from collections import Counter

ON_DUPLICATE = ('rename', 'skip', 'keep')
YARA_LIKE = {'yara', 'nova'}
IDS = {'suricata', 'snort', 'sagan'}
NAME_KEY = {'sigma': 'title', 'atr': 'title', 'plum': 'title', 'splunk': 'name', 'kunai': 'name', 'elastic': 'name'}
NUMERIC_ID = {'wazuh': r'<rule\b[^>]*\bid="(\d+)"', 'crs': r'\bid:\s*\'?(\d+)'}
FIRST_FREE_SID = 9000000

# comments, strings and regexes are never rewritten (YARA divides with '\', not '/')
_LITERAL = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"|/(?:\\.|[^/\\\n])+/', re.S)
_DECL = re.compile(r'\brule\s+([A-Za-z_]\w*)(?=\s*[:{])')
_CONDITION = re.compile(r'\bcondition\s*:[^}]*')
_SID = re.compile(r'\bsid\s*:\s*(\d+)\s*;')


def safe_filename(rule, ext):
    title = re.sub(r'\W+', '_', rule.title or '').strip('_')[:80] or 'rule'
    return f"{title}_{rule.uuid}.{ext}"


def _mask(text):
    """text with its literals blanked out, same length: positions stay valid."""
    return _LITERAL.sub(lambda m: ' ' * len(m.group()), text)


def _key_line(fmt):
    sep = '=' if fmt == 'elastic' else ':'
    return re.compile(rf'^({NAME_KEY[fmt]}[ \t]*{sep}[ \t]*)(["\']?)(.+?)(\2)([ \t\r]*)$', re.M)


def rule_names(fmt, text):
    """The names (or ids) that must be unique once the rules of a format are loaded together."""
    if fmt in YARA_LIKE:
        return _DECL.findall(_mask(text))
    if fmt in IDS:
        return [s for line in text.splitlines() if not line.lstrip().startswith('#') for s in _SID.findall(line)]
    if fmt in NAME_KEY:
        return [m.group(3) for m in _key_line(fmt).finditer(text)]
    if fmt in NUMERIC_ID:
        return re.findall(NUMERIC_ID[fmt], text)
    return []


def _rename_yara(text, names, suffix):
    new = {n: f"{n[:127 - len(suffix)]}_{suffix}" for n in names}          # 128 characters at most
    masked = _mask(text)
    spans = {m.span(1): new[m.group(1)] for m in _DECL.finditer(masked) if m.group(1) in new}
    # the renamed rule used in a condition of the same file (a private helper rule)
    word = re.compile(r'(?<![\w.$#@!])(' + '|'.join(map(re.escape, new)) + r')(?![\w*.])')
    for block in _CONDITION.finditer(masked):
        for m in word.finditer(masked, block.start(), block.end()):
            spans[m.span(1)] = new[m.group(1)]
    for (start, end), value in sorted(spans.items(), reverse=True):
        text = text[:start] + value + text[end:]
    return text


def duplicates(rules):
    """[{format, name, rules: [{id, uuid, title}]}] — names held by more than one rule of the export."""
    held = {}
    for r in rules:
        fmt = (r.format or '').lower()
        for n in set(rule_names(fmt, str(r.to_string or ''))):
            held.setdefault((fmt, n), []).append({'id': r.id, 'uuid': r.uuid, 'title': r.title})
    return [{'format': f, 'name': n, 'rules': rs} for (f, n), rs in sorted(held.items()) if len(rs) > 1]


def dedupe(rules, on_duplicate='rename'):
    """([(rule, content)], report): the rules to write and what was done to them."""
    items = [(r, (r.format or '').lower(), str(r.to_string or '')) for r in rules]
    found = [rule_names(fmt, text) for _, fmt, text in items]
    total = Counter((fmt, n) for (_, fmt, _), names in zip(items, found) for n in set(names))
    used_sids = {int(n) for (_, fmt, _), names in zip(items, found) if fmt in IDS for n in names}
    report = {'on_duplicate': on_duplicate, 'duplicates': sorted(f'{f}:{n}' for (f, n), c in total.items() if c > 1),
              'renamed': [], 'skipped': [], 'unresolved': []}
    out, seen, next_sid = [], set(), FIRST_FREE_SID

    for (rule, fmt, text), names in zip(items, found):
        dup = sorted({n for n in names if total[(fmt, n)] > 1})
        entry = {'uuid': rule.uuid, 'title': rule.title, 'names': dup}
        if on_duplicate == 'skip':
            keys = {(fmt, n) for n in names}
            if keys & seen:
                report['skipped'].append(entry)
                continue
            seen |= keys
        elif on_duplicate == 'rename' and dup:
            if fmt in YARA_LIKE:
                text = _rename_yara(text, dup, rule.uuid.replace('-', ''))
            elif fmt in IDS:
                sids = {}

                def new_sid(m):
                    nonlocal next_sid
                    if m.group(1) not in dup:
                        return m.group()
                    while next_sid in used_sids:
                        next_sid += 1
                    used_sids.add(next_sid)
                    sids[m.group(1)] = next_sid
                    return f'sid:{next_sid};'
                text = '\n'.join(l if l.lstrip().startswith('#') else _SID.sub(new_sid, l) for l in text.split('\n'))
                entry['new_sids'] = sids
            elif fmt in NAME_KEY:
                text = _key_line(fmt).sub(lambda m: f'{m[1]}{m[2]}{m[3]}_{rule.uuid}{m[4]}{m[5]}' if m[3] in dup else m[0], text)
            else:
                report['unresolved'].append(entry)
                out.append((rule, text))
                continue
            report['renamed'].append(entry)
        out.append((rule, text))
    return out, report
