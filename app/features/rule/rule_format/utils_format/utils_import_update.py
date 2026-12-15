#---------------------------------------------------------------------------------------For_all_rules_types----------------------------------------------------------------------------------------------------------#

import contextlib
import fcntl
import os
import re
import shutil
import subprocess
import threading
import time
from urllib.parse import urlparse
from flask_login import current_user
import datetime

from urllib.parse import urlparse
from git import Repo
import requests

from app.features.rule.rule_format.utils_format import git_provider
from app.features.rule.rule_format.utils_format.git_provider import get_github_host  # noqa: F401 (re-exported)


def _github_auth_headers() -> dict:
    """Authorization header for GitHub API calls, if GITHUB_TOKEN is configured.
    Unauthenticated calls are capped at 60 req/hour by GitHub and start failing
    under normal admin usage (repeated imports/branch checks/metadata lookups)."""
    token = os.environ.get('GITHUB_TOKEN')
    return {'Authorization': f'Bearer {token}'} if token else {}


def get_github_api_base() -> str:
    """Base URL for GitHub REST API calls, matching get_github_host().

    github.com is served from the separate api.github.com host; a GitHub
    Enterprise Server instance (or compatible offline mirror) serves its API
    from the same host under /api/v3, per GitHub's own documentation."""
    host = get_github_host()
    if host == 'github.com':
        return 'https://api.github.com'
    return f'https://{host}/api/v3'


def get_github_rate_limit_status() -> dict:
    """Current GitHub REST API rate-limit status (the 'core' bucket — the
    one every plain GET /repos/... call in this app draws from). Hitting
    GET /rate_limit does NOT itself consume a request against that quota
    (GitHub explicitly exempts it), so this is safe to call as often as an
    admin page wants to show "how long until the API is usable again"
    without making the situation worse.

    Returns {'limit', 'remaining', 'reset_at' (ISO 8601 UTC),
    'reset_in_seconds', 'authenticated'} — or {'error': str} if the call
    itself fails (e.g. no network)."""
    try:
        resp = requests.get(
            f'{get_github_api_base()}/rate_limit',
            headers=_github_auth_headers(),
            timeout=8,
        )
        if resp.status_code == 401:
            # Distinct from a plain RequestException below — a 401 here
            # means the configured GITHUB_TOKEN itself is invalid/revoked,
            # not that the quota ran out. Worth saying plainly: uncommenting
            # a dead token in .env doesn't revive it on GitHub's side.
            return {'error': 'GITHUB_TOKEN was rejected by GitHub (401) — it is invalid or revoked. Generate a new one at https://github.com/settings/tokens.'}
        resp.raise_for_status()
        core = resp.json().get('resources', {}).get('core', {})
        reset_ts = core.get('reset')
        reset_at = datetime.datetime.fromtimestamp(reset_ts, tz=datetime.timezone.utc) if reset_ts else None
        now = datetime.datetime.now(tz=datetime.timezone.utc)
        return {
            'limit':            core.get('limit'),
            'remaining':        core.get('remaining'),
            'reset_at':         reset_at.isoformat() if reset_at else None,
            'reset_in_seconds': max(0, int((reset_at - now).total_seconds())) if reset_at else None,
            'authenticated':    bool(os.environ.get('GITHUB_TOKEN')),
        }
    except requests.RequestException as e:
        return {'error': str(e)}

def get_repo_name_from_url(repo_url):
    """Extract the full repository path (owner/repo) from its Git URL."""
    parts = repo_url.rstrip('/').split('/')
    if len(parts) < 2:
        return None  # URL invalide
    owner = parts[-2]
    repo = parts[-1]
    if repo.endswith('.git'):
        repo = repo[:-4]
    return f"{owner}/{repo}"
  

RULES_GITHUB_DIR = "app/rule_from_github/Rules_Github"

# ── Clone cache lock ──
# Every import / update holds a SHARED lock on this file for as long as it
# uses the clones; clearing the cache needs the EXCLUSIVE lock, so it is
# refused while anything is reading a clone, and an import started during a
# clear waits for it to finish. flock() works across the gunicorn workers and
# the job worker, and the OS drops the lock if a process dies.
_CACHE_LOCK_FILE = os.path.join(os.path.dirname(RULES_GITHUB_DIR), '.clone_cache.lock')
CLONE_LEASE_SECONDS = 300          # from the clone until the import / update session takes over
MAX_CACHE_HOLD_SECONDS = 6 * 3600  # a session that never finishes can't block the clear forever


