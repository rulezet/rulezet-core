"""media_browse.py — the v2 Media page (/admin/media): folders on the left, files on the right, made for a lot of files.
The folders come with their counts (a walk of the disk, no image opened); the files of a folder come a page at a time,
and only that page is measured, named after its owner, and reduced to thumbnails. Same files, same checks and same
changes as media_core.py. Admins only (media_routes.py).

A source is 'lib:<root>' (site images) or 'up:<category>' (stored files)."""
import os
import time
from io import BytesIO

from app.features.admin.media import media_core as M

PER_PAGE = 48
THUMB = 360
THUMB_FROM = 60 * 1024        # lighter images are sent as they are
SORTS = {'name': lambda f: f['rel'].lower(), 'newest': lambda f: -f['mtime'], 'biggest': lambda f: -f['size']}
_owners_cache = {}            # category -> (when, owners): the labels of the grid; the panel reads them again


def split(source):
    kind, _, key = (source or '').partition(':')
    if kind == 'lib' and key in M.LIBRARY_ROOTS:
        return 'library', key
    if kind == 'up' and key in M.UPLOAD_CATEGORIES:
        return 'uploads', key
    raise ValueError('Unknown source.')


def _clean_folder(folder):
    folder = (folder or '').replace('\\', '/').strip('/')
    if folder and any(p in ('', '.', '..') for p in folder.split('/')):
        raise ValueError('Invalid folder.')
    return folder


def _entries(kind, key):
    """Every file of a source as {rel, name, folder, size, mtime, path, ext} — names and sizes only."""
    if kind == 'library':
        base, over, gone = M.library_dir(key), M.override_dir(key), M._deleted(key)
        found = {}
        for top in (base, over):                 # this instance's copies replace the shipped ones
            for path in M._walk(top):
                rel = os.path.relpath(path, top).replace(os.sep, '/')
                if top == base and rel in gone:
                    continue
                found[rel] = path
    else:
        top = M.upload_dir(key)
        found = {os.path.relpath(p, top).replace(os.sep, '/'): p for p in M._walk(top)} if os.path.isdir(top) else {}
    out = []
    for rel, path in found.items():
        ext = os.path.splitext(rel)[1].lower()
        if kind == 'library' and ext not in M.IMAGE_EXTENSIONS:
            continue
        try:
            st = os.stat(path)
        except OSError:
            continue
        out.append({'rel': rel, 'name': os.path.basename(rel), 'folder': os.path.dirname(rel), 'ext': ext,
                    'size': st.st_size, 'mtime': int(st.st_mtime), 'path': path})
    return out


def _workspace_names(folders):
    from app.core.db_class.workspace import Workspace
    tops = {f.split('/')[0] for f in folders if f}
    return {w.uuid: w.name for w in Workspace.query.filter(Workspace.uuid.in_(tops)).all()} if tops else {}


def sources():
    """The left column: each source with its files, its weight and its folders (files of their sub-folders included)."""
    out = []
    for kind, keys in (('library', M.LIBRARY_ROOTS), ('uploads', M.UPLOAD_CATEGORIES)):
        for key in keys:
            files = _entries(kind, key)
            counts = {}
            for f in files:
                parts = f['folder'].split('/') if f['folder'] else []
                for i in range(len(parts)):
                    path = '/'.join(parts[:i + 1])
                    counts[path] = counts.get(path, 0) + 1
            names = _workspace_names(counts) if key == 'workspace' and kind == 'uploads' else {}
            meta = M.LIBRARY_ROOTS[key] if kind == 'library' else M.UPLOAD_CATEGORIES[key]
            out.append({'key': f'{"lib" if kind == "library" else "up"}:{key}', 'kind': kind, 'label': meta[0],
                        'icon': 'fa-image' if kind == 'library' else meta[1],
                        'where': f'/static/{key}/' if kind == 'library' else '/'.join(meta[2]) + '/',
                        'count': len(files), 'size': sum(f['size'] for f in files),
                        'deleted': len(M._deleted(key)) if kind == 'library' else 0,
                        'folders': [{'path': p, 'name': names.get(p) or p.split('/')[-1], 'depth': p.count('/'), 'count': n}
                                    for p, n in sorted(counts.items())]})
    return out


def _owners(category, fresh=False):
    at, owners = _owners_cache.get(category, (0, None))
    if fresh or owners is None or time.time() - at > 30:
        owners = M._owners(category)
        _owners_cache[category] = (time.time(), owners)
    return owners


