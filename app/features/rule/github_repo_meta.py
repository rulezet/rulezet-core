"""Details of a Git source read from its host — description, owner's picture, stars, forks, topics,
language, default branch, last push — stored on GithubRepo for the Git sources list.

Any host: GitHub (and GitHub Enterprise), GitLab, Gitea / Forgejo and Bitbucket through their API
(git_provider.api_get + _normalize_metadata, the same layer the import uses, with the tokens of
Manage Git → Git tokens & hosts); a plain git host has no API: only what the URL tells.

The owner's picture is downloaded once and stored in static/uploads/git_avatars/<repo uuid>.png
(re-encoded to a 128px PNG by Pillow): visitors never load an image from the git host.

Run by the 'git_repo_metadata' job (job_handlers.py): button on the Git sources list, after an
import, Workflows task 'repo_meta'. Stops as soon as a host's rate limit is reached.
"""
import datetime
import io
import ipaddress
import os
import socket
from urllib.parse import urlparse

import requests

from app import db
from app.core.db_class.git import GithubRepo
from app.features.rule.rule_format.utils_format import git_provider

AVATAR_DIR = os.path.join(os.path.dirname(__file__), '..', '..', 'static', 'uploads', 'git_avatars')
AVATAR_SIZE = 128
AVATAR_MAX_BYTES = 2 * 1024 * 1024


def _now():
    return datetime.datetime.now(tz=datetime.timezone.utc)


def _parse_date(value):
    if not value:
        return None
    try:
        return datetime.datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return None


def _public_http_url(url):
    """True for an http(s) URL whose host resolves to public addresses only — the picture URL comes
    from the host's API (a self-hosted Gitea could send anything): never fetch an internal address."""
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname:
            return False
        for info in socket.getaddrinfo(parsed.hostname, None):
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
        return True
    except (ValueError, OSError):
        return False


def _store_avatar(repo, avatar_url):
    """Download the owner's picture, re-encode it as a square 128px PNG, store it. Returns the file
    name, or the current one when the download fails (a failed refresh never removes a picture)."""
    if not avatar_url or not _public_http_url(avatar_url):
        return repo.avatar_file
    try:
        from PIL import Image
        resp = requests.get(avatar_url, timeout=8, stream=True)
        if resp.status_code != 200 or not resp.headers.get('Content-Type', '').startswith('image/'):
            return repo.avatar_file
        data = resp.raw.read(AVATAR_MAX_BYTES + 1, decode_content=True)
        if len(data) > AVATAR_MAX_BYTES:
            return repo.avatar_file
        img = Image.open(io.BytesIO(data))
        img = img.convert('RGBA')
        img.thumbnail((AVATAR_SIZE, AVATAR_SIZE))
        os.makedirs(AVATAR_DIR, exist_ok=True)
        name = f'{repo.uuid}.png'
        img.save(os.path.join(AVATAR_DIR, name), 'PNG', optimize=True)
        return name
    except Exception:
        return repo.avatar_file


def refresh_repo(repo):
    """Read one repository's details from its host and store them. Returns
    {'ok': bool, 'rate_limited': bool, 'reset_at': iso|None, 'error': str|None}."""
    url = repo.url
    kind = git_provider.detect_provider(url)
    out = {'ok': False, 'rate_limited': False, 'reset_at': None, 'error': None}
    if kind == 'generic':
        meta = git_provider.fallback_metadata(url)
    else:
        resp = git_provider.api_get(url)
        if resp is None or resp.status_code != 200:
            if resp is not None and resp.status_code in (403, 429) and resp.headers.get('X-RateLimit-Remaining') == '0':
                reset = resp.headers.get('X-RateLimit-Reset')
                out['rate_limited'] = True
                out['reset_at'] = (datetime.datetime.fromtimestamp(int(reset), tz=datetime.timezone.utc).isoformat()
                                   if reset and reset.isdigit() else None)
            out['error'] = git_provider.api_error_message(url, resp)
            if not out['rate_limited']:
                repo.meta_error = out['error'][:255]
                repo.meta_synced_at = _now()
                # the host says it does not exist / we may not see it (deleted, made private, no token
                # for it): the source turns private — only admins and git managers see it in the lists
                if resp is not None and resp.status_code in (401, 403, 404) and 'private' not in (repo.meta_manual or []):
                    repo.is_private = True
                    out['private'] = True
                db.session.commit()
            return out
        meta = git_provider._normalize_metadata(kind, resp.json())

    fetched = {
        'description': (meta.get('description') or '').strip()[:5000] or None,
        'homepage': (meta.get('homepage') or '')[:500] or None,
        'language': (meta.get('language') or '')[:80] or None,
        'topics': [str(t)[:60] for t in (meta.get('topics') or [])][:30],
        'stars': meta.get('stars') if kind != 'generic' else None,
        'forks': meta.get('forks') if kind != 'generic' else None,
        'default_branch': (meta.get('default_branch') or '')[:255] or None,
        'archived': bool(meta.get('archived')),
        'pushed_at': _parse_date(meta.get('pushed_at')),
    }
    manual = set(repo.meta_manual or [])
    for field, value in fetched.items():
        if field not in manual:  # set by hand by an admin: kept until "back to automatic"
            setattr(repo, field, value)
    if 'private' not in manual:
        repo.is_private = False   # the host shows it again
    if 'avatar' not in manual:
        repo.avatar_file = _store_avatar(repo, meta.get('author_avatar'))
    repo.meta_error = None
    repo.meta_synced_at = _now()
    db.session.commit()
    out['ok'] = True
    return out


