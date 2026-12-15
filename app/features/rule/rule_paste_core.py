"""Several rules pasted at once on the create page: cut the text into rules (of one or several formats),
say what is right or wrong with each (rule_analyze_core.analyze), create the good ones.

The text of a rule is kept as it was pasted (the formats' own extract_rules_from_file drop the comments,
rewrite the YAML or lose the broken rules: fine for a repository, not for what someone has just typed).

Not cut: Zeek, NSE and KQL — nothing marks where a script or a query ends, the text is one rule.
"""
import re

from app import db
from app.core.utils.app_settings import get_setting
from app.features.rule.rule_analyze_core import analyze, detect, known_formats

# what the start of a block looks like → the formats it can be (the content then decides)
KINDS = {
    'yara': ('yara', 'nova'),
    'snort': ('suricata', 'sagan'),
    'secrule': ('crs',),
    'xml': ('wazuh',),
    'toml': ('elastic',),
    'yaml': ('sigma', 'splunk', 'atr', 'plum', 'kunai'),
}
_YARA = re.compile(r'\s*(?:(?:private|global)\s+)*rule\s+[A-Za-z_]\w*\s*(?::[^{]*)?(?:\{|$)')
_YARA_IMPORT = re.compile(r'\s*(?:import|include)\s+"([^"]+)"\s*$')
_SNORT = re.compile(r'\s*(?:alert|drop|reject|pass|rejectsrc|rejectdst|rejectboth|log)\s+\w[\w.-]*\s+\S.*\(', re.I)
_SECRULE = re.compile(r'\s*Sec(?:Rule|Action)\b')
_XML = re.compile(r'\s*(?:<\?xml|<group\b|<rule\b)')
_TOML = re.compile(r'\[(metadata|rule)\]\s*$')
_YAML_KEY = re.compile(r'([A-Za-z_][\w.-]*)\s*:(?:\s|$)')
_FENCE = re.compile(r'\s*```')


def _yara_end(text, pos):
    """Position after the closing brace of the YARA rule starting at pos; None when it never closes.
    Strings, regular expressions and comments may hold braces."""
    depth, i, n, before = 0, pos, len(text), ''
    while i < n:
        c = text[i]
        if text.startswith('//', i) and before != '=':
            i = text.find('\n', i)
            if i < 0:
                return None
            continue
        if text.startswith('/*', i):
            i = text.find('*/', i)
            if i < 0:
                return None
            i += 2
            continue
        if c == '"' or (c == '/' and before in ('=', 's', '(')):      # $a = /…/, matches /…/, func(/…/)
            j = i + 1
            while j < n and text[j] != c and text[j] != '\n':
                j += 2 if text[j] == '\\' else 1
            i = j + 1
            before = c
            continue
        if c == '{':
            depth += 1
        elif c == '}':
            depth -= 1
            if depth == 0:
                return i + 1
        if not c.isspace():
            before = c
        i += 1
    return None


def _kind(line):
    if _YARA.match(line):
        return 'yara'
    if _SNORT.match(line):
        return 'snort'
    if _SECRULE.match(line):
        return 'secrule'
    if _XML.match(line):
        return 'xml'
    if _TOML.match(line):
        return 'toml'
    if line.rstrip() == '---' or _YAML_KEY.match(line):
        return 'yaml'
    return None