def _url(kind, key, f):
    prefix = M.LIBRARY_ROOTS[key][2] if kind == 'library' else M.UPLOAD_CATEGORIES[key][3]
    return f'{prefix}/{f["rel"]}?v={f["mtime"]}' if prefix else f'/admin/media/file/{key}/{f["rel"]}?v={f["mtime"]}'


def _used(key, rel):
    refs = M.library_references(key, rel)
    return {'refs': refs, 'ref_count': len(refs['code']) + len(refs['posts'])}


def _card(kind, key, f, measure=True):
    from urllib.parse import quote
    info = {k: f[k] for k in ('rel', 'name', 'folder', 'ext', 'size', 'mtime')}
    info.update(is_image=f['ext'] in M.IMAGE_EXTENSIONS, url=_url(kind, key, f), width=None, height=None)
    raster = info['is_image'] and f['ext'] not in ('.svg', '.ico')
    if raster and measure:
        try:
            from PIL import Image
            with Image.open(f['path']) as im:
                info['width'], info['height'] = im.size
        except Exception:
            pass
    info['thumb'] = info['url']
    if raster and f['ext'] != '.gif' and f['size'] > THUMB_FROM:
        info['thumb'] = f'/admin/media/thumb/{"lib" if kind == "library" else "up"}:{key}/{quote(f["rel"])}?v={f["mtime"]}'
    if kind == 'library':
        info['status'] = M._status(key, f['rel'])
    return info


def browse(source, folder='', search='', only='', sort='name', page=1):
    """One page of the files of a folder, its sub-folders included."""
    kind, key = split(source)
    folder = _clean_folder(folder)
    files = _entries(kind, key)
    if folder:
        files = [f for f in files if f['folder'] == folder or f['folder'].startswith(folder + '/')]
    owners = _owners(key) if kind == 'uploads' else {}
    term = (search or '').strip().lower()[:100]
    if term:
        files = [f for f in files if term in f['rel'].lower() or term in (owners.get(f['rel'], {}).get('label') or '').lower()]
    if only == 'unused':
        files = [f for f in files if (f['rel'] not in owners if kind == 'uploads' else not _used(key, f['rel'])['ref_count'])]
    elif only == 'changed' and kind == 'library':
        files = [f for f in files if M._status(key, f['rel'])]
    files.sort(key=SORTS.get(sort, SORTS['name']))
    total, page = len(files), max(1, page)
    cards = [_card(kind, key, f) for f in files[(page - 1) * PER_PAGE:page * PER_PAGE]]
    if kind == 'uploads':
        for c in cards:
            c['owner'] = owners.get(c['rel'])
    return {'items': cards, 'total': total, 'total_pages': max(1, -(-total // PER_PAGE)), 'size': sum(f['size'] for f in files)}


def usage(source, rels):
    """{rel: number of places using it} for site images — asked after the page is shown (it reads the code)."""
    kind, key = split(source)
    if kind != 'library':
        return {}
    return {rel: _used(key, M._check_rel(key, rel))['ref_count'] for rel in rels[:PER_PAGE]}


def detail(source, rel):
    """Everything about one file, read now: its owner, or where the site uses it."""
    kind, key = split(source)
    path = M.resolve_library(key, rel) if kind == 'library' else M.safe_path(M.upload_dir(key), rel)
    if not path:
        raise ValueError('File not found.')
    rel = rel.replace('\\', '/').strip('/')
    st = os.stat(path)
    info = _card(kind, key, {'rel': rel, 'name': os.path.basename(rel), 'folder': os.path.dirname(rel),
                             'ext': os.path.splitext(rel)[1].lower(), 'size': st.st_size, 'mtime': int(st.st_mtime), 'path': path})
    info['source'] = source
    if kind == 'library':
        info.update(_used(key, rel))
    else:
        info['owner'] = _owners(key, fresh=True).get(rel)
    return info


def thumbnail(source, rel):
    """A small WebP of an image."""
    from PIL import Image, ImageOps
    kind, key = split(source)
    path = M.resolve_library(key, rel) if kind == 'library' else M.safe_path(M.upload_dir(key), rel)
    if not path or os.path.splitext(path)[1].lower() not in M.IMAGE_EXTENSIONS - {'.svg', '.ico'}:
        raise ValueError('Not an image.')
    with Image.open(path) as im:
        im.draft('RGB', (THUMB * 2, THUMB * 2))
        im = ImageOps.exif_transpose(im)
        im.thumbnail((THUMB * 2, THUMB))
        if im.mode not in ('RGB', 'RGBA'):
            im = im.convert('RGBA' if 'transparency' in im.info or im.mode in ('LA', 'PA') else 'RGB')
        out = BytesIO()
        im.save(out, 'WEBP', quality=80)
    out.seek(0)
    return out
