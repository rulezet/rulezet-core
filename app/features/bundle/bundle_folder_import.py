"""Create a bundle from a folder picked in the browser (create-bundle page,
"Import a folder").

The files are written to a temporary folder and read like a GitHub import
(same format detection, one file can hold several rules: session_class.py),
then turned into the portable bundle JSON (bundle_portable.py): the folder
tree becomes the bundle structure, each rule found a rule of the bundle. The
review modal and the import itself are the bundle JSON import's: rules that
are new are created, rules already here are linked (and updated when the
importer may edit them), invalid ones are skipped. Nothing is written before
the person confirms, and only the rules they kept are imported.
"""
import os
import shutil
import tempfile

from app.core.utils.app_settings import get_setting
from app.features.bundle.bundle_portable import FORMAT_NAME, FORMAT_VERSION

MAX_FILE_BYTES = 2 * 1024 * 1024      # read per file: far above any rule file
PLAIN_FILE_BYTES = 1 * 1024 * 1024    # a plain file kept in the tree (bundle_core.MAX_FILE_BYTES)


def max_request_bytes() -> int:
    """The largest upload a preview accepts: the folder limit, plus room for
    the multipart framing and the paths. Checked by Flask before reading."""
    return _limits()["max_bytes"] + 2 * 1024 * 1024


def _limits() -> dict:
    """Setting bundle.folder_import: plain-file extensions and the limits of one import."""
    v = get_setting('bundle.folder_import') or {}
    exts = {str(e).lower() if str(e).startswith('.') else '.' + str(e).lower() for e in v.get('file_extensions') or []}
    return {"exts": exts, "max_files": min(int(v.get('max_files') or 900), 990),
            "max_bytes": int(v.get('max_total_mb') or 25) * 1024 * 1024}