def split_rules(text):
    """[(kind or None, rule text)] in the order of the text. None = a part that looks like no rule."""
    lines = text.replace('\r\n', '\n').replace('\r', '\n').split('\n')
    out, imports, pending, i = [], [], [], 0          # pending: comments just above a rule, kept with it

    def starts_other(line, own):
        if own in ('yaml', 'toml') and line[:1].isspace():
            return False                              # indented: the text of that rule
        k = _kind(line)
        return k is not None and k != own and (k != 'yaml' or own == 'toml')

    while i < len(lines):
        line = lines[i]
        s = line.strip()
        if not s or _FENCE.match(line):
            if not s and pending and pending[-1] == '' or _FENCE.match(line):
                pending = []
            elif pending:
                pending.append('')
            i += 1
            continue
        if s.startswith('/*'):
            j = i
            while j < len(lines) and '*/' not in lines[j]:
                j += 1
            pending += lines[i:j + 1]
            i = j + 1
            continue
        if s.startswith('//') or s.startswith('#'):
            pending.append(line)
            i += 1
            continue
        m = _YARA_IMPORT.match(line)
        if m:
            imports.append((m.group(1), s))
            i += 1
            continue
        kind, start = _kind(line), i
        head = [p for p in pending if p] if pending else []
        pending = []

        if kind == 'yara':
            rest = '\n'.join(lines[i:])
            end = _yara_end(rest, 0)
            if end is None:                           # never closed: up to the next rule
                i += 1
                while i < len(lines) and not _YARA.match(lines[i]) and not starts_other(lines[i], 'yara'):
                    i += 1
                body = '\n'.join(lines[start:i])
            else:
                body = rest[:end]
                used = body.count('\n')
                left = rest[end:].split('\n', 1)[0]   # "} rule b {" on one line
                i += used
                if left.strip() and not left.strip().startswith(('//', '/*')):
                    lines[i] = left
                else:
                    i += 1
            needs = [imp for name, imp in imports if re.search(rf'\b{re.escape(name)}\s*\.', body)]
            out.append((kind, '\n'.join(needs + ([''] if needs else []) + [h for h in head if not h.strip().startswith('#')] + [body]).strip()))
            continue

        if kind == 'snort':
            i += 1
            while lines[i - 1].rstrip().endswith('\\') and i < len(lines):
                i += 1
            out.append((kind, '\n'.join(lines[start:i]).strip()))
            continue

        if kind == 'secrule':
            while True:                               # a chained rule goes on with the next SecRule
                first = i
                i += 1
                while lines[i - 1].rstrip().endswith('\\') and i < len(lines):
                    i += 1
                chained = re.search(r'["\s,]chain\b', '\n'.join(lines[first:i]))
                j = i
                while j < len(lines) and not lines[j].strip():
                    j += 1
                if not (chained and j < len(lines) and _SECRULE.match(lines[j])):
                    break
                i = j
            out.append((kind, '\n'.join(lines[start:i]).strip()))
            continue

        if kind == 'xml':
            rest = '\n'.join(lines[i:])
            close = re.search(r'</group>' if not re.match(r'\s*<rule\b', line) else r'</rule>', rest)
            end = close.end() if close else len(rest)
            block = rest[:end]
            rules = re.findall(r'<rule\b.*?</rule>', block, re.S)
            out += [(kind, r.strip()) for r in rules] or [(kind, block.strip())]
            i += block.count('\n') + 1
            continue

        if kind == 'toml':
            seen, quote = set(), None
            while i < len(lines):
                t = lines[i]
                if quote is None:
                    m = _TOML.match(t)
                    if m and (m.group(1) in seen or (m.group(1) == 'metadata' and seen)):
                        break
                    if m:
                        seen.add(m.group(1))
                    elif i > start and (starts_other(t, 'toml') or t.rstrip() == '---'):
                        break
                for q in ('"""', "'''"):              # a long string can hold anything, even a rule
                    if t.count(q) % 2 and quote in (None, q):
                        quote = None if quote == q else q
                i += 1
            out.append((kind, '\n'.join(head + lines[start:i]).strip()))
            continue

        if kind == 'yaml':
            first_key, keys, opening = None, set(), None      # opening: last key written after an empty line
            if s == '---':
                i += 1
                start = i
            while i < len(lines):
                t = lines[i]
                if t.rstrip() in ('---', '...') or t.startswith('```') or (i > start and starts_other(t, 'yaml')):
                    break
                m = _YAML_KEY.match(t)
                if m:
                    key, spaced = m.group(1), i > start and not lines[i - 1].strip()
                    if first_key is None:
                        first_key = key
                    elif key == first_key:            # "title:" again without a "---": the next rule
                        break
                    elif key in keys and (spaced or opening):
                        i = i if spaced else opening  # another format's rule, its first key is not the same
                        break
                    if spaced:
                        opening = i
                    keys.add(key)
                i += 1
            if i < len(lines) and lines[i].rstrip() == '...':
                i += 1
            body = '\n'.join(head + lines[start:i]).strip()
            if body:
                out.append((kind, body))
            continue

        # ModSecurity directives between two rules (SecMarker…): not rules, not an error either
        if re.match(r'Sec[A-Z]\w+', s):
            i += 1
            while lines[i - 1].rstrip().endswith('\\') and i < len(lines):
                i += 1
            continue
        # nothing known: up to the next thing that looks like a rule
        i += 1
        while i < len(lines) and lines[i].strip() and not starts_other(lines[i], None):
            i += 1
        out.append((None, '\n'.join(head + lines[start:i]).strip()))
    return out