def _open_cache_lock(mode):
    os.makedirs(os.path.dirname(_CACHE_LOCK_FILE), exist_ok=True)
    handle = open(_CACHE_LOCK_FILE, 'a')
    try:
        fcntl.flock(handle, mode)
    except BaseException:
        handle.close()
        raise
    return handle


def _release_cache_lock(handle):
    try:
        fcntl.flock(handle, fcntl.LOCK_UN)
    finally:
        handle.close()


@contextlib.contextmanager
def repo_cache_in_use():
    """Hold the clone cache for the duration of the block."""
    handle = _open_cache_lock(fcntl.LOCK_SH)
    try:
        yield
    finally:
        _release_cache_lock(handle)


def hold_repo_cache(done=None, max_seconds=MAX_CACHE_HOLD_SECONDS, threads=None):
    """Hold the clone cache from now until done() returns True (checked every
    2 s) or max_seconds have passed — for imports / updates whose threads
    outlive the call that started them.

    threads: the list the session adds its working threads to. The hold also
    ends once every thread in it has stopped (a worker that crashed never
    calls done), or when nothing was added within CLONE_LEASE_SECONDS (a
    session created but never started) — else the cache stayed "in use" for
    hours with nothing running."""
    handle = _open_cache_lock(fcntl.LOCK_SH)

    def _wait():
        start = time.monotonic()
        deadline = start + max_seconds
        try:
            while time.monotonic() < deadline:
                try:
                    if done is not None and done():
                        return
                    if threads is not None:
                        if threads:
                            if not any(t.is_alive() for t in list(threads)):
                                return
                        elif time.monotonic() - start > CLONE_LEASE_SECONDS:
                            return
                except Exception:
                    return
                time.sleep(2)
        finally:
            _release_cache_lock(handle)

    threading.Thread(target=_wait, daemon=True, name='clone-cache-hold').start()

# A git branch name as a user may type it: no ".." (path escape), no leading
# "-" (read as an option by `git checkout <branch>`) or "/".
_BRANCH_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._/+-]{0,199}$')
_UNSAFE_PATH_CHARS = re.compile(r'[^A-Za-z0-9._-]+')


# owner/repo as GitHub allows them — anything else would be pasted into a
# GitHub API path sent with our token.
_GITHUB_NAME_RE = re.compile(r'^(?!\.\.?/)[A-Za-z0-9_.-]{1,100}/(?!\.\.?$)[A-Za-z0-9_.-]{1,100}$')


def is_valid_branch_name(branch) -> bool:
    return bool(branch) and bool(_BRANCH_RE.match(branch)) and '..' not in branch and not branch.endswith(('/', '.lock'))


def _safe_path_part(value) -> str:
    """One directory name from user input (repo owner, repo name, branch)."""
    part = _UNSAFE_PATH_CHARS.sub('_', str(value or '')).strip('.')
    return part[:120] or '_'


def _inside(base_dir, path) -> bool:
    base = os.path.realpath(base_dir)
    return os.path.realpath(path).startswith(base + os.sep)


