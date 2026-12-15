// gitLink — reads the link of a git repository, as copied from its host (any page of it).

// the link names a repository: an owner and a name (the server checks it too, valider_repo_github)
export function isRepoUrl(url) {
    const m = String(url).trim().match(/^(?:https?:\/\/|git@)([^\/:\s]+)(?::\d+(?=\/))?[\/:]+([^?#\s]*)/i);
    if (!m) return false;
    const names = m[2].split('/').filter(Boolean).slice(0, 2).map(n => n.replace(/\.git$/i, ''));
    const flat = !/(github|gitlab|gitea|bitbucket|codeberg)/i.test(m[1]);      // a plain git server may have no owner
    return names.length >= (flat ? 1 : 2) && names.every(n => /^[\w.~+-]+$/.test(n) && /[^.]/.test(n) && n[0] !== '-');
}

// A link to a branch, a folder or a file → the repository and what follows in the path:
//   https://github.com/owner/repo/tree/dev/rules → { url: 'https://github.com/owner/repo', rest: 'dev/rules', file: false }
// GitHub /tree/ /blob/, GitLab /-/tree/, Gitea and Codeberg /src/branch/, Bitbucket /src/. rest is '' without a branch.
export function readGitLink(link) {
    const clean = String(link).trim().replace(/[?#].*$/, '');
    const m = clean.match(/^(https?:\/\/[^/]+\/.+?)\/(?:-\/)?(tree|blob|src\/branch|src)\/(.+?)\/*$/i);
    if (!m || !isRepoUrl(m[1])) return { url: String(link).trim(), rest: '', file: false };
    let rest = m[3];
    try { rest = decodeURIComponent(rest); } catch { /* left as it is */ }
    return { url: m[1], rest, file: m[2].toLowerCase() === 'blob' };
}
// A branch may hold a "/" (feature/x) and a folder may follow it: the repository's own branches tell them apart.
export function branchOf({ rest, file }, branches = []) {
    if (!rest) return '';
    const known = branches.filter(b => rest === b || rest.startsWith(b + '/')).sort((a, b) => b.length - a.length)[0];
    return known || (branches.length && !file ? rest : rest.split('/')[0]);
}