def max_rules():
    return max(2, int((get_setting('rule.format_detection') or {}).get('max_rules') or 50))


def rules_of(content):
    """The rules of a pasted text, [(kind, text)], or [] when it is to be read as one rule."""
    parts = split_rules(content)
    known = [p for p in parts if p[0]]
    if len(known) < 2:
        return []
    if any(k == 'yaml' and re.search(r'(?m)^action\s*:', t) for k, t in known):
        return []                                     # a Sigma collection only makes sense whole
    # a script or a query that merely holds lines looking like rules
    if parts[0][0] is None:
        shapes = (get_setting('rule.format_detection') or {}).get('shapes') or {}
        if any(shapes.get(f) and re.match(shapes[f], parts[0][1], re.I) for f in ('zeek', 'nse')):
            return []
    return parts


def _format_of(kind, text, formats):
    names = [n for n in KINDS.get(kind, ()) if n in formats]
    if not names:
        return None
    if len(names) == 1:
        return names[0]
    for n in names:                                   # the formats' own recognition, as an import does
        if hasattr(formats[n], 'detect') and formats[n].detect(text):
            return n
    return detect(text, {n: formats[n] for n in names})[0] or names[0]


def _yara_name(text):
    m = re.search(r'\brule\s+([A-Za-z_]\w*)', re.sub(r'/\*.*?\*/|//[^\n]*', '', text, flags=re.S))
    return m.group(1) if m else None


# ── Rules that use each other ────────────────────────────────────────────────
# provides() = what a rule can be named by, needs() = what it names. One is linked to the other when they meet.
#   YARA      a rule named in the condition            (required: it does not compile without it)
#   Kunai     matches: rule(<name>)                    Wazuh  <if_sid> / <if_matched_sid>
#   Sigma     correlation / filter: rules: [id or name]
#   Suricata  flowbits / xbits / hostbits: isset,<bit> that another rule sets     (Sagan too)
_BITS = re.compile(r'\b(flowbits|xbits|hostbits)\s*:\s*(set|toggle|isset)\s*,\s*([^;,]+)', re.I)


def _yaml_doc(content):
    import yaml
    try:
        doc = yaml.safe_load(content)
    except Exception:
        return {}
    return doc if isinstance(doc, dict) else {}


def provides(fmt, content, metadata=None) -> set:
    if fmt == 'yara':
        name = _yara_name(content)
        return {name} if name else set()
    if fmt in ('suricata', 'sagan'):
        return {f'{b.lower()}:{n.strip()}' for b, what, n in _BITS.findall(content) if what.lower() != 'isset'}
    if fmt == 'sigma':
        doc = _yaml_doc(content)
        return {str(doc[k]).strip() for k in ('id', 'name') if doc.get(k)}
    if fmt in ('kunai', 'wazuh'):
        ident = (metadata or {}).get('original_uuid')
        return {str(ident)} if ident else set()
    return set()