def refresh_many(urls=None, only_missing=False, progress_cb=None, log_cb=None):
    """Refresh the given repositories (every one when urls is None; with only_missing, those never
    fetched or whose last fetch failed — so a private / vanished source is checked again). Stops at the first rate limit. Returns {'total', 'done', 'ok', 'failed',
    'rate_limited', 'reset_at'}."""
    query = GithubRepo.query
    if urls:
        query = query.filter(GithubRepo.url.in_(list(urls)))
    if only_missing:
        query = query.filter(db.or_(GithubRepo.meta_synced_at.is_(None), GithubRepo.meta_error.isnot(None)))
    repos = query.order_by(GithubRepo.id).all()
    result = {'total': len(repos), 'done': 0, 'ok': 0, 'failed': 0, 'rate_limited': False, 'reset_at': None}
    for i, repo in enumerate(repos, 1):
        try:
            r = refresh_repo(repo)
        except Exception as e:  # one broken repo never stops the others
            db.session.rollback()
            r = {'ok': False, 'rate_limited': False, 'error': str(e)[:200]}
        if r.get('rate_limited'):
            result['rate_limited'], result['reset_at'] = True, r.get('reset_at')
            break
        result['done'] = i
        result['ok' if r['ok'] else 'failed'] += 1
        if log_cb and not r['ok']:
            log_cb(f"{repo.url} — {r.get('error')}")
        if progress_cb:
            progress_cb(i, len(repos))
    return result



# ── Edited by hand (admins) ──────────────────────────────────────────────────

EDITABLE = ('is_private', 'description', 'homepage', 'language', 'topics', 'default_branch', 'archived', 'stars', 'forks')


def _clean(field, value):
    if field in ('stars', 'forks'):
        try:
            return max(int(value), 0) if value not in (None, '') else None
        except (TypeError, ValueError):
            raise ValueError(f'{field} must be a number')
    if field in ('archived', 'is_private'):
        return bool(value)
    if field == 'topics':
        items = value if isinstance(value, list) else str(value or '').split(',')
        seen = []
        for t in items:
            t = str(t).strip().lower()[:60]
            if t and t not in seen:
                seen.append(t)
        return seen[:30]
    limit = {'description': 5000, 'homepage': 500, 'language': 80, 'default_branch': 255}[field]
    value = str(value or '').strip()[:limit] or None
    if field == 'homepage' and value and not value.startswith(('http://', 'https://')):
        raise ValueError('The website must start with http:// or https://')
    return value


def edit_repo(repo, values: dict, automatic: list = None, avatar_bytes: bytes = None, remove_avatar=False):
    """Admin edit: every field in `values` is stored and marked as set by hand (a fetch keeps it);
    every field in `automatic` goes back to the host's value at the next fetch. Raises ValueError."""
    manual = set(repo.meta_manual or [])
    for field, value in (values or {}).items():
        if field not in EDITABLE:
            continue
        setattr(repo, field, _clean(field, value))
        manual.add('private' if field == 'is_private' else field)
    if avatar_bytes is not None:
        repo.avatar_file = store_avatar_bytes(repo, avatar_bytes)
        manual.add('avatar')
    elif remove_avatar:
        _remove_avatar_file(repo)
        repo.avatar_file = None
        manual.add('avatar')
    for field in (automatic or []):
        manual.discard('private' if field == 'is_private' else field)
    repo.meta_manual = sorted(manual)
    db.session.commit()
    return repo


def store_avatar_bytes(repo, data: bytes):
    """A picture uploaded by an admin: same treatment as a downloaded one (128px PNG)."""
    if not data or len(data) > AVATAR_MAX_BYTES:
        raise ValueError('The picture must be an image of at most 2 MB')
    try:
        from PIL import Image
        img = Image.open(io.BytesIO(data))
        img = img.convert('RGBA')
        img.thumbnail((AVATAR_SIZE, AVATAR_SIZE))
    except Exception:
        raise ValueError('This file is not an image Rulezet can read')
    os.makedirs(AVATAR_DIR, exist_ok=True)
    name = f'{repo.uuid}.png'
    img.save(os.path.join(AVATAR_DIR, name), 'PNG', optimize=True)
    return name


def _remove_avatar_file(repo):
    if repo.avatar_file:
        try:
            os.remove(os.path.join(AVATAR_DIR, os.path.basename(repo.avatar_file)))
        except OSError:
            pass