def clone_or_access_repo(repo_url, branch=None, is_generic_source=False, refresh=True):
    """Clone or access the repository from a git URL.

    If *branch* is specified the repo is cloned on that branch and cached in a
    separate directory so it does not collide with the default-branch clone.

    Works with any git host (GitHub, GitLab, Gitea/Forgejo, Bitbucket, plain
    git): the host's token, if one is configured, is sent by git itself (see
    git_provider.git_env). is_generic_source is kept for older callers — the
    host is detected from the URL now.
    """
    base_dir = RULES_GITHUB_DIR
    os.makedirs(base_dir, exist_ok=True)
    # Covers the clone and the few calls until the import / update session
    # takes the cache over (see hold_repo_cache). Ends early when the thread
    # that cloned stops (a request, a session's preparing thread): it used to
    # keep "Clear cache" refused for 5 min after every clone, nothing running.
    hold_repo_cache(max_seconds=CLONE_LEASE_SECONDS, threads=[threading.current_thread()])

    if branch and not is_valid_branch_name(branch):
        raise Exception(f"Invalid branch name: '{str(branch)[:80]}'.")

    repo_name = get_repo_name_from_url(repo_url)
    if not repo_name:
        raise Exception("Invalid repository URL.")
    owner, _, name = repo_name.partition('/')
    # Use a branch-specific subfolder so different branches don't overwrite each other.
    # Every part comes from user input: sanitised, and the result must stay
    # under base_dir (a URL ending in "/../.." must not escape it).
    dir_suffix = f"--{_safe_path_part(branch)}" if branch else ""
    # GitHub clones keep their historical owner/repo layout; any other host
    # gets its own top folder so the same owner/repo on two hosts can't collide.
    host = git_provider.split_repo_url(repo_url)[0]
    host_dir = [] if git_provider.detect_provider(repo_url) == 'github' else [_safe_path_part(host)]
    repo_dir = os.path.join(base_dir, *host_dir, _safe_path_part(owner), _safe_path_part(name) + dir_suffix)
    if not _inside(base_dir, repo_dir):
        raise Exception("Invalid repository path.")

    existe = os.path.exists(repo_dir)
    if not existe:
        if git_provider.detect_provider(repo_url) == 'github':
            status, msg = is_github_repo_accessible(repo_url)
            if not status:
                raise Exception(f"The repo {repo_url} is not accessible: {msg}")
        try:
            kwargs = {"branch": branch, "depth": 1} if branch else {"depth": 1}
            Repo.clone_from(repo_url, repo_dir, env=git_provider.git_env(repo_url), **kwargs)
        except Exception as e:
            # Remove the partially-created directory so a retry starts fresh
            if os.path.exists(repo_dir):
                shutil.rmtree(repo_dir, ignore_errors=True)
            err = str(e)
            if branch and ("Remote branch" in err and "not found" in err or
                           "not found in upstream" in err):
                raise Exception(f"Branch '{branch}' does not exist in this repository.")
            if "Repository not found" in err or "not found" in err.lower():
                raise Exception("Repository not found or not accessible. Check the URL.")
            if "Authentication failed" in err or "could not read Username" in err:
                raise Exception("Authentication failed — the repository may be private. Add a token for this host in Manage Git → Git tokens & hosts.")
            raise Exception(f"Clone failed: {err.split('stderr:')[-1].strip()[:200]}")
    elif refresh:
        # Repo already cached — bring it to the remote's latest commit, or
        # start over with a fresh clone when that fails (a re-import must
        # never read stale files). An update passes refresh=False: it notes
        # the clone's commit first, then refreshes it itself to diff the two.
        ok, message = refresh_clone(repo_dir, repo_url, branch)
        if not ok:
            if branch and ("couldn't find remote ref" in message or "not found" in message.lower()):
                raise Exception(f"Branch '{branch}' does not exist in this repository.")
            shutil.rmtree(repo_dir, ignore_errors=True)
            return clone_or_access_repo(repo_url, branch=branch, is_generic_source=is_generic_source)

    return repo_dir, existe


def _clean_github_error(response) -> str:
    """Turn a non-2xx GitHub API response into a clear, actionable message —
    never GitHub's raw JSON error body. For a rate-limit response in
    particular that body includes the caller's own public IP address
    ("API rate limit exceeded for 203.0.113.4 ..."), which has no business
    being displayed back in the UI or stored in a session's error field."""
    if response.headers.get('X-RateLimit-Remaining') == '0':
        reset_ts = response.headers.get('X-RateLimit-Reset')
        if reset_ts:
            mins = max(1, round((int(reset_ts) - datetime.datetime.now().timestamp()) / 60))
            when = f"in {mins} min" if mins < 60 else f"in {mins // 60}h {mins % 60}m"
        else:
            when = "soon"
        token_hint = "" if os.environ.get('GITHUB_TOKEN') else " Add a GITHUB_TOKEN (Manage Git → Git tokens & hosts) to raise it from 60 to 5000 requests/hour."
        return f"GitHub API rate limit exceeded — resets {when}.{token_hint}"

    if response.status_code == 401:
        return "GITHUB_TOKEN was rejected by GitHub (401 Bad credentials) — it is invalid or revoked. Generate a new one at https://github.com/settings/tokens and update it in Manage Git → Git tokens & hosts."

    # Secondary rate limit / abuse detection (a 403 without
    # X-RateLimit-Remaining: 0 — GitHub uses Retry-After for this one).
    if response.status_code == 403:
        retry_after = response.headers.get('Retry-After')
        when = f"in {retry_after}s" if retry_after else "shortly"
        return f"GitHub API temporarily throttled this request — try again {when}."

    if response.status_code == 404:
        return "Repository not found, or the token can't see it (private repo?)."

    return f"GitHub API returned an unexpected status ({response.status_code})."