def needs(fmt, content, formats=None) -> list:
    """[(name, relation type)]"""
    out = []
    if fmt == 'yara':
        condition = re.split(r'\bcondition\s*:', re.sub(r'/\*.*?\*/|//[^\n]*', '', content, flags=re.S))[-1]
        condition = re.sub(r'"(?:\\.|[^"\\])*"', '', condition)
        out = [(n, 'yara_condition_ref') for n in re.findall(r'(?<![\w$#@!.])([A-Za-z_]\w*)\b(?!\s*[.(])', condition)]
    elif fmt in ('suricata', 'sagan'):
        out = [(f'{b.lower()}:{n.strip()}', b.lower()) for b, what, n in _BITS.findall(content) if what.lower() == 'isset']
    elif fmt == 'sigma':
        doc = _yaml_doc(content)
        for key in ('correlation', 'filter'):
            part = doc.get(key)
            rules = part.get('rules') if isinstance(part, dict) else None
            out += [(str(x).strip(), f'sigma_{key}') for x in (rules if isinstance(rules, list) else [rules]) if isinstance(x, (str, int))]
    elif fmt in ('kunai', 'wazuh'):
        for rel in (formats or known_formats())[fmt].extract_relations(content, {}) or []:
            if rel.get('kind') == 'target_ref':
                out += [(n.strip(), rel['relation_type']) for n in re.split(r'[,\s]+', str(rel['target_identifier'])) if n.strip()]
    return list(dict.fromkeys(out))


def in_rulezet(fmt, name):
    """The rule of Rulezet a pasted rule names: only where a name means one rule everywhere (a Wazuh id or a
    Suricata bit does not; YARA's are found by its validator)."""
    if fmt not in ('kunai', 'sigma'):
        return None
    from app.core.db_class.rule import Rule
    from app.features.rule.rule_core import _active
    hit = _active().filter(Rule.format == fmt, Rule.original_uuid == name).order_by(Rule.id).first()
    if hit is None and fmt == 'sigma':                # by its "name:", as the Sigma validator looks for it
        for rule in _active().filter(Rule.format == fmt, Rule.to_string.contains(f'name: {name}', autoescape=True)).limit(20):
            if name in provides('sigma', rule.to_string or ''):
                return rule
    return hit


def _link(items, formats):
    """Fills item['uses'] = [{name, index | rule | missing, required}] and returns the order of creation: a rule
    after those it uses."""
    owners = {}
    for it in items:
        for name in provides(it['format'], it['content'], it['metadata']):
            owners.setdefault((it['format'], name), []).append(it['index'])
    for it in items:
        it['uses'], done = [], set()
        for name, relation in needs(it['format'], it['content'], formats):
            required = it['format'] == 'yara' or relation == 'sigma_correlation'    # refused without it
            found = [i for i in owners.get((it['format'], name), []) if i != it['index'] and i not in done]
            label = name.split(':', 1)[-1] if it['format'] in ('suricata', 'sagan') else name
            for i in found:
                done.add(i)
                it['uses'].append({'name': label, 'index': i, 'required': required})
            if found or (it['format'], name) in owners:
                continue
            rule = in_rulezet(it['format'], name)
            if rule:
                it['uses'].append({'name': label, 'rule': {'id': rule.id, 'title': rule.title}, 'required': False})
            elif it['format'] in ('kunai', 'sigma'):
                it['uses'].append({'name': label, 'missing': True, 'required': False})
        for dep in it.pop('dependencies', None) or []:            # YARA: rules of Rulezet its validator found
            if not any(u['name'] == dep['title'] for u in it['uses']):
                it['uses'].append({'name': dep['title'], 'rule': dep, 'required': True})
    order, seen = [], set()

    def visit(i):
        if i in seen:
            return
        seen.add(i)
        for u in items[i]['uses']:
            if 'index' in u:
                visit(u['index'])
        order.append(i)
    for it in items:
        visit(it['index'])
    return order


def link_created(rule, wanted_ids, user):
    """Links of a rule just created to the rules of the same paste it uses (ids sent by the page, checked again
    here: the two texts must really name each other) and to the ones Rulezet already had.
    YARA: nothing to do, add_rule_core does it."""
    from app.core.db_class.rule import Rule
    from app.features.rule.rule_core import _active
    from app.features.rule_relation.rule_relation_core import add_relation
    fmt = (rule.format or '').lower()
    if fmt == 'yara':
        return 0
    wanted = needs(fmt, rule.to_string or '')
    ids = [i for i in wanted_ids if isinstance(i, int)][:max_rules()] if isinstance(wanted_ids, list) else []
    targets = _active().filter(Rule.id.in_(ids), Rule.user_id == user.id, Rule.format == rule.format).all() if ids and wanted else []
    count = 0
    for name, relation in wanted:
        hits = [t for t in targets if name in provides(fmt, t.to_string or '', {'original_uuid': t.original_uuid})]
        if not hits:
            known = in_rulezet(fmt, name)
            hits = [known] if known is not None else []
        for target in hits:
            if target.id != rule.id:
                count += add_relation(rule.id, target.id, relation, note=name, user_id=None, source='auto')[1] == 'created'
    return count