def _safe_rel_path(path: str) -> str | None:
    """A relative path inside the picked folder, or None (absolute, .., hidden parts)."""
    parts = [p for p in str(path or "").replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or any(p == ".." or p.startswith(".") for p in parts):
        return None
    return "/".join(parts)


def read_folder(files, paths) -> tuple[dict | None, str | None]:
    """The uploaded files (werkzeug FileStorage, with their paths in the
    folder) → (bundle JSON, None) or (None, error)."""
    if not files:
        return None, "Pick a folder first."
    paths = paths if isinstance(paths, list) else []
    lim = _limits()
    if len(files) > lim["max_files"]:
        return None, f"Too many files ({len(files)}): at most {lim['max_files']} — pick a smaller folder."
    tmp = tempfile.mkdtemp(prefix="bundle_folder_")
    try:
        total, written = 0, []
        real_tmp = os.path.realpath(tmp)
        for i, f in enumerate(files):
            rel = _safe_rel_path(paths[i] if i < len(paths) else f.filename)
            if not rel:
                continue
            data = f.read(MAX_FILE_BYTES + 1)
            if len(data) > MAX_FILE_BYTES:
                continue                                   # far too big for a rule file
            total += len(data)
            if total > lim["max_bytes"]:
                return None, f"The folder is too heavy (max {lim['max_bytes'] // (1024 * 1024)} MB of files)."
            dest = os.path.realpath(os.path.join(tmp, rel))
            if not dest.startswith(real_tmp + os.sep):
                continue
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as out:
                out.write(data)
            written.append(rel)
        root = _common_root(written)
        data = _scan(tmp, sorted(written), root, lim["exts"])
        from .bundle_portable import MAX_IMPORT_RULES
        if len(data["rules"]) > MAX_IMPORT_RULES:
            return None, (f"{len(data['rules']):,} rules in this folder: at most {MAX_IMPORT_RULES:,} at once "
                          "— import it in several parts.")
        return data, None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _common_root(paths) -> str:
    """The picked folder's own name (browsers prefix every path with it)."""
    firsts = {p.split("/", 1)[0] for p in paths if "/" in p}
    return firsts.pop() if len(firsts) == 1 and all("/" in p for p in paths) else ""


def _rule_instances():
    from app.features.rule.rule_format.abstract_rule_type.rule_type_abstract import RuleType, load_all_rule_formats
    load_all_rule_formats()
    return [cls() for cls in RuleType.__subclasses__()]


def _extract(instances, filepath, filename):
    """(format instance, [rule texts]) for one file — same detection as a GitHub import."""
    candidates = [ri for ri in instances if ri.get_rule_files(filename)]
    if not candidates:
        return None, []
    detected = []
    if len(candidates) > 1:
        try:
            with open(filepath, "r", encoding="utf-8", errors="replace") as fh:
                sample = fh.read(8192)
            detected = [ri for ri in candidates if hasattr(ri, "detect") and ri.detect(sample)]
        except Exception:
            detected = []
    for ri in detected + [ri for ri in candidates if ri not in detected]:
        try:
            texts = ri.extract_rules_from_file(filepath)
        except Exception:
            texts = []
        if texts:
            return ri, texts
    return None, []


def _scan(tmp, rel_paths, root, plain_exts) -> dict:
    """Rules of every rule file; files with a plain-file extension that hold no
    rule (README.md, notes.txt, config.yml…) are kept as plain files."""
    instances = _rule_instances()
    rules, plain, tree = [], [], {}
    info = {"origin": "folder_upload", "license": "Unknown", "url": "folder_upload", "repo_url": root or "Folder upload"}
    for rel in rel_paths:
        ri, texts = _extract(instances, os.path.join(tmp, rel), os.path.basename(rel))
        inside = rel[len(root) + 1:] if root else rel
        folders, filename = inside.split("/")[:-1], inside.split("/")[-1]
        if not ri:
            if os.path.splitext(filename)[1].lower() in plain_exts:
                full = os.path.join(tmp, rel)
                if os.path.getsize(full) <= PLAIN_FILE_BYTES:
                    with open(full, "r", encoding="utf-8", errors="replace") as fh:
                        content = fh.read()
                    plain.append({"ref": "file:" + inside, "path": inside, "name": filename,
                                  "size": len(content.encode("utf-8")), "content": content})
            continue
        for n, raw in enumerate(texts, start=1):
            text = (raw or "").strip()
            if not text or all(l.lstrip().startswith("#") for l in text.splitlines() if l.strip()):
                continue
            try:
                validation = ri.validate(text)
                meta = ri.parse_metadata(text, {**info, "github_path": inside}, validation) or {}
            except Exception:
                meta = {}
            ref = f"{inside}#{n}"
            rules.append({
                "ref": ref,
                "format": ri.format,
                "title": meta.get("title") or (os.path.splitext(filename)[0] + (f" {n}" if len(texts) > 1 else "")),
                "to_string": text,
                "description": meta.get("description") or "",
                "author": meta.get("author") or "",
                "license": meta.get("license") or "",
                "source": meta.get("source") or "",
                "version": meta.get("version") or "",
                "original_uuid": meta.get("original_uuid") or "",
                "cve_id": meta.get("cve_id") or [],
                "folder_path": inside,
            })
            node = tree
            for d in folders:
                node = node.setdefault(d, {})
            node.setdefault(None, []).append({"type": "rule", "ref": ref, "name": rules[-1]["title"]})
    return {
        "format": FORMAT_NAME,
        "format_version": FORMAT_VERSION,
        "bundle": {"name": root or "Imported folder", "description": "", "access": True,
                   "tags": [], "vulnerabilities": []},
        "rules": rules,
        "structure": _tree_json(tree),
        "notes": [], "ai_analyses": [], "releases": [],
        "folder_files": plain,
    }


def _tree_json(node) -> list:
    out = [{"type": "folder", "name": name, "children": _tree_json(child)}
           for name, child in sorted((k, v) for k, v in node.items() if k is not None)]
    return out + node.get(None, [])


def keep_only(data: dict, refs, bad_refs=None) -> tuple[dict, list]:
    """(the bundle JSON with only the rules and files picked in the review, the
    folders left empty dropped; the rules picked to go to the bad rules)."""
    keep = {str(r) for r in refs} if isinstance(refs, list) else set()
    bad = {str(r) for r in bad_refs} if isinstance(bad_refs, list) else set()
    all_rules = [r for r in data.get("rules") or [] if isinstance(r, dict)]
    bad_rules = [r for r in all_rules if str(r.get("ref")) in bad]
    data["rules"] = [r for r in all_rules if str(r.get("ref")) in keep and str(r.get("ref")) not in bad]

    def prune(nodes):
        out = []
        for n in nodes or []:
            if n.get("type") == "rule":
                if str(n.get("ref")) in keep:
                    out.append(n)
            elif n.get("type") == "folder":
                children = prune(n.get("children"))
                if children:
                    out.append({**n, "children": children})
        return out
    data["structure"] = prune(data.get("structure"))
    data["folder_files"] = [f for f in data.get("folder_files") or []
                            if isinstance(f, dict) and str(f.get("ref")) in keep]
    return data, bad_rules


def _rule_ext(fmt) -> str:
    from types import SimpleNamespace
    from app.core.db_class.rule import Rule
    try:
        return Rule.get_extension(SimpleNamespace(format=fmt)) or "txt"
    except Exception:
        return "txt"


def bundle_tree_light(bundle_id) -> list:
    """The bundle's tree without any content (names as the editor shows them):
    the "Result in the bundle" preview merges the folder into it."""
    from app import db
    from app.core.db_class.bundle import BundleNode
    from app.core.db_class.rule import Rule
    nodes = BundleNode.query.filter_by(bundle_id=bundle_id).order_by(BundleNode.id).all()
    ids = [n.rule_id for n in nodes if n.rule_id]
    rules = {rid: (t, f) for rid, t, f in db.session.query(Rule.id, Rule.title, Rule.format).filter(Rule.id.in_(ids))} if ids else {}
    children = {}
    for n in nodes:
        children.setdefault(n.parent_id, []).append(n)

    def walk(n):
        if n.rule_id:
            t, f = rules.get(n.rule_id, ("(deleted rule)", ""))
            return {"type": "rule", "name": f"{(t or '').rstrip('.')}.{_rule_ext(f)}", "rule_id": n.rule_id}
        if n.node_type == "folder":
            return {"type": "folder", "name": n.name, "children": [walk(c) for c in children.get(n.id, [])]}
        return {"type": "file", "name": n.name}
    return [walk(n) for n in children.get(None, [])]


def mark_in_bundle(preview: dict, bundle, user) -> dict:
    """For each rule of the preview: in this bundle already, may `user` edit
    the copy already on Rulezet (an import only updates rules you own, or any as
    admin), its name in the tree. Plus the bundle's tree, for the result preview."""
    from app import db
    from app.core.db_class.bundle import BundleRuleAssociation
    from app.core.db_class.rule import Rule
    have = {rid for (rid,) in db.session.query(BundleRuleAssociation.rule_id).filter_by(bundle_id=bundle.id)}
    ex_ids = [((r.get("preview") or {}).get("existing") or {}).get("id") for r in preview["rules"]]
    owners = dict(db.session.query(Rule.id, Rule.user_id).filter(Rule.id.in_([i for i in ex_ids if i]))) if any(ex_ids) else {}
    for r, rid in zip(preview["rules"], ex_ids):
        r["existing_id"] = rid
        r["in_bundle"] = rid in have
        r["can_edit"] = bool(rid) and (user.is_admin() or owners.get(rid) == user.id)
        r["tree_name"] = f"{(r.get('title') or 'rule').rstrip('.')}.{_rule_ext(r.get('format'))}"
    preview["counts"]["in_bundle"] = sum(1 for r in preview["rules"] if r["in_bundle"])
    preview["tree"] = bundle_tree_light(bundle.id)
    return preview


def save_bad_rules(rules, user) -> int:
    """The invalid rules picked in the review, saved to the user's bad rules
    (Bad rules page, to fix them later) — the same as a GitHub import does.
    A rule that turns out valid is left alone."""
    from app.features.rule.rule_portable import normalize_rule_json
    from app.features.rule.rule_format.main_format import verify_syntax_rule_by_format
    from app.features.rule.rules_core import bad_rule_core as BadRuleModel
    done = 0
    for raw in rules or []:
        rule_dict, error = normalize_rule_json(raw)
        if error:
            continue
        try:
            valid, why = verify_syntax_rule_by_format(dict(rule_dict))
        except Exception as e:
            valid, why = False, f"Validation failed: {e}"
        if valid:
            continue
        form = {"title": rule_dict["title"], "source": rule_dict.get("source") or None,
                "license": rule_dict.get("license") or None, "github_path": raw.get("folder_path")}
        BadRuleModel.save_invalid_rule(form, rule_dict["to_string"], rule_dict["format"], why or "Invalid rule.", user)
        done += 1
    return done


def add_folder_to_bundle(bundle, data: dict, user, progress=None) -> dict:
    """Import the kept rules of the folder into `bundle`: new rules created,
    rules already here linked (updated when they changed and `user` may edit
    them), each placed in the bundle tree under <folder>/<its sub-folders>
    (folders of the same name are reused, rules already placed stay where they
    are). One history entry. Returns the report."""
    from app import db
    from app.core.db_class.bundle import BundleRuleAssociation
    from app.core.utils.activity_log import log_activity
    from .bundle_core import place_rules_in_structure
    from .bundle_history_core import track_bundle_change
    from .bundle_portable import _import_rules, _now

    report = {"created": [], "updated": [], "reused": [], "skipped": [], "added": 0, "files": 0}
    root = str(data["bundle"].get("name") or "Imported folder").strip()[:255]
    folder_of = {r["ref"]: "/".join([root] + str(r.get("folder_path") or "").split("/")[:-1])
                 for r in data.get("rules") or [] if isinstance(r, dict)}
    with track_bundle_change(bundle.id, "import", user=user):
        rule_ids_by_ref, _ = _import_rules(data, user, report, progress=progress)
        have = {rid for (rid,) in db.session.query(BundleRuleAssociation.rule_id).filter_by(bundle_id=bundle.id)}
        for rid in dict.fromkeys(rule_ids_by_ref.values()):
            if rid not in have:
                have.add(rid)
                report["added"] += 1
                db.session.add(BundleRuleAssociation(bundle_id=bundle.id, rule_id=rid, added_at=_now(),
                                                     description=f"Imported from the folder {root} on {_now():%Y-%m-%d}"))
        db.session.flush()
        by_folder = {}
        for ref, rid in rule_ids_by_ref.items():
            by_folder.setdefault(folder_of.get(ref) or root, []).append(rid)
        for folder, ids in by_folder.items():
            place_rules_in_structure(bundle.id, ids, folder)
        report["files"] = _place_plain_files(bundle.id, root, data.get("folder_files") or [])
        bundle.updated_at = _now()
        db.session.commit()
    log_activity("bundle.import", f"Imported the folder '{root}' into bundle '{bundle.name}' "
                 f"({len(report['created'])} rule(s) created, {len(report['updated'])} updated, "
                 f"{report['added']} added to the bundle, {len(report['skipped'])} skipped)",
                 target_type="bundle", target_id=bundle.id, target_uuid=bundle.uuid,
                 is_public=bool(bundle.access))
    return report


def _place_plain_files(bundle_id, root, files) -> int:
    """The kept plain files in the bundle tree, under <root>/<their folders>:
    a file of the same name already there gets the new content. Within the
    bundle's caps (bundle_core: nodes, size per file and in all)."""
    from app import db
    from app.core.db_class.bundle import BundleNode
    from .bundle_core import MAX_FILE_BYTES as NODE_MAX, MAX_TOTAL_BYTES, MAX_STRUCTURE_NODES

    nodes = BundleNode.query.filter_by(bundle_id=bundle_id).all()
    total = sum(len((n.custom_content or "").encode("utf-8")) for n in nodes)
    count = len(nodes)
    done = 0
    for f in files:
        content, name = f.get("content"), str(f.get("name") or "").strip()[:255]
        path = _safe_rel_path(f.get("path"))
        if not isinstance(content, str) or not name or not path:
            continue
        size = len(content.encode("utf-8"))
        if size > NODE_MAX or total + size > MAX_TOTAL_BYTES or count + 1 > MAX_STRUCTURE_NODES:
            continue
        parent = None
        for part in [root] + path.split("/")[:-1]:
            q = BundleNode.query.filter_by(bundle_id=bundle_id, node_type="folder", name=part[:255],
                                           parent_id=parent.id if parent else None)
            folder = q.first()
            if not folder:
                folder = BundleNode(bundle_id=bundle_id, parent_id=parent.id if parent else None,
                                    name=part[:255], node_type="folder")
                db.session.add(folder)
                db.session.flush()
                count += 1
            parent = folder
        same = BundleNode.query.filter_by(bundle_id=bundle_id, node_type="file", name=name,
                                          parent_id=parent.id, rule_id=None).first()
        if same:
            total -= len((same.custom_content or "").encode("utf-8"))
            same.custom_content = content
        else:
            db.session.add(BundleNode(bundle_id=bundle_id, parent_id=parent.id, name=name,
                                      node_type="file", custom_content=content))
            count += 1
        total += size
        done += 1
    db.session.flush()
    return done