def is_github_repo_accessible(repo_url):
    """Verify if a GitHub repository is public and accessible."""
    try:
        parsed = urlparse(repo_url)
        path = parsed.path.strip("/").replace(".git", "")
        api_url = f"{get_github_api_base()}/repos/{path}"

        response = requests.get(api_url, headers=_github_auth_headers(), timeout=5)
        if response.status_code == 200:
            return True, ""

        # Surface a clear, actionable message instead of GitHub's raw JSON
        # error body — this is the message a stalled import shows verbatim
        # on the loading page, so "rate limit exceeded" needs to say when
        # it'll work again, not just quote {"message": "API rate limit..."}.
        return False, _clean_github_error(response)
    except Exception as e:
        return False , str(e)


def get_github_repo_live_info(repo_url: str) -> dict:
    """Server-side, authenticated (GITHUB_TOKEN) equivalent of the
    stars/forks/commits/branches/contributors data the "GitHub Repository
    info" panel shows (GithubRepoInfoCard / the GitHub source detail page).

    This used to be 4 direct, unauthenticated `fetch()` calls to
    api.github.com from EVERY visitor's own browser — capped at 60/hour per
    visitor IP, and a rate-limit hit echoed that visitor's own public IP
    back in GitHub's raw error body. Proxying through here uses our
    GITHUB_TOKEN (5000/hour, shared) and never returns a raw GitHub error
    body (see _clean_github_error).

    Each of the 4 calls fails independently — a repo-info failure doesn't
    block the other three, matching the old client-side Promise.allSettled
    behavior. Returns {'repo', 'repo_error', 'commits', 'branches',
    'contributors'}.

    Non-GitHub hosts (GitLab, Gitea, …) go through git_provider.repo_live_info,
    which returns the same shape."""
    if git_provider.detect_provider(repo_url) != 'github':
        return git_provider.repo_live_info(repo_url)
    clean = repo_url.rstrip('/')
    if clean.endswith('.git'):
        clean = clean[:-4]
    repo_name = get_repo_name_from_url(clean)
    if not repo_name:
        return {'repo': None, 'repo_error': 'Could not parse repository name from URL.',
                'commits': [], 'branches': [], 'contributors': []}

    headers = dict(_github_auth_headers())
    headers['Accept'] = 'application/vnd.github+json'
    base = f"{get_github_api_base()}/repos/{repo_name}"

    def _get(path, params=None):
        try:
            return requests.get(f"{base}{path}", headers=headers, params=params, timeout=8)
        except requests.RequestException:
            return None

    repo = None
    repo_error = None
    resp = _get('')
    if resp is None:
        repo_error = "Could not reach GitHub."
    elif resp.status_code == 200:
        repo = resp.json()
    else:
        repo_error = _clean_github_error(resp)

    commits = []
    resp = _get('/commits', params={'per_page': 10})
    if resp is not None and resp.status_code == 200:
        commits = resp.json()

    branches = []
    resp = _get('/branches', params={'per_page': 50})
    if resp is not None and resp.status_code == 200:
        branches = resp.json()

    contributors = []
    resp = _get('/contributors', params={'per_page': 20, 'anon': 'false'})
    if resp is not None and resp.status_code == 200:
        contributors = resp.json()

    return {'provider': 'github', 'provider_label': 'GitHub',
            'repo': repo, 'repo_error': repo_error, 'commits': commits,
            'branches': branches, 'contributors': contributors}

def repo_cache_stats():
    """Size of the local clone cache (RULES_GITHUB_DIR) and how many clones it holds."""
    size, repos = 0, 0
    if not os.path.isdir(RULES_GITHUB_DIR):
        return {'size_bytes': 0, 'repos': 0}
    for root, dirs, files in os.walk(RULES_GITHUB_DIR):
        if '.git' in dirs:
            repos += 1
        for f in files:
            try:
                size += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return {'size_bytes': size, 'repos': repos}