def link_imported(ids, uploaded=True):
    """Same links for the rules an import has just created. A repository (uploaded=False) is only read for the
    Sigma correlations: the rest is linked while importing, or at its next synchronisation."""
    from app.core.db_class.rule import Rule
    from app.features.rule_relation.rule_relation_core import add_relation
    rules = [r for k in range(0, len(ids), 500) for r in Rule.query.filter(Rule.id.in_(ids[k:k + 500])).all()]
    wanted = []
    for r in rules:
        fmt, text = (r.format or '').lower(), r.to_string or ''
        if fmt == 'sigma' and not re.search(r'(?m)^(correlation|filter)\s*:', text):
            continue
        wanted += [(r, fmt, name, relation) for name, relation in needs(fmt, text)]
    if not wanted:
        return 0
    owners = {}
    if uploaded:
        for r in rules:
            fmt = (r.format or '').lower()
            for name in provides(fmt, r.to_string or '', {'original_uuid': r.original_uuid}):
                owners.setdefault((fmt, name), []).append(r.id)
    count = 0
    for r, fmt, name, relation in wanted:
        targets = [i for i in owners.get((fmt, name), []) if i != r.id][:20]     # a bit set by a hundred rules
        if not targets:
            known = in_rulezet(fmt, name)
            targets = [known.id] if known is not None and known.id != r.id else []
        for target in targets:
            count += add_relation(r.id, target, relation, note=name, user_id=None, source='auto')[1] == 'created'
    return count


def _check_with_the_paste(item, items, formats):
    """A YARA rule or a Sigma correlation refused alone: fine with the rules of the paste it uses? Else the
    reason in plain words."""
    import yara
    sources, seen, broken = [], set(), []

    def add(it):
        for u in it['uses']:
            if 'index' not in u or u['index'] in seen:
                continue
            seen.add(u['index'])
            dep = items[u['index']]
            add(dep)
            sources.append(dep['content'])
            if not dep['valid'] and not any('index' in x for x in dep['uses']):
                broken.append(dep['name'] or (dep['metadata'] or {}).get('title') or 'another rule')
    add(item)
    if broken:
        item['errors'] = [f'It uses {", ".join(broken)}, which has an error.']
        return
    if item['format'] == 'sigma':
        result = formats['sigma'].validate(item['content'], context=sources)
        item['valid'], item['errors'] = bool(result.ok), [] if result.ok else [str(e) for e in result.errors][:5]
        return
    try:
        yara.compile(source='\n\n'.join(sources + [item['content']]), includes=False)
        item['valid'], item['errors'] = True, []
    except Exception:
        pass


def analyze_paste(content, user):
    """None for a single rule, else {rules: [...], order: [...], total, limit, ignored}: one analyze() per rule."""
    parts = rules_of(content)
    if not parts:
        return None
    ignored = [t for k, t in parts if k is None]      # words around the rules
    parts = [p for p in parts if p[0]]
    limit, total = max_rules(), len(parts)
    formats = known_formats()
    items, texts = [], {}
    for index, (kind, text) in enumerate(parts[:limit]):
        fmt = _format_of(kind, text, formats)
        item = {'index': index, 'content': text, 'format': fmt, 'name': _yara_name(text) if fmt == 'yara' else None}
        same = texts.setdefault(re.sub(r'\s+', ' ', text), index)
        item['same_as'] = same if same != index else None
        if fmt:
            a = analyze(text, fmt, user)
            item.update(valid=a['valid'], errors=a['errors'][:5], metadata=a['metadata'], existing=a['existing'], same_title=a['same_title'], dependencies=a.get('dependencies'))
        else:
            item.update(valid=False, errors=['Rulezet does not recognise a rule here.'], metadata={}, existing=None, same_title=[])
        items.append(item)
    order = _link(items, formats)
    for i in order:                                   # those used by others first
        if items[i]['format'] in ('yara', 'sigma') and not items[i]['valid'] and any('index' in u for u in items[i]['uses']):
            _check_with_the_paste(items[i], items, formats)
    return {'rules': items, 'order': order, 'total': total, 'limit': limit, 'ignored': ignored[:20]}


