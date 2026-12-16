"""What MISP offers and this instance does not have yet — its taxonomies and galaxies in one list, for the v2 page
"Add from MISP" (/tags/admin/list?tab=add). Reads the two submodules on disk; a file is parsed again only when it
changes (the galaxies are tens of megabytes). Importing stays in tags_core."""
import json
from pathlib import Path

from app import db
from app.core.db_class.tag import Tag
from app.features.tags import tags_core

PER_PAGE = 20
_files = {}                    # path -> (mtime, what matters of the file)


def _read(path, keep):
    path = Path(path)
    mtime = path.stat().st_mtime
    known = _files.get(str(path))
    if known and known[0] == mtime:
        return known[1]
    with open(path, encoding='utf-8') as fp:
        kept = keep(json.load(fp))
    _files[str(path)] = (mtime, kept)
    return kept


def _taxonomy(d):
    values = sum(len(v.get('entry') or []) for v in d.get('values') or [])
    return {'key': d.get('namespace'), 'uuid': d.get('uuid'), 'name': d.get('namespace'), 'description': d.get('description') or d.get('expanded') or '',
            'version': d.get('version'), 'count': values or len(d.get('predicates') or [])}


def _galaxy(d):
    return {'key': d.get('type'), 'uuid': d.get('uuid'), 'name': d.get('name') or d.get('type'), 'description': d.get('description') or '',
            'version': d.get('version'), 'icon': d.get('icon')}


def _have(source):
    """Namespaces already imported from a source."""
    return {n for (n,) in db.session.query(Tag.namespace).filter(Tag.source == source, Tag.namespace.isnot(None)).distinct()}


def _all(kind):
    out = []
    if kind == 'taxonomy':
        files = sorted(Path(tags_core.MISP_TAXONOMIES_PATH).glob('*/machinetag.json'))
        have = _have('Taxonomy')
    else:
        files = sorted((Path(tags_core.MISP_GALAXIES_PATH) / 'galaxies').glob('*.json'))
        have = _have('Galaxy')
    for f in files:
        try:
            item = dict(_read(f, _taxonomy if kind == 'taxonomy' else _galaxy))
            if not item['key'] or item['key'] in have:
                continue
            if kind == 'galaxy':
                clusters = Path(tags_core.MISP_GALAXIES_PATH) / 'clusters' / f.name
                item['count'] = _read(clusters, lambda d: len(d.get('values') or [])) if clusters.exists() else 0
        except (OSError, ValueError, AttributeError):
            continue
        out.append({**item, 'kind': kind})
    return out


def available():
    """The submodules are there (an instance installed without them has nothing to offer)."""
    return Path(tags_core.MISP_TAXONOMIES_PATH, 'MANIFEST.json').exists() or (Path(tags_core.MISP_GALAXIES_PATH) / 'galaxies').is_dir()


def browse(args):
    items = _all('taxonomy') + _all('galaxy')
    term = (args.get('search') or '').strip().lower()[:100]
    if term:
        items = [i for i in items if term in f"{i['name']} {i['key']} {i['description']}".lower()]
    counts = {k: sum(1 for i in items if i['kind'] == k) for k in ('taxonomy', 'galaxy')}
    if args.get('kind') in counts:
        items = [i for i in items if i['kind'] == args['kind']]
    key, direction = args.get('sort') or 'name', args.get('dir') or 'asc'
    items.sort(key=(lambda i: i['count']) if key == 'count' else (lambda i: (i['name'] or '').lower()), reverse=direction == 'desc')
    page = max(1, int(args.get('page'))) if str(args.get('page') or '').isdigit() else 1
    return {'items': items[(page - 1) * PER_PAGE:page * PER_PAGE], 'total': len(items), 'total_pages': max(1, -(-len(items) // PER_PAGE)),
            'counts': counts, 'available': available()}