def list_cached_clones():
    """Every clone in the cache (folders holding a .git), sorted."""
    clones = []
    if os.path.isdir(RULES_GITHUB_DIR):
        for root, dirs, _files in os.walk(RULES_GITHUB_DIR):
            if '.git' in dirs:
                clones.append(root)
                dirs[:] = []          # don't walk into the clone itself
    return sorted(clones)


@contextlib.contextmanager
def repo_cache_exclusive():
    """Yield True with the clone cache to ourselves (nothing imports or
    updates meanwhile), or False when an import / update is using it."""
    try:
        handle = _open_cache_lock(fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        yield False
        return
    try:
        yield True
    finally:
        _release_cache_lock(handle)


def clear_repo_cache():
    """Delete every clone kept after an import or update — they are cloned
    again the next time they are needed. Returns the stats of what was
    removed, or None when an import / update is using the cache right now."""
    with repo_cache_exclusive() as free:
        if not free:
            return None
        removed = repo_cache_stats()
        if os.path.isdir(RULES_GITHUB_DIR):
            for entry in os.listdir(RULES_GITHUB_DIR):
                path = os.path.join(RULES_GITHUB_DIR, entry)
                if os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    os.remove(path)
        return removed


def delete_existing_repo_folder(local_dir):
    """Delete the existing folder if it exists — only ever a clone under
    RULES_GITHUB_DIR, never anything else on disk."""
    if not _inside(RULES_GITHUB_DIR, local_dir):
        return False
    if os.path.exists(local_dir):
        shutil.rmtree(local_dir)
        return True
    else:
        return False

#################
#   GITHUB API  #
#################

def get_github_branches(repo_url: str) -> tuple[list[str], str | None]:
    """Return (branch_names, error_message) for a repository on any git host
    (GitHub through its API, every other host through `git ls-remote`).

    error_message is None on success, a string on failure.
    """
    if git_provider.detect_provider(repo_url) != 'github':
        return git_provider.list_branches(repo_url)
    clean = repo_url.rstrip('/')
    if clean.endswith('.git'):
        clean = clean[:-4]
    repo_name = get_repo_name_from_url(clean)
    if not repo_name or not _GITHUB_NAME_RE.match(repo_name):
        return [], "Could not parse repository name from URL."
    api_url = f"{get_github_api_base()}/repos/{repo_name}/branches?per_page=100"
    headers = {}
    token = os.environ.get('GITHUB_TOKEN')
    if token:
        headers['Authorization'] = f'Bearer {token}'
    try:
        res = requests.get(api_url, headers=headers, timeout=8)
        if res.status_code == 401 and token:
            from app.features.notification.notification_core import notify_admins_github_token_invalid
            notify_admins_github_token_invalid(
                'The configured GITHUB_TOKEN was rejected (401 Bad credentials) while fetching '
                'branches for a GitHub import. GitHub-backed features are down until it is replaced.'
            )
            return [], "GITHUB_TOKEN is invalid or expired — all admins have been alerted."
        if res.status_code == 403:
            return [], "GitHub API rate limit exceeded. Add a GITHUB_TOKEN to .env to increase the limit."
        if res.status_code == 404:
            return [], "Repository not found or is private."
        if res.status_code != 200:
            return [], f"GitHub API returned status {res.status_code}."
        return [b['name'] for b in res.json()], None
    except Exception as exc:
        return [], f"Network error: {exc}"


def github_repo_to_api_url(git_url: str) -> str:
    """Get the url to speak with the github api"""
    if git_url.endswith(".git"):
        git_url = git_url[:-4]

    parts = git_url.rstrip("/").split("/")

    owner = parts[-2]
    repo = parts[-1]

    api_url = f"{get_github_api_base()}/repos/{owner}/{repo}"
    return api_url

def extract_github_repo_metadata(data: dict, selected_license: str) -> dict:
    """
    Extract useful metadata from a GitHub repository API response.

    Args:
        data (dict): JSON response from GitHub's repo API.
        selected_license (str): license the user explicitly picked in the
            import form. Takes priority over GitHub's auto-detected repo
            license — the user may know the repo's top-level LICENSE
            doesn't actually cover the rule content itself (e.g. a AGPL
            code repo whose rules/data files are meant to be reused under
            a more permissive license), so an explicit choice must not be
            silently discarded. Falls back to GitHub's detection only when
            the user left the field blank.

    Returns:
        dict: Simplified metadata about the repository.
    """
    return {
        "id": data.get("id"),
        "name": data.get("name"),
        "full_name": data.get("full_name"),
        "private": data.get("private", False),
        "author": data.get("owner", {}).get("login"),
        "author_url": data.get("owner", {}).get("html_url"),
        "author_avatar": data.get("owner", {}).get("avatar_url"),
        "repo_url": data.get("html_url"),
        "api_url": data.get("url"),
        "description": data.get("description"),
        "homepage": data.get("homepage"),
        "language": data.get("language"),
        "topics": data.get("topics", []),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
        "pushed_at": data.get("pushed_at"),
        "license": (
            selected_license
            if selected_license
            else (data.get("license", {}).get("spdx_id") if data.get("license") else None)
        ),
        "license_name": (
            selected_license
            if selected_license
            else (data.get("license", {}).get("name") if data.get("license") else None)
        ),
        "stars": data.get("stargazers_count", 0),
        "watchers": data.get("watchers_count", 0),
        "forks": data.get("forks_count", 0),
        "open_issues": data.get("open_issues_count", 0),
        "default_branch": data.get("default_branch"),
        "visibility": data.get("visibility"),
        "archived": data.get("archived", False),
        "disabled": data.get("disabled", False),
    }


def github_repo_metadata(repo_url: str, selected_license: str) -> dict:
    """
    Fetch metadata of a GitHub repository from its clone URL.
    
    Args:
        repo_url (str): GitHub repo URL (https://github.com/... or ending with .git)
    
    Returns:
        dict: Extracted repository metadata.
    """
    if git_provider.detect_provider(repo_url) != 'github':
        return git_provider.repo_metadata(repo_url, selected_license)

    # --- Build API URL ---
    api_url = github_repo_to_api_url(repo_url)

    # --- Call GitHub API ---
    response = requests.get(api_url, headers=_github_auth_headers(), timeout=8)
    response.raise_for_status()  # raise exception if request failed
    data = response.json()

    # --- Extract metadata ---
    return extract_github_repo_metadata(data , selected_license)



def generic_repo_metadata(repo_url: str, selected_license: str, user) -> dict:
    """
    Metadata for a repository on any git host — same shape as
    extract_github_repo_metadata()'s output. Read from the host's API when it
    has one (GitLab, Gitea/Forgejo, Bitbucket, GitHub), otherwise filled from
    the URL itself (owner, name). Rule formats' own parse_metadata() only
    ever reads author/license/repo_url off this dict.
    """
    return git_provider.repo_metadata(repo_url, selected_license, user)


def valider_repo_github(repo_url: str, is_generic_source: bool = False) -> bool:
    """
    Is this a repository URL the server may clone / query? The server fetches
    it, so this is also the SSRF gate:

    - always refused: credentials in the URL (user@host — also the
      "github.com@evil.example" trick), localhost and any private, loopback,
      link-local or reserved IP address (cloud metadata at 169.254.169.254…);
    - accepted: a known git host — GitHub (and GITHUB_HOST), GitLab, Codeberg,
      Bitbucket…, plus the hosts declared in Manage Git → Git tokens & hosts (GIT_HOSTS /
      GIT_HOST_TOKENS); see git_provider.is_known_git_host;
    - any other host only when the caller explicitly marks it as a generic
      git server (is_generic_source=True) — a self-hosted server by name.

    Path: /owner/repo (GitLab may nest groups), both with a real name; is_generic_source=True
    also accepts a flat /repo, which some plain git servers use — never on a known host.
    """
    import ipaddress
    try:
        parsed = urlparse(repo_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return False
        if '@' in parsed.netloc:
            return False
        host = parsed.hostname.lower().rstrip('.')
        if host == 'localhost' or host.endswith('.localhost'):
            return False
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
        if ip is not None and (ip.is_private or ip.is_loopback or ip.is_link_local
                               or ip.is_reserved or ip.is_multicast or ip.is_unspecified):
            return False
        if not is_generic_source and not git_provider.is_known_git_host(host):
            return False
        path_parts = [p for p in parsed.path.split('/') if p]
        # a known host (GitHub, GitLab…) always has an owner and a repository, even marked as generic
        known = git_provider.is_known_git_host(host)
        min_parts = 1 if is_generic_source and not known else 2
        if len(path_parts) < min_parts:
            return False
        names = path_parts[:min_parts]
        names[-1] = names[-1][:-4] if names[-1].lower().endswith('.git') else names[-1]
        if not all(re.fullmatch(r'[\w.~+-]+', n) and n.strip('.') and not n.startswith('-') for n in names):
            return False
        return True
    except Exception:
        return False

def get_licst_license() -> list:
    licenses = []
    with open("app/features/rule/utils/import_licenses/licenses.txt", "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                licenses.append(line)
    return licenses

def _git(repo_dir, *args, env=None, timeout=120):
    return subprocess.run(["git", "-C", repo_dir, *args], env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True, timeout=timeout)


def refresh_clone(repo_dir, repo_url=None, branch=None):
    """Make a cached clone exactly the remote's latest commit: fetch the tip of
    its branch, `reset --hard` onto it and drop untracked files. Unlike `git
    pull`, this works on the shallow (--depth 1) clones kept here and can't
    stop on a merge or a local change. Returns (ok, message)."""
    try:
        if repo_url is None:
            repo_url = _git(repo_dir, "remote", "get-url", "origin", timeout=10).stdout.strip()
        if not branch:
            branch = _git(repo_dir, "rev-parse", "--abbrev-ref", "HEAD", timeout=10).stdout.strip()
        if not branch or branch == 'HEAD' or not is_valid_branch_name(branch):
            return False, 'Unknown branch.'
        env = {**os.environ, **git_provider.git_env(repo_url or '')}
        fetched = _git(repo_dir, "fetch", "--depth", "1", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}", env=env)
        if fetched.returncode != 0:
            return False, fetched.stderr.strip()[:300]
        for args in (("checkout", "-q", "-f", "-B", branch, f"origin/{branch}"),
                     ("reset", "-q", "--hard", f"origin/{branch}"),
                     ("clean", "-q", "-fdx")):
            done = _git(repo_dir, *args, env=env, timeout=60)
            if done.returncode != 0:
                return False, done.stderr.strip()[:300]
        return True, 'Up to date.'
    except (subprocess.TimeoutExpired, OSError) as e:
        return False, str(e)[:300]


def git_pull_repo(repo_dir, repo_url=None):
    """Bring a cached clone to the remote's latest commit (see refresh_clone) —
    with the host's token when repo_url is given (read from the clone's own
    remote otherwise)."""
    return refresh_clone(repo_dir, repo_url)[0]


def get_repo_head_sha(repo_dir):
    """Current HEAD commit SHA of a local clone, or None if unavailable."""
    try:
        result = subprocess.run(
            ["git", "-C", repo_dir, "rev-parse", "HEAD"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True,
            timeout=10,
        )
        return result.stdout.strip() or None
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return None


def get_changed_files_between(repo_dir, sha_before, sha_after):
    """Repo-relative paths that changed between two commits, or None if the diff
    can't be computed (e.g. sha_before fell out of a shallow clone's history) —
    callers should treat None as "diff unknown, re-check everything"."""
    if not sha_before or not sha_after or sha_before == sha_after:
        return set()
    try:
        result = subprocess.run(
            ["git", "-C", repo_dir, "diff", "--name-only", sha_before, sha_after],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True,
            timeout=15,
        )
        return {line.strip() for line in result.stdout.splitlines() if line.strip()}
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return None



def fill_all_void_field(form_dict: dict) -> dict:
    """Fill all the void fields of a rule form with default values."""

    if not form_dict.get('author'):
        form_dict['author'] = current_user.first_name + " " + current_user.last_name

    if not form_dict.get('description'):
        form_dict['description'] = "No description for the rule"

    if not form_dict.get('source'):
        first = getattr(current_user, "first_name", "")
        last = getattr(current_user, "last_name", "")
        form_dict['source'] = f"{first} {last}".strip() or "Unknown source"

    if not form_dict.get('license'):
        form_dict['license'] = "No license"

    if not form_dict.get('version'):
        form_dict['version'] = "1.0"

    if not form_dict.get('creation_date'):
        form_dict['creation_date'] = datetime.datetime.now(tz=datetime.timezone.utc),

    if not form_dict.get('cve_id'):
        form_dict['cve_id'] = "None"

    return form_dict