def create_pasted(entry, user):
    """Create one rule of the paste, as the create form does (same checks, default tags, history):
    {status: created | exists | trash | error, id?, title, message?}. entry['uses']: ids of the rules of the paste,
    already created, that this one uses (link_created). Everything is read again here:
    of what the page sends only the text, the format, the title and the license count."""
    from app.features.rule.rule_format.main_format import verify_syntax_rule_by_format
    from app.features.rule.rule_portable import create_rule_from_portable

    def text(key, limit):
        v = entry.get(key)
        return v.strip()[:limit] if isinstance(v, str) else ''
    content, fmt = text('content', 500_000), text('format', 50).lower()
    if not content or fmt not in known_formats():
        return {'status': 'error', 'title': text('title', 200), 'message': 'This rule could not be read.'}
    a = analyze(content, fmt, user)
    md = a['metadata'] or {}
    title, license_ = text('title', 500) or md.get('title') or '', text('license', 200) or md.get('license') or ''
    if not title or not license_:
        return {'status': 'error', 'title': title, 'message': 'It needs a title.' if not title else 'It needs a license.'}
    rule_dict = {
        'title': title, 'format': fmt, 'license': license_, 'to_string': content,
        'description': md.get('description') or '', 'version': md.get('version') or '', 'source': md.get('source') or '',
        'original_uuid': md.get('original_uuid') or '', 'cve_id': md.get('cves') or [],
        'attacks': [t['technique_id'] for t in md.get('attacks') or []], 'tag_names': [],
    }
    valid, error = verify_syntax_rule_by_format(dict(rule_dict))
    if not valid:
        return {'status': 'error', 'title': title, 'message': str(error or 'The validator refuses it.')[:500]}
    rule, message = create_rule_from_portable(rule_dict, user)
    if rule:
        try:
            links = link_created(rule, entry.get('uses'), user)
        except Exception:
            db.session.rollback()                     # never lose a rule over a link
            links = 0
        return {'status': 'created', 'id': rule.id, 'title': rule.title, 'format': rule.format, 'links': links}
    message = str(message or 'It could not be created.')
    kind, _, rest = message.partition(':')
    if kind in ('DUPLICATE', 'UUID_DUPLICATE', 'TRASH_CONFLICT'):
        bits = rest.split(':', 2)
        trash = kind == 'TRASH_CONFLICT'
        return {'status': 'trash' if trash else 'exists', 'id': int(bits[1]) if len(bits) > 1 and bits[1].isdigit() and not trash else None,
                'title': title, 'message': 'The same rule is in the trash.' if trash else 'Already in Rulezet.'}
    return {'status': 'error', 'title': title, 'message': message[:500]}


def keep_invalid(entry, user):
    """A rule with an error put aside in Invalid rules, to be corrected later: {status: kept | error, message}.
    Checked again: a valid rule has nothing to do there."""
    from app.features.rule.rules_core.bad_rule_core import save_invalid_rule
    content, fmt = entry.get('content'), entry.get('format')
    formats = known_formats()
    if not isinstance(content, str) or not content.strip() or not isinstance(fmt, str) or fmt.lower() not in formats:
        return {'status': 'error', 'message': 'This rule could not be read.'}
    content, fmt = content.strip()[:500_000], fmt.lower()
    result = formats[fmt].validate(content)
    if result.ok:
        return {'status': 'error', 'message': 'This rule is valid: add it instead.'}
    title = entry.get('title') if isinstance(entry.get('title'), str) else ''
    title = (title.strip() or _yara_name(content) or f'{fmt} rule')[:200]
    name = f"{user.first_name or ''} {user.last_name or ''}".strip()
    save_invalid_rule({'title': title, 'source': name or 'Pasted', 'license': None, 'github_path': None},
                      content, formats[fmt].format, result.errors, user)
    return {'status': 'kept', 'title': title}
