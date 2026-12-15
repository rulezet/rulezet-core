import threading
import datetime
import json
import re
import os
import shutil
import tempfile
from queue import Queue
from threading import Event, Lock, Thread
from uuid import uuid4

from app.features.rule.rule_format.abstract_rule_type.rule_type_abstract import RuleType, load_all_rule_formats

from ..... import db
from app.core.db_class.git import ImporterResult, InvalidRuleModel
from app.core.db_class.user import User
from app.features.rule import rule_core as RuleModel
from app.features.rule.rules_core import bad_rule_core as BadRuleModel
from flask import current_app
from flask_login import current_user

sessions = list()


def _names_a_missing_rule(errors) -> bool:
    """A validator's error that another rule of the same import may solve."""
    return any('undefined identifier' in str(e) or 'is not in the document nor in Rulezet' in str(e) for e in errors or [])

class Session_class:
    def __init__(self, repo_dir, user: User, info) -> None:
        self.uuid = str(uuid4())
        self.thread_count = 4
        self.jobs = Queue(maxsize=0)
        self.threads = []
        self.stopped = False
        self.repo_dir = repo_dir
        self.bad_rules = 0
        self.imported = 0
        self.skipped = 0
        self.skipped_rules = []      # what each skipped rule matched (ImporterResult.skipped_rules)
        self.query_date = datetime.datetime.now(tz=datetime.timezone.utc)
        self.current_user = user
        self.user_id      = user.id if user else None
        self.info = info
        self.total = 0
        self.count_per_format = {}
        self._stop_lock    = Lock()
        self._finalized    = False
        self._save_done    = Event()  # set once save_info() has completed
        self._workers_done = 0        # how many worker threads have exited
        self.deferred      = []       # rules naming another one not imported yet (see _finish_waiting)
        self._to_link      = []       # ids of the created rules that may use each other
        self._finishing    = False
        # Bad rules saved before this import started (see _drop_stale_bad_rules)
        self._bad_rule_id_floor = None
        # Keep the clone cache (Manage Git → Clear cache) from being emptied
        # while this import reads the repository.
        from app.features.rule.rule_format.utils_format.utils_import_update import hold_repo_cache
        self._cache_threads = []   # threads doing this import's work (see hold_repo_cache)
        hold_repo_cache(lambda: self._save_done.is_set() or getattr(self, 'phase', None) == 'error',
                        threads=self._cache_threads)

        # 'preparing' (repo not cloned/accessed yet) -> 'scanning' (walking the
        # repo, building the job queue) -> 'importing' (worker threads running)
        # -> 'done'. Callers that do the clone/access step in a background
        # thread (see rule.py's import_rules_from_github) set 'preparing' up
        # front so the loading page can show a "Step 1" state before self.total
        # is known, instead of misreading an empty job queue as "finished".
        self.phase = 'preparing'
        self.error = None

        # Live activity feed for the loading page — not persisted (ImporterResult
        # only stores the final counts), purely for the "what's happening right
        # now" log while the import is still running. Capped so a huge repo
        # doesn't grow this — and the JSON payload status() sends — without bound.
        self.events      = []
        self._events_lock = Lock()

        # Cross-rule correlation for extract_relations()'s 'correlation_key'
        # entries (e.g. Kunai rules sharing a hash in meta.comments) — a
        # plain dict keyed by (format, key) -> [rule_id, ...], guarded by
        # _relation_lock since process() runs on self.thread_count worker
        # threads concurrently. Only correlates rules seen within THIS
        # session; a rule from an earlier sync sharing the same key isn't
        # retroactively linked (see _resolve_relations' docstring).
        self._correlation_seen = {}
        self._relation_lock = Lock()

    SKIPPED_KEPT = 5000

    def _note_skipped(self, name, fmt, path, msg=None, content=None):
        """Why a rule was not added: the rule of Rulezet it matches (add_rule_core's DUPLICATE: / UUID_DUPLICATE:
        uuid:id:title), kept for the import's page."""
        entry = {"name": name, "format": fmt, "path": path, "reason": "already_there", "rule_id": None, "rule_title": None}
        text = str(msg or '')
        for prefix, reason in (("UUID_DUPLICATE:", "same_id"), ("DUPLICATE:", "same_content"), ("TRASH_CONFLICT:", "in_trash")):
            if text.startswith(prefix):
                parts = text.split(":", 3)
                entry["reason"] = reason
                if len(parts) > 2 and parts[2].isdigit():
                    entry["rule_id"] = int(parts[2])
                entry["rule_title"] = parts[3] if len(parts) > 3 else None
                break
        else:
            # another check refused it (its name already used — check_identifier_uniqueness —, a Suricata dataset or bit
            # collision…): its own message, and the rule it names when it names one ("… by rule 'X' (id=12).")
            if text:
                entry["reason"] = "conflict"
                entry["detail"] = text[:500]
                m = re.search(r"rule '(.+?)' \(id=(\d+)\)", text)
                if m:
                    entry["rule_title"], entry["rule_id"] = m.group(1), int(m.group(2))
        # the same id with another content: its text, to show the differences (the same content needs none)
        if entry["reason"] in ("same_id", "conflict") and entry["rule_id"] and content and len(content) <= 20000:
            entry["content"] = content
        with self._events_lock:
            if len(self.skipped_rules) < self.SKIPPED_KEPT:
                self.skipped_rules.append(entry)

    def _log_event(self, kind, name, fmt, count=None):
        with self._events_lock:
            entry = {"type": kind, "name": name, "format": fmt}
            if count is not None:
                entry["count"] = count
            self.events.append(entry)
            if len(self.events) > 500:
                self.events = self.events[-500:]

    def _build_rule_instances(self):
        """One instance per known rule format, shared read-only across the
        scan workers (and the import workers right after). Also pre-populates
        count_per_format for every format up front, since it's fixed for the
        whole scan — this way the scan workers below never race each other
        creating the same count_per_format[format] key."""
        load_all_rule_formats()
        rule_subclasses = RuleType.__subclasses__()
        rule_instances = [RuleClass() for RuleClass in rule_subclasses]
        for ri in rule_instances:
            self.count_per_format.setdefault(ri.format, {"bad_rule": 0, "skipped": 0, "imported": 0})
        return rule_instances

    def _queue_repo_details(self):
        """Every import of a git repository (page, API, jobs, proposals, schedules — they all come
        here) also reads the source's details from its host: description, picture, stars…
        (github_repo_meta.py). The job waits until the first rules have created the GithubRepo row.
        A feed or an upload (no git repository address) is left alone. Never breaks the import."""
        try:
            url = (self.info or {}).get('repo_url')
            from app.features.rule.rule_format.utils_format.git_provider import is_git_repo_url
            if url and is_git_repo_url(url):
                from app.features.rule.github_repo_meta_jobs import queue_meta_refresh
                queue_meta_refresh([url], self.user_id, wait_for_repo=True)
        except Exception:
            pass

    def start(self, app_obj=None, user_obj=None):
        self._cache_threads.append(threading.current_thread())
        self._queue_repo_details()
        self.phase = 'scanning'
        rule_instances = self._build_rule_instances()

        if os.path.exists(self.repo_dir):
            self._scan_repo(rule_instances)

        if app_obj is None:
            app_obj = current_app._get_current_object()
        if user_obj is None:
            user_obj = current_user._get_current_object()

        self.phase = 'importing'
        for _ in range(self.thread_count):
            worker = Thread(target=self.process, args=[app_obj, user_obj])
            worker.daemon = True
            self._cache_threads.append(worker)
            worker.start()
            self.threads.append(worker)

    def _scan_repo(self, rule_instances):
        """Walk self.repo_dir and extract every rule, spread across a small
        pool of worker threads instead of one file at a time.

        The os.walk itself stays single-threaded (directory traversal is
        cheap and isn't the bottleneck) and only does a cheap extension match
        per file to decide what's worth handing off — everything that
        actually costs time (the symlink/containment resolution, format
        disambiguation, and extract_rules_from_file) runs concurrently across
        self.thread_count workers, the same pool size already used for the
        import phase right after this. Filtering non-candidate files (the
        bulk of most repos: docs, CI config, license files...) out before
        the expensive path-resolution checks, instead of after, also means
        that cost is only ever paid for files that are actually rules.
        """
        repo_real = os.path.realpath(self.repo_dir)
        from app.features.rule.rule_format.main_format import forced_format_claims, forced_format_instance
        forced = forced_format_instance((self.info or {}).get('force_format'), rule_instances)
        self.scanned_paths = set()   # every rule-candidate file, for _drop_stale_bad_rules
        try:
            self._bad_rule_id_floor = db.session.query(db.func.max(InvalidRuleModel.id)).scalar() or 0
        except Exception:
            self._bad_rule_id_floor = None   # no cleanup rather than a wrong one
        file_queue = Queue()
        job_lock = Lock()
        job_index = [0]  # boxed so scan workers can bump it under job_lock

        def scan_worker():
            while True:
                item = file_queue.get()
                try:
                    if item is None:
                        return
                    filepath, rel_path, candidates = item

                    # Reject symlinks outright: a cloned repo can contain a symlink
                    # (e.g. rule.yar -> /etc/passwd) whose target open() would follow
                    # transparently, leaking arbitrary filesystem content as a "rule".
                    if os.path.islink(filepath):
                        continue

                    # Defense in depth: also reject any path that, once resolved,
                    # escapes the cloned repo directory (covers symlinked ancestors).
                    real_filepath = os.path.realpath(filepath)
                    if real_filepath != repo_real and not real_filepath.startswith(repo_real + os.sep):
                        continue

                    # When multiple formats share an extension (e.g. ATR + Sigma on .yml),
                    # use each format's detect() method on the file content to pick the
                    # right one.
                    detected = []
                    if len(candidates) > 1:
                        try:
                            with open(filepath, 'r', encoding='utf-8', errors='replace') as _fh:
                                _sample = _fh.read(8192)
                            detected = [ri for ri in candidates
                                        if hasattr(ri, 'detect') and ri.detect(_sample)]
                        except Exception:
                            detected = []
                    # Try the detected format first, then every other candidate:
                    # a file no format recognised (e.g. a long comment banner
                    # before the rule) goes to the first one that actually
                    # extracts rules from it, instead of being dropped silently.
                    ordered = detected + [ri for ri in candidates if ri not in detected]

                    # Read + split into individual rule texts now (once) so each queue
                    # item is one RULE, not one file — a file can hold dozens of rules,
                    # and progress must reflect rules actually processed, not files
                    # dequeued (dequeuing a file is instant; parsing/validating/writing
                    # every rule inside it is what takes time).
                    rule_instance, extracted_rules = None, []
                    for ri in ordered:
                        try:
                            extracted_rules = ri.extract_rules_from_file(filepath)
                        except Exception:
                            extracted_rules = []
                        if extracted_rules:
                            rule_instance = ri
                            break

                    if not extracted_rules:
                        continue

                    with job_lock:
                        base = job_index[0]
                        job_index[0] += len(extracted_rules)
                        # Surface progress live during the scan itself — a big
                        # repo can take a while just to walk/parse, and
                        # without this the loading page has nothing to show
                        # but a spinner for that whole time. self.total is
                        # updated as we go (not only at the end) so status()
                        # can report a running "found so far" count while
                        # phase == 'scanning'.
                        self.total = job_index[0]

                    for offset, raw_text in enumerate(extracted_rules, start=1):
                        self.jobs.put((base + offset, rel_path, rule_instance, raw_text))

                    self._log_event("found", rel_path, rule_instance.format, count=len(extracted_rules))
                finally:
                    file_queue.task_done()

        workers = []
        for _ in range(self.thread_count):
            t = Thread(target=scan_worker)
            t.daemon = True
            t.start()
            workers.append(t)

        for root, dirs, files in os.walk(self.repo_dir, followlinks=False):
            # Skip hidden directories and symlinked directories (a symlinked
            # directory could otherwise be walked into via its resolved target)
            dirs[:] = [
                d for d in dirs
                if not d.startswith(('.', '_'))
                and not os.path.islink(os.path.join(root, d))
            ]
            for file in files:
                if file.startswith(('.', '_')):
                    continue

                # Cheap extension match first — skip handing off (and later,
                # the islink/realpath resolution) for the files that make up
                # the bulk of any repo but are never rule candidates anyway.
                candidates = [ri for ri in rule_instances if ri.get_rule_files(file)]
                if not candidates and forced and forced_format_claims(file):
                    candidates = [forced]    # no / unknown extension: the format chosen at import (#9)
                if not candidates:
                    continue

                filepath = os.path.join(root, file)
                rel_path = os.path.relpath(filepath, self.repo_dir)
                self.scanned_paths.add(rel_path)
                file_queue.put((filepath, rel_path, candidates))

        for _ in workers:
            file_queue.put(None)
        for t in workers:
            t.join()

    def run_sync(self, app_obj, user: User):
        """Blocking single-threaded import — for use inside a BackgroundJob.
        No daemon threads and no Flask request context needed: unlike start(),
        the acting user is passed explicitly instead of read from
        flask_login.current_user (which is unavailable in a worker thread)."""
        self._cache_threads.append(threading.current_thread())
        self.thread_count = 1  # process() self-finalizes (calls save_info()) after 1 worker; _scan_repo also uses this as its scan-worker count
        rule_instances = self._build_rule_instances()
        if os.path.exists(self.repo_dir):
            self._scan_repo(rule_instances)
        self.phase = 'importing'
        self.process(app_obj, user)
        return self.imported, self.skipped, self.bad_rules, self.total

    def status(self):
        # Only treat an empty queue as "nothing left to do" once scanning has
        # actually populated it — during 'preparing'/'scanning' the queue is
        # empty simply because it hasn't been filled yet.
        if self.phase == 'importing' and self.jobs.empty() and not self.deferred and not self._finishing:
            self.stop()

        total = self.total
        remaining = max(self.jobs.qsize(), len(self.threads))
        complete = total - remaining

        with self._events_lock:
            events = list(self.events)

        return {
            'id': self.uuid,
            'phase': self.phase,
            'error': self.error,
            'total': total,
            'complete': complete,
            'remaining': remaining,
            'stopped' : self.stopped,
            "bad_rules": self.bad_rules,
            "imported": self.imported,
            "skipped": self.skipped,
            "events": events,
        }

    def _ensure_finalized(self, app_obj=None):
        """Save import results and send notifications exactly once, thread-safe.
        Called by _bg_watchdog (background, needs app_obj) or stop() (request context).
        Sets _save_done once the DB commit and notifications are complete so that
        stop() never clears threads before the result is persisted."""
        with self._stop_lock:
            if self._finalized:
                return
            self._finalized = True
            self.phase = 'done'
        try:
            if app_obj:
                with app_obj.app_context():
                    self.save_info()
            else:
                self.save_info()
            if self in sessions:
                sessions.remove(self)
        except Exception:
            pass
        finally:
            self._save_done.set()   # always unblock stop(), even on error
            self._drop_upload()

    def _drop_upload(self):
        """An uploaded file / ZIP is only needed while it is read: its temp folder is deleted once the
        import is over. Never a repository clone (kept, see the clone cache)."""
        path = os.path.realpath(self.repo_dir or '')
        if ((self.info or {}).get('origin') == 'zip_upload'
                and os.path.dirname(path) == os.path.realpath(tempfile.gettempdir())
                and os.path.basename(path).startswith('rules_zip_')):
            shutil.rmtree(path, ignore_errors=True)

    def stop(self):
        self.jobs.queue.clear()
        for worker in self.threads:
            worker.join(3.5)
        self._ensure_finalized()        # save + notify (no-op if watchdog already did it)
        self._save_done.wait(timeout=30)  # wait until save is committed before clearing
        self.threads.clear()            # only now is remaining=0 safe to return

    def process(self, loc_app, user: User):
        while not self.jobs.empty():
            try:
                work = self.jobs.get(timeout=1)
            except Exception:
                continue                             # another worker took the last one
            try:
                self._process_one(work, loc_app, user)
            except Exception as e:
                self._lost(work, e, loc_app)
            self.jobs.task_done()

        # Detect whether this is the last worker to exit.
        # If so, finalize the session right here — we already have an app context
        # available via loc_app, so no extra thread or Queue.join() is needed.
        with self._stop_lock:
            self._workers_done += 1
            is_last = (self._workers_done >= self.thread_count and not self._finalized)
            self._finishing = is_last

        if is_last:
            self._finish_waiting(loc_app, user)
            with self._stop_lock:
                is_last = not self._finalized
                self._finalized = True
                self.phase = 'done'

        if is_last:
            with loc_app.app_context():
                try:
                    self.save_info()
                except Exception:
                    pass
                finally:
                    self._save_done.set()
                    self._drop_upload()
            if self in sessions:
                sessions.remove(self)

        return True
    
    def _finish_waiting(self, loc_app, user):
        """The rules that named a rule not imported yet, again now that the others are there (several times: one
        may wait for another one that waits too). Still not found: bad rules, as usual. Then the links."""
        while self.deferred:
            waiting, self.deferred = self.deferred, []
            for work in waiting:
                try:
                    self._process_one(work, loc_app, user)
                except Exception as e:
                    self._lost(work, e, loc_app)
            if len(self.deferred) >= len(waiting):   # nothing moved
                waiting, self.deferred = self.deferred, []
                for work in waiting:
                    try:
                        self._process_one(work, loc_app, user, last_try=True)
                    except Exception as e:
                        self._lost(work, e, loc_app)
        try:
            with loc_app.app_context():
                from app.features.rule.rule_paste_core import link_imported
                link_imported(self._to_link, uploaded=(self.info or {}).get('origin') == 'zip_upload')
        except Exception:
            pass                                     # links are a plus, never a failed import

    def _keep_for_links(self, rule):
        fmt = (rule.format or '').lower()
        text = rule.to_string or ''
        uploaded = (self.info or {}).get('origin') == 'zip_upload'
        # YARA, and Kunai / Wazuh of a repository, are linked one by one (add_rule_core, _resolve_relations)
        if (uploaded and fmt in ('sigma', 'kunai', 'wazuh', 'suricata', 'sagan')) or (fmt == 'sigma' and 'correlation:' in text):
            with self._stop_lock:
                self._to_link.append(rule.id)

    def _lost(self, work, error, loc_app):
        """A rule must never vanish from an import without a word: counted and shown as bad, and logged."""
        self.bad_rules += 1
        try:
            fmt = work[2].format
            self.count_per_format[fmt]["bad_rule"] += 1
            self._log_event("bad", os.path.basename(work[1]), fmt)
            loc_app.logger.error("import: rule of %s lost: %s", work[1], error)
        except Exception:
            pass

    def _process_one(self, work, loc_app, user, last_try=False):
        rel_path = work[1]      # Path relative to the repo root
        rule_instance = work[2]
        raw_text = work[3]

        clean_text = raw_text.strip()
        # Skip only comment-only text — a rule file that merely OPENS
        # with a comment header (e.g. a YAML banner before a Sigma
        # rule) must still be validated, not silently dropped.
        if not clean_text or all(
            line.lstrip().startswith('#')
            for line in clean_text.splitlines() if line.strip()
        ):
            return

        # ENRICHMENT: Adding the filepath to the info dictionary
        # This allows the metadata parser to see the 'github_path'
        enriched_info = {**self.info, "github_path": rel_path}

        # in the app context: a rule that names another one (YARA condition, Sigma correlation) is checked with
        # it, which is read in the database
        with loc_app.app_context():
            validation = rule_instance.validate(clean_text, source=self.info.get('repo_url'), github_path=rel_path,
                                                owner_ids=(self.user_id,))
            if not validation.ok and not last_try and _names_a_missing_rule(validation.errors):
                with self._stop_lock:
                    self.deferred.append(work)       # maybe further on in this same import: again at the end
                return
        metadata = rule_instance.parse_metadata(clean_text, enriched_info, validation)
        # add to metadata the enriched info (github_path, branch) —
        # same pattern for both: no format parser needs to know
        # about these, they're stamped on after parse_metadata()
        # returns so every format gets them uniformly.
        metadata["github_path"] = rel_path
        metadata["branch"] = self.info.get("branch")
        rule_name = metadata.get("title") or os.path.basename(rel_path)
        with loc_app.app_context():
            local_user = db.session.merge(user)

            if validation.ok:
                # metadata now contains 'github_path' for RuleModel.add_rule_core.
                # record_activity=False — a single aggregate entry is logged for
                # the whole import in save_info() instead of one per rule.
                success, msg = RuleModel.add_rule_core(metadata, local_user, record_activity=False)
                if success:
                    self._keep_for_links(success)
                    self.imported += 1
                    self.count_per_format[rule_instance.format]["imported"] += 1
                    self._log_event("imported", rule_name, rule_instance.format)
                    try:
                        self._resolve_relations(rule_instance, clean_text, metadata, success)
                    except Exception:
                        pass  # never let a relation-extraction bug fail the import itself
                else:
                    self.skipped += 1
                    self.count_per_format[rule_instance.format]["skipped"] += 1
                    self._log_event("skipped", rule_name, rule_instance.format)
                    self._note_skipped(rule_name, rule_instance.format, rel_path, msg, clean_text)
            else:
                dep_status, dep_new_rule = ('no_match', None)
                if rule_instance.format == 'yara':
                    from app.features.rule.rule_format.available_format.yara_format import try_resolve_yara_missing_dependency
                    dep_status, dep_new_rule = try_resolve_yara_missing_dependency(
                        rule_instance, clean_text, metadata, validation, local_user,
                        source_repo_url=self.info.get('repo_url'), github_path=rel_path,
                    )

                if dep_status == 'created':
                    self.imported += 1
                    self.count_per_format[rule_instance.format]["imported"] += 1
                    self._log_event("imported", rule_name, rule_instance.format)
                    try:
                        self._resolve_relations(rule_instance, clean_text, metadata, dep_new_rule)
                    except Exception:
                        pass
                elif dep_status == 'skipped':
                    self.skipped += 1
                    self.count_per_format[rule_instance.format]["skipped"] += 1
                    self._log_event("skipped", rule_name, rule_instance.format)
                    self._note_skipped(rule_name, rule_instance.format, rel_path)
                else:
                    BadRuleModel.save_invalid_rule(
                        form_dict=metadata,
                        to_string=clean_text,
                        rule_type=rule_instance.format,
                        error=validation.errors,
                        user=local_user
                    )
                    self.bad_rules += 1
                    self.count_per_format[rule_instance.format]["bad_rule"] += 1
                    self._log_event("bad", rule_name, rule_instance.format)

    def _resolve_relations(self, rule_instance, raw_text, metadata, new_rule):
        """Thin wrapper around the shared resolve_and_link_relations() —
        see that function's docstring for what it actually does. This
        session's own _correlation_seen dict + _relation_lock scope the
        cross-rule correlation (Kunai-style shared hashes) to just this
        import run, since process() runs on self.thread_count threads."""
        from app.features.rule_relation.rule_relation_core import resolve_and_link_relations
        resolve_and_link_relations(rule_instance, raw_text, metadata, new_rule,
                                    self._correlation_seen, lock=self._relation_lock)

    def _drop_stale_bad_rules(self):
        """A re-import replaces this repository's bad rules from earlier imports:
        those whose file was just read again (re-saved below if still invalid,
        with the current content) or no longer exists in the repository."""
        repo_url = (self.info or {}).get('repo_url')
        floor = self._bad_rule_id_floor
        if not repo_url or floor is None or not self.repo_dir:
            return
        scanned = getattr(self, 'scanned_paths', set())
        stale = InvalidRuleModel.query.filter(InvalidRuleModel.url == repo_url, InvalidRuleModel.id <= floor).all()
        for bad in stale:
            path = bad.github_path or ''
            if path in scanned or not os.path.exists(os.path.join(self.repo_dir, path)):
                db.session.delete(bad)

    def save_info(self):
        try:
            self._drop_stale_bad_rules()
        except Exception:
            db.session.rollback()   # never fail the import's summary over this cleanup
        result_entry = ImporterResult(
            uuid=str(self.uuid),
            info=json.dumps(self.info),
            bad_rules=self.bad_rules,
            imported=self.imported,
            skipped=self.skipped,
            total=self.total,
            count_per_format=json.dumps(self.count_per_format),
            skipped_rules=list(self.skipped_rules),
            query_date=self.query_date,
            user_id=self.user_id
        )
        db.session.add(result_entry)
        db.session.commit()

        try:
            from app.core.utils.activity_log import log_activity
            source = self.info.get("repo_url") or self.info.get("url") or "unknown source"
            log_activity(
                "github.import_finished",
                f"Imported {self.imported} rule(s) from '{source}' "
                f"({self.skipped} skipped, {self.bad_rules} bad)",
                target_type="github_import", target_uuid=self.uuid,
                actor_id=self.user_id,
            )
        except Exception:
            pass

        try:
            from app.features.notification.notification_core import notify_github_import_done
            notify_github_import_done(
                user_id    = self.user_id,
                imported   = self.imported,
                skipped    = self.skipped,
                bad_rules  = self.bad_rules,
                result_uuid = self.uuid,
            )
        except Exception:
            pass

        return result_entry