"""
job_handlers.py
Concrete job handlers for bulk tag operations.

Each handler writes structured log lines via log_job() so the UI can
display a real-time activity feed with timestamps and event types.

Resume support:
    '_resume_offset' is saved in job.payload after every batch.
    On restart/resume the handler reads it and skips already-processed rows.

Pause / Cancel support:
    _should_pause() and _is_cancelled() are checked between every batch.
"""

import datetime
import html as _html
import json
import os
import re
import subprocess
import sys
import uuid as uuid_mod
from pathlib import Path

from app.features.jobs.job_worker import register_handler
from app import db
from app.core.db_class.activity_log import ActivityLog
from app.core.db_class.git import GithubProposal
from app.core.db_class.job import BackgroundJob, BackgroundJobLog
from app.core.db_class.rule import RequestOwnerRule, Rule
from app.core.db_class.tag import RuleTagAssociation, Tag
from app.core.db_class.user import User
from app.features.rule.rule_core import _wipe_rule_children, create_rule_history, add_contributor
from app.core.utils.activity_log import log_activity
from app.core.utils.python_packages import pip_command

BATCH_SIZE = 2000   # bulk_insert_mappings handles large batches efficiently

LOG_EVERY  = 10     # write a progress log line every N batches


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _now():
    return datetime.datetime.now(datetime.timezone.utc)


def log_job(job, message, level='info', event=None):
    """Write one log line for the job. Commits immediately so the UI sees it."""
    try:
        entry = BackgroundJobLog(
            job_id=job.id,
            level=level,
            event=event,
            message=message,
            created_at=_now(),
        )
        db.session.add(entry)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        print(f"[log_job] failed to write log: {e}")


def _reload(job):
    try:
        db.session.expire(job)
        db.session.refresh(job)
    except Exception:
        pass


RETRY_EVERY = 10 * 60          # seconds
RETRY_GIVE_UP = 4 * 3600


def retry_later(job, reason, every=RETRY_EVERY, give_up_after=RETRY_GIVE_UP):
    """Something the job needs is busy (e.g. the Git cache): put it back in the queue to run again in `every`
    seconds; after `give_up_after` seconds of trying it fails for good. The handler returns right after.
    True = will retry, False = gave up (the job is failed)."""
    now = datetime.datetime.now(datetime.timezone.utc)
    payload = dict(job.payload or {})
    since = payload.get('_retry_since') or now.isoformat()
    waited = (now - datetime.datetime.fromisoformat(since)).total_seconds()
    tries = int(payload.get('_retry_count', 0)) + 1
    if waited + every > give_up_after:
        for k in ('_retry_at', '_retry_since', '_retry_count'):
            payload.pop(k, None)
        job.payload = payload
        message = f'{reason} Tried {tries} times over {round(waited / 3600, 1)} h — giving up.'
        log_job(job, message, level='error', event='failed')
        job.status, job.error = 'failed', message
        db.session.commit()
        return False
    at = now + datetime.timedelta(seconds=every)
    payload.update({'_retry_at': at.isoformat(), '_retry_since': since, '_retry_count': tries})
    job.payload = payload
    job.status = 'pending'
    log_job(job, f'{reason} Trying again at {at.strftime("%H:%M")} UTC (attempt {tries}, '
                 f'gives up after {give_up_after // 3600} h).', level='warning', event='retry')
    db.session.commit()
    return True


def _is_cancelled(job):
    _reload(job)
    return job.status == 'cancelled'


def _should_pause(job):
    _reload(job)
    return job.status == 'paused'


def _save_offset(job, offset):
    payload = dict(job.payload or {})
    payload['_resume_offset'] = offset
    job.payload = payload


def _refresh_quality_scores(rule_ids):
    """Recompute quality_score for rules whose tags/ATT&CK associations just
    changed in bulk — these bulk handlers write via bulk_insert_mappings/
    delete() (no ORM Rule objects touched), so nothing else would trigger the
    per-write recompute hooks that live on the interactive routes."""
    rule_ids = [rid for rid in rule_ids if rid]
    if not rule_ids:
        return
    try:
        from app.features.rule.rule_quality.quality_score_core import build_batch_context, recompute_rule_quality_score
        batch_context = build_batch_context(rule_ids)
        for rule in Rule.query.filter(Rule.id.in_(rule_ids)).all():
            recompute_rule_quality_score(rule, commit=False, batch_context=batch_context)
        db.session.commit()
    except Exception:
        db.session.rollback()


def _append_transferred_ids(job, ids):
    """Accumulate transferred rule ids in job.payload so they survive a
    pause/resume cycle (each resume calls the handler fresh, so an in-memory
    list alone would lose everything gathered before the pause)."""
    payload = dict(job.payload or {})
    payload['_transferred_ids'] = payload.get('_transferred_ids', []) + list(ids)
    job.payload = payload


def _build_rule_query(payload):
    """
    Build a Rule query from the filter payload.
    Mirrors get_rules_page_filter params exactly so the job processes
    the same rules the user previewed in the UI — active rules only, never
    the trash.
    """
    from sqlalchemy import or_, func
    from app.features.rule.rule_core import _active

    query = _active()

    # pick mode — only these specific rule IDs, skip all other filters
    if payload.get('rule_ids'):
        query = query.filter(Rule.id.in_(payload['rule_ids']))
        return query

    # excluded_ids — used in 'all' mode when user deselected some rows
    excluded = payload.get('excluded_ids', [])
    if excluded:
        query = query.filter(Rule.id.notin_(excluded))

    # search
    search = payload.get('search')
    if search:
        search        = search.strip()
        search_field  = payload.get('search_field', 'all')
        exact_match   = payload.get('exact_match', False)

        if exact_match:
            if search_field == 'title':
                query = query.filter(Rule.title == search)
            elif search_field == 'content':
                query = query.filter(Rule.to_string.like(f"%{search}%"))
            else:
                query = query.filter(or_(Rule.title == search,
                                         Rule.to_string.like(f"%{search}%")))
        else:
            s = f"%{search.lower()}%"
            if search_field == 'title':
                query = query.filter(Rule.title.ilike(s))
            elif search_field == 'content':
                query = query.filter(Rule.to_string.ilike(s))
            else:
                query = query.filter(or_(
                    Rule.title.ilike(s),
                    Rule.description.ilike(s),
                    Rule.format.ilike(s),
                    Rule.author.ilike(s),
                    Rule.to_string.ilike(s),
                    Rule.uuid.ilike(s),
                ))

    # format / rule_type
    fmt = payload.get('rule_type') or payload.get('format')
    if fmt:
        query = query.filter(Rule.format.ilike(f"%{fmt}%"))

    # author (single, free-text `Rule.author` field)
    if payload.get('author'):
        query = query.filter(Rule.author.ilike(f"%{payload['author'].lower()}%"))

    # authors (plural, comma-separated — same free-text `Rule.author` field,
    # sent by ruleList.js's "select all matching" when person_mode='author')
    if payload.get('authors'):
        author_list = [a.strip() for a in payload['authors'].split(',') if a.strip()]
        if author_list:
            query = query.filter(or_(*[Rule.author.ilike(f"%{a}%") for a in author_list]))

    # editors (comma-separated) — the rule's owning User account (username or
    # first+last name), not the free-text `author` field. Mirrors filter_rules'
    # editor_names handling exactly so "select all matching" scopes the same
    # way the on-screen list did.
    if payload.get('editors'):
        editor_list = [e.strip() for e in payload['editors'].split(',') if e.strip()]
        if editor_list:
            editor_col = func.coalesce(User.username, func.concat(User.first_name, ' ', User.last_name))
            query = (query
                     .join(User, User.id == Rule.user_id)
                     .filter(or_(*[editor_col.ilike(f"%{e}%") for e in editor_list])))

    # user_id
    if payload.get('user_id'):
        query = query.filter(Rule.user_id == int(payload['user_id']))

    # sources (comma-separated string)
    if payload.get('sources'):
        src_list = [s.strip() for s in payload['sources'].split(',') if s.strip()]
        if src_list:
            query = query.filter(or_(*[Rule.source.ilike(f"%{s}%") for s in src_list]))

    # licenses (comma-separated string)
    if payload.get('licenses'):
        lic_list = [l.strip() for l in payload['licenses'].split(',') if l.strip()]
        if lic_list:
            query = query.filter(or_(*[Rule.license.ilike(f"%{l}%") for l in lic_list]))

    # vulnerabilities / CVEs (comma-separated string)
    if payload.get('vulnerabilities'):
        vuln_list = [v.strip() for v in payload['vulnerabilities'].split(',') if v.strip()]
        if vuln_list:
            query = query.filter(or_(*[Rule.cve_id.ilike(f'%"{v}"%') for v in vuln_list]))

    # filter rules that already have certain tags (comma-separated tag names)
    if payload.get('tags'):
        tag_names = [t.strip().lower() for t in payload['tags'].split(',') if t.strip()]
        if tag_names:
            found    = Tag.query.filter(func.lower(Tag.name).in_(tag_names)).all()
            tag_ids  = [t.id for t in found]
            if tag_ids:
                query = query.join(RuleTagAssociation, Rule.id == RuleTagAssociation.rule_id)\
                             .filter(RuleTagAssociation.tag_id.in_(tag_ids))\
                             .distinct()

    # "has at least one CVE / tag / license / ATT&CK technique" — same
    # semantics as the rule listing's toggles (rule_core.apply_presence_filters).
    from app.features.rule.rule_core import apply_presence_filters
    query = apply_presence_filters(
        query,
        has_cve=bool(payload.get('has_cve')),
        has_tags=bool(payload.get('has_tags')),
        has_license=bool(payload.get('has_license')),
        has_attack=bool(payload.get('has_attack')),
    )

    # sort
    sort_by = payload.get('sort_by', 'newest')
    if sort_by == 'oldest':
        query = query.order_by(Rule.creation_date.asc())
    elif sort_by == 'most_likes':
        query = query.order_by(Rule.vote_up.desc())
    elif sort_by == 'least_likes':
        query = query.order_by(Rule.vote_down.desc())
    else:
        query = query.order_by(Rule.creation_date.desc())

    return query


# ─── bulk_add_tag_to_rules ────────────────────────────────────────────────────

@register_handler('bulk_add_tag_to_rules')
def handle_bulk_add_tag_to_rules(job, app):
    payload = job.payload or {}
    tag_ids = payload.get('tag_ids', [])
    filters = payload.get('filters', {})
    user_id = payload.get('user_id')
    offset  = payload.get('_resume_offset', 0)

    if not tag_ids:
        raise ValueError("No tag_ids provided.")

    tags = Tag.query.filter(Tag.id.in_(tag_ids)).all()
    if not tags:
        raise ValueError("None of the provided tags were found.")
    tag_ids = [t.id for t in tags]   # only the tags that exist get linked

    tag_names = ', '.join(t.name for t in tags)
    rule_query = _build_rule_query(filters)

    # ── First run: compute total and log start ────────────────────────────────
    if job.total == 0:
        job.total = rule_query.count()
        db.session.commit()

        filter_desc = []
        if filters.get('search'):   filter_desc.append(f"search={filters['search']}")
        if filters.get('format'):   filter_desc.append(f"format={filters['format']}")
        if filters.get('rule_type'): filter_desc.append(f"format={filters['rule_type']}")
        if filters.get('author'):   filter_desc.append(f"author={filters['author']}")
        if filters.get('sources'):  filter_desc.append(f"source={filters['sources']}")
        if filters.get('rule_ids'): filter_desc.append(f"{len(filters['rule_ids'])} rule(s) manually selected")
        filter_str = ' · '.join(filter_desc) if filter_desc else 'all rules'

        log_job(job,
            f"Job started — {job.total} rule(s) targeted · tags: {tag_names} · filters: {filter_str}",
            level='info', event='started')

    # ── Resume: log that we are picking up where we left off ──────────────────
    elif offset > 0:
        log_job(job,
            f"Resuming from offset {offset} ({offset}/{job.total} already processed, "
            f"{job.progress_pct}% done)",
            level='info', event='resumed')

    if job.total == 0:
        log_job(job, "No rules matched the filters — nothing to do.", level='warning', event='done')
        return

    # ── Pre-load existing associations in one query ───────────────────────────
    existing = set(
        db.session.query(
            RuleTagAssociation.rule_id,
            RuleTagAssociation.tag_id,
        ).filter(
            RuleTagAssociation.tag_id.in_(tag_ids)
        ).all()
    )
    log_job(job,
        f"Loaded {len(existing)} existing association(s) to skip — starting bulk insert.",
        level='info', event='preload')

    batch_num   = 0
    total_added = 0
    added_at    = _now()

    while True:
        # ── Check cancel / pause ──────────────────────────────────────────────
        if _is_cancelled(job):
            log_job(job,
                f"Job cancelled at offset {offset} ({job.progress_pct}% done — "
                f"{total_added} association(s) added so far).",
                level='warning', event='cancelled')
            return

        if _should_pause(job):
            _save_offset(job, offset)
            db.session.commit()
            log_job(job,
                f"Job paused at offset {offset} ({job.progress_pct}% done — "
                f"{total_added} association(s) added so far). "
                f"Click Resume to continue.",
                level='info', event='paused')
            return

        # ── Fetch next batch of rule IDs (+ title/content/owner for history
        #    entries and contributor crediting) ──
        batch_rows = rule_query.with_entities(Rule.id, Rule.title, Rule.to_string, Rule.user_id) \
                                .offset(offset).limit(BATCH_SIZE).all()
        batch_ids = [r[0] for r in batch_rows]
        if not batch_ids:
            break

        # ── Build insert list — skip already-existing pairs ───────────────────
        to_insert = [
            {
                "uuid":     str(uuid_mod.uuid4()),
                "rule_id":  rule_id,
                "tag_id":   tag_id,
                "user_id":  user_id,
                "added_at": added_at,
            }
            for rule_id in batch_ids
            for tag_id  in tag_ids
            if (rule_id, tag_id) not in existing
        ]

        if to_insert:
            db.session.bulk_insert_mappings(RuleTagAssociation, to_insert)
            for row in to_insert:
                existing.add((row["rule_id"], row["tag_id"]))
            total_added += len(to_insert)

            # A bulk tag operation is otherwise invisible in a rule's own
            # history — the UI-driven quick_meta path records this, and a
            # caller shouldn't get weaker auditing just for using the bulk
            # job. One entry per rule that actually gained a tag here.
            #
            # old/new snapshot only needs the "tags" key: diff_rule_snapshots
            # renders it as a set difference (added = new - old), so an empty
            # old list + the names actually added to THIS rule is enough to
            # show "Tags added: x, y" correctly — no need to fetch every tag
            # already on the rule just to reproduce a value the diff discards.
            tag_name_by_id = {t.id: t.name for t in tags}
            added_names_by_rule = {}
            for row in to_insert:
                added_names_by_rule.setdefault(row["rule_id"], []).append(tag_name_by_id[row["tag_id"]])

            for rule_id, rule_title, rule_content, rule_owner_id in batch_rows:
                added_names = added_names_by_rule.get(rule_id)
                if not added_names:
                    continue
                create_rule_history({
                    "id": rule_id,
                    "title": rule_title,
                    "success": True,
                    "manual_submit": False,
                    "message": f"Bulk-tagged with: {tag_names}",
                    "new_content": rule_content,
                    "old_content": rule_content,
                    "old_snapshot": {"tags": []},
                    "new_snapshot": {"tags": sorted(added_names)},
                    "change_type": "metadata",
                    "analyzed_by_user_id": user_id,
                })
                # Credit whoever ran the bulk tag as a contributor — same
                # treatment a manual/quick_meta tag edit already gets — but
                # only when they don't already own the rule (no self-credit).
                if user_id and user_id != rule_owner_id:
                    add_contributor(user_id, rule_id)

            _refresh_quality_scores(added_names_by_rule.keys())

        offset    += len(batch_ids)
        batch_num += 1
        job.done   = offset
        _save_offset(job, offset)
        db.session.commit()

        # ── Periodic progress log ─────────────────────────────────────────────
        if batch_num % LOG_EVERY == 0:
            log_job(job,
                f"Progress: {job.done}/{job.total} rules ({job.progress_pct}%) — "
                f"{total_added} association(s) added so far.",
                level='info', event='progress')

    # ── Done ──────────────────────────────────────────────────────────────────
    log_job(job,
        f"Completed — {job.total} rule(s) processed, "
        f"{total_added} new association(s) created, "
        f"{len(existing) - total_added} skipped (already existed).",
        level='success', event='done')


# ─── bulk_remove_tag_from_rules ───────────────────────────────────────────────

@register_handler('bulk_remove_tag_from_rules')
def handle_bulk_remove_tag_from_rules(job, app):
    payload = job.payload or {}
    tag_ids = payload.get('tag_ids', [])
    filters = payload.get('filters', {})
    offset  = payload.get('_resume_offset', 0)

    tags = Tag.query.filter(Tag.id.in_(tag_ids)).all()
    tag_names = ', '.join(t.name for t in tags) if tags else str(tag_ids)

    rule_query = _build_rule_query(filters)

    if job.total == 0:
        job.total = rule_query.count()
        db.session.commit()

        filter_desc = []
        if filters.get('search'):   filter_desc.append(f"search={filters['search']}")
        if filters.get('format'):   filter_desc.append(f"format={filters['format']}")
        if filters.get('rule_type'): filter_desc.append(f"format={filters['rule_type']}")
        if filters.get('author'):   filter_desc.append(f"author={filters['author']}")
        if filters.get('sources'):  filter_desc.append(f"source={filters['sources']}")
        if filters.get('rule_ids'): filter_desc.append(f"{len(filters['rule_ids'])} rule(s) manually selected")
        filter_str = ' · '.join(filter_desc) if filter_desc else 'all rules'

        log_job(job,
            f"Job started — {job.total} rule(s) targeted · tags to remove: {tag_names} · filters: {filter_str}",
            level='info', event='started')

    elif offset > 0:
        log_job(job,
            f"Resuming from offset {offset} ({job.progress_pct}% done).",
            level='info', event='resumed')

    if job.total == 0:
        log_job(job, "No rules matched the filters — nothing to do.", level='warning', event='done')
        return

    all_rule_ids = [r[0] for r in rule_query.with_entities(Rule.id).all()]

    batch_num     = 0
    total_removed = 0

    while offset < len(all_rule_ids):
        if _is_cancelled(job):
            log_job(job,
                f"Job cancelled at offset {offset} ({job.progress_pct}% done — "
                f"{total_removed} association(s) removed so far).",
                level='warning', event='cancelled')
            return

        if _should_pause(job):
            _save_offset(job, offset)
            db.session.commit()
            log_job(job,
                f"Job paused at offset {offset} ({job.progress_pct}% done — "
                f"{total_removed} association(s) removed so far). "
                f"Click Resume to continue.",
                level='info', event='paused')
            return

        chunk = all_rule_ids[offset:offset + BATCH_SIZE]

        deleted = RuleTagAssociation.query.filter(
            RuleTagAssociation.rule_id.in_(chunk),
            RuleTagAssociation.tag_id.in_(tag_ids),
        ).delete(synchronize_session=False)

        if deleted:
            _refresh_quality_scores(chunk)

        offset        += len(chunk)
        batch_num     += 1
        total_removed += deleted
        job.done       = offset
        _save_offset(job, offset)
        db.session.commit()

        if batch_num % LOG_EVERY == 0:
            log_job(job,
                f"Progress: {job.done}/{job.total} rules ({job.progress_pct}%) — "
                f"{total_removed} association(s) removed so far.",
                level='info', event='progress')

    log_job(job,
        f"Completed — {job.total} rule(s) processed, "
        f"{total_removed} association(s) removed.",
        level='success', event='done')


# ─── compute_rule_quality_score ────────────────────────────────────────────────

@register_handler('compute_rule_quality_score')
def handle_compute_rule_quality_score(job, app):
    """Bulk (re)analyze rules for the quality-score dashboard — 'analyze all'
    or 'analyze selection' from the admin panel. Same shape as
    bulk_add_tag_to_rules: _build_rule_query() handles both 'rule_ids'
    (RuleList select-mode picks) and the full filter set (RuleList
    'select all matching filters')."""
    from app.features.rule.rule_quality.quality_score_core import build_batch_context, recompute_rule_quality_score

    payload = job.payload or {}
    filters = payload.get('filters', {})
    offset  = payload.get('_resume_offset', 0)

    rule_query = _build_rule_query(filters)

    if job.total == 0:
        job.total = rule_query.count()
        db.session.commit()

        filter_desc = []
        if filters.get('search'):    filter_desc.append(f"search={filters['search']}")
        if filters.get('format'):    filter_desc.append(f"format={filters['format']}")
        if filters.get('rule_type'): filter_desc.append(f"format={filters['rule_type']}")
        if filters.get('author'):    filter_desc.append(f"author={filters['author']}")
        if filters.get('sources'):   filter_desc.append(f"source={filters['sources']}")
        if filters.get('rule_ids'):  filter_desc.append(f"{len(filters['rule_ids'])} rule(s) manually selected")
        filter_str = ' · '.join(filter_desc) if filter_desc else 'all rules'

        log_job(job,
            f"Job started — {job.total} rule(s) targeted · filters: {filter_str}",
            level='info', event='started')
    elif offset > 0:
        log_job(job,
            f"Resuming from offset {offset} ({offset}/{job.total} already processed, "
            f"{job.progress_pct}% done)",
            level='info', event='resumed')

    if job.total == 0:
        log_job(job, "No rules matched the filters — nothing to do.", level='warning', event='done')
        return

    batch_num = 0
    analyzed  = 0

    while True:
        if _is_cancelled(job):
            log_job(job,
                f"Job cancelled at offset {offset} ({job.progress_pct}% done — {analyzed} rule(s) analyzed so far).",
                level='warning', event='cancelled')
            return

        if _should_pause(job):
            _save_offset(job, offset)
            db.session.commit()
            log_job(job,
                f"Job paused at offset {offset} ({job.progress_pct}% done — {analyzed} rule(s) analyzed so far). "
                f"Click Resume to continue.",
                level='info', event='paused')
            return

        batch = rule_query.offset(offset).limit(BATCH_SIZE).all()
        if not batch:
            break

        # One query per signal for the whole batch instead of ~5 per rule —
        # this is what made a full "analyze all" run take hours instead of
        # minutes at 300k+ rules.
        batch_context = build_batch_context([r.id for r in batch])
        for rule in batch:
            try:
                recompute_rule_quality_score(rule, commit=False, batch_context=batch_context)
                analyzed += 1
            except Exception as e:
                log_job(job, f"Failed to score rule #{rule.id} ({rule.title}): {e}",
                         level='error', event='rule_error')
        db.session.commit()

        offset    += len(batch)
        batch_num += 1
        job.done   = offset
        _save_offset(job, offset)
        db.session.commit()

        if batch_num % LOG_EVERY == 0:
            log_job(job,
                f"Progress: {job.done}/{job.total} rules ({job.progress_pct}%) — {analyzed} analyzed so far.",
                level='info', event='progress')

    log_job(job,
        f"Completed — {analyzed}/{job.total} rule(s) analyzed.",
        level='success', event='done')


# ─── delete_github_rules ──────────────────────────────────────────────────────

@register_handler('delete_github_rules')
def handle_delete_github_rules(job, app):
    """
    Soft-delete all rules from the given GitHub source URLs.
    Rules are moved to the trash (is_deleted=True) and can be restored by an admin.

    Payload:
        urls : list[str] — GitHub source URLs
    """
    import uuid as _uuid
    import datetime

    payload = job.payload or {}
    urls    = payload.get('urls', [])
    if not urls:
        raise ValueError("No URLs provided.")

    # Count active rules for these sources
    initial = Rule.query.filter(Rule.source.in_(urls), Rule.is_deleted == False).count()
    if job.total == 0:
        job.total = initial
        db.session.commit()
        log_job(job, f"Job started — {initial} rule(s) to move to trash from: {', '.join(urls)}",
                level='info', event='started')

    if initial == 0:
        log_job(job, "No active rules found — nothing to delete.", level='warning', event='done')
        return

    batch_uuid = payload.get('batch_uuid') or str(_uuid.uuid4())
    now        = datetime.datetime.now(tz=datetime.timezone.utc)
    created_by = job.created_by

    # Snapshot the exact rule ids about to be deleted BEFORE the bulk update,
    # so GithubRepo's aggregates (rule_count/formats/licenses/cve_count) can
    # be decremented by exactly what's about to change — see
    # github_repo_core.py's module docstring for the full write-site list.
    try:
        pre_ids = [r[0] for r in db.session.query(Rule.id).filter(
            Rule.source.in_(urls), Rule.is_deleted == False
        ).all()]
        from app.features.rule.github_repo_core import apply_deltas_for_rule_ids
        apply_deltas_for_rule_ids(pre_ids, sign=-1, is_deleted=False)
    except Exception:
        db.session.rollback()

    # Soft-delete in one bulk update
    updated = Rule.query.filter(Rule.source.in_(urls), Rule.is_deleted == False).update(
        {"is_deleted": True, "deleted_at": now, "deleted_by_id": created_by, "delete_batch_uuid": batch_uuid},
        synchronize_session=False,
    )
    db.session.commit()

    job.done = updated
    db.session.commit()

    log_job(job, f"Completed — {updated} rule(s) moved to trash (batch: {batch_uuid[:8]}).",
            level='success', event='done')


# ─── github_repo_resync ───────────────────────────────────────────────────────

@register_handler('github_repo_resync')
def handle_github_repo_resync(job, app):
    """Full recompute of the GithubRepo registry from Rule (+ RuleSimilarity
    for conflicts) — the same correctness backstop as the GitHub Sources
    page's admin "Resync" button, wrapped as a schedulable/background job
    (see app.features.rule.github_repo_core.rebuild_github_repos_from_rules
    for the write-site list this repairs drift against)."""
    log_job(job, 'Resyncing git repository registry from current rule data…', level='info', event='start')
    from app.features.rule.github_repo_core import rebuild_github_repos_from_rules
    result = rebuild_github_repos_from_rules()
    job.total = result['repos']
    job.done  = result['repos']
    db.session.commit()
    log_job(job, f"Done — {result['repos']} repo(s), {result['rules_counted']} rule(s) counted.",
            level='success', event='done')


# ─── relink_rules ──────────────────────────────────────────────────────────────

# Formats whose rules link to each other automatically: Wazuh (if_sid /
# if_matched_sid parents), Kunai (shared hash), YARA (rules a condition names).
RELINK_FORMATS = ('wazuh', 'kunai', 'yara')


@register_handler('relink_rules')
def handle_relink_rules(job, app):
    """Look again for the links between rules already in the database — the
    same detection an import runs, for rules imported before their parent
    (Wazuh), in another import than their peers (Kunai) or before the rule
    they name (YARA). Only adds links: existing ones (manual or automatic)
    are kept and never duplicated.

    Payload: formats (list, default all of RELINK_FORMATS), source (optional,
    a repository URL — only that source's rules).
    """
    from app.core.db_class.rule import Rule
    from app.core.db_class.rule_relation import RuleRelation
    from app.features.rule.rule_core import _active
    from app.features.rule.rule_format.abstract_rule_type.rule_type_abstract import RuleType, load_all_rule_formats
    from app.features.rule.rule_format.available_format.yara_format import sync_yara_dependency_relations
    from app.features.rule_relation.rule_relation_core import resolve_and_link_relations

    payload = job.payload or {}
    formats = [f for f in (payload.get('formats') or RELINK_FORMATS) if f in RELINK_FORMATS]
    source = (payload.get('source') or '').strip() or None
    if not formats:
        log_job(job, 'No format to relink.', level='error', event='failed')
        job.status, job.error = 'failed', 'No format to relink.'
        db.session.commit()
        return

    load_all_rule_formats()
    instances = {ri.format: ri for ri in (cls() for cls in RuleType.__subclasses__()) if ri.format in formats}

    query = _active().filter(Rule.format.in_(formats))
    if source:
        query = query.filter(Rule.source == source)
    rule_ids = [rid for (rid,) in query.with_entities(Rule.id).order_by(Rule.format, Rule.id).all()]
    job.total = len(rule_ids)
    db.session.commit()
    links_before = RuleRelation.query.count()
    log_job(job, f"Looking for links between {len(rule_ids)} rule(s) — {', '.join(formats)}"
                 f"{f' from {source}' if source else ''}…", level='info', event='start')

    # One map for the whole run: Kunai rules sharing a hash are linked even
    # when they came in through different imports.
    correlation_seen = {}
    errors = 0
    for i, rule_id in enumerate(rule_ids, start=1):
        if i % 50 == 0 and _is_cancelled(job):
            log_job(job, f'Cancelled after {job.done}/{job.total} rule(s).', level='warning', event='cancelled')
            return
        rule = db.session.get(Rule, rule_id)
        try:
            if rule.format == 'yara':
                sync_yara_dependency_relations(rule)
            elif rule.format in instances:
                metadata = {'format': rule.format, 'source': rule.source, 'title': rule.title,
                            'github_path': rule.github_path, 'branch': rule.branch}
                resolve_and_link_relations(instances[rule.format], rule.to_string or '', metadata, rule,
                                           correlation_seen)
        except Exception as e:
            db.session.rollback()
            errors += 1
            if errors <= 20:
                log_job(job, f'Rule {rule_id} ({rule.format}) skipped: {str(e)[:200]}', level='warning', event='progress')
        job.done = i
        if i % 50 == 0 or i == len(rule_ids):
            db.session.commit()
            if i % 500 == 0:
                log_job(job, f'{i}/{len(rule_ids)} — {RuleRelation.query.count() - links_before} new link(s) so far.',
                        level='info', event='progress')

    created = RuleRelation.query.count() - links_before
    log_job(job, f'Done — {created} new link(s) across {len(rule_ids)} rule(s)'
                 f"{f', {errors} rule(s) skipped on an error' if errors else ''}.",
            level='warning' if errors else 'success', event='done')


# ─── github_sync_schedule_launch / clear_caches (Workflows) ───────────────────

@register_handler('github_sync_schedule_launch')
def handle_github_sync_schedule_launch(job, app):
    """A Workflows task: run one Git sync schedule now (its update check, accept / add-new rules
    as the schedule says), like its own timer does — the same GithubSyncRun and the same
    handler (github_sync_schedule_run), in this job. Payload: schedule_uuid."""
    from app.core.db_class.git import GithubSyncRun, GithubSyncSchedule
    import datetime as _dt
    import uuid as _uuid
    schedule_uuid = (job.payload or {}).get('schedule_uuid')
    schedule = GithubSyncSchedule.query.filter_by(uuid=schedule_uuid).first() if schedule_uuid else None
    if not schedule or not schedule.repos:
        msg = 'Sync schedule not found.' if not schedule else f'"{schedule.title}" has no repository.'
        log_job(job, msg, level='error', event='failed')
        job.status, job.error = 'failed', msg
        db.session.commit()
        return
    run = GithubSyncRun(uuid=str(_uuid.uuid4()), schedule_id=schedule.id, status='pending', job_uuid=job.uuid)
    db.session.add(run)
    schedule.last_run_at = _dt.datetime.utcnow()
    job.total = len(schedule.repos)
    job.payload = {**(job.payload or {}), 'run_uuid': run.uuid}
    db.session.commit()
    log_job(job, f'Running the sync schedule "{schedule.title}" ({len(schedule.repos)} repositories)…',
            level='info', event='start')
    return handle_github_sync_schedule_run(job, app)


@register_handler('git_repo_metadata')
def handle_git_repo_metadata(job, app):
    """Details of the Git sources read from their host (github_repo_meta.py): description, owner's
    picture (stored locally), stars, topics… Payload: urls (list, default every source),
    only_missing (bool), wait_for_repo (bool — right after an import: wait until its first rules
    have created the source's row)."""
    import time as _time
    from app.core.db_class.git import GithubRepo
    from app.features.rule.github_repo_meta import refresh_many
    payload = job.payload or {}
    urls = payload.get('urls') or None
    if urls and payload.get('wait_for_repo'):
        for _ in range(120):  # up to 10 minutes
            if GithubRepo.query.filter(GithubRepo.url.in_(urls)).count():
                break
            _time.sleep(5)
            db.session.expire_all()
    log_job(job, f"Reading the details of {len(urls) if urls else 'every'} Git source(s) from their host…",
            level='info', event='start')

    def _progress(done, total):
        job.total, job.done = total, done
        db.session.commit()

    result = refresh_many(urls, only_missing=bool(payload.get('only_missing')), progress_cb=_progress,
                          log_cb=lambda m: log_job(job, m, level='warning', event='progress'))
    if result['rate_limited']:
        reset = f" — resets at {result['reset_at']}" if result['reset_at'] else ''
        log_job(job, f"Stopped at the host's API rate limit after {result['done']}/{result['total']} source(s){reset}. "
                     f"Run it again later (\"only missing\" to skip the done ones).", level='warning', event='done')
    elif not result['total']:
        log_job(job, "Nothing to fetch — every Git source already has its details. Use \"Refresh every "
                     "repository's details\" to read them all again.", level='success', event='done')
    else:
        log_job(job, f"Done — {result['ok']} source(s) updated, {result['failed']} without details "
                     f"(host unreachable, private repository…).", level='success', event='done')


@register_handler('compute_repo_quality')
def handle_compute_repo_quality(job, app):
    """Quality score of the Git sources (github_repo_quality.py) — all, or the CIRCL ones."""
    from app.core.db_class.git import GithubRepo
    from app.features.rule.github_repo_quality import recompute
    scope = (job.payload or {}).get('scope') or 'all'
    query = GithubRepo.query
    if scope == 'circl':
        query = query.filter(GithubRepo.circl_badge.is_(True))
    repos = query.order_by(GithubRepo.id).all()
    job.total = len(repos)
    db.session.commit()
    log_job(job, f'Scoring {len(repos)} Git source(s)…', level='info', event='started')
    for i, repo in enumerate(repos, 1):
        try:
            score = recompute(repo)
            if i <= 50 or i % 50 == 0:
                log_job(job, f'{repo.url} — {score if score is not None else "no rule"}', level='info')
        except Exception as e:
            db.session.rollback()
            log_job(job, f'{repo.url} failed: {e}', level='warning')
        job.done = i
        db.session.commit()
    log_job(job, f'{len(repos)} Git source(s) scored.', level='success', event='done')


@register_handler('clear_caches')
def handle_clear_caches(job, app):
    """A Workflows task, typically last: empty the caches (home figures, stats, cached pages,
    leaderboard) so what the workflow changed shows right away. Payload: none."""
    from app import cache
    cache.clear()
    job.total = job.done = 1
    db.session.commit()
    log_job(job, 'Caches cleared: pages and figures are computed again on their next visit.',
            level='success', event='done')


@register_handler('similar_rules_scan')
def handle_similar_rules_scan(job, app):
    """A Workflows task: the similar-rules analysis of Admin → Similar rules, same code and same
    parameters as its buttons ('New rules only' → {mode: new_only}, 'Full scan' → {mode: all}).
    Waits for the run (it works in threads), polling its status like the progress page does —
    status() is also what lets the run finish and save its figures. Payload: {scope}."""
    import time
    from app.core.db_class.user import User
    from app.features.rule.utils.similar_rules import similarity_class as SimilarityModel
    scope = (job.payload or {}).get('scope') or 'new_only'
    if scope not in ('new_only', 'all'):
        return _action_fail(job, f'Unknown scope {scope!r} (new_only or all).')
    user = db.session.get(User, job.created_by) if job.created_by else None
    if user is None:
        user = User.query.filter_by(admin=True).order_by(User.id).first()
    if user is None:
        return _action_fail(job, 'No user to run the analysis as.')
    params = {'mode': scope, 'selected_ids': []} if scope == 'all' else {'mode': 'new_only'}
    session = SimilarityModel.Similarity_class(user, 'Update similar rules (workflow)', mode='filter', params=params)
    SimilarityModel.sessions.append(session)
    session.start()
    log_job(job, f'Similarity analysis started ({"every rule" if scope == "all" else "new rules only"}) — '
                 f'/rule/similar_loading/{session.uuid}', event='progress')
    deadline = time.time() + 6 * 3600
    st = session.status()
    while not st.get('stopped') and time.time() < deadline:
        if session.stopped and session not in SimilarityModel.sessions:
            break                          # ended on its own (nothing to scan, or an error) — never wait 6 h for it
        time.sleep(2)
        st = session.status()
        job.total, job.done = st.get('total_jobs') or 0, st.get('complete') or 0
        db.session.commit()
    if not st.get('stopped') and time.time() >= deadline:
        session.stop()
        return _action_fail(job, 'The similarity analysis did not finish within 6 hours — stopped.')
    if session.status_message.startswith('Error'):
        return _action_fail(job, f'Similarity analysis failed: {session.status_message}')
    job.total = job.done = max(1, st.get('total_jobs') or 0)
    db.session.commit()
    log_job(job, f"Similarity analysis done: {st.get('total', 0)} rule(s) scanned, "
                 f"{st.get('similar_pairs_found', 0)} new similar pair(s).", level='success', event='done')


@register_handler('cache_refresh_rules')
def handle_cache_refresh_rules(job, app):
    """A Workflows task: every rule page / list / API answer gets a new cache key (Admin → Cache)."""
    from app.features.admin.cache import cache_core
    cache_core.refresh_all_rules()
    job.total = job.done = 1
    db.session.commit()
    log_job(job, 'Rule caches refreshed: every rule page and list is computed again on its next visit.',
            level='success', event='done')


@register_handler('cache_warm_rules')
def handle_cache_warm_rules(job, app):
    """A Workflows task: render the most voted rule pages as an anonymous visitor (fills the page cache).
    Payload: {limit}."""
    from app.features.admin.cache import cache_core
    from app.core.utils.page_cache import enabled
    if not enabled():
        job.total = job.done = 0
        db.session.commit()
        log_job(job, 'App cache is off (setting cache.enabled): nothing to warm.', level='warning', event='done')
        return
    limit = (job.payload or {}).get('limit') or 200
    done, failed = cache_core.warm_rules(limit)
    job.total, job.done = done + failed, done
    db.session.commit()
    log_job(job, f'{done} rule page(s) warmed' + (f', {failed} failed' if failed else '') + '.',
            level='success' if not failed else 'warning', event='done')


# ─── Workflows actions: email, notification, log, webhook (not jobs on rules) ──
# Their messages take {variables} — see app/features/admin/task_scheduler/actions.py.

def _action_setup(job):
    from flask import current_app
    from app.features.admin.task_scheduler import actions
    ctx = actions.run_context(job)
    base = current_app.config.get('INSTANCE_PUBLIC_URL') or ''
    return actions, ctx, actions.variables(ctx, base), (job.payload or {})


def _action_fail(job, msg):
    job.status, job.error = 'failed', msg
    db.session.commit()
    log_job(job, msg, level='error', event='failed')


@register_handler('action_email')
def handle_action_email(job, app):
    """Send an email (recipients: the workflow's alert addresses and its editor, plus the ones given)."""
    from flask_mail import Message
    from markupsafe import escape
    from app import mail
    from app.core.utils.mail_status import is_email_available
    actions, ctx, values, p = _action_setup(job)
    if not is_email_available():
        return _action_fail(job, 'Email is not configured on this instance (Admin → Settings → Mail).')
    recipients = [e.strip() for e in re.split(r'[,;\s]+', p.get('to') or '') if re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', e.strip())]
    wf = ctx.get('workflow')
    if p.get('to_workflow_recipients', True) and wf:
        from app.features.admin.task_scheduler.notifications import editor_wants
        if editor_wants(wf, 'task_alerts'):
            recipients.append(wf.editor.email)
        recipients += list(wf.notify_emails or [])
    recipients = list(dict.fromkeys(recipients))[:20]
    if not recipients:
        return _action_fail(job, 'No recipient.')
    subject = actions.render(p.get('subject') or '[Rulezet] {workflow}: {task}', values)[:200]
    body = actions.render(p.get('message') or '', values)
    msg = Message(subject, recipients=recipients)
    msg.body = body
    msg.html = ('<div style="font-family:Segoe UI,Arial,sans-serif;max-width:600px;margin:0 auto;border:1px solid #eee;border-radius:12px;overflow:hidden">'
                f'<div style="background:#0d6efd;color:#fff;padding:18px 24px;font-size:18px;font-weight:700">{escape(subject)}</div>'
                f'<div style="padding:24px;line-height:1.6;color:#333">{escape(body).replace(chr(10), "<br>")}</div>'
                f'<div style="padding:12px 24px;background:#f8f9fa;font-size:12px;color:#888">Workflow <a href="{escape(values["link"])}">{escape(values["workflow"])}</a> — {escape(values["date"])} {escape(values["time"])}</div></div>')
    try:
        mail.send(msg)
    except Exception as e:
        return _action_fail(job, f'Email not sent: {str(e)[:200]}')
    job.total = job.done = 1
    db.session.commit()
    log_job(job, f'Email "{subject}" sent to {len(recipients)} recipient(s).', level='success', event='done')


@register_handler('action_notify')
def handle_action_notify(job, app):
    """A notification in the bell of every admin (or of the workflow's editor only)."""
    from app.features.notification.notification_core import create_notification, _get_all_admin_ids
    actions, ctx, values, p = _action_setup(job)
    title = actions.render(p.get('title') or '{workflow}: {task}', values)[:200]
    body = actions.render(p.get('message') or '', values)[:2000] or None
    wf = ctx.get('workflow')
    users = [wf.editor_id] if p.get('only_editor') and wf else _get_all_admin_ids()
    for uid in users:
        create_notification(uid, 'workflow_action', title, body=body,
                            link=f'/admin/tasks/{wf.uuid}' if wf else '/admin/tasks/', icon='fa-solid fa-diagram-project')
    job.total = job.done = 1
    db.session.commit()
    log_job(job, f'Notification "{title}" sent to {len(users)} admin(s).', level='success', event='done')


@register_handler('action_log')
def handle_action_log(job, app):
    """A line in the activity log (Admin → Logs): what happened, written by the workflow."""
    from app.core.utils.activity_log import log_activity
    actions, ctx, values, p = _action_setup(job)
    text = actions.render(p.get('message') or '{workflow}: {status}', values)[:1000]
    wf = ctx.get('workflow')
    log_activity('admin.workflow_note', text, target_type='admin_workflow',
                 target_uuid=wf.uuid if wf else None, icon='fa-solid fa-pen-to-square', is_public=False)
    job.total = job.done = 1
    db.session.commit()
    log_job(job, f'Written to the activity log: {text[:200]}', level='success', event='done')


@register_handler('action_check')
def handle_action_check(job, app):
    """A gate: counts one of the instance's figures and succeeds only if the condition holds —
    tasks chained "If it succeeds" go on, "If it fails" ones take the other road."""
    actions, ctx, values, p = _action_setup(job)
    metric, op = p.get('metric'), p.get('operator') or 'gt'
    if metric not in actions.FIGURES or op not in actions.OPERATORS:
        return _action_fail(job, 'Unknown figure or comparison.')
    try:
        threshold = int(str(p.get('value', '0')).strip())
    except ValueError:
        return _action_fail(job, 'The value to compare with must be a whole number.')
    count = actions.figure(metric)
    sign, compare = actions.OPERATORS[op]
    label = actions.FIGURES[metric][0]
    job.total = job.done = 1
    if not compare(count, threshold):
        return _action_fail(job, f'{label}: {count} — condition {sign} {threshold} not met.')
    db.session.commit()
    log_job(job, f'{label}: {count} {sign} {threshold} — condition met.', level='success', event='done')


@register_handler('action_webhook')
def handle_action_webhook(job, app):
    """POST a JSON message to a public https URL (Slack / Mattermost / Teams incoming webhook,
    or any service): {"text": message, "workflow", "task", "status", "failed_tasks", "link"}."""
    import requests as _req
    actions, ctx, values, p = _action_setup(job)
    url = (p.get('url') or '').strip()
    err = actions.public_https_url(url)
    if err:
        return _action_fail(job, f'Webhook refused: {err}')
    payload = {'text': actions.render(p.get('message') or '{workflow}: {task} — {status}', values)[:4000],
               'workflow': values['workflow'], 'task': values['task'], 'status': values['status'],
               'failed_tasks': values['failed_tasks'], 'link': values['link']}
    try:
        res = _req.post(url, json=payload, timeout=15, allow_redirects=False,
                        headers={'User-Agent': 'Rulezet-Workflows'})
    except Exception as e:
        return _action_fail(job, f'Webhook not reached: {str(e)[:200]}')
    if res.status_code >= 300:
        return _action_fail(job, f'Webhook answered {res.status_code}.')
    job.total = job.done = 1
    db.session.commit()
    log_job(job, f'Webhook called ({res.status_code}).', level='success', event='done')


# ─── submodules_update (Workflows) ─────────────────────────────────────────────

# Data submodules a workflow may update (never code: the editor / tester / validation float with
# manage.py update, on purpose, not from a scheduled task)
def list_submodules():
    """{name: (path, initialized)} for every submodule of this checkout (git submodule status) —
    the choices of the Workflows "Submodules — update" task; the name is the last path segment."""
    out = {}
    try:
        res = subprocess.run(['git', 'submodule', 'status'], capture_output=True, text=True, timeout=15, cwd=os.getcwd())
        for line in res.stdout.splitlines():
            parts = line[1:].split() if line else []
            if len(parts) >= 2:
                out[parts[1].rstrip('/').split('/')[-1]] = (parts[1], line[0] != '-')
    except Exception:
        pass
    return out


@register_handler('submodules_update')
def handle_submodules_update(job, app):
    """A Workflows task: pull the latest commit of the chosen submodules
    (git submodule update --init --remote --merge) — data (MISP taxonomies / galaxies,
    MITRE CTI) or code (rulezet-editor, rulezet-tester…, a restart picks it up).
    Payload: names (submodule names, see list_submodules — anything else is ignored)."""
    known = list_submodules()
    names = [n for n in ((job.payload or {}).get('names') or []) if n in known]
    if not names:
        log_job(job, 'No submodule chosen (or none of the chosen ones exists any more).', level='error', event='failed')
        job.status, job.error = 'failed', 'No submodule chosen.'
        db.session.commit()
        return
    job.total, job.done = len(names), 0
    db.session.commit()
    failed = []
    for name in names:
        log_job(job, f'Updating {name}…', level='info', event='progress')
        try:
            res = subprocess.run(['git', 'submodule', 'update', '--init', '--remote', '--merge', '--', known[name][0]],
                                 capture_output=True, text=True, timeout=1800, cwd=os.getcwd())
            if res.returncode != 0:
                failed.append(name)
                log_job(job, f'{name}: {(res.stderr or res.stdout).strip()[-300:]}', level='warning', event='progress')
        except Exception as e:
            failed.append(name)
            log_job(job, f'{name}: {str(e)[:200]}', level='warning', event='progress')
        job.done += 1
        db.session.commit()
    if failed:
        job.status, job.error = 'failed', f"Failed: {', '.join(failed)}"
        db.session.commit()
        log_job(job, f"Done with errors — {', '.join(failed)} not updated.", level='error', event='failed')
    else:
        log_job(job, f"Up to date: {', '.join(names)}.", level='success', event='done')


# ─── bad_rules_retry ───────────────────────────────────────────────────────────

@register_handler('bad_rules_retry')
def handle_bad_rules_retry(job, app):
    """Try every bad rule again, what "Edit" of a bad rule does by hand, for all of them:

    - YARA "undefined identifier X" where X is another rule's name (a condition naming a rule,
      `condition: Macho and …`): find the rule(s) it names on this instance — several if needed —,
      compile them together and, if it compiles, import the bad rule linked to them (depends_on),
      like the relink job does for rules already in the database;
    - any format: validate the rule again as it is — a validator fixed since the import, or a rule it
      needed imported since, makes it valid; it is imported for its owner. When it still fails, its
      error message is refreshed.
    A bad rule whose content is already a rule is removed from the bad rules (duplicate).

    Payload: formats (list, empty = every format), link_dependencies (bool, YARA, default true),
    source (optional repository URL).
    """
    import yara
    from sqlalchemy import func
    from app.core.db_class.rule import InvalidRuleModel
    from app.features.rule.rule_format.available_format.yara_format import (
        extract_undefined_identifier, find_missing_dependency_rule,
    )
    from app.features.rule.rule_format.main_format import (
        import_bad_rule_with_dependency, process_and_import_fixed_rule,
    )
    from app.features.rule.rule_format.abstract_rule_type.rule_type_abstract import load_all_rule_formats

    payload = job.payload or {}
    formats = [str(f).lower() for f in (payload.get('formats') or []) if str(f).strip()]
    link = payload.get('link_dependencies', True) not in (False, 'false', 0)
    source = (payload.get('source') or '').strip() or None

    load_all_rule_formats()
    q = InvalidRuleModel.query
    if formats:
        q = q.filter(func.lower(InvalidRuleModel.rule_type).in_(formats))
    if source:
        q = q.filter(InvalidRuleModel.url == source)
    ids = [i for (i,) in q.with_entities(InvalidRuleModel.id).order_by(InvalidRuleModel.id).all()]
    job.total = len(ids)
    db.session.commit()
    log_job(job, f"Trying {len(ids)} bad rule(s) again — {', '.join(formats) if formats else 'every format'}"
                 f"{f' from {source}' if source else ''}"
                 f"{' (YARA: linking the rules a condition names)' if link else ''}…", level='info', event='start')

    imported = linked = duplicates = still_bad = skipped = 0
    for n, bad_id in enumerate(ids, start=1):
        if n % 25 == 0 and _is_cancelled(job):
            log_job(job, f'Cancelled after {job.done}/{job.total} bad rule(s).', level='warning', event='cancelled')
            return
        bad = db.session.get(InvalidRuleModel, bad_id)
        job.done = n
        if not bad or not bad.raw_content or not bad.user:
            skipped += 1
            continue
        owner, content, fmt = bad.user, bad.raw_content, (bad.rule_type or '').lower()
        try:
            # 1. YARA: a condition naming other rules — compile with them, add them one by one
            if fmt == 'yara' and link and 'undefined identifier' in (bad.error_message or ''):
                deps = []
                for _ in range(8):
                    try:
                        yara.compile(source='\n\n'.join([d.to_string or '' for d in deps] + [content]), includes=False)
                        break
                    except yara.SyntaxError as e:
                        name = extract_undefined_identifier(str(e))
                        dep = find_missing_dependency_rule(name, bad) if name else None
                        if not dep or dep in deps:
                            deps = []
                            break
                        deps.append(dep)
                if deps:
                    title = bad.file_name
                    ok, msg, rule = import_bad_rule_with_dependency(bad, content, deps, owner)
                    if ok and msg == 'DUPLICATE_REDIRECT':
                        duplicates += 1
                    elif ok:
                        linked += 1
                        log_job(job, f'Imported "{rule.title}" linked to {", ".join(d.title for d in deps)}.',
                                level='success', event='progress')
                    else:
                        still_bad += 1
                        if still_bad <= 20:
                            log_job(job, f'{title}: {str(msg)[:200]}', level='warning', event='progress')
                    continue
            # 2. any format: validate again as it is
            ok, msg, rule = process_and_import_fixed_rule(bad, content, user=owner)
            if ok:
                imported += 1
            elif db.session.get(InvalidRuleModel, bad_id) is None:
                duplicates += 1          # already a rule: the bad rule entry was removed
            else:
                still_bad += 1
        except Exception as e:
            db.session.rollback()
            still_bad += 1
            if still_bad <= 20:
                log_job(job, f'Bad rule {bad_id} ({fmt}): {str(e)[:200]}', level='warning', event='progress')
        if n % 25 == 0:
            db.session.commit()
            if n % 250 == 0:
                log_job(job, f'{n}/{len(ids)} — {imported + linked} imported so far.', level='info', event='progress')
    db.session.commit()
    log_job(job, f'Done — {imported + linked} bad rule(s) imported ({linked} linked to the rules they name, '
                 f'{imported} valid as they are), {duplicates} already rules (removed from the bad rules), '
                 f'{still_bad} still bad (error refreshed){f", {skipped} skipped (no content or owner)" if skipped else ""}.',
            level='success', event='done')


# ─── git_cache_pull ────────────────────────────────────────────────────────────

@register_handler('git_cache_pull')
def handle_git_cache_pull(job, app):
    """`git pull` every clone kept in the clone cache (Manage Git → Git tokens
    & hosts → Pull all), so the next re-import or update reads the latest
    files. Holds the cache exclusively: refused while an import / update is
    reading a clone, and imports / updates started meanwhile wait for it."""
    import os as _os
    from app.features.rule.rule_format.utils_format.utils_import_update import (
        RULES_GITHUB_DIR, git_pull_repo, list_cached_clones, repo_cache_exclusive,
    )
    with repo_cache_exclusive() as free:
        if not free:
            retry_later(job, 'A Git import or update is using the cache right now.')
            return
        clones = list_cached_clones()
        job.total = len(clones)
        db.session.commit()
        log_job(job, f'Pulling {len(clones)} cached clone(s)…', level='info', event='start')
        failed = 0
        for path in clones:
            if _is_cancelled(job):
                log_job(job, f'Cancelled after {job.done}/{job.total}.', level='warning', event='cancelled')
                return
            name = _os.path.relpath(path, RULES_GITHUB_DIR)
            if git_pull_repo(path):
                log_job(job, f'{name} — up to date', level='info', event='progress')
            else:
                failed += 1
                log_job(job, f'{name} — could not be refreshed (repository gone, token rejected or branch removed) — it will be cloned again on its next import',
                        level='warning', event='progress')
            job.done += 1
            db.session.commit()
    level = 'warning' if failed else 'success'
    log_job(job, f'Done — {len(clones) - failed} pulled, {failed} failed.', level=level, event='done')


# ─── github_import ─────────────────────────────────────────────────────────────

@register_handler('github_import')
def handle_github_import(job, app):
    """Import every rule of a git repository — the GitHub Import page's
    import (clone → scan → validate/import, bad rules kept for review,
    result stored in the import history), as a background/schedulable job.
    Runs the same Session_class with its worker threads and mirrors its
    counters into the job's progress, so a re-run on a schedule just adds
    whatever is new in the repo (existing rules are skipped as duplicates).

    Payload: url (required), branch, license, is_generic_source.
    """
    import time as _time
    from app.features.rule.rule_from_github.import_rule import session_class as SessionModel
    from app.features.rule.rule_format.utils_format.utils_import_update import (
        clone_or_access_repo, github_repo_metadata, generic_repo_metadata, valider_repo_github,
    )

    payload    = job.payload or {}
    repo_url   = (payload.get('url') or '').strip()
    branch     = (payload.get('branch') or '').strip() or None
    license_   = (payload.get('license') or '').strip() or None
    is_generic = bool(payload.get('is_generic_source'))

    def _fail(message):
        log_job(job, message, level='error', event='failed')
        job.status = 'failed'
        job.error  = message
        db.session.commit()

    if not valider_repo_github(repo_url, is_generic_source=is_generic):
        return _fail(f'Invalid repository URL: {repo_url or "(empty)"}')

    user = User.query.get(job.created_by)
    if not user:
        return _fail('The user who launched this import no longer exists.')

    branch_label = f' (branch {branch})' if branch else ''
    log_job(job, f'Cloning {repo_url}{branch_label}…', level='info', event='start')
    repo_dir, _ = clone_or_access_repo(repo_url, branch=branch, is_generic_source=is_generic)
    if not repo_dir:
        return _fail('Failed to clone or access the repository.')

    try:
        info = (generic_repo_metadata(repo_url, license_, user) if is_generic
                else github_repo_metadata(repo_url, license_))
    except Exception as e:
        return _fail(f'Could not read the repository metadata: {e}')
    if branch:
        info['branch'] = branch
    if payload.get('force_format'):
        info['force_format'] = str(payload['force_format']).strip().lower()   # checked by the import (#9)

    session = SessionModel.Session_class(repo_dir, user, info)
    log_job(job, 'Scanning the repository for rules…', level='info', event='scan')
    session.start(app_obj=app, user_obj=user)
    job.total = session.total
    db.session.commit()
    log_job(job, f'Found {session.total} rule(s) — importing.', level='info', event='progress')

    log_activity("github.import_started",
                 f"Started Git import from '{repo_url}'{branch_label} (scheduled task)",
                 target_type="github_import", target_uuid=session.uuid,
                 extra={"url": repo_url, "branch": branch, "job_uuid": job.uuid},
                 is_public=True, icon="fa-brands fa-github", actor_id=user.id)

    last_report = 0
    while not session._save_done.wait(timeout=2):
        if _is_cancelled(job):
            session.jobs.queue.clear()   # workers drain and finalize on their own
            session._save_done.wait(timeout=60)
            log_job(job, f'Cancelled — {session.imported} imported, {session.skipped} skipped, '
                         f'{session.bad_rules} bad before stopping.', level='warning', event='cancelled')
            return
        job.done = session.imported + session.skipped + session.bad_rules
        db.session.commit()
        if _time.monotonic() - last_report > 15:
            last_report = _time.monotonic()
            log_job(job, f'{job.done}/{job.total} — {session.imported} imported, {session.skipped} skipped, '
                         f'{session.bad_rules} bad.', level='info', event='progress')

    job.done = job.total
    db.session.commit()
    level = 'warning' if session.bad_rules and not session.imported else 'success'
    log_job(job, f'Done — {session.imported} imported, {session.skipped} skipped (already there), '
                 f'{session.bad_rules} bad rule(s) kept for review. Details in the Git import history.',
            level=level, event='done')
    from app.features.rule.github_repo_meta_jobs import queue_meta_refresh
    queue_meta_refresh([repo_url], job.created_by)


# ─── feed_sync ─────────────────────────────────────────────────────────────────

FEED_MAX_BYTES = 100 * 1024 * 1024
_FEED_EXT = {'yara': '.yar', 'sigma': '.yml', 'suricata': '.rules', 'sagan': '.rules', 'zeek': '.zeek',
             'wazuh': '.xml', 'crs': '.conf', 'nse': '.nse', 'kql': '.kql'}


def _feed_public_url(url):
    """https only, and a host that resolves to public addresses: the server fetches it (SSRF gate)."""
    import ipaddress
    import socket
    from urllib.parse import urlparse
    parts = urlparse(url or '')
    if parts.scheme != 'https' or not parts.hostname or parts.username or parts.password:
        return False
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port or 443, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            return False
    return True


def _feed_download(url, data=None):
    """The feed's bytes (POST when `data`), at most FEED_MAX_BYTES; raises on any problem."""
    import requests
    if not _feed_public_url(url):
        raise ValueError(f'refused URL (https and a public host only): {url}')
    method = requests.post if data is not None else requests.get
    with method(url, data=data, timeout=120, stream=True, allow_redirects=False,
                headers={'User-Agent': 'Rulezet rule feed sync'}) as r:
        r.raise_for_status()
        chunks, size = [], 0
        for chunk in r.iter_content(1024 * 1024):
            size += len(chunk)
            if size > FEED_MAX_BYTES:
                raise ValueError(f'feed larger than {FEED_MAX_BYTES // (1024 * 1024)} MB')
            chunks.append(chunk)
    return b''.join(chunks)


def _run_feed_session(job, app, rules_dir, user, info, label):
    """The Git import's pipeline (Session_class) on a folder of downloaded rules."""
    from app.features.rule.rule_from_github.import_rule import session_class as SessionModel
    session = SessionModel.Session_class(rules_dir, user, info)
    log_job(job, 'Scanning the feed for rules…', level='info', event='scan')
    session.start(app_obj=app, user_obj=user)
    job.total = session.total
    db.session.commit()
    log_job(job, f'Found {session.total} rule(s) — importing.', level='info', event='progress')
    while not session._save_done.wait(timeout=2):
        if _is_cancelled(job):
            session.jobs.queue.clear()
            session._save_done.wait(timeout=60)
            log_job(job, f'Cancelled — {session.imported} imported, {session.skipped} skipped.', level='warning', event='cancelled')
            return
        job.done = session.imported + session.skipped + session.bad_rules
        db.session.commit()
    job.done = job.total
    db.session.commit()
    log_activity('feed.sync', f"Rule feed '{label}': {session.imported} imported, {session.skipped} already there, "
                              f"{session.bad_rules} kept for review", target_type='feed', extra={'job_uuid': job.uuid},
                 is_public=True, icon='fa-solid fa-satellite-dish', actor_id=user.id)
    log_job(job, f'Done — {session.imported} imported, {session.skipped} skipped (already there), '
                 f'{session.bad_rules} bad rule(s) kept for review.',
            level='warning' if session.bad_rules and not session.imported else 'success', event='done')


def _feed_rule_identifier(fmt, text):
    """What identifies a rule across versions: Suricata / Sagan SID, YARA name, Wazuh id, Sigma id."""
    if fmt == 'sigma':
        import yaml
        try:
            doc = yaml.safe_load(text)
        except Exception:
            return None
        return str(doc.get('id')).strip() if isinstance(doc, dict) and doc.get('id') else None
    from app.features.rule.rule_core import _extract_corpus_identifier
    return _extract_corpus_identifier(fmt, text)


def _feed_update_existing(job, path, fmt, feed, user, label):
    """Rules of the feed already in Rulezet *from this feed* (same identifier, same source) whose
    text changed upstream: updated in place — history kept, version bumped. A new version that does
    not validate never replaces the rule. Rules from any other source are never touched.
    Returns (updated, unchanged, invalid)."""
    from app.core.utils.utils import bump_version
    from app.features.rule import rule_core as RuleModel
    from app.features.rule.rule_format.abstract_rule_type.rule_type_abstract import RuleType, load_all_rule_formats
    load_all_rule_formats()
    rule_type = next((c() for c in RuleType.__subclasses__() if _safe_format(c) == fmt), None)
    if not rule_type:
        return 0, 0, 0
    try:
        texts = rule_type.extract_rules_from_file(path)
    except Exception:
        return 0, 0, 0
    source = feed.get('url')
    updated = unchanged = invalid = 0
    squash = lambda t: ''.join((t or '').split())   # noqa: E731 — layout changes are not updates
    for text in texts:
        ident = _feed_rule_identifier(fmt, text)
        if not ident:
            continue
        q = RuleModel._active().filter(db.func.lower(Rule.format) == fmt, Rule.source == source)
        q = q.filter(Rule.original_uuid == ident) if fmt == 'sigma' else q.filter(Rule.corpus_identifier == ident)
        rule = q.first()
        if not rule:
            continue                         # new: the import adds it
        if squash(rule.to_string) == squash(text):
            unchanged += 1
            continue
        validation = rule_type.validate(text)
        if not validation.ok:
            invalid += 1
            log_job(job, f'"{rule.title}": the new version does not validate, the rule is kept as it was.',
                    level='warning', event='progress')
            continue
        old = rule.to_string
        history_id = RuleModel.create_rule_history({
            'id': rule.id, 'title': rule.title, 'success': True, 'manual_submit': False,
            'message': f'Updated from the rule feed {label}', 'new_content': text, 'old_content': old,
            'old_snapshot': RuleModel.rule_metadata_snapshot(rule), 'analyzed_by_user_id': user.id,
        })
        ok, rule = RuleModel.edit_rule_core({
            'format': rule.format, 'title': rule.title, 'license': rule.license, 'description': rule.description,
            'source': rule.source, 'version': bump_version(rule.version or '1.0'), 'to_string': text,
            'author': rule.author, 'original_uuid': rule.original_uuid, 'cve_id': rule.cve_id,
        }, rule.id)
        if not ok:
            invalid += 1
            continue
        history = RuleModel.get_history_rule_by_id(history_id) if history_id else None
        if history is not None:
            history.message = 'accepted'
            history.new_snapshot = RuleModel.rule_metadata_snapshot(rule)
            history.change_type = 'content'
        db.session.commit()
        updated += 1
    return updated, unchanged, invalid


def _safe_format(cls):
    try:
        return cls().format.lower()
    except Exception:
        return None


def _feed_git_update(job, app, feed, user, label):
    """A git feed already imported: the Git Sources update check (_git_update_repo) — changed rules
    updated (never an invalid one), new rules added (feed options auto_update / auto_add, default on)."""
    url = feed.get('url')
    out = _git_update_repo(job, url, user, f'Rule feed — {label}', feed.get('auto_update', True), feed.get('auto_add', True))
    if out['error']:
        raise RuntimeError(out['error'])
    log_activity('feed.sync', f"Rule feed '{label}': {out['accepted'] or 0} updated, {out['added'] or 0} new", target_type='feed',
                 extra={'job_uuid': job.uuid}, is_public=True, icon='fa-solid fa-satellite-dish', actor_id=user.id)
    log_job(job, f"Done — {out['accepted'] or 0} rule(s) updated, {out['added'] or 0} new rule(s) added.", level='success', event='done')


@register_handler('feed_sync')
def handle_feed_sync(job, app):
    """A Workflows task: one feed of the setting feeds.sources, synced. kind git → the Git import
    (github_import); url → one rules file over https; valhalla → Nextron's VALHALLA API (key in
    .env VALHALLA_API_KEY). A feed must be enabled; a feed whose rules are not openly licensed must
    say license_ok (the right to republish them). Payload: feed (its key)."""
    import tempfile
    from app.core.utils.app_settings import get_setting

    def _fail(message):
        log_job(job, message, level='error', event='failed')
        job.status, job.error = 'failed', message
        db.session.commit()

    key = (job.payload or {}).get('feed')
    feed = next((f for f in (get_setting('feeds.sources') or []) if isinstance(f, dict) and f.get('key') == key), None)
    if not feed:
        return _fail(f'Unknown feed {key!r}: see the setting feeds.sources.')
    label = feed.get('label') or key
    if not feed.get('enabled', True):
        return _fail(f'The feed "{label}" is disabled (setting feeds.sources).')
    kind = feed.get('kind')
    if kind == 'valhalla' and not feed.get('license_ok'):
        return _fail(f'"{label}": its rules may not be republished without the provider\'s consent — set license_ok in '
                     f'feeds.sources only once Rulezet has it.')
    user = User.query.get(job.created_by)
    if not user:
        return _fail('The user who launched this sync no longer exists.')

    if kind == 'git':
        url = (feed.get('url') or '').rstrip('/')
        already = Rule.query.filter(Rule.is_deleted == False,                                  # noqa: E712
                                    db.or_(Rule.source == url, Rule.source == url + '.git')).first()
        if already:
            # imported before: the Git Sources update check (changed rules updated, new ones added)
            try:
                return _feed_git_update(job, app, feed, user, label)
            except Exception as e:
                return _fail(f'"{label}": update failed — {str(e)[:300]}')
        job.payload = {**(job.payload or {}), 'url': feed.get('url'), 'branch': feed.get('branch') or '',
                       'license': feed.get('license') or '', 'force_format': feed.get('format') or ''}
        db.session.commit()
        return handle_github_import(job, app)

    fmt = (feed.get('format') or '').lower()
    with tempfile.TemporaryDirectory(prefix='rz-feed-') as tmp:
        try:
            if kind == 'url':
                log_job(job, f'Downloading {feed.get("url")}…', level='info', event='start')
                data = _feed_download(feed.get('url'))
            elif kind == 'valhalla':
                apikey = os.environ.get('VALHALLA_API_KEY', '').strip()
                if not apikey:
                    return _fail('VALHALLA_API_KEY is not set in .env.')
                log_job(job, 'Downloading the VALHALLA rule set…', level='info', event='start')
                form = {'apikey': apikey, 'format': 'text'}
                if feed.get('product'):
                    form['product'] = feed['product']
                if feed.get('min_score'):
                    form['score'] = str(int(feed['min_score']))
                data = _feed_download(feed.get('url') or 'https://valhalla.nextron-systems.com/api/v1/get', data=form)
            else:
                return _fail(f'Unknown feed kind {kind!r} (git, url, valhalla).')
        except Exception as e:
            return _fail(f'"{label}": download failed — {str(e)[:300]}')
        name = os.path.basename(__import__('urllib.parse', fromlist=['urlparse']).urlparse(feed.get('url') or '').path) or key
        if fmt and not os.path.splitext(name)[1]:
            name += _FEED_EXT.get(fmt, '.txt')
        with open(os.path.join(tmp, name), 'wb') as f:
            f.write(data)
        log_job(job, f'{len(data) // 1024} kB downloaded.', level='info', event='progress')
        info = {'repo_url': feed.get('url'), 'url': feed.get('url'), 'author': feed.get('author') or label,
                'license': feed.get('license') or 'Unknown', 'license_name': feed.get('license') or 'Unknown'}
        if fmt:
            info['force_format'] = fmt
            # rules of this feed already in Rulezet whose text changed upstream: updated first
            updated, unchanged, invalid = _feed_update_existing(job, os.path.join(tmp, name), fmt, feed, user, label)
            log_job(job, f'Already in Rulezet: {updated} updated, {unchanged} unchanged'
                         + (f', {invalid} new version(s) refused (invalid)' if invalid else '') + '.',
                    level='info', event='progress')
        _run_feed_session(job, app, tmp, user, info, label)


# ─── github_repo_branch_backfill ───────────────────────────────────────────────

@register_handler('github_repo_branch_backfill')
def handle_github_repo_branch_backfill(job, app):
    """One-off repair: stamp Rule.branch for rules imported before that
    column existed, using each repo's own GitHub-reported default_branch
    (never a hardcoded "main" guess — see
    github_repo_core.backfill_rule_branches_from_default). Background job
    since it's one HTTP request per distinct repo in the registry."""
    log_job(job, 'Looking up each repo\'s default branch on its git host…', level='info', event='start')
    from app.features.rule.github_repo_core import backfill_rule_branches_from_default

    def _progress(done, total):
        job.total = total
        job.done = done
        db.session.commit()

    result = backfill_rule_branches_from_default(progress_cb=_progress)
    for err in result['errors'][:20]:
        log_job(job, f"  {err}", level='warning', event='progress')
    if len(result['errors']) > 20:
        log_job(job, f"  … and {len(result['errors']) - 20} more error(s).", level='warning', event='progress')

    if result['rate_limited']:
        reset_msg = f" — resets at {result['reset_at']}" if result['reset_at'] else ""
        log_job(
            job,
            f"Stopped — GitHub API rate limit hit after {result['repos_checked']}/{result['repos_total']} "
            f"repo(s) ({result['repos_updated']} updated, {result['rules_updated']} rule(s) backfilled so far)"
            f"{reset_msg}. Safe to re-run \"Backfill branches\" once the limit resets — it only ever "
            f"touches rules still missing a branch.",
            level='warning', event='done',
        )
    else:
        log_job(
            job,
            f"Done — checked {result['repos_checked']} repo(s), backfilled "
            f"{result['rules_updated']} rule(s) across {result['repos_updated']} repo(s).",
            level='success', event='done',
        )


# ─── delete_activity_logs ─────────────────────────────────────────────────────

LOG_DELETE_BATCH = 1000


@register_handler('delete_activity_logs')
def handle_delete_activity_logs(job, app):
    """Delete activity log entries in batches.

    Payload keys:
      log_ids      list[int]  — specific IDs to delete (ignored if delete_all=True)
      delete_all   bool       — delete everything (filtered by action_filter if set)
      action_filter str       — optional action prefix to filter when delete_all=True
    """
    payload      = job.payload or {}
    log_ids      = payload.get('log_ids', [])
    delete_all   = payload.get('delete_all', False)
    action_filter = payload.get('action_filter', '')

    log_job(job, "Starting activity log deletion…", level='info', event='started')

    if delete_all:
        q = ActivityLog.query
        if action_filter:
            q = q.filter(ActivityLog.action.ilike(f'{action_filter}%'))
        total = q.count()
    else:
        log_ids = [int(i) for i in log_ids if str(i).isdigit()]
        total = len(log_ids)

    job.total = total
    job.done  = 0
    db.session.commit()

    if total == 0:
        log_job(job, "Nothing to delete.", level='info', event='done')
        return

    deleted = 0

    if delete_all:
        q = ActivityLog.query
        if action_filter:
            q = q.filter(ActivityLog.action.ilike(f'{action_filter}%'))

        offset = payload.get('_resume_offset', 0)

        while True:
            if _is_cancelled(job):
                log_job(job, f"Cancelled — {deleted} deleted so far.", level='warning', event='cancelled')
                return
            if _should_pause(job):
                _save_offset(job, offset)
                db.session.commit()
                log_job(job, f"Paused — {deleted} deleted so far.", level='warning', event='paused')
                while _should_pause(job):
                    import time; time.sleep(1)
                log_job(job, "Resumed.", level='info', event='resumed')

            batch_ids = [r.id for r in ActivityLog.query
                         .filter(ActivityLog.action.ilike(f'{action_filter}%') if action_filter else db.true())
                         .order_by(ActivityLog.id)
                         .offset(offset)
                         .limit(LOG_DELETE_BATCH)
                         .with_entities(ActivityLog.id)
                         .all()]
            if not batch_ids:
                break

            ActivityLog.query.filter(ActivityLog.id.in_(batch_ids)).delete(synchronize_session=False)
            db.session.commit()
            deleted += len(batch_ids)
            job.done = deleted
            db.session.commit()
            log_job(job, f"Deleted {deleted}/{total} log(s).", level='info', event='progress')
    else:
        for i in range(0, len(log_ids), LOG_DELETE_BATCH):
            if _is_cancelled(job):
                log_job(job, f"Cancelled — {deleted} deleted.", level='warning', event='cancelled')
                return

            batch = log_ids[i:i + LOG_DELETE_BATCH]
            ActivityLog.query.filter(ActivityLog.id.in_(batch)).delete(synchronize_session=False)
            db.session.commit()
            deleted += len(batch)
            job.done = deleted
            db.session.commit()

    log_job(job, f"Done — {deleted} activity log(s) deleted.", level='success', event='done')


# ─── update_misp_data ─────────────────────────────────────────────────────────

ROOT_DIR = Path(__file__).resolve().parents[3]   # rulezet-core/
TAX_PATH = ROOT_DIR / "app" / "modules" / "misp-taxonomies"
GAL_PATH = ROOT_DIR / "app" / "modules" / "misp-galaxy"


def _git_submodule_update(submodule_path: Path) -> tuple[bool, str]:
    """Update a git submodule to its latest upstream commit.

    Submodules are always in detached-HEAD state, so `git pull` inside them
    fails. The correct command is `git submodule update --remote` run from
    the project root, passing the relative submodule path.
    """
    try:
        rel = submodule_path.relative_to(ROOT_DIR)
        r = subprocess.run(
            ["git", "submodule", "update", "--remote", "--merge", str(rel)],
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
            timeout=120,
        )
        output = (r.stdout + r.stderr).strip()
        return r.returncode == 0, output or "Already up to date."
    except Exception as e:
        return False, str(e)


@register_handler('update_misp_data')
def handle_update_misp_data(job, app):
    """3-step MISP data update:
      Step 1 — git pull both submodules
      Step 2 — update ALREADY-IMPORTED taxonomies only (add new tags, skip existing)
      Step 3 — update ALREADY-IMPORTED galaxies only (add new clusters, skip existing)
    """
    from app.core.db_class.user import User
    from app.features.tags import tags_core

    user = User.query.get(job.created_by)
    if not user:
        log_job(job, "User not found — aborting.", level='error', event='error')
        return

    # ── Step 1: git pull ──────────────────────────────────────────────────────
    log_job(job, "Step 1 — Pulling latest MISP data from GitHub…",
            level='info', event='step1_start')
    job.total = 3
    job.done  = 0
    db.session.commit()

    tax_ok, tax_out = _git_submodule_update(TAX_PATH)
    log_job(job,
            f"misp-taxonomies: {tax_out}",
            level='success' if tax_ok else 'warning',
            event='step1_tax_pull')

    gal_ok, gal_out = _git_submodule_update(GAL_PATH)
    log_job(job,
            f"misp-galaxy: {gal_out}",
            level='success' if gal_ok else 'warning',
            event='step1_gal_pull')

    job.done = 1
    db.session.commit()
    log_job(job, "Step 1 done.", level='success', event='step1_done')

    # ── Step 2: update already-imported taxonomies only ───────────────────────
    tax_list = tags_core.get_imported_taxonomy_uuids_from_disk()
    log_job(job,
            f"Step 2 — Updating {len(tax_list)} imported taxonomy(ies)…",
            level='info', event='step2_start')

    updated_t = 0
    uptodate_t = 0
    error_t = 0

    for uid, ns in tax_list:
        if _is_cancelled(job):
            log_job(job, "Cancelled during taxonomy update.", level='warning', event='cancelled')
            return

        ok, msg = tags_core.update_tags_from_misp_taxonomy(uid, user)
        if ok is True and "up to date" in msg:
            uptodate_t += 1
        elif ok is True:
            updated_t += 1
            log_job(job, f"[taxonomy] {msg}", level='success', event='step2_progress')
        else:
            error_t += 1
            log_job(job, f"[taxonomy] {msg}", level='warning', event='step2_progress')

    job.done = 2
    db.session.commit()
    log_job(job,
            f"Step 2 done — {updated_t} updated, {uptodate_t} already up to date, {error_t} errors.",
            level='success', event='step2_done')

    # ── Step 3: update already-imported galaxies only ────────────────────────
    gal_list = tags_core.get_imported_galaxy_uuids_from_disk()
    log_job(job,
            f"Step 3 — Updating {len(gal_list)} imported galaxy(ies)…",
            level='info', event='step3_start')

    updated_g  = 0
    uptodate_g = 0
    error_g    = 0

    for uid, gtype in gal_list:
        if _is_cancelled(job):
            log_job(job, "Cancelled during galaxy update.", level='warning', event='cancelled')
            return

        ok, msg = tags_core.update_tags_from_misp_galaxy(uid, user)
        if ok is True and "up to date" in msg:
            uptodate_g += 1
        elif ok is True:
            updated_g += 1
            log_job(job, f"[galaxy] {msg}", level='success', event='step3_progress')
        else:
            error_g += 1
            log_job(job, f"[galaxy] {msg}", level='warning', event='step3_progress')

    job.done = 3
    db.session.commit()
    log_job(job,
            f"Step 3 done — {updated_g} updated, {uptodate_g} already up to date, {error_g} errors.",
            level='success', event='step3_done')

    log_job(job, "All done. Your imported MISP data is up to date.", level='success', event='done')


# ─── MISP: import ALL taxonomies / galaxies (new + already-imported) ────────

@register_handler('import_all_taxonomies')
def handle_import_all_taxonomies(job, app):
    """Import every taxonomy found on disk — brand new ones included.
    add_tags_from_misp_taxonomy() already skips a namespace that's already
    imported, so this is safe to re-run."""
    from app.core.db_class.user import User
    from app.features.tags import tags_core

    user = User.query.get(job.created_by)
    if not user:
        log_job(job, "User not found — aborting.", level='error', event='error')
        return

    tax_list = tags_core.get_all_taxonomy_uuids_from_disk()
    job.total = len(tax_list)
    job.done  = 0
    db.session.commit()
    log_job(job, f"Found {len(tax_list)} taxonomy(ies) on disk — importing…",
            level='info', event='start')

    imported, skipped, error = 0, 0, 0
    for i, (uid, ns) in enumerate(tax_list, start=1):
        if _is_cancelled(job):
            log_job(job, "Cancelled.", level='warning', event='cancelled')
            return
        while _should_pause(job):
            import time; time.sleep(2)

        ok, msg = tags_core.add_tags_from_misp_taxonomy(uid, user)
        if ok is True and "already imported" in msg:
            skipped += 1
        elif ok is True:
            imported += 1
            log_job(job, f"[{ns}] {msg}", level='success', event='progress')
        else:
            error += 1
            log_job(job, f"[{ns}] {msg}", level='warning', event='progress')

        job.done = i
        db.session.commit()

    log_job(job,
            f"Done — {imported} taxonomy(ies) imported, {skipped} already present, {error} errors.",
            level='success', event='done')


@register_handler('import_all_galaxies')
def handle_import_all_galaxies(job, app):
    """Import every galaxy found on disk — brand new ones included.
    add_tags_from_misp_galaxy() already skips a type that's already
    imported, so this is safe to re-run."""
    from app.core.db_class.user import User
    from app.features.tags import tags_core

    user = User.query.get(job.created_by)
    if not user:
        log_job(job, "User not found — aborting.", level='error', event='error')
        return

    gal_list = tags_core.get_all_galaxy_uuids_from_disk()
    job.total = len(gal_list)
    job.done  = 0
    db.session.commit()
    log_job(job, f"Found {len(gal_list)} galaxy(ies) on disk — importing…",
            level='info', event='start')

    imported, skipped, error = 0, 0, 0
    for i, (uid, gtype) in enumerate(gal_list, start=1):
        if _is_cancelled(job):
            log_job(job, "Cancelled.", level='warning', event='cancelled')
            return
        while _should_pause(job):
            import time; time.sleep(2)

        ok, msg = tags_core.add_tags_from_misp_galaxy(uid, user)
        if ok is True and "already imported" in msg:
            skipped += 1
        elif ok is True:
            imported += 1
            log_job(job, f"[{gtype}] {msg}", level='success', event='progress')
        else:
            error += 1
            log_job(job, f"[{gtype}] {msg}", level='warning', event='progress')

        job.done = i
        db.session.commit()

    log_job(job,
            f"Done — {imported} galaxy(ies) imported, {skipped} already present, {error} errors.",
            level='success', event='done')

# ─── trash_restore_bulk ───────────────────────────────────────────────────────

TRASH_BATCH = 200


@register_handler('trash_restore_bulk')
def handle_trash_restore_bulk(job, app):
    """
    Restore soft-deleted rules in batches.

    Payload:
        ids          : list[int]  — specific rule IDs to restore (optional)
        restore_all  : bool       — restore every rule in the trash
        batch_uuid   : str        — restore all rules sharing this batch UUID
    """
    import datetime as _dt
    payload    = job.payload or {}
    restore_all = payload.get('restore_all', False)
    batch_uuid  = payload.get('batch_uuid')
    ids         = payload.get('ids', [])

    # Build the target query
    query = Rule.query.filter(Rule.is_deleted == True)
    if restore_all:
        pass  # all deleted rules
    elif batch_uuid:
        query = query.filter(Rule.delete_batch_uuid == batch_uuid)
    elif ids:
        query = query.filter(Rule.id.in_(ids))
    else:
        log_job(job, "No target specified.", level='warning', event='done')
        return

    total = query.count()
    if job.total == 0:
        job.total = total
        db.session.commit()
        log_job(job, f"Job started — {total} rule(s) to restore.", level='info', event='started')

    if total == 0:
        log_job(job, "No deleted rules found.", level='warning', event='done')
        return

    offset = payload.get('_resume_offset', 0)
    restored = 0
    all_ids  = [r[0] for r in query.with_entities(Rule.id).all()]

    for i in range(offset, len(all_ids), TRASH_BATCH):
        if _is_cancelled(job):
            log_job(job, "Cancelled.", level='warning', event='cancelled')
            return
        while _should_pause(job):
            import time; time.sleep(2)
        chunk = all_ids[i:i + TRASH_BATCH]
        now   = _dt.datetime.now(tz=_dt.timezone.utc)
        try:
            from app.features.rule.github_repo_core import apply_deltas_for_rule_ids
            apply_deltas_for_rule_ids(chunk, sign=+1, is_deleted=True)
        except Exception:
            db.session.rollback()
        Rule.query.filter(Rule.id.in_(chunk), Rule.is_deleted == True).update(
            {"is_deleted": False, "deleted_at": None, "deleted_by_id": None, "delete_batch_uuid": None},
            synchronize_session=False,
        )
        db.session.commit()
        restored  += len(chunk)
        job.done   = restored
        _save_offset(job, i + TRASH_BATCH)
        db.session.commit()
        log_job(job, f"{restored}/{total} rule(s) restored.", level='info', event='progress')

    log_job(job, f"Done — {restored} rule(s) restored.", level='success', event='done')


# ─── trash_permanent_delete_bulk ──────────────────────────────────────────────

@register_handler('trash_permanent_delete_bulk')
def handle_trash_permanent_delete_bulk(job, app):
    """
    Permanently delete soft-deleted rules (irreversible) — single-shot, not
    chunked. This used to process TRASH_BATCH (200) rows at a time with a
    commit + progress log line per chunk, for incremental progress/pause/
    resume — nobody actually needs to watch this one, and the chunking made
    a large purge far slower than necessary for no benefit. Still runs as a
    background job so the triggering request returns immediately, but does
    the whole thing in one pass: one _wipe_rule_children() call, one DELETE,
    one commit.

    Payload:
        ids          : list[int]  — specific rule IDs
        delete_all   : bool       — delete every rule in the trash
        batch_uuid   : str        — delete all rules sharing this batch UUID
    """
    payload    = job.payload or {}
    delete_all = payload.get('delete_all', False)
    batch_uuid = payload.get('batch_uuid')
    ids        = payload.get('ids', [])

    query = Rule.query.filter(Rule.is_deleted == True)
    if delete_all:
        pass
    elif batch_uuid:
        query = query.filter(Rule.delete_batch_uuid == batch_uuid)
    elif ids:
        query = query.filter(Rule.id.in_(ids))
    else:
        log_job(job, "No target specified.", level='warning', event='done')
        return

    all_ids = [r[0] for r in query.with_entities(Rule.id).all()]
    total = len(all_ids)
    job.total = total
    db.session.commit()

    if total == 0:
        log_job(job, "No rules found.", level='warning', event='done')
        return

    log_job(job, f"Permanently deleting {total} rule(s)…", level='info', event='started')

    _wipe_rule_children(all_ids)
    Rule.query.filter(Rule.id.in_(all_ids), Rule.is_deleted == True).delete(synchronize_session=False)
    job.done = total
    db.session.commit()

    log_job(job, f"Done — {total} rule(s) permanently deleted.", level='success', event='done')


# ─── Connector pull ───────────────────────────────────────────────────────────

@register_handler('connector_pull')
def handle_connector_pull(job, app):
    """
    Pull rules (and optionally bundles) from a remote Rulezet instance.

    Payload:
        connector_id : int — local Connector.id to pull from
    """
    import datetime
    import requests as http_requests
    from concurrent.futures import ThreadPoolExecutor
    from app.core.db_class.connector import Connector
    from app.core.db_class.rule import Rule
    from app.core.db_class.tag import RuleTagAssociation
    from app.features.connector.connector_core import (
        _get_or_create_shadow_user, _upsert_rule, _upsert_bundle,
        _extract_tag_family, build_tag_cache,
        _prepare_new_rule, _import_rule_history_new, _sync_tags, _sync_cve_ids, _sync_attacks,
        structure_rule_uuids, clean_remote_rule, clean_remote_bundle, _remote_count,
    )
    from app.core.utils.activity_log import log_activity
    from sqlalchemy import or_

    import time as _time

    payload      = job.payload or {}
    connector_id = payload.get('connector_id')
    job_uuid     = job.uuid
    t_start      = _time.monotonic()

    with app.app_context():
        from app.core.db_class.job import BackgroundJob as BJ
        job = BJ.query.filter_by(uuid=job_uuid).first()
        connector = Connector.query.get(connector_id)
        if not connector or not connector.is_active:
            job.status = 'failed'
            job.error  = 'Connector not found or inactive.'
            db.session.commit()
            return

        if connector.owner_mode == 'self':
            effective_user_id = connector.owner_id
        else:
            shadow = _get_or_create_shadow_user(connector)
            effective_user_id = shadow.id
        headers = {'Accept': 'application/json'}
        if connector.api_key_outbound:
            headers['X-API-KEY'] = connector.api_key_outbound
        # Identify this instance on the remote so it can track pull history
        try:
            from app.core.db_class.connector import InstanceConfig as _IC
            import os as _os
            _cfg = _IC.query.first()
            if _cfg:
                headers['X-Rulezet-Instance-UUID'] = str(_cfg.uuid)
            _pub = _os.environ.get('INSTANCE_PUBLIC_URL') or ''
            if _pub:
                headers['X-Rulezet-Instance-URL'] = _pub
        except Exception:
            pass

        # Per-pull content overrides (from trigger payload, fall back to connector flags)
        do_rules   = payload.get('sync_rules',   connector.sync_rules)
        do_bundles = payload.get('sync_bundles', connector.sync_bundles)


        since    = '1970-01-01T00:00:00'
        base     = connector.instance_url.rstrip('/')
        PER_PAGE = 500    # safe page size — remote serialises 500 rules per request

        # ── Build filter query-string params from the pull payload ──────────
        pull_filters = payload.get('filters', {}) or {}

        def _names_from_groups(groups, include_exclude=False):
            """Extract names from [{names, mode, exclude}, ...] filter groups.
            With include_exclude=False (default) only include non-excluded groups."""
            result = []
            for grp in (groups or []):
                if not isinstance(grp, dict):
                    continue
                if include_exclude or not grp.get('exclude', False):
                    result.extend(grp.get('names', []))
            return [n for n in result if n]

        # CVE filter
        cve_names  = _names_from_groups(pull_filters.get('cves', []))
        cve_qs     = ','.join(cve_names) if cve_names else ''

        # Format filter
        fmt_list   = [f for f in (pull_filters.get('formats') or []) if f]
        formats_qs = ','.join(fmt_list) if fmt_list else ''

        # Author filter
        auth_list   = [a for a in (pull_filters.get('authors') or []) if a]
        authors_qs  = ','.join(auth_list) if auth_list else ''

        # License filter (group structure, include only non-excluded)
        lic_names  = _names_from_groups(pull_filters.get('licenses', []))
        license_qs = ','.join(lic_names) if lic_names else ''

        # Tag filter
        tag_groups  = pull_filters.get('tags', []) or []
        tag_names   = _names_from_groups(tag_groups, include_exclude=True)  # include all for building params
        tags_qs     = ','.join(tag_names) if tag_names else ''
        tag_mode_qs = 'OR'
        tag_excl_qs = 'false'
        if tag_groups and isinstance(tag_groups[0], dict):
            tag_mode_qs = (tag_groups[0].get('mode') or 'OR').upper()
            tag_excl_qs = 'true' if tag_groups[0].get('exclude', False) else 'false'

        # Date range
        date_from_qs = (pull_filters.get('date_from') or '').strip()
        date_to_qs   = (pull_filters.get('date_to') or '').strip()

        # ATT&CK filter
        atk_list   = [a for a in (pull_filters.get('attacks') or []) if a]
        attacks_qs = ','.join(atk_list) if atk_list else ''

        from urllib.parse import quote as _quote

        def _filter_qs() -> str:
            """The filters as query-string parameters, each value URL-encoded
            (commas kept: they separate the values of one filter)."""
            params = [('cve', cve_qs), ('formats', formats_qs), ('author', authors_qs),
                      ('license', license_qs)]
            if tags_qs:
                params += [('tags', tags_qs), ('tag_mode', tag_mode_qs), ('tag_exclude', tag_excl_qs)]
            params += [('date_from', date_from_qs), ('date_to', date_to_qs), ('attacks', attacks_qs)]
            return ''.join(f"&{k}={_quote(v, safe=',:')}" for k, v in params if v)

        def _build_rule_url(p: int) -> str:
            return f"{base}/api/sync/rules?since={since}&page={p}&per_page={PER_PAGE}{_filter_qs()}"

        def _build_preflight_url() -> str:
            return f"{base}/api/sync/rules?since={since}&count_only=true{_filter_qs()}"

        active_filters = [k for k in [cve_qs, formats_qs, authors_qs, license_qs, tags_qs, date_from_qs, date_to_qs, attacks_qs] if k]

        log_job(job, f"Starting pull from {base}", level='info', event='started')
        if active_filters:
            parts = []
            if cve_qs:       parts.append(f"cve={cve_qs}")
            if formats_qs:   parts.append(f"formats={formats_qs}")
            if authors_qs:   parts.append(f"authors={authors_qs}")
            if license_qs:   parts.append(f"license={license_qs}")
            if tags_qs:      parts.append(f"tags={tags_qs} ({tag_mode_qs}{', exclude' if tag_excl_qs=='true' else ''})")
            if date_from_qs: parts.append(f"from={date_from_qs}")
            if date_to_qs:   parts.append(f"to={date_to_qs}")
            if attacks_qs:   parts.append(f"attacks={attacks_qs}")
            log_job(job, f"Filters active: {' · '.join(parts)}", level='info', event='progress')

        # ── Manifest preflight: verify remote supports sync API ────────────────
        # Capabilities of a remote that predates `sync_api_version` (Rulezet
        # 1.6.0 → 1.7.x): everything but the bundle folder tree. Also the
        # fallback when the manifest can't be read.
        remote_caps = {
            'sync_rules': True, 'sync_bundles': True, 'rule_filters': True, 'rule_attacks': True,
            'rule_uuids': True, 'count_only': True, 'bundle_structure': False,
        }
        try:
            mf_resp = http_requests.get(f"{base}/api/sync/manifest", headers=headers, timeout=8)
            if mf_resp.status_code == 404:
                msg = ("Remote does not support the sync API — it may be running an older version of "
                       "Rulezet that does not support federation. Ask the remote admin to upgrade.")
                log_job(job, msg, level='error', event='done')
                job.status = 'failed'
                job.error  = msg
                connector.last_error = msg
                db.session.commit()
                return
            elif mf_resp.status_code != 200:
                msg = f"Remote manifest check failed (HTTP {mf_resp.status_code}) — check connectivity."
                log_job(job, msg, level='error', event='done')
                job.status = 'failed'
                job.error  = msg
                connector.last_error = msg
                db.session.commit()
                return
            mf_data    = mf_resp.json()
            remote_ver = mf_data.get('instance', {}).get('version', 'unknown')
            api_ver    = mf_data.get('sync_api_version')
            caps = mf_data.get('capabilities', {}) or {}
            if api_ver:
                # A versioned remote lists everything it supports — absent = unsupported
                remote_caps = {k: bool(caps.get(k, False)) for k in remote_caps}
            else:
                remote_caps.update({k: bool(v) for k, v in caps.items() if k in remote_caps})
            log_job(job, f"Remote version: {remote_ver} (sync API v{api_ver or 1})", level='info', event='progress')
            if do_rules and not remote_caps['sync_rules']:
                log_job(job, "Remote reports sync_rules=false — no rules will be fetched.", level='warning', event='progress')
            if do_bundles and not remote_caps['sync_bundles']:
                log_job(job, "Remote reports sync_bundles=false — no bundles will be fetched.", level='warning', event='progress')
            if do_bundles and remote_caps['sync_bundles'] and not remote_caps['bundle_structure']:
                log_job(job, "Remote does not send bundle folder trees (older Rulezet) — "
                             "pulled bundles get their rules in an \"Unsorted\" folder.",
                        level='info', event='progress')
        except Exception as mf_exc:
            log_job(job, f"Manifest preflight failed: {mf_exc}", level='warning', event='progress')

        # A filter the remote doesn't understand would be silently ignored and
        # the whole corpus pulled instead — refuse rather than over-import.
        unsupported = []
        if do_rules and not remote_caps['rule_filters'] and any(
                [cve_qs, formats_qs, authors_qs, license_qs, tags_qs, date_from_qs, date_to_qs]):
            unsupported.append('rule filters')
        if do_rules and attacks_qs and not remote_caps['rule_attacks']:
            unsupported.append('ATT&CK filter')
        if unsupported:
            msg = (f"Remote Rulezet does not support: {', '.join(unsupported)}. "
                   "Remove these filters or ask the remote admin to upgrade.")
            log_job(job, msg, level='error', event='done')
            job.status = 'failed'
            job.error  = msg
            connector.last_error = msg
            db.session.commit()
            return
        do_rules   = do_rules and remote_caps['sync_rules']
        do_bundles = do_bundles and remote_caps['sync_bundles']

        # ── Pre-flight: fetch totals for progress bar ─────────────────────────
        total_rules_remote   = 0
        total_bundles_remote = 0
        try:
            if do_rules and remote_caps['count_only']:
                r = http_requests.get(_build_preflight_url(), headers=headers, timeout=10)
                if r.status_code == 200:
                    d = r.json()
                    if isinstance(d, dict):
                        total_rules_remote = _remote_count(d.get('count', d.get('total', 0))) or 0
            if do_bundles:
                r = http_requests.get(f"{base}/api/sync/bundles?since={since}&page=1&per_page=1",
                                      headers=headers, timeout=10)
                if r.status_code == 200:
                    d = r.json()
                    if isinstance(d, dict):
                        total_bundles_remote = _remote_count(d.get('total', 0)) or 0
        except Exception:
            pass

        job.total = max(1, total_rules_remote + total_bundles_remote)
        job.done  = 0
        db.session.commit()
        log_job(job,
                f"Remote: {total_rules_remote} rule(s), {total_bundles_remote} bundle(s) available.",
                level='info', event='progress')

        rules_created  = 0
        rules_updated  = 0
        rules_skipped  = 0
        rules_errors   = 0
        bundles_created = 0
        bundles_updated = 0
        bundles_skipped = 0
        had_error       = False
        all_missing_tags: set = set()
        tag_cache: dict = None   # built once and reused across rules + bundles
        atk_assoc_set: set = set()  # {(rule_id, technique_id)} to avoid duplicate inserts
        attack_install_triggered = False  # only trigger the install job once

        # ── Check if ATT&CK data is installed ─────────────────────────────────
        from app.core.db_class.attack import AttackTechnique as _ATK
        if not _ATK.query.first():
            log_job(job,
                    "ATT&CK technique database is empty — queuing an install now. "
                    "Techniques will be available on the next pull.",
                    level='warning', event='progress')
            from app.features.jobs.jobs_core import create_job
            create_job(job_type='update_attack_data', payload={},
                       label='Update MITRE ATT&CK data', created_by=job.created_by, total=1)
            attack_install_triggered = True

        MAX_PAGES = 10_000  # safety guard against infinite pagination loops

        # ── Pull rules ────────────────────────────────────────────────────────
        if do_rules:
            # Build a full tag cache once for the entire pull — reused for bundles too.
            tag_cache = build_tag_cache()
            log_job(job, f"Tag cache built: {len(tag_cache)} tags loaded.", level='info', event='progress')

            PREFETCH  = 4     # sliding window: up to 4 pages fetched in parallel

            def _http_get_rules(p):
                return http_requests.get(_build_rule_url(p), headers=headers, timeout=120)

            page          = 1
            prev_uuids    = None  # uuids of the previous page — a remote repeating itself is stopped
            page_futures  = {}   # page_num → Future
            executor      = ThreadPoolExecutor(max_workers=PREFETCH)

            def _enqueue(p):
                if p not in page_futures and p <= MAX_PAGES:
                    page_futures[p] = executor.submit(_http_get_rules, p)

            # Seed the sliding window
            for p in range(1, PREFETCH + 1):
                _enqueue(p)

            try:
                while page <= MAX_PAGES:
                    if _is_cancelled(job):
                        log_job(job, 'Cancelled.', level='warning', event='cancelled')
                        return
                    while _should_pause(job):
                        import time; time.sleep(2)

                    if page not in page_futures:
                        break

                    try:
                        resp = page_futures.pop(page).result(timeout=90)
                    except Exception as exc:
                        msg = f"Error fetching rules page {page}: {exc}"
                        log_job(job, msg, level='error', event='progress')
                        connector.last_error = msg
                        had_error = True
                        db.session.commit()
                        break

                    if resp.status_code != 200:
                        msg = f"Remote returned HTTP {resp.status_code} for rules page {page}."
                        log_job(job, msg, level='error', event='progress')
                        connector.last_error = msg
                        had_error = True
                        break

                    try:
                        data = resp.json()
                    except ValueError:
                        data = None
                    items = data.get('rules', []) if isinstance(data, dict) else None
                    if not isinstance(items, list):
                        msg = f"Remote answered something that is not a page of rules (page {page})."
                        log_job(job, msg, level='error', event='progress')
                        connector.last_error = msg
                        had_error = True
                        break
                    if not items and page > 1:
                        break

                    # Untrusted items: malformed ones are skipped, a uuid
                    # repeated within the page is only imported once.
                    clean_items, seen = [], set()
                    for raw in items:
                        item = clean_remote_rule(raw)
                        if item is None:
                            rules_errors += 1
                        elif item['uuid'] in seen:
                            rules_skipped += 1
                        else:
                            seen.add(item['uuid'])
                            clean_items.append(item)
                    invalid = len(items) - len(clean_items)
                    if invalid:
                        log_job(job, f"Rules p.{page}: {invalid} malformed or repeated item(s) skipped.",
                                level='warning', event='progress')
                    items = clean_items

                    page_uuids = [item['uuid'] for item in items]
                    if page > 1 and page_uuids and page_uuids == prev_uuids:
                        msg = (f"Remote served the same rules again on page {page} — stopping "
                               "(it may ignore the page parameter).")
                        log_job(job, msg, level='error', event='progress')
                        connector.last_error = msg
                        had_error = True
                        break
                    prev_uuids = page_uuids

                    # Advance the sliding window
                    _enqueue(page + PREFETCH)

                    # ── Batch UUID lookup: 1 query for the whole page ─────────
                    existing_rules = Rule.query.filter(
                        or_(Rule.remote_rule_uuid.in_(page_uuids),
                            Rule.uuid.in_(page_uuids))
                    ).order_by(Rule.is_deleted.asc()).all()

                    rule_lookup: dict = {}
                    for r in existing_rules:
                        if r.remote_rule_uuid and r.remote_rule_uuid not in rule_lookup:
                            rule_lookup[r.remote_rule_uuid] = r
                        if r.uuid not in rule_lookup:
                            rule_lookup[r.uuid] = r

                    # ── Batch assoc lookup: 1 query for all matched rules ─────
                    matched_ids = [r.id for r in existing_rules]
                    assoc_set: set = set()
                    if matched_ids:
                        assocs = (RuleTagAssociation.query
                                  .filter(RuleTagAssociation.rule_id.in_(matched_ids))
                                  .with_entities(RuleTagAssociation.rule_id,
                                                 RuleTagAssociation.tag_id)
                                  .all())
                        assoc_set = {(a.rule_id, a.tag_id) for a in assocs}

                    # ── Two-pass page processing ──────────────────────────────
                    # Pass 1: existing rules (already have DB ids — no flush needed).
                    # Pass 2: new rules — batch all INSERTs into a single flush.
                    pg_created = pg_updated = pg_skipped = 0
                    new_rules_pending: list = []   # [(remote_item, Rule)]

                    for item in items:
                        remote_uuid = item['uuid']
                        pre_match = rule_lookup.get(remote_uuid)

                        if pre_match:
                            # Existing rule — handle inline (update or skip)
                            try:
                                result = _upsert_rule(
                                    connector, effective_user_id, item,
                                    triggered_by_id=job.created_by,
                                    missing_tags=all_missing_tags,
                                    local_match=pre_match,
                                    tag_cache=tag_cache,
                                    assoc_set=assoc_set,
                                )
                                if result == 'updated':
                                    rules_updated += 1; pg_updated += 1
                                elif result == 'skipped':
                                    rules_skipped += 1; pg_skipped += 1
                                else:
                                    rules_errors += 1
                            except Exception as item_exc:
                                rules_errors += 1
                                log_job(job, f"Error updating '{item.get('title', '?')}': {item_exc}",
                                        level='warning', event='progress')
                        else:
                            # New rule — stage for batch insert
                            try:
                                rule = _prepare_new_rule(connector, effective_user_id, item)
                                new_rules_pending.append((item, rule))
                            except Exception as item_exc:
                                rules_errors += 1
                                log_job(job, f"Error staging '{item.get('title', '?')}': {item_exc}",
                                        level='warning', event='progress')

                    # Single flush for ALL new rules on this page (1 DB round-trip)
                    if new_rules_pending:
                        try:
                            db.session.flush()
                            for item, rule in new_rules_pending:
                                missed = _sync_tags(rule, item.get('tags', []),
                                                    effective_user_id,
                                                    tag_cache=tag_cache,
                                                    assoc_set=assoc_set)
                                all_missing_tags.update(missed)
                                _sync_cve_ids(rule, item.get('cve_ids', []))
                                unknown_atk = _sync_attacks(rule, item.get('attack_ids', []),
                                                            effective_user_id,
                                                            atk_assoc_set=atk_assoc_set)
                                if '__empty__' in unknown_atk and not attack_install_triggered:
                                    attack_install_triggered = True
                                    log_job(job, "ATT&CK data missing — install job already queued.",
                                            level='warning', event='progress')
                                _import_rule_history_new(rule, item.get('update_history', []),
                                                         effective_user_id)
                            # Not wrapped in its own try/except: this whole
                            # block is still inside the outer try that flushed
                            # new_rules_pending above (not yet committed) — a
                            # swallowed-but-uncaught failure here would leave
                            # the session poisoned while still reporting
                            # pg_created/rules_created as success. Let it
                            # propagate to the outer except below, which
                            # correctly rolls back and counts these as errors.
                            from app.features.rule.github_repo_core import apply_deltas_for_new_rules
                            apply_deltas_for_new_rules([rule for item, rule in new_rules_pending])
                            pg_created    = len(new_rules_pending)
                            rules_created += pg_created
                        except Exception as batch_exc:
                            rules_errors += len(new_rules_pending)
                            log_job(job, f"Batch insert error on page {page}: {batch_exc}",
                                    level='error', event='progress')
                            db.session.rollback()

                    db.session.commit()

                    processed = (rules_created + rules_updated + rules_skipped + rules_errors
                                 + bundles_created + bundles_updated + bundles_skipped)
                    job.done = min(processed, job.total)
                    log_job(job,
                            f"Rules p.{page}: +{pg_created} new, ~{pg_updated} updated, ={pg_skipped} skipped.",
                            level='info', event='progress')
                    if not data.get('has_more', False):
                        break
                    page += 1
            finally:
                executor.shutdown(wait=False)

        # ── Pull bundles ──────────────────────────────────────────────────────
        if do_bundles:
            if tag_cache is None:
                tag_cache = build_tag_cache()
                log_job(job, f"Tag cache built: {len(tag_cache)} tags loaded.", level='info', event='progress')

            # Phase 1 — collect all bundle pages and their referenced rule UUIDs
            all_bundle_items: list = []
            bundle_rule_uuids: set = set()
            page = 1
            while page <= MAX_PAGES:
                if _is_cancelled(job):
                    log_job(job, 'Cancelled.', level='warning', event='cancelled')
                    return
                url = f"{base}/api/sync/bundles?since={since}&page={page}&per_page={PER_PAGE}"
                try:
                    resp = http_requests.get(url, headers=headers, timeout=60)
                    if resp.status_code != 200:
                        had_error = True; break
                    data  = resp.json()
                    items = data.get('bundles', []) if isinstance(data, dict) else None
                    if not isinstance(items, list):
                        log_job(job, f"Remote answered something that is not a page of bundles (page {page}).",
                                level='error', event='progress')
                        had_error = True; break
                    if not items and page > 1:
                        break
                    clean_items = [b for b in (clean_remote_bundle(x) for x in items) if b]
                    if len(clean_items) < len(items):
                        log_job(job, f"Bundles p.{page}: {len(items) - len(clean_items)} malformed item(s) skipped.",
                                level='warning', event='progress')
                    items = clean_items
                    all_bundle_items.extend(items)
                    for item in items:
                        bundle_rule_uuids.update(item.get('rules', []))
                        bundle_rule_uuids.update(structure_rule_uuids(item.get('structure')))
                    if not data.get('has_more', False):
                        break
                    page += 1
                except Exception as exc:
                    log_job(job, f"Error fetching bundles page {page}: {exc}",
                            level='error', event='progress')
                    had_error = True; break

            # Phase 2 — when not already pulling all rules, import only the rules
            # referenced by the bundles that don't exist locally yet.
            if bundle_rule_uuids and not do_rules and not remote_caps['rule_uuids']:
                log_job(job, "Remote cannot serve rules by uuid — bundles will only link rules "
                             "that already exist locally. Enable \"sync rules\" to import them.",
                        level='warning', event='progress')
            elif bundle_rule_uuids and not do_rules:
                existing_local = set(
                    r[0] for r in Rule.query.filter(
                        or_(Rule.uuid.in_(bundle_rule_uuids),
                            Rule.remote_rule_uuid.in_(bundle_rule_uuids))
                    ).with_entities(Rule.uuid).all()
                ) | set(
                    r[0] for r in Rule.query.filter(
                        or_(Rule.uuid.in_(bundle_rule_uuids),
                            Rule.remote_rule_uuid.in_(bundle_rule_uuids))
                    ).with_entities(Rule.remote_rule_uuid).all()
                    if r[0]
                )
                missing_uuids = bundle_rule_uuids - existing_local
                if missing_uuids:
                    log_job(job,
                            f"Fetching {len(missing_uuids)} rule(s) referenced by bundles…",
                            level='info', event='progress')
                    # Chunk to keep URL size reasonable
                    CHUNK = 100
                    missing_list = list(missing_uuids)
                    for i in range(0, len(missing_list), CHUNK):
                        if _is_cancelled(job):
                            log_job(job, 'Cancelled.', level='warning', event='cancelled')
                            return
                        chunk = missing_list[i:i + CHUNK]
                        uuids_qs = ','.join(chunk)
                        try:
                            r = http_requests.get(
                                f"{base}/api/sync/rules?uuids={uuids_qs}",
                                headers=headers, timeout=60,
                            )
                            if r.status_code != 200:
                                log_job(job, f"Failed to fetch bundle rules chunk (HTTP {r.status_code})",
                                        level='warning', event='progress')
                                continue
                            chunk_data  = r.json()
                            chunk_rules = chunk_data.get('rules', []) if isinstance(chunk_data, dict) else None
                            if not isinstance(chunk_rules, list):
                                log_job(job, "Remote answered something that is not a list of rules "
                                             "for the bundle rules chunk.", level='warning', event='progress')
                                continue
                            chunk_rules = list({c['uuid']: c for c in
                                                (clean_remote_rule(x) for x in chunk_rules) if c}.values())
                            new_rules_pending = []
                            chunk_uuids = [item['uuid'] for item in chunk_rules if item.get('uuid')]
                            existing_chunk = Rule.query.filter(
                                or_(Rule.remote_rule_uuid.in_(chunk_uuids),
                                    Rule.uuid.in_(chunk_uuids))
                            ).all()
                            chunk_lookup = {}
                            for ex in existing_chunk:
                                if ex.remote_rule_uuid:
                                    chunk_lookup[ex.remote_rule_uuid] = ex
                                chunk_lookup[ex.uuid] = ex

                            for item in chunk_rules:
                                pre_match = chunk_lookup.get(item.get('uuid'))
                                if pre_match:
                                    _upsert_rule(connector, effective_user_id, item,
                                                 triggered_by_id=job.created_by,
                                                 missing_tags=all_missing_tags,
                                                 local_match=pre_match,
                                                 tag_cache=tag_cache)
                                    rules_updated += 1
                                else:
                                    rule = _prepare_new_rule(connector, effective_user_id, item)
                                    new_rules_pending.append((item, rule))

                            if new_rules_pending:
                                db.session.flush()
                                for item, rule in new_rules_pending:
                                    missed = _sync_tags(rule, item.get('tags', []),
                                                        effective_user_id,
                                                        tag_cache=tag_cache)
                                    all_missing_tags.update(missed)
                                    _sync_cve_ids(rule, item.get('cve_ids', []))
                                    unknown_atk = _sync_attacks(rule, item.get('attack_ids', []),
                                                                effective_user_id,
                                                                atk_assoc_set=atk_assoc_set)
                                    if '__empty__' in unknown_atk and not attack_install_triggered:
                                        attack_install_triggered = True
                                        log_job(job, "ATT&CK data missing — install job already queued.",
                                                level='warning', event='progress')
                                    _import_rule_history_new(rule, item.get('update_history', []),
                                                             effective_user_id)
                                # Not wrapped in its own try/except — same
                                # reasoning as connector_pull above: this is
                                # still inside the outer try that flushed
                                # new_rules_pending (not yet committed), so a
                                # swallowed failure here would leave the
                                # session poisoned while still reporting
                                # rules_created as success. Let it propagate
                                # to the outer except below, which rolls back.
                                from app.features.rule.github_repo_core import apply_deltas_for_new_rules
                                apply_deltas_for_new_rules([rule for item, rule in new_rules_pending])
                                rules_created += len(new_rules_pending)

                            db.session.commit()
                        except Exception as exc:
                            log_job(job, f"Error importing bundle rules chunk: {exc}",
                                    level='warning', event='progress')
                            db.session.rollback()

            # Phase 3 — upsert bundles (rules are now locally available)
            for item in all_bundle_items:
                if _is_cancelled(job):
                    log_job(job, 'Cancelled.', level='warning', event='cancelled')
                    return
                try:
                    result = _upsert_bundle(connector, effective_user_id, item,
                                            triggered_by_id=job.created_by,
                                            tag_cache=tag_cache)
                    if result == 'created':
                        bundles_created += 1
                    elif result == 'updated':
                        bundles_updated += 1
                    elif result == 'skipped':
                        bundles_skipped += 1
                    db.session.commit()   # one bundle at a time: a failure only undoes its own
                except Exception as bundle_exc:
                    db.session.rollback()
                    log_job(job, f"Error on bundle '{item.get('name', '?')}': {bundle_exc}",
                            level='warning', event='progress')
                processed = rules_created + rules_updated + rules_skipped + rules_errors + bundles_created + bundles_updated + bundles_skipped
                job.done = min(processed, job.total)
            db.session.commit()

        # ── Finalize ──────────────────────────────────────────────────────────
        now       = datetime.datetime.now(datetime.timezone.utc)
        duration  = round(_time.monotonic() - t_start, 1)

        # Compute unique tag families that had no local match
        missing_families = sorted({
            f for n in all_missing_tags
            for f in [_extract_tag_family(n)] if f
        })

        if not had_error:
            connector.last_sync_at = now
            connector.is_verified  = True
        connector.rules_synced   += rules_created + rules_updated
        connector.bundles_synced += bundles_created + bundles_updated
        job.done   = job.total
        job.status = 'done'
        db.session.commit()

        summary = (
            f"Pull done in {duration}s — "
            f"rules: +{rules_created} new, ~{rules_updated} updated, "
            f"={rules_skipped} skipped, {rules_errors} errors | "
            f"bundles: +{bundles_created} new, ~{bundles_updated} updated, ={bundles_skipped} skipped."
        )
        if missing_families:
            log_job(job,
                    f"Tag families from remote not installed locally: {', '.join(missing_families)}",
                    level='warning', event='progress')

        log_job(job, summary, level='success', event='done')
        log_activity('connector.pull_done',
                     f"Connector '{connector.name}': {summary}",
                     target_type='connector', target_id=connector.id,
                     target_uuid=connector.uuid,
                     actor_id=job.created_by,
                     extra={
                         'rules_added':         rules_created,
                         'rules_updated':       rules_updated,
                         'rules_skipped':       rules_skipped,
                         'rules_errors':        rules_errors,
                         'bundles_added':       bundles_created,
                         'bundles_updated':     bundles_updated,
                         'bundles_skipped':     bundles_skipped,
                         'remote_rules':        total_rules_remote,
                         'remote_bundles':      total_bundles_remote,
                         'had_error':           had_error,
                         'duration_s':          duration,
                         'missing_tag_families': missing_families,
                         'job_id':              job.id,
                         'job_uuid':            job.uuid,
                     })


# ─── Package management ───────────────────────────────────────────────────────

@register_handler('update_package')
def handle_update_package(job, app):
    payload = job.payload or {}
    name = payload.get('name', '').strip()
    if not name:
        job.status = 'failed'
        job.error = 'No package name provided.'
        db.session.commit()
        return

    job_uuid = job.uuid
    with app.app_context():
        # Re-fetch in this context's session — the worker's `job` object belongs
        # to another session, so commits here would silently drop its changes.
        job = BackgroundJob.query.filter_by(uuid=job_uuid).first()
        if job is None:
            return
        job.total = 1
        job.done = 0
        db.session.commit()
        log_job(job, f"Upgrading: {name}", level='info', event='started')
        try:
            result = subprocess.run(
                pip_command('install', '--upgrade', name),
                capture_output=True, text=True, timeout=180,
            )
            output = (result.stdout + result.stderr).strip()
            # Emit output lines as log entries
            for line in output.splitlines()[-30:]:
                if line.strip():
                    log_job(job, line, level='info', event='progress')
            if result.returncode == 0:
                log_job(job, f"Successfully upgraded {name}.", level='success', event='done')
                job.status = 'done'
                job.done = 1
            else:
                job.status = 'failed'
                job.error = output[-500:]
                log_job(job, f"pip returned code {result.returncode}.", level='error', event='failed')
        except Exception as e:
            job.status = 'failed'
            job.error = str(e)
            log_job(job, str(e), level='error', event='failed')
        db.session.commit()


@register_handler('uninstall_package')
def handle_uninstall_package(job, app):
    payload = job.payload or {}
    name = payload.get('name', '').strip()
    if not name:
        job.status = 'failed'
        job.error = 'No package name provided.'
        db.session.commit()
        return

    job_uuid = job.uuid
    with app.app_context():
        # Re-fetch in this context's session (see handle_update_package).
        job = BackgroundJob.query.filter_by(uuid=job_uuid).first()
        if job is None:
            return
        job.total = 1
        job.done = 0
        db.session.commit()
        log_job(job, f"Uninstalling: {name}", level='warning', event='started')
        try:
            result = subprocess.run(
                pip_command('uninstall', '-y', name),
                capture_output=True, text=True, timeout=60,
            )
            output = (result.stdout + result.stderr).strip()
            for line in output.splitlines()[-20:]:
                if line.strip():
                    log_job(job, line, level='info', event='progress')
            if result.returncode == 0:
                log_job(job, f"Successfully uninstalled {name}.", level='success', event='done')
                job.status = 'done'
                job.done = 1
            else:
                job.status = 'failed'
                job.error = output[-500:]
                log_job(job, f"pip returned code {result.returncode}.", level='error', event='failed')
        except Exception as e:
            job.status = 'failed'
            job.error = str(e)
            log_job(job, str(e), level='error', event='failed')
        db.session.commit()


# ─── Git submodule management ─────────────────────────────────────────────────

@register_handler('update_submodule_bg')
def handle_update_submodule_bg(job, app):
    payload = job.payload or {}
    path = payload.get('path', '').strip()
    if not path:
        job.status = 'failed'
        job.error = 'No submodule path provided.'
        db.session.commit()
        return

    cwd = os.getcwd()
    job_uuid = job.uuid
    with app.app_context():
        # Re-fetch in this context's session (see handle_update_package).
        job = BackgroundJob.query.filter_by(uuid=job_uuid).first()
        if job is None:
            return
        job.total = 1
        job.done = 0
        db.session.commit()
        log_job(job, f"Updating submodule: {path}", level='info', event='started')
        try:
            result = subprocess.run(
                ['git', 'submodule', 'update', '--remote', '--merge', '--', path],
                capture_output=True, text=True, timeout=300, cwd=cwd,
            )
            output = (result.stdout + result.stderr).strip()
            for line in output.splitlines()[-30:]:
                if line.strip():
                    log_job(job, line, level='info', event='progress')
            if result.returncode != 0:
                job.status = 'failed'
                job.error = output[-500:]
                log_job(job, f"git returned code {result.returncode}.", level='error', event='failed')
                db.session.commit()
                return

            log_job(job, f"Submodule '{path}' updated successfully.", level='success', event='progress')

            # `git submodule update --remote` only moves the submodule's own
            # checkout ahead — it never records that new commit in this
            # repo's own tree, so `git submodule status` keeps showing it as
            # "modified" (a '+' flag) forever after, even though the content
            # is exactly what was asked for. Commit the updated pointer here
            # so the repo's recorded state matches what's checked out —
            # otherwise every click just adds another perpetual "modified".
            status = subprocess.run(
                ['git', 'status', '--porcelain', '--', path],
                capture_output=True, text=True, timeout=15, cwd=cwd,
            )
            if not status.stdout.strip():
                log_job(job, f"Submodule '{path}' was already at the latest upstream commit — nothing to commit.",
                         level='info', event='done')
                job.status = 'done'
                job.done = 1
                db.session.commit()
                return

            add_result = subprocess.run(['git', 'add', '--', path], capture_output=True, text=True, timeout=15, cwd=cwd)
            if add_result.returncode != 0:
                job.status = 'failed'
                job.error = (add_result.stderr or add_result.stdout).strip()[-500:]
                log_job(job, f"git add failed: {job.error}", level='error', event='failed')
                db.session.commit()
                return

            commit_result = subprocess.run(
                ['git', 'commit', '-m', f"chore: bump '{path}' submodule to latest upstream"],
                capture_output=True, text=True, timeout=15, cwd=cwd,
            )
            if commit_result.returncode != 0:
                job.status = 'failed'
                job.error = (commit_result.stderr or commit_result.stdout).strip()[-500:]
                log_job(job, f"git commit failed: {job.error}", level='error', event='failed')
                db.session.commit()
                return

            log_job(job, f"Committed the updated pointer for '{path}' — this instance's repo is up to date "
                         f"(git push it to keep other deployments in sync).", level='success', event='done')
            job.status = 'done'
            job.done = 1
        except Exception as e:
            job.status = 'failed'
            job.error = str(e)
            log_job(job, str(e), level='error', event='failed')
        db.session.commit()


@register_handler('remove_submodule')
def handle_remove_submodule(job, app):
    payload = job.payload or {}
    path = payload.get('path', '').strip()
    if not path:
        job.status = 'failed'
        job.error = 'No submodule path provided.'
        db.session.commit()
        return

    cwd = os.getcwd()
    job_uuid = job.uuid
    with app.app_context():
        # Re-fetch in this context's session (see handle_update_package).
        job = BackgroundJob.query.filter_by(uuid=job_uuid).first()
        if job is None:
            return
        job.total = 3
        job.done = 0
        db.session.commit()
        log_job(job, f"Removing submodule: {path}", level='warning', event='started')
        try:
            # Step 1: deinit
            r1 = subprocess.run(
                ['git', 'submodule', 'deinit', '--force', '--', path],
                capture_output=True, text=True, timeout=30, cwd=cwd,
            )
            log_job(job, (r1.stdout + r1.stderr).strip() or 'deinit done', level='info', event='progress')
            job.done = 1
            db.session.commit()

            # Step 2: git rm
            r2 = subprocess.run(
                ['git', 'rm', '-f', path],
                capture_output=True, text=True, timeout=30, cwd=cwd,
            )
            log_job(job, (r2.stdout + r2.stderr).strip() or 'git rm done', level='info', event='progress')
            job.done = 2
            db.session.commit()

            # Step 3: remove .git/modules entry
            modules_dir = os.path.join(cwd, '.git', 'modules', path)
            if os.path.isdir(modules_dir):
                import shutil
                shutil.rmtree(modules_dir, ignore_errors=True)
                log_job(job, f"Cleaned .git/modules/{path}", level='info', event='progress')

            if r1.returncode == 0 and r2.returncode == 0:
                log_job(job, f"Submodule '{path}' removed successfully.", level='success', event='done')
                job.status = 'done'
                job.done = 3
            else:
                err = (r1.stderr + r2.stderr).strip()
                job.status = 'failed'
                job.error = err[-500:]
                log_job(job, f"Removal may be incomplete: {err[:300]}", level='warning', event='failed')
        except Exception as e:
            job.status = 'failed'
            job.error = str(e)
            log_job(job, str(e), level='error', event='failed')
        db.session.commit()


# ─────────────────────────────────────────────────────────────────────────────
#  bulk_update_decision — accept or reject all pending rule updates for a scan
# ─────────────────────────────────────────────────────────────────────────────

@register_handler('bulk_update_decision')
def handle_bulk_update_decision(job, app):
    # No nested `with app.app_context()` here — the worker loop that calls
    # this handler already holds one, and `job`/`db.session` were bound to
    # that outer context. Pushing a second one gives `db.session` a *different*
    # underlying SQLAlchemy Session that has no idea `job` was mutated, so
    # `job.done = n; db.session.commit()` silently commits nothing for `job`
    # (see job_worker.py's own comment about this exact footgun for handlers
    # that spawn their own app_context).
    try:
        sid    = job.payload.get('sid')
        action = job.payload.get('action')  # 'accept' | 'reject'

        from app.features.rule.rule_core import (
            get_rule_update_list_filtered, accept_all_update, reject_all_update,
        )
        rule_list, count = get_rule_update_list_filtered(
            sid,
            f_found=job.payload.get('f_found'),
            f_error=job.payload.get('f_error'),
            f_syntax_valid=job.payload.get('f_syntax_valid'),
        )

        job.total = max(count, 1)
        if not rule_list or count == 0:
            log_job(job, 'No pending updates found.', level='info', event='done')
            job.status = 'done'
            job.done = job.total
            db.session.commit()
            return

        verb_ing = 'Accepted' if action == 'accept' else 'Rejected'
        stopped  = {'early': False}

        def _on_progress(n, rule):
            job.done = n
            log_job(job, f"{verb_ing} '{rule.name_rule}'", level='info', event='progress')

        def _should_stop():
            if _is_cancelled(job):
                log_job(job, f"Cancelled at {job.done}/{job.total} ({job.progress_pct}% done).",
                        level='warning', event='cancelled')
                stopped['early'] = True
                return True
            if _should_pause(job):
                db.session.commit()
                log_job(job, f"Paused at {job.done}/{job.total} ({job.progress_pct}% done). Click Resume to continue.",
                        level='info', event='paused')
                stopped['early'] = True
                return True
            return False

        ok = (accept_all_update(rule_list, on_progress=_on_progress, should_stop=_should_stop) if action == 'accept'
              else reject_all_update(rule_list, on_progress=_on_progress, should_stop=_should_stop))

        if stopped['early']:
            db.session.commit()
            return

        job.done   = job.total
        job.status = 'done' if ok else 'failed'
        verb = 'accepted' if action == 'accept' else 'rejected'
        log_job(job, f'{count} update(s) {verb}.', level='success' if ok else 'error', event='done')
    except Exception as e:
        job.status = 'failed'
        job.error  = str(e)
        log_job(job, str(e), level='error', event='failed')
    db.session.commit()


# ─────────────────────────────────────────────────────────────────────────────
#  pending_update_history_bulk_decision — Accept/Reject/Delete on the Pending
#  Updates page (RuleUpdateHistory rows), for a bulk action large enough that
#  running it inline in the request would time out — see rule.py's
#  bulk_pending_update_decision route for the inline-vs-job threshold.
# ─────────────────────────────────────────────────────────────────────────────

@register_handler('pending_update_history_bulk_decision')
def handle_pending_update_history_bulk_decision(job, app):
    try:
        action = job.payload.get('action')  # 'accept' | 'reject' | 'delete'
        ids    = job.payload.get('ids') or []

        from app.features.rule.rule_core import (
            accept_update_history, reject_update_history, delete_update_history,
        )
        action_fn = {
            'accept': accept_update_history,
            'reject': reject_update_history,
            'delete': delete_update_history,
        }.get(action)

        job.total = max(len(ids), 1)
        if not ids or not action_fn:
            log_job(job, 'Nothing to do.', level='info', event='done')
            job.status = 'done'
            job.done = job.total
            db.session.commit()
            return

        done_count = 0
        for i, history_id in enumerate(ids):
            if _is_cancelled(job):
                log_job(job, f"Cancelled at {job.done}/{job.total} ({job.progress_pct}% done).",
                        level='warning', event='cancelled')
                db.session.commit()
                return
            if _should_pause(job):
                db.session.commit()
                log_job(job, f"Paused at {job.done}/{job.total} ({job.progress_pct}% done). Click Resume to continue.",
                        level='info', event='paused')
                db.session.commit()
                return

            try:
                ok = action_fn(history_id)
                ok = ok[0] if isinstance(ok, tuple) else ok
                if ok:
                    done_count += 1
            except Exception as e:
                log_job(job, f'Entry {history_id}: {e}', level='warning', event='progress')

            job.done = i + 1
            if job.done % 25 == 0 or job.done == job.total:
                log_job(job, f'{action.capitalize()}ed {job.done}/{job.total}…', level='info', event='progress')
                db.session.commit()

        job.status = 'done'
        log_job(job, f'{done_count}/{job.total} entr{"y" if job.total == 1 else "ies"} {action}ed.',
                level='success', event='done')
    except Exception as e:
        job.status = 'failed'
        job.error  = str(e)
        log_job(job, str(e), level='error', event='failed')
    db.session.commit()


# ─────────────────────────────────────────────────────────────────────────────
#  audit_suricata_rules — one-time health check for issue #61
#  (docs/design/suricata_sagan_rework.md): runs every active format=
#  'suricata' rule through the (now-tightened) SuricataRule.validate() and
#  buckets it as ok / should-be-sagan / genuinely-broken, so an admin can
#  act on each bucket with one click afterwards (see suricata_sagan_reclassify
#  and suricata_audit_act routes in rule.py) instead of guessing.
# ─────────────────────────────────────────────────────────────────────────────

@register_handler('audit_suricata_rules')
def handle_audit_suricata_rules(job, app):
    try:
        from app.features.rule.rule_format.available_format.suricata_format import SuricataRule
        from app.features.rule.rule_format.available_format._snort_family_common import looks_like_sagan

        suricata = SuricataRule()
        total = Rule.query.filter(Rule.format == 'suricata', Rule.is_deleted == False).count()
        job.total = max(total, 1)
        db.session.commit()

        ok_count   = 0
        sagan_ids  = []
        broken_ids = []

        # Keyset pagination (WHERE id > last_id ORDER BY id LIMIT N), not
        # yield_per()/a server-side cursor — psycopg2's named cursor doesn't
        # survive a commit() while still being iterated ("named cursor
        # isn't valid anymore"), and this handler needs to commit
        # periodically for the UI's live progress. Each batch below is a
        # complete, already-fetched query result, so committing between
        # batches is safe.
        BATCH = 1000
        last_id = 0
        done = 0

        while True:
            if _is_cancelled(job):
                log_job(job, f"Cancelled at {job.done}/{job.total} ({job.progress_pct}% done).",
                        level='warning', event='cancelled')
                db.session.commit()
                return
            if _should_pause(job):
                db.session.commit()
                log_job(job, f"Paused at {job.done}/{job.total} ({job.progress_pct}% done). Click Resume to continue.",
                        level='info', event='paused')
                db.session.commit()
                return

            batch = (Rule.query
                      .filter(Rule.format == 'suricata', Rule.is_deleted == False, Rule.id > last_id)
                      .order_by(Rule.id.asc())
                      .with_entities(Rule.id, Rule.to_string)
                      .limit(BATCH)
                      .all())
            if not batch:
                break

            for rule_id, content in batch:
                result = suricata.validate(content or '')
                if result.ok:
                    ok_count += 1
                elif looks_like_sagan(content or ''):
                    sagan_ids.append(rule_id)
                else:
                    broken_ids.append(rule_id)
                done += 1

            last_id  = batch[-1][0]
            job.done = done
            log_job(job, f'Audited {job.done}/{job.total}… {ok_count} ok, '
                         f'{len(sagan_ids)} look like Sagan, {len(broken_ids)} broken so far.',
                    level='info', event='progress')
            db.session.commit()

        # payload is a plain JSON column (not MutableDict) — reassign the
        # whole dict rather than mutate in place, or SQLAlchemy won't see
        # the change and this commit silently persists nothing new.
        job.payload = {**(job.payload or {}), 'ok_count': ok_count,
                        'sagan_ids': sagan_ids, 'broken_ids': broken_ids}
        job.status = 'done'
        log_job(job, f'Audit complete — {ok_count} ok, {len(sagan_ids)} should become Sagan, '
                     f'{len(broken_ids)} broken (recommend review/trash).',
                level='success', event='done')
    except Exception as e:
        job.status = 'failed'
        job.error  = str(e)
        log_job(job, str(e), level='error', event='failed')
    db.session.commit()


# ─────────────────────────────────────────────────────────────────────────────
#  deep_validate_suricata_rules — real-engine validation over a bounded batch
#  of Suricata rules (issue #61 suggestion #1). Each call is a real
#  `suricata -T -v` subprocess run (~0.5-5s — see
#  docs/design/suricata_language_server_integration.md), so this only ever
#  processes a bounded slice (payload['limit'], admin-chosen at trigger time)
#  per job, not the whole corpus — an admin runs it again to cover the next
#  slice. Resumable via the standard _resume_offset convention if paused
#  mid-slice.
# ─────────────────────────────────────────────────────────────────────────────

@register_handler('deep_validate_suricata_rules')
def handle_deep_validate_suricata_rules(job, app):
    try:
        from app.features.rule.rule_format.deep_validate import (
            deep_validate_suricata_rule, is_deep_validation_configured,
        )

        if not is_deep_validation_configured():
            log_job(job, 'Deep validation is not configured on this instance (SURICATA_BINARY_PATH unset).',
                    level='error', event='failed')
            job.status = 'failed'
            job.error  = 'Not configured'
            db.session.commit()
            return

        payload = job.payload or {}
        limit   = min(int(payload.get('limit') or 500), 5000)
        offset  = payload.get('_resume_offset', 0)

        query = (Rule.query
                 .filter(Rule.format == 'suricata', Rule.is_deleted == False)
                 .order_by(Rule.id.asc())
                 .with_entities(Rule.id, Rule.to_string))

        if job.total == 0:
            job.total = min(query.count(), limit)
            db.session.commit()
            log_job(job, f'Deep-validating up to {job.total} Suricata rule(s) against a real engine…',
                    level='info', event='started')
        elif offset > 0:
            log_job(job, f'Resuming from offset {offset} ({offset}/{job.total} already done).',
                    level='info', event='resumed')

        ok_count   = payload.get('_ok_count', 0)
        failed     = payload.get('_failed', [])  # [{id, title, message}], capped below

        batch = query.offset(offset).limit(limit - offset).all()

        for i, (rule_id, content) in enumerate(batch):
            if _is_cancelled(job):
                log_job(job, f"Cancelled at {job.done}/{job.total} ({job.progress_pct}% done).",
                        level='warning', event='cancelled')
                db.session.commit()
                return
            if _should_pause(job):
                job.payload = {**payload, '_resume_offset': offset + i,
                                '_ok_count': ok_count, '_failed': failed}
                db.session.commit()
                log_job(job, f"Paused at {job.done}/{job.total} ({job.progress_pct}% done). Click Resume to continue.",
                        level='info', event='paused')
                return

            result = deep_validate_suricata_rule(content or '')
            if result.get('error'):
                log_job(job, f'Rule #{rule_id}: {result["error"]}', level='warning', event='progress')
            elif result.get('ok'):
                ok_count += 1
            else:
                rule = Rule.query.get(rule_id)
                msg = result['diagnostics'][0]['message'] if result.get('diagnostics') else 'Unknown error'
                if len(failed) < 200:  # cap stored detail — a job.payload isn't meant to hold thousands of messages
                    failed.append({'id': rule_id, 'title': rule.title if rule else '?', 'message': msg})

            job.done = offset + i + 1
            if job.done % 20 == 0 or job.done == job.total:
                log_job(job, f'Deep-validated {job.done}/{job.total}… {ok_count} ok, {len(failed)} failed so far.',
                        level='info', event='progress')
                db.session.commit()

        job.payload = {**payload, '_ok_count': ok_count, '_failed': failed,
                        'ok_count': ok_count, 'failed': failed}
        job.status = 'done'
        log_job(job, f'Deep validation complete — {ok_count} ok, {len(failed)} failed a real engine check.',
                level='success', event='done')
    except Exception as e:
        job.status = 'failed'
        job.error  = str(e)
        log_job(job, str(e), level='error', event='failed')
    db.session.commit()


# ─────────────────────────────────────────────────────────────────────────────
#  reclassify_suricata_to_sagan — one-time retroactive fix for issue #61:
#  Suricata rules that are actually Sagan rules (see
#  docs/design/suricata_sagan_rework.md). ids are resolved up front by the
#  triggering route (get_mistagged_suricata_rule_ids) so the job's payload
#  is a stable, already-computed list rather than re-deriving it mid-run.
# ─────────────────────────────────────────────────────────────────────────────

@register_handler('reclassify_suricata_to_sagan')
def handle_reclassify_suricata_to_sagan(job, app):
    try:
        ids = job.payload.get('ids') or []

        from app.features.rule.rule_core import reclassify_mistagged_suricata_rules

        job.total = max(len(ids), 1)
        if not ids:
            log_job(job, 'Nothing to reclassify.', level='info', event='done')
            job.status = 'done'
            job.done = job.total
            db.session.commit()
            return

        def _on_progress(n, rule):
            job.done = n
            if n % 100 == 0 or n == job.total:
                log_job(job, f'Reclassified {n}/{job.total}…', level='info', event='progress')
                db.session.commit()

        def _should_stop():
            if _is_cancelled(job):
                log_job(job, f"Cancelled at {job.done}/{job.total} ({job.progress_pct}% done).",
                        level='warning', event='cancelled')
                return True
            if _should_pause(job):
                db.session.commit()
                log_job(job, f"Paused at {job.done}/{job.total} ({job.progress_pct}% done). Click Resume to continue.",
                        level='info', event='paused')
                return True
            return False

        count = reclassify_mistagged_suricata_rules(ids, on_progress=_on_progress, should_stop=_should_stop)

        if job.done < job.total and (_is_cancelled(job) or _should_pause(job)):
            db.session.commit()
            return

        job.done = job.total
        job.status = 'done'
        log_job(job, f'{count} rule(s) reclassified from suricata to sagan.', level='success', event='done')
    except Exception as e:
        job.status = 'failed'
        job.error  = str(e)
        log_job(job, str(e), level='error', event='failed')
    db.session.commit()


# ─────────────────────────────────────────────────────────────────────────────
#  bulk_new_rules_decision — add or reject all new rules found in a scan
# ─────────────────────────────────────────────────────────────────────────────

@register_handler('bulk_new_rules_decision')
def handle_bulk_new_rules_decision(job, app):
    # No nested `with app.app_context()` — see the comment on
    # handle_bulk_update_decision() just above for why that silently breaks
    # progress tracking (job.done/total mutations end up on the wrong session).
    try:
        sid     = job.payload.get('sid')
        action  = job.payload.get('action')   # 'add' | 'reject'
        user_id = job.payload.get('user_id')

        from app.features.rule.rule_core import (
            get_valid_new_rules_by_sid, reject_all_new_rules_by_sid,
            import_single_new_rule,
        )
        from app.core.db_class.user import User

        if action == 'reject':
            reject_all_new_rules_by_sid(sid)
            job.done = job.total = 1
            job.status = 'done'
            log_job(job, 'All new rules rejected.', level='success', event='done')
            db.session.commit()
            return

        # action == 'add'
        new_rules = get_valid_new_rules_by_sid(sid)
        job.total = max(len(new_rules), 1)

        if not new_rules:
            log_job(job, 'No valid new rules to add.', level='info', event='done')
            job.status = 'done'
            job.done = job.total
            db.session.commit()
            return

        user   = User.query.get(user_id)
        # who the new rules belong to (chosen on the page, resolve_new_rule_owner); older jobs: the user
        owner  = User.query.get(job.payload.get('owner_id')) if job.payload.get('owner_id') else user
        added  = errors = 0

        for i, nr in enumerate(new_rules):
            if _is_cancelled(job):
                log_job(job, f"Cancelled — {added} added, {errors} error(s) before stopping.",
                        level='warning', event='cancelled')
                return
            if _should_pause(job):
                db.session.commit()
                log_job(job, f"Paused — {added} added, {errors} error(s) so far. Click Resume to continue.",
                        level='info', event='paused')
                return

            added_ok, message = import_single_new_rule(nr, user, owner)
            if added_ok:
                added += 1
                log_job(job, message, level='success', event='progress')
            else:
                errors += 1
                log_job(job, message, level='warning', event='progress')

            job.done = i + 1
            db.session.commit()

        job.status = 'done'
        log_job(job, f'{added} rule(s) added, {errors} error(s).', level='success', event='done')
    except Exception as e:
        job.status = 'failed'
        job.error  = str(e)
        log_job(job, str(e), level='error', event='failed')
    db.session.commit()


# ─── ownership_transfer_bulk ───────────────────────────────────────────────────

OWNERSHIP_BATCH = 100

@register_handler('ownership_transfer_bulk')
def handle_ownership_transfer_bulk(job, app):
    """
    Transfer ownership of a large set of rules to a new owner in batches.

    Payload:
        request_id : int        — RequestOwnerRule id
        rule_ids   : list[int]  — rules to transfer
    """
    payload    = job.payload or {}
    request_id = payload.get('request_id')
    rule_ids   = payload.get('rule_ids', [])

    if not request_id or not rule_ids:
        log_job(job, "Missing request_id or rule_ids.", level='error', event='done')
        job.status = 'failed'
        db.session.commit()
        return

    ownership_request = RequestOwnerRule.query.get(request_id)
    if not ownership_request:
        log_job(job, f"RequestOwnerRule #{request_id} not found.", level='error', event='done')
        job.status = 'failed'
        db.session.commit()
        return

    total = len(rule_ids)
    if job.total == 0:
        job.total = total
        db.session.commit()

    # Mark request as approved upfront
    ownership_request.status = 'approved'
    db.session.commit()
    log_job(job, f"Starting transfer of {total} rule(s) to user #{ownership_request.user_id}.",
            level='info', event='started')

    offset    = payload.get('_resume_offset', 0)
    new_owner = ownership_request.user_id
    source    = ownership_request.rule_source
    transferred = 0

    for i in range(offset, total, OWNERSHIP_BATCH):
        if _is_cancelled(job):
            log_job(job, "Cancelled.", level='warning', event='cancelled')
            return
        while _should_pause(job):
            import time; time.sleep(2)

        chunk_ids = rule_ids[i:i + OWNERSHIP_BATCH]

        # Transfer ownership
        Rule.query.filter(Rule.id.in_(chunk_ids)).update(
            {"user_id": new_owner}, synchronize_session=False
        )

        # Auto-reject other pending requests for these rules
        RequestOwnerRule.query.filter(
            RequestOwnerRule.rule_id.in_(chunk_ids),
            RequestOwnerRule.status == 'pending',
            RequestOwnerRule.id != request_id,
        ).update(
            {"status": "rejected", "user_id_to_send": new_owner},
            synchronize_session=False,
        )

        db.session.commit()
        transferred += len(chunk_ids)
        job.done = transferred
        _save_offset(job, i + OWNERSHIP_BATCH)
        db.session.commit()
        log_job(job, f"{transferred}/{total} rule(s) transferred.", level='info', event='progress')

    # Also reject pending source-level requests if applicable
    if source:
        RequestOwnerRule.query.filter(
            RequestOwnerRule.rule_source == source,
            RequestOwnerRule.status == 'pending',
            RequestOwnerRule.id != request_id,
        ).update(
            {"status": "rejected", "user_id_to_send": new_owner},
            synchronize_session=False,
        )
        db.session.commit()

    # Notify the requester
    try:
        from app.features.notification.notification_core import notify_ownership_decision
        notify_ownership_decision(ownership_request, approved=True,
                                  rule_title=f"{transferred} rules from {source or 'source'}")
    except Exception as _e:
        log_job(job, f"Notification error: {_e}", level='warning')

    log_job(job, f"Done — {transferred} rule(s) transferred.", level='success', event='done')


# ─── bulk_transfer_ownership (admin manual grant, no formal request) ──────────

@register_handler('bulk_transfer_ownership')
def handle_bulk_transfer_ownership(job, app):
    """
    Admin-initiated ownership transfer — picks rules directly via the
    RuleList selector (no RequestOwnerRule involved), grants ownership to an
    arbitrary target user.

    Payload:
        new_owner_id : int   — user to become the new owner
        filters      : dict  — same shape _build_rule_query expects
                                ({'rule_ids': [...]} for a manual pick, or
                                filter criteria for "all matching")
    """
    payload      = job.payload or {}
    new_owner_id = payload.get('new_owner_id')
    filters      = payload.get('filters', {})
    offset       = payload.get('_resume_offset', 0)

    if not new_owner_id:
        raise ValueError("No new_owner_id provided.")

    new_owner = User.query.get(new_owner_id)
    if not new_owner:
        raise ValueError(f"Target user #{new_owner_id} not found.")

    rule_query = _build_rule_query(filters)

    if job.total == 0:
        job.total = rule_query.count()
        db.session.commit()
        log_job(job,
            f"Job started — granting ownership of {job.total} rule(s) to "
            f"{new_owner.get_username()} (#{new_owner_id}).",
            level='info', event='started')
    elif offset > 0:
        log_job(job,
            f"Resuming from offset {offset} ({offset}/{job.total} already processed, "
            f"{job.progress_pct}% done)",
            level='info', event='resumed')

    if job.total == 0:
        log_job(job, "No rules matched the filters — nothing to do.", level='warning', event='done')
        return

    batch_num   = 0
    transferred = 0

    while True:
        if _is_cancelled(job):
            log_job(job,
                f"Job cancelled at offset {offset} ({job.progress_pct}% done — "
                f"{transferred} rule(s) transferred so far).",
                level='warning', event='cancelled')
            return
        if _should_pause(job):
            _save_offset(job, offset)
            db.session.commit()
            log_job(job,
                f"Job paused at offset {offset} ({job.progress_pct}% done). Click Resume to continue.",
                level='info', event='paused')
            return

        batch_ids = [
            r[0] for r in
            rule_query.with_entities(Rule.id).offset(offset).limit(OWNERSHIP_BATCH).all()
        ]
        if not batch_ids:
            break

        # Snapshot pre-transfer state so each rule's OWN history shows the
        # ownership change (old owner -> new owner) — the bulk .update() below
        # bypasses ORM instance tracking entirely, so this is the only place
        # that can capture it.
        from app.features.rule.rule_core import rule_metadata_snapshot, create_rule_history, add_contributor
        batch_rules    = Rule.query.filter(Rule.id.in_(batch_ids)).all()
        old_snapshots  = {r.id: rule_metadata_snapshot(r) for r in batch_rules}

        Rule.query.filter(Rule.id.in_(batch_ids)).update(
            {"user_id": new_owner_id}, synchronize_session=False
        )

        # A rule reassigned by an admin shouldn't leave a stale pending claim
        # for the OLD owner sitting in the requests queue.
        RequestOwnerRule.query.filter(
            RequestOwnerRule.rule_id.in_(batch_ids),
            RequestOwnerRule.status == 'pending',
        ).update(
            {"status": "rejected", "user_id_to_send": new_owner_id},
            synchronize_session=False,
        )

        db.session.commit()

        new_owner_name = f"{new_owner.first_name} {new_owner.last_name}".strip()
        for rid, old_snap in old_snapshots.items():
            new_snap = {**old_snap, "owner_id": new_owner_id, "owner_name": new_owner_name}
            create_rule_history({
                "id": rid,
                "title": old_snap.get("title") or "Unknown Title",
                "success": True,
                "manual_submit": False,
                "message": f"Ownership transferred to {new_owner_name} (bulk admin action)",
                "old_snapshot": old_snap,
                "new_snapshot": new_snap,
                "change_type": "ownership",
                "analyzed_by_user_id": job.created_by,
            })
            log_activity("rule.ownership_transfer",
                         f"Ownership of '{old_snap.get('title') or 'Unknown Title'}' transferred to {new_owner_name} (bulk admin action)",
                         target_type="rule", target_id=rid,
                         icon="fa-solid fa-user-shield", category="rule",
                         actor_id=job.created_by,
                         extra={'job_id': job.id, 'job_uuid': job.uuid})

            # The dispossessed owner authored/held this rule — credit them as a contributor.
            previous_owner_id = old_snap.get("owner_id")
            if previous_owner_id and previous_owner_id != new_owner_id:
                add_contributor(previous_owner_id, rid)

        transferred += len(batch_ids)
        offset      += len(batch_ids)
        batch_num   += 1
        job.done     = transferred
        _save_offset(job, offset)
        _append_transferred_ids(job, batch_ids)
        db.session.commit()

        if batch_num % LOG_EVERY == 0:
            log_job(job,
                f"Progress: {job.done}/{job.total} rules ({job.progress_pct}%) transferred.",
                level='info', event='progress')

    all_transferred_ids = (job.payload or {}).get('_transferred_ids', [])

    try:
        from app.features.notification.notification_core import notify_ownership_granted
        notify_ownership_granted(new_owner_id, transferred)
    except Exception as _e:
        log_job(job, f"Notification error: {_e}", level='warning')

    log_job(job,
        f"Done — {transferred} rule(s) transferred to {new_owner.get_username()}.",
        level='success', event='done')
    log_activity('admin.bulk_transfer_ownership',
                 f"Manually transferred ownership of {transferred} rule(s) to {new_owner.get_username()} (#{new_owner_id})",
                 target_type='user', target_id=new_owner_id, target_uuid=getattr(new_owner, 'uuid', None),
                 actor_id=job.created_by,
                 extra={'rule_count': transferred, 'filters': filters, 'job_id': job.id, 'job_uuid': job.uuid})

    # Manual grants bypass the formal request/approval flow entirely, so
    # without this the History tab would show no record of them at all.
    # Mirror the shape of a normal request that got approved: the new owner
    # is the "requester" (user_id) and the admin who granted it is the
    # approver (user_id_to_send) — same as if the new owner had asked and
    # the admin had said yes, just recorded after the fact as already
    # "approved" since the transfer already happened.
    if transferred > 0:
        now = datetime.datetime.now(tz=datetime.timezone.utc)
        history_entry = RequestOwnerRule(
            uuid=str(uuid_mod.uuid4()),
            user_id=new_owner_id,
            user_id_to_send=job.created_by,
            title=f"Ownership grant — {transferred} rule(s)",
            content=(f"{new_owner.get_username()} was granted ownership of {transferred} rule(s) "
                     f"(manually approved by an administrator)."),
            status="approved",
            created_at=now,
            updated_at=now,
            rule_ids=all_transferred_ids or None,
        )
        db.session.add(history_entry)
        db.session.commit()


# ─── github_proposal_bulk_import (accepted GitHub import proposals) ─────────

@register_handler('github_proposal_bulk_import')
def handle_github_proposal_bulk_import(job, app):
    """
    Sequentially imports every accepted GithubProposal in the batch, one repo
    at a time (single-threaded — Session_class.run_sync, no daemon threads),
    attributing new rules' ownership to either the requester or the admin who
    accepted the batch. This runs the exact same Session_class an interactive
    "Add rule from GitHub" import uses — proposal.importer_result_uuid is set
    (and the session registered in SessionModel.sessions) BEFORE run_sync()
    is called, so /rule/import_loading/<uuid> shows live progress instead of
    only reporting once everything is already done.

    If the repo already had rules in Rulezet under a different owner, this
    always imports first (picking up anything added upstream since the last
    import) and only THEN queues a 'bulk_transfer_ownership' job (fire and
    forget — never awaited, see handle_github_sync_schedule_run's docstring
    on why a job handler must never block on another job) to hand those
    pre-existing rules to the chosen owner too.

    Payload:
        proposal_uuids : list[str]
        ownership_mode : 'requester' | 'admin'
    """
    from app.features.rule.rule_from_github.import_rule import session_class as SessionModel
    from app.features.rule.rule_format.utils_format.utils_import_update import (
        clone_or_access_repo, generic_repo_metadata, github_repo_metadata, valider_repo_github,
    )

    payload = job.payload or {}
    proposal_uuids = payload.get('proposal_uuids', [])
    ownership_mode = payload.get('ownership_mode', 'admin')
    offset = payload.get('_resume_offset', 0)

    acting_admin = User.query.get(job.created_by)
    if not acting_admin:
        raise ValueError(f"Acting admin #{job.created_by} not found.")

    if job.total == 0:
        job.total = len(proposal_uuids)
        db.session.commit()
        log_job(job, f"Job started — importing {job.total} accepted proposal(s).",
                level='info', event='started')
    elif offset > 0:
        log_job(job, f"Resuming from proposal {offset + 1}/{job.total}.",
                level='info', event='resumed')

    if job.total == 0:
        log_job(job, "No proposals to import.", level='warning', event='done')
        return

    done = offset
    while offset < len(proposal_uuids):
        if _is_cancelled(job):
            log_job(job, f"Job cancelled after {done}/{job.total} proposal(s).",
                    level='warning', event='cancelled')
            return
        if _should_pause(job):
            _save_offset(job, offset)
            db.session.commit()
            log_job(job, f"Job paused after {done}/{job.total} proposal(s). Click Resume to continue.",
                    level='info', event='paused')
            return

        proposal_uuid = proposal_uuids[offset]
        proposal = GithubProposal.query.filter_by(uuid=proposal_uuid).first()
        if not proposal:
            log_job(job, f"Proposal {proposal_uuid} no longer exists — skipping.", level='warning')
            offset += 1
            done += 1
            job.done = done
            _save_offset(job, offset)
            db.session.commit()
            continue

        owner = proposal.requester if ownership_mode == 'requester' else acting_admin
        try:
            if not valider_repo_github(proposal.repo_url, is_generic_source=proposal.is_generic_source):
                raise ValueError("Invalid repository URL.")

            repo_dir, _ = clone_or_access_repo(
                proposal.repo_url, branch=proposal.branch, is_generic_source=proposal.is_generic_source,
            )
            if not repo_dir:
                raise ValueError("Failed to clone or access the repository.")

            if proposal.is_generic_source:
                info = generic_repo_metadata(proposal.repo_url, proposal.license, owner)
            else:
                info = github_repo_metadata(proposal.repo_url, proposal.license)
            if proposal.branch:
                info['branch'] = proposal.branch

            session = SessionModel.Session_class(repo_dir, owner, info)

            # Set the tracking id and register the session BEFORE the blocking
            # run_sync() call, and only then — so /rule/import_loading/<uuid>
            # (and the proposal detail page polling for importer_result_uuid)
            # can find and report live progress the same way a direct "Add
            # rule from GitHub" import does, instead of only becoming visible
            # once the whole thing is already done.
            proposal.importer_result_uuid = session.uuid
            db.session.commit()
            SessionModel.sessions.append(session)

            imported, skipped, bad_rules, _total = session.run_sync(app, owner)

            proposal.status = 'imported'
            db.session.commit()

            log_job(job,
                    f"Imported '{proposal.repo_url}': {imported} imported, {skipped} skipped, {bad_rules} invalid.",
                    level='success', event='progress')

            try:
                from app.features.notification.notification_core import notify_github_proposal_import_done
                notify_github_proposal_import_done(proposal.user_id, proposal.repo_url, imported, success=True)
            except Exception as e:
                log_job(job, f"Notification error: {e}", level='warning')

            # The import just ran regardless of whether this source already
            # had rules in Rulezet (see decide_proposals — no more "either
            # import or hand over ownership" split). If it did, and some of
            # those pre-existing rules belong to someone other than the
            # chosen owner, hand them over too — fire-and-forget (a separate
            # BackgroundJob, not awaited: this handler must never block on
            # another job, see handle_github_sync_schedule_run's docstring).
            try:
                from app.features.rule.rule_core import _active
                from app.features.rule.rule_from_github.proposal.proposal_core import _normalize_repo_url
                other_owned = _active().filter(
                    Rule.source.ilike(f"%{_normalize_repo_url(proposal.repo_url)}%"),
                    Rule.user_id != owner.id,
                ).count()
            except Exception:
                other_owned = 0
            if other_owned:
                import app.features.jobs.jobs_core as jobs_core
                transfer_job = jobs_core.create_job(
                    job_type='bulk_transfer_ownership',
                    payload={
                        'new_owner_id': owner.id,
                        'filters': {'sources': _normalize_repo_url(proposal.repo_url)},
                    },
                    label=f"Transfer ownership of pre-existing rules from {proposal.repo_url} to {owner.get_username()}",
                    created_by=job.created_by,
                )
                if transfer_job:
                    log_job(job,
                            f"{other_owned} pre-existing rule(s) from '{proposal.repo_url}' queued for "
                            f"ownership transfer to {owner.get_username()} (job {transfer_job.uuid}).",
                            level='info', event='progress')

        except Exception as e:
            db.session.rollback()
            proposal.status = 'failed'
            db.session.commit()
            # A systemic failure before Session_class.process() reaches its own
            # normal end-of-run finalization (e.g. the clone itself failing)
            # would otherwise leave a stale, "still running forever" entry in
            # SessionModel.sessions for /rule/import_loading/<uuid> to trip on.
            if 'session' in locals() and session in SessionModel.sessions:
                SessionModel.sessions.remove(session)
            log_job(job, f"Failed importing '{proposal.repo_url}': {e}", level='error', event='progress')

            try:
                from app.features.notification.notification_core import notify_github_proposal_import_done
                notify_github_proposal_import_done(proposal.user_id, proposal.repo_url, 0, success=False, error=str(e))
            except Exception as e2:
                log_job(job, f"Notification error: {e2}", level='warning')

        offset += 1
        done += 1
        job.done = done
        _save_offset(job, offset)
        db.session.commit()

    log_job(job, f"Done — processed {done}/{job.total} proposal(s).", level='success', event='done')
    log_activity('admin.github_proposal_bulk_import',
                 f"Imported {done} accepted repository proposal(s) (ownership: {ownership_mode})",
                 target_type='job', target_id=job.id, target_uuid=job.uuid,
                 actor_id=job.created_by,
                 extra={'proposal_uuids': proposal_uuids, 'ownership_mode': ownership_mode})


# ─── ATT&CK: update catalogue from MITRE ─────────────────────────────────────

@register_handler('update_attack_data')
def handle_update_attack_data(job, app):
    """Download MITRE ATT&CK STIX bundle and upsert AttackTechnique rows."""
    log_job(job, 'Fetching ATT&CK data from MITRE GitHub…', level='info', event='start')
    try:
        from app.features.attack.attack_core import fetch_and_update_attack_data
        created, updated = fetch_and_update_attack_data()
        job.done = 1
        db.session.commit()
        log_job(job, f'Done — {created} techniques created, {updated} updated.',
                level='success', event='done')
    except Exception as exc:
        log_job(job, f'Error: {exc}', level='error', event='error')
        raise


# ─── ATT&CK: bulk auto-parse rules ───────────────────────────────────────────

ATTACK_PARSE_BATCH = 500

@register_handler('bulk_parse_attack_rules')
def handle_bulk_parse_attack_rules(job, app):
    """
    Scan all (or format-filtered) rules and auto-create RuleAttackAssociation
    entries by parsing rule content for ATT&CK technique IDs.
    """
    payload  = job.payload or {}
    fmt      = payload.get('format')        # optional format filter, e.g. 'sigma'
    offset   = payload.get('_resume_offset', 0)

    from app.features.attack.attack_core import _extract_technique_ids
    from app.core.db_class.attack import AttackTechnique, RuleAttackAssociation
    import datetime as _dt

    # Build query
    q = Rule.query.filter(Rule.is_deleted == False)
    if fmt:
        q = q.filter(Rule.format == fmt)

    if job.total == 0:
        job.total = q.count()
        db.session.commit()
        log_job(job, f'Starting — {job.total} rules to parse.', level='info', event='start')

    # Cache all known technique IDs — include deprecated ones so sigma rules
    # that explicitly reference deprecated IDs (e.g. T1068) are still associated.
    known_ids = {
        t.technique_id
        for t in AttackTechnique.query.all()
    }
    if not known_ids:
        log_job(job, 'No ATT&CK techniques in DB — run "Update ATT&CK data" job first.',
                level='warning', event='done')
        job.done = job.total
        db.session.commit()
        return

    total_added = 0
    batch_num   = 0

    while True:
        if _is_cancelled(job): # noqa — defined in local scope via job_worker helpers
            log_job(job, 'Cancelled.', level='warning', event='cancelled')
            return
        while _should_pause(job):
            import time; time.sleep(2)

        rules = (
            q.with_entities(Rule.id, Rule.format, Rule.to_string)
            .offset(offset)
            .limit(ATTACK_PARSE_BATCH)
            .all()
        )
        if not rules:
            break

        new_assocs = []
        # Fetch existing associations for this batch to avoid duplicates
        rule_ids = [r.id for r in rules]
        existing = {
            (a.rule_id, a.technique_id)
            for a in RuleAttackAssociation.query.filter(
                RuleAttackAssociation.rule_id.in_(rule_ids)
            ).all()
        }

        for rule_id, rule_fmt, content in rules:
            ids = _extract_technique_ids(rule_fmt or '', content or '')
            for tid in dict.fromkeys(ids):   # dedup
                if tid not in known_ids:
                    continue
                if (rule_id, tid) in existing:
                    continue
                new_assocs.append({
                    'uuid':         str(uuid_mod.uuid4()),
                    'rule_id':      rule_id,
                    'technique_id': tid,
                    'user_id':      None,
                    'source':       'auto',
                    'added_at':     _dt.datetime.now(tz=_dt.timezone.utc),
                })
                existing.add((rule_id, tid))

        if new_assocs:
            db.session.bulk_insert_mappings(RuleAttackAssociation, new_assocs)
            db.session.commit()
            total_added += len(new_assocs)
            _refresh_quality_scores({a['rule_id'] for a in new_assocs})

        offset   += len(rules)
        job.done  = offset
        _save_offset(job, offset)
        db.session.commit()

        batch_num += 1
        if batch_num % LOG_EVERY == 0:
            log_job(job, f'{offset}/{job.total} rules processed, {total_added} associations created.',
                    level='info', event='progress')

    log_job(job, f'Done — {offset} rules parsed, {total_added} ATT&CK associations created.',
            level='success', event='done')


# ── Bulk Field Parser ────────────────────────────────────────────────────────

FIELD_PARSE_BATCH = 200
FIELD_PARSE_LOG_EVERY = 10

@register_handler('bulk_parse_fields')
def handle_bulk_parse_fields(job, app):
    """
    Parse rule content and update metadata fields (license, author, original_uuid, etc.)
    based on keyword/regex config provided in the job payload.
    """
    from app.features.rule.field_parser_core import parse_field_from_content, rescan_cve_ids, PARSEABLE_FIELD_KEYS

    payload       = job.payload or {}
    rule_ids      = payload.get('rule_ids', 'ALL')
    format_filter = payload.get('format_filter') or None
    fields_config = payload.get('fields_config', {})
    rescan_cve    = bool(payload.get('rescan_cve'))
    offset        = payload.get('_resume_offset', 0)

    # A scheduled task (Admin Task Scheduler) points at a saved config
    # instead of carrying its own copy — read it now, so an edit on the
    # Bulk Parse Fields page applies to the next run.
    if payload.get('config_id') and not fields_config:
        from app.features.rule.field_parser_core import get_config, CONFIG_TYPE_FIELD_PARSER
        cfg = get_config(payload.get('config_id'), config_type=CONFIG_TYPE_FIELD_PARSER)
        if not cfg:
            log_job(job, f"Field Parser config #{payload.get('config_id')} not found (deleted?) — aborting.",
                    level='error', event='error')
            job.status = 'failed'
            job.error  = 'Config not found'
            db.session.commit()
            return
        fields_config = cfg.config or {}
        if offset == 0:
            log_job(job, f'Using saved Field Parser config "{cfg.name}".', level='info', event='config')

    enabled_fields = [k for k, v in fields_config.items() if v.get('enabled')]
    if not enabled_fields and not rescan_cve:
        log_job(job, 'No fields enabled — nothing to do.', level='warning', event='done')
        job.done = job.total or 0
        db.session.commit()
        return

    # with_entities column order: id, to_string, license, author, original_uuid, description, version, title, cve_id
    FIELD_IDX  = {k: i + 2 for i, k in enumerate(PARSEABLE_FIELD_KEYS)}
    CVE_IDX    = 2 + len(PARSEABLE_FIELD_KEYS)

    # Deterministic order is required: this job UPDATES the very rows it pages
    # through via OFFSET/LIMIT, and OFFSET pagination without a stable ORDER BY
    # can silently skip or re-show rows as the table is mutated mid-scan —
    # rows skipped this way looked like "new" CVEs again on the next full run.
    q = Rule.query.filter(Rule.is_deleted == False).order_by(Rule.id.asc())
    if rule_ids != 'ALL':
        q = q.filter(Rule.id.in_(rule_ids))
    elif format_filter:
        q = q.filter(Rule.format == format_filter)

    label_bits = list(enabled_fields) + (['cve/vulnerability'] if rescan_cve else [])
    if job.total == 0:
        job.total = q.count()
        db.session.commit()
        log_job(job, f'Starting — {job.total} rules to process, fields: {", ".join(label_bits)}.',
                level='info', event='start')
    else:
        log_job(job, f'Resuming from offset {offset}.', level='info', event='resume')

    total_updated = 0
    total_cve_added = 0
    batch_num     = 0

    while True:
        if _is_cancelled(job):
            log_job(job, 'Cancelled.', level='warning', event='cancelled')
            return
        while _should_pause(job):
            import time; time.sleep(2)

        rows = (
            q.with_entities(
                Rule.id, Rule.to_string,
                Rule.license, Rule.author, Rule.original_uuid,
                Rule.description, Rule.version, Rule.title,
                Rule.cve_id,
            )
            .offset(offset)
            .limit(FIELD_PARSE_BATCH)
            .all()
        )
        if not rows:
            break

        for row in rows:
            rule_id = row[0]
            content = row[1] or ''
            updates = {}

            for field_key in enabled_fields:
                if field_key not in FIELD_IDX:
                    continue
                cfg         = fields_config.get(field_key, {})
                current_val = row[FIELD_IDX[field_key]]

                if current_val and not cfg.get('overwrite', False):
                    continue

                new_val = parse_field_from_content(content, cfg)
                if new_val:
                    updates[field_key] = new_val

            if rescan_cve:
                changed, new_cve_json = rescan_cve_ids(content, row[CVE_IDX])
                if changed:
                    updates['cve_id'] = new_cve_json
                    total_cve_added += 1

            if updates:
                Rule.query.filter(Rule.id == rule_id).update(updates)
                total_updated += 1

        db.session.commit()
        offset    += len(rows)
        job.done   = offset
        _save_offset(job, offset)
        db.session.commit()

        batch_num += 1
        if batch_num % FIELD_PARSE_LOG_EVERY == 0:
            msg = f'{offset}/{job.total} rules processed, {total_updated} rules updated'
            if rescan_cve:
                msg += f' ({total_cve_added} with new CVE/vulnerability ids)'
            log_job(job, msg + '.', level='info', event='progress')

    done_msg = f'Done — {offset} rules processed, {total_updated} rules updated'
    if rescan_cve:
        done_msg += f', {total_cve_added} rule(s) got new CVE/vulnerability ids merged in'
    log_job(job, done_msg + '.', level='success', event='done')


# ─────────────────────────────────────────────────────────────────────────────
# bulk_tag_platforms — detect OS/platform mentions (or any other admin-defined
# regex → tag mapping) in rule content and attach the matching tag. Fully
# config-driven: the pattern list is an admin-authored FieldParserConfig row
# (config_type='platform_tags'), not a hardcoded dict — see
# field_parser_core.validate_platform_tag_config() and the "Platform Tags" tab
# on /account/admin/bulk_parse_fields.
# ─────────────────────────────────────────────────────────────────────────────

@register_handler('bulk_tag_platforms')
def handle_bulk_tag_platforms(job, app):
    """Scan rule title/description/content against an admin-defined config of
    (tag, regex) patterns and attach the matching tag. Additive only — never
    removes an existing tag, and never re-adds one a rule already has, so
    re-running this job is always safe.

    The config is re-validated here (not just trusted from when it was
    saved) since a referenced tag could have been deleted in the meantime —
    if that happened, the job stops immediately rather than silently running
    with a smaller pattern set than the admin configured.

    config_id may also be the ALL_PLATFORM_CONFIGS sentinel ("Run All Saved
    Configs") — every saved platform_tags config's patterns combined live,
    deduped by tag_id, instead of one specific saved config.
    """
    from app.features.rule.field_parser_core import (
        get_config, validate_platform_tag_config, combine_all_platform_tag_patterns,
        CONFIG_TYPE_PLATFORM_TAGS, ALL_PLATFORM_CONFIGS,
    )

    payload       = job.payload or {}
    rule_ids      = payload.get('rule_ids', 'ALL')
    format_filter = payload.get('format_filter') or None
    offset        = payload.get('_resume_offset', 0)
    config_id     = payload.get('config_id')
    user_id       = job.created_by

    if not config_id:
        log_job(job, 'No config_id in job payload — nothing to run.', level='error', event='error')
        job.status = 'failed'
        job.error  = 'Missing config_id'
        db.session.commit()
        return

    if config_id == ALL_PLATFORM_CONFIGS:
        cfg_label = 'all saved configs'
        ok, error, resolved_patterns = combine_all_platform_tag_patterns()
    else:
        cfg = get_config(config_id, config_type=CONFIG_TYPE_PLATFORM_TAGS)
        if not cfg:
            log_job(job, f'Config #{config_id} not found (deleted?) — aborting.', level='error', event='error')
            job.status = 'failed'
            job.error  = 'Config not found'
            db.session.commit()
            return
        cfg_label = f'"{cfg.name}"'
        ok, error, resolved_patterns = validate_platform_tag_config(cfg.config)

    if not ok:
        log_job(job, f'Config {cfg_label} is no longer valid — aborting without changing anything: {error}',
                level='error', event='error')
        job.status = 'failed'
        job.error  = error
        db.session.commit()
        return

    active_patterns = [p for p in resolved_patterns if p['enabled']]
    if not active_patterns:
        log_job(job, f'Config {cfg_label} has no enabled patterns — nothing to do.',
                level='warning', event='done')
        job.done = job.total or 0
        db.session.commit()
        return

    # Compile once; label kept alongside for logging.
    compiled = []
    for p in active_patterns:
        try:
            compiled.append((p, re.compile(p['regex'], re.IGNORECASE)))
        except re.error:
            # Already checked by validate_platform_tag_config, but a config
            # is free-form JSON — defense in depth against it changing shape
            # between validation and use within the same run.
            continue

    q = Rule.query.filter(Rule.is_deleted == False).order_by(Rule.id.asc())
    if rule_ids != 'ALL':
        q = q.filter(Rule.id.in_(rule_ids))
    elif format_filter:
        q = q.filter(Rule.format == format_filter)

    if job.total == 0:
        job.total = q.count()
        db.session.commit()
        pattern_names = ', '.join(p['label'] for p, _ in compiled)
        log_job(job, f'Starting — scanning {job.total} rule(s) using config {cfg_label} ({pattern_names}).',
                level='info', event='start')
    else:
        log_job(job, f'Resuming from offset {offset}.', level='info', event='resume')

    total_tagged       = 0
    total_associations = 0
    batch_num          = 0

    while True:
        if _is_cancelled(job):
            log_job(job, 'Cancelled.', level='warning', event='cancelled')
            return
        while _should_pause(job):
            import time; time.sleep(2)

        rows = (
            q.with_entities(Rule.id, Rule.title, Rule.description, Rule.to_string)
            .offset(offset)
            .limit(FIELD_PARSE_BATCH)
            .all()
        )
        if not rows:
            break

        touched_rule_ids = []
        for rule_id, title, description, content in rows:
            haystack = ' '.join(filter(None, [title, description, content]))
            if not haystack:
                continue
            matched = [p for p, pat in compiled if pat.search(haystack)]
            if not matched:
                continue

            existing_tag_ids = {
                tid for (tid,) in db.session.query(RuleTagAssociation.tag_id)
                    .filter(RuleTagAssociation.rule_id == rule_id).all()
            }
            new_assocs = 0
            for p in matched:
                if p['tag_id'] in existing_tag_ids:
                    continue
                db.session.add(RuleTagAssociation(
                    uuid=str(uuid_mod.uuid4()),
                    rule_id=rule_id,
                    tag_id=p['tag_id'],
                    user_id=user_id,
                    added_at=_now(),
                ))
                new_assocs += 1
            if new_assocs:
                total_tagged += 1
                total_associations += new_assocs
                touched_rule_ids.append(rule_id)

        db.session.commit()
        _refresh_quality_scores(touched_rule_ids)
        offset  += len(rows)
        job.done = offset
        _save_offset(job, offset)
        db.session.commit()

        batch_num += 1
        if batch_num % FIELD_PARSE_LOG_EVERY == 0:
            log_job(job, f'{offset}/{job.total} rules scanned, {total_tagged} rules tagged '
                         f'({total_associations} new tag association(s)).',
                    level='info', event='progress')

    log_job(job, f'Done — {offset} rule(s) scanned, {total_tagged} rule(s) tagged with '
                 f'{total_associations} new platform tag(s).', level='success', event='done')


@register_handler('import_native_tags')
def handle_import_native_tags(job, app):
    """Re-parse existing rules and attach their author's own tags (YARA
    `rule X : a b` + meta tags, Sigma `tags:`, Kunai `meta.tags`, CRS
    `tag:'…'`… — see imported_tags_core.FORMAT_TAG_SOURCES) as public
    "Imported" tags owned by the admin who launched the job (GitHub #70).

    Idempotent — safe to re-run, and re-running repairs past imports: a
    rule's Imported tags its content no longer yields (older parser, tag
    removed by the author) are detached, and Imported tags left unused
    anywhere are deleted at the end. Taxonomy/galaxy/Manual tags are never
    touched.

    Payload:
        formats  : list[str] — rule formats to scan (required)
        rule_ids : 'ALL' | list[int] — optional restriction to some rules
    """
    from collections import defaultdict
    from sqlalchemy import func
    from app.features.tags.imported_tags_core import (
        FORMAT_TAG_SOURCES, attach_imported_tags, delete_orphan_imported_tags,
    )

    payload  = job.payload or {}
    formats  = [f for f in (payload.get('formats') or []) if f in FORMAT_TAG_SOURCES]
    rule_ids = payload.get('rule_ids', 'ALL')
    offset   = payload.get('_resume_offset', 0)
    user_id  = job.created_by

    if not formats:
        log_job(job, 'No supported format selected — nothing to do.', level='error', event='error')
        job.status = 'failed'
        job.error  = 'No format selected'
        db.session.commit()
        return

    q = (Rule.query.filter(Rule.is_deleted == False, func.lower(Rule.format).in_(formats))
         .order_by(Rule.id.asc()))
    if rule_ids != 'ALL':
        q = q.filter(Rule.id.in_(rule_ids or [-1]))

    if job.total == 0:
        job.total = q.count()
        db.session.commit()
        log_job(job, f'Starting — scanning {job.total} rule(s) ({", ".join(formats)}) for their native tags.',
                level='info', event='start')
    else:
        log_job(job, f'Resuming from offset {offset}.', level='info', event='resume')

    tag_cache     = {}     # normalized name -> Tag | None, shared across batches
    rules_tagged  = 0
    tags_added    = 0
    tags_removed  = 0
    refused       = set()
    batch_num     = 0

    while True:
        if _is_cancelled(job):
            log_job(job, 'Cancelled.', level='warning', event='cancelled')
            return
        while _should_pause(job):
            import time; time.sleep(2)

        rules = q.offset(offset).limit(FIELD_PARSE_BATCH).all()
        if not rules:
            break

        existing = defaultdict(set)
        for rid, tid in (db.session.query(RuleTagAssociation.rule_id, RuleTagAssociation.tag_id)
                         .filter(RuleTagAssociation.rule_id.in_([r.id for r in rules]))):
            existing[rid].add(tid)

        touched = []
        for rule in rules:
            try:
                with db.session.begin_nested():
                    stats = attach_imported_tags(rule, user_id, cache=tag_cache,
                                                 existing_tag_ids=existing[rule.id], prune=True)
            except Exception as exc:
                # A tag created concurrently (same name) — drop the cache for
                # this rule's names and move on; the next run picks it up.
                tag_cache.clear()
                log_job(job, f'Rule #{rule.id}: skipped ({exc.__class__.__name__}).', level='warning', event='progress')
                continue
            refused.update(stats['skipped'])
            tags_removed += stats['removed']
            if stats['added'] or stats['removed']:
                touched.append(rule.id)
            if stats['added']:
                rules_tagged += 1
                tags_added   += stats['added']

        db.session.commit()
        _refresh_quality_scores(touched)
        offset  += len(rules)
        job.done = offset
        _save_offset(job, offset)
        db.session.commit()

        batch_num += 1
        if batch_num % FIELD_PARSE_LOG_EVERY == 0:
            log_job(job, f'{offset}/{job.total} rules scanned — {rules_tagged} rule(s) tagged, '
                         f'{tags_added} tag association(s) added.', level='info', event='progress')

    distinct_tags = sum(1 for t in tag_cache.values() if t is not None)
    orphans = delete_orphan_imported_tags()
    db.session.commit()
    if refused:
        sample = ', '.join(sorted(refused)[:10])
        log_job(job, f'{len(refused)} tag name(s) left out because a private or disabled tag already '
                     f'uses that name: {sample}{"…" if len(refused) > 10 else ""}', level='warning', event='progress')
    log_job(job, f'Done — {offset} rule(s) scanned, {rules_tagged} rule(s) tagged with {tags_added} '
                 f'tag association(s), {distinct_tags} distinct tag(s) seen; {tags_removed} outdated '
                 f'association(s) removed, {orphans} unused imported tag(s) deleted.', level='success', event='done')


# ─────────────────────────────────────────────────────────────────────────────
# blog_from_cve — auto-generate a blog post from vulnerability data
# ─────────────────────────────────────────────────────────────────────────────

def _circl_severity(score):
    try:
        s = float(score)
        if s >= 9.0: return 'Critical'
        if s >= 7.0: return 'High'
        if s >= 4.0: return 'Medium'
        return 'Low'
    except Exception:
        return 'Unknown'


def _parse_circl_v5(raw):
    """Normalise a CIRCL v5 CVE record into a flat dict used by _render_cve_section."""
    meta = raw.get('cveMetadata', {})
    containers = raw.get('containers', {})
    cna  = containers.get('cna', {})
    adps = containers.get('adp', []) if isinstance(containers.get('adp'), list) else []

    # ── Basic metadata ────────────────────────────────────────────────────
    cve_id   = meta.get('cveId', '')
    assigner = meta.get('assignerShortName', '')
    pub_raw  = meta.get('datePublished', '') or cna.get('datePublic', '')
    mod_raw  = meta.get('dateUpdated', '')
    pub      = pub_raw[:10] if pub_raw else ''
    mod      = mod_raw[:10] if mod_raw else ''

    # ── Title & description ───────────────────────────────────────────────
    cna_title = cna.get('title', '')
    descs     = cna.get('descriptions', [])
    summary   = next((d.get('value', '') for d in descs if d.get('lang', 'en').startswith('en')), '')

    # ── CVSS from CNA metrics ─────────────────────────────────────────────
    cvss_score, cvss_vector, cvss_sev = '', '', ''
    for m in (cna.get('metrics') or []):
        for key in ('cvssV3_1', 'cvssV3_0', 'cvssV4_0', 'cvssV2_0'):
            if key in m:
                c = m[key]
                cvss_score  = str(c.get('baseScore', ''))
                cvss_vector = c.get('vectorString', '')
                cvss_sev    = c.get('baseSeverity', _circl_severity(cvss_score))
                break
        if cvss_score:
            break

    # ── CWE ───────────────────────────────────────────────────────────────
    cwes = []
    for pt in (cna.get('problemTypes') or []):
        for d in (pt.get('descriptions') or []):
            cid  = d.get('cweId', '')
            cname = d.get('description', '')
            if cid:
                cwes.append((cid, cname))

    # ── Affected products ────────────────────────────────────────────────
    affected = []
    for a in (cna.get('affected') or []):
        entry = {
            'vendor':  a.get('vendor', ''),
            'product': a.get('product', '') or a.get('packageName', ''),
            'url':     a.get('collectionURL', ''),
            'versions': [
                v for v in (a.get('versions') or [])
                if v.get('status') == 'affected'
            ],
            'default': a.get('defaultStatus', ''),
        }
        if entry['product']:
            affected.append(entry)

    # ── References (CNA + CVE Program ADP) ───────────────────────────────
    refs = []
    seen = set()
    for src in [cna] + adps:
        for r in (src.get('references') or []):
            u = r.get('url', '')
            if u and u not in seen:
                seen.add(u)
                refs.append({'url': u, 'name': r.get('name', ''), 'tags': r.get('tags', [])})

    # ── Credits ───────────────────────────────────────────────────────────
    credits_ = []
    for c in (cna.get('credits') or []):
        v = c.get('value', '') or c.get('user', '')
        if v:
            credits_.append(v)

    # ── Timeline ──────────────────────────────────────────────────────────
    timeline = [
        {'date': t.get('time', '')[:10], 'event': t.get('value', '')}
        for t in (cna.get('timeline') or [])
        if t.get('value')
    ]

    # ── SSVC from CISA ADP ────────────────────────────────────────────────
    ssvc = {}
    for adp in adps:
        for m in (adp.get('metrics') or []):
            o = m.get('other', {})
            if o.get('type') == 'ssvc':
                content = o.get('content', {})
                for opt in (content.get('options') or []):
                    for k, v in opt.items():
                        ssvc[k] = v
                break

    return {
        'cve_id':      cve_id,
        'cna_title':   cna_title,
        'summary':     summary,
        'assigner':    assigner,
        'pub':         pub,
        'mod':         mod,
        'cvss_score':  cvss_score,
        'cvss_vector': cvss_vector,
        'cvss_sev':    cvss_sev or _circl_severity(cvss_score),
        'cwes':        cwes,
        'affected':    affected,
        'refs':        refs,
        'credits':     credits_,
        'timeline':    timeline,
        'ssvc':        ssvc,
    }



def _render_cve_section(cve_id, parsed, epss_pct=None, rule_count=0, bundle_count=0):
    """Generate rich, human-readable markdown from a parsed CIRCL v5 record."""
    summary    = parsed.get('summary', '')
    cna_title  = parsed.get('cna_title', '')
    cvss_score = parsed.get('cvss_score', '')
    cvss_vec   = parsed.get('cvss_vector', '')
    cvss_sev   = parsed.get('cvss_sev', '')
    cwes       = parsed.get('cwes', [])
    affected   = parsed.get('affected', [])
    refs       = parsed.get('refs', [])
    cred_names = parsed.get('credits', [])
    timeline   = parsed.get('timeline', [])
    ssvc       = parsed.get('ssvc', {})
    assigner   = parsed.get('assigner', '')
    pub        = parsed.get('pub', '')
    mod        = parsed.get('mod', '')

    sev = cvss_sev or _circl_severity(cvss_score)
    sev_lower = sev.lower() if sev else ''

    lines = []

    # ── Lead paragraph ────────────────────────────────────────────────────
    prod_names = list({a['product'] for a in affected if a['product']})[:4]
    prod_str   = ', '.join(f'**{p}**' for p in prod_names) if prod_names else ''

    if cna_title:
        lines.append(f'> {_html.escape(cna_title)}\n')

    if summary:
        lines.append(_html.escape(summary) + '\n')
    elif prod_str:
        lines.append(f'{cve_id} is a {sev_lower} vulnerability affecting {prod_str}.\n')

    # ── Severity & Risk Assessment ────────────────────────────────────────
    lines.append('## Severity & Risk Assessment\n')

    sev_prose = {
        'Critical': (
            f'This vulnerability is rated **Critical** (CVSS {cvss_score}) — '
            'the highest possible severity level. Successful exploitation can lead to '
            'complete system compromise, often remotely and without authentication.'
        ),
        'High': (
            f'Rated **High** severity (CVSS {cvss_score}), this vulnerability represents '
            'a significant risk to affected systems and should be treated as a priority.'
        ),
        'Medium': (
            f'This vulnerability carries a **Medium** severity rating (CVSS {cvss_score}). '
            'Exploitation typically requires specific conditions or user interaction, but it '
            'should not be ignored in exposed environments.'
        ),
        'Low': (
            f'Classified as **Low** severity (CVSS {cvss_score}), the practical impact of '
            'this vulnerability is limited in most deployment scenarios.'
        ),
    }.get(sev, '')
    if sev_prose:
        lines.append(sev_prose + '\n')

    # CVSS breakdown
    if cvss_vec:
        # Parse vector components for human explanation
        parts = {}
        for segment in cvss_vec.split('/'):
            if ':' in segment:
                k, v = segment.split(':', 1)
                parts[k] = v
        av_map  = {'N': 'Network (remotely exploitable)', 'A': 'Adjacent network', 'L': 'Local access', 'P': 'Physical access'}
        ac_map  = {'L': 'Low complexity', 'H': 'High complexity'}
        pr_map  = {'N': 'No privileges required', 'L': 'Low privileges', 'H': 'High privileges'}
        ui_map  = {'N': 'No user interaction required', 'R': 'Requires user interaction'}
        imp_map = {'H': 'High', 'L': 'Low', 'N': 'None'}
        lines.append('**CVSS v3.1 Breakdown:**\n')
        lines.append(f'| Attribute | Value |')
        lines.append(f'|-----------|-------|')
        lines.append(f'| Score | **{cvss_score}** ({sev}) |')
        if 'AV' in parts: lines.append(f'| Attack Vector | {av_map.get(parts["AV"], parts["AV"])} |')
        if 'AC' in parts: lines.append(f'| Attack Complexity | {ac_map.get(parts["AC"], parts["AC"])} |')
        if 'PR' in parts: lines.append(f'| Privileges Required | {pr_map.get(parts["PR"], parts["PR"])} |')
        if 'UI' in parts: lines.append(f'| User Interaction | {ui_map.get(parts["UI"], parts["UI"])} |')
        if 'C'  in parts: lines.append(f'| Confidentiality Impact | {imp_map.get(parts["C"], parts["C"])} |')
        if 'I'  in parts: lines.append(f'| Integrity Impact | {imp_map.get(parts["I"], parts["I"])} |')
        if 'A'  in parts: lines.append(f'| Availability Impact | {imp_map.get(parts["A"], parts["A"])} |')
        lines.append(f'| Vector String | `{cvss_vec}` |\n')

    # EPSS
    if epss_pct is not None:
        risk_level = 'extremely high' if epss_pct > 50 else 'high' if epss_pct > 10 else 'moderate' if epss_pct > 1 else 'low'
        lines.append(
            f'**EPSS Score: {epss_pct:.2f}%** — {risk_level} probability of real-world exploitation '
            f'within the next 30 days based on threat intelligence data.\n'
        )

    # SSVC
    if ssvc:
        lines.append('**SSVC Assessment (CISA):**\n')
        for k, v in ssvc.items():
            lines.append(f'- **{k}**: {v}')
        lines.append('')

    # CWE
    if cwes:
        lines.append('**Weakness Classification:**\n')
        for cid, cname in cwes:
            num = cid.replace('CWE-', '')
            lines.append(f'- [{cid}](https://cwe.mitre.org/data/definitions/{num}.html) — {cname}')
        lines.append('')

    # ── Affected products & versions ──────────────────────────────────────
    if affected:
        lines.append('## Affected Products & Versions\n')
        shown = []
        for a in affected:
            prod    = a['product']
            vendor  = a['vendor']
            vers    = a['versions']
            default = a['default']
            url     = a['url']

            if not prod or prod in shown:
                continue
            shown.append(prod)

            header = f'**{prod}**'
            if vendor:
                header += f' by {vendor}'
            if url:
                header += f' ([source]({url}))'
            lines.append(f'### {header}\n')

            if vers:
                lines.append('Affected versions:\n')
                for v in vers[:10]:
                    ver_str = v.get('version', '')
                    thru    = v.get('versionEndIncluding', '') or v.get('lessThanOrEqual', '')
                    lt      = v.get('lessThan', '')
                    if thru:
                        lines.append(f'- `{ver_str}` through `{thru}` (inclusive)')
                    elif lt:
                        lines.append(f'- `{ver_str}` up to (but not including) `{lt}`')
                    else:
                        lines.append(f'- `{ver_str}`')
                lines.append('')
            elif default == 'unaffected':
                lines.append('*Default status: unaffected — specific versions listed above may still be impacted.*\n')

    # ── Timeline ─────────────────────────────────────────────────────────
    if timeline or pub:
        lines.append('## Vulnerability Timeline\n')
        if pub:
            lines.append(f'- **{pub}** — CVE published by {assigner or "the assigning organization"}')
        for t in timeline:
            d, e = t['date'], t['event']
            if d:
                lines.append(f'- **{d}** — {e}')
            else:
                lines.append(f'- {e}')
        if mod and mod != pub:
            lines.append(f'- **{mod}** — Entry last updated')
        lines.append('')

    # ── Detection with Rulezet ────────────────────────────────────────────
    if rule_count or bundle_count:
        lines.append('## Detect This Threat with Rulezet\n')
        parts = []
        if rule_count:
            parts.append(f'**{rule_count}** detection rule{"s" if rule_count != 1 else ""}')
        if bundle_count:
            parts.append(f'**{bundle_count}** detection bundle{"s" if bundle_count != 1 else ""}')
        lines.append(
            f'Rulezet already has {" and ".join(parts)} that cover {cve_id}. '
            'These have been automatically attached to this post so your security team can deploy '
            'them immediately. Browse and download them in the **Detection Rules** section below.\n'
        )
        if rule_count:
            lines.append(
                f'Using these rules you can identify exploitation attempts, post-exploitation '
                f'activity, and malicious artifacts associated with {cve_id} in your environment.\n'
            )

    # ── What to do ────────────────────────────────────────────────────────
    lines.append('## What Should You Do?\n')
    lines.append(
        '**Patch immediately.** Apply the latest security updates from the vendor. '
        'If patching is not immediately possible, consider the following interim measures:\n'
    )
    lines.append('1. Identify all instances of affected software in your environment')
    lines.append('2. Apply available workarounds or mitigations from the vendor advisory')
    lines.append('3. Increase monitoring for indicators of compromise')
    if rule_count or bundle_count:
        lines.append('4. Deploy the detection rules available in Rulezet to catch exploitation attempts')
    lines.append('5. Review access controls and restrict exposure of vulnerable services')
    lines.append(
        f'\nFor the latest patch information and affected version ranges, '
        f'consult the [official {cve_id} advisory](https://vulnerability.circl.lu/vuln/{cve_id.lower()}) '
        f'on Vulnerability Lookup.\n'
    )

    # ── References ────────────────────────────────────────────────────────
    if refs:
        lines.append('## External References\n')
        # Categorize
        advisories, patches, other_refs = [], [], []
        for r in refs[:20]:
            u    = r['url']
            name = r['name'] or u
            tags = r.get('tags', [])
            label = r['name'] if r['name'] and r['name'] != u else None
            entry = f'- [{label or u}]({u})' if label else f'- {u}'
            if any(t in tags for t in ('vendor-advisory', 'x_refsource_REDHAT', 'x_refsource_DEBIAN')):
                advisories.append(entry)
            elif any(t in tags for t in ('patch', 'issue-tracking')):
                patches.append(entry)
            else:
                other_refs.append(entry)
        if advisories:
            lines.append('**Vendor Advisories:**\n')
            lines += advisories + ['']
        if patches:
            lines.append('**Patches & Issue Trackers:**\n')
            lines += patches + ['']
        if other_refs:
            lines.append('**Additional Resources:**\n')
            lines += other_refs[:8] + ['']

    # ── Credits ───────────────────────────────────────────────────────────
    if cred_names:
        lines.append('## Credits\n')
        if len(cred_names) == 1:
            lines.append(f'This vulnerability was discovered and responsibly disclosed by **{cred_names[0]}**.\n')
        else:
            lines.append('Responsibly disclosed by:\n')
            lines += [f'- {n}' for n in cred_names]
            lines.append('')

    lines += [
        '---',
        f'*Data sourced from [Vulnerability Lookup](https://vulnerability.circl.lu) '
        f'(assigner: {assigner}). For real-time updates and additional technical details, '
        f'visit the [{cve_id} entry](https://vulnerability.circl.lu/vuln/{cve_id.lower()}).*',
    ]
    return '\n'.join(lines)


@register_handler('blog_from_cve')
def handle_blog_from_cve(job, app):
    payload         = job.payload or {}
    post_id         = payload.get('post_id')
    cve_ids         = payload.get('cve_ids') or []
    formats         = payload.get('formats') or []
    include_rules   = payload.get('include_rules', True)
    include_bundles = payload.get('include_bundles', True)

    with app.app_context():
        import requests as _req
        from app.core.db_class.blog import BlogPost
        from app.core.db_class.bundle import Bundle
        from app.features.blog.blog_core import _sync_tags, _sync_rules, _sync_bundles, _make_slug

        post = BlogPost.query.get(post_id)
        if not post:
            log_job(job, f'BlogPost {post_id} not found.', level='error', event='error')
            return

        log_job(job, f'Generating CVE post for: {", ".join(cve_ids)}', event='start')

        # 1. Fetch CVE data
        cve_data = {}
        for cve_id in cve_ids:
            try:
                resp = _req.get(
                    f'https://vulnerability.circl.lu/api/cve/{cve_id.lower()}',
                    timeout=15,
                    headers={'Accept': 'application/json', 'User-Agent': 'Rulezet/1.0'},
                )
                if resp.ok:
                    cve_data[cve_id] = resp.json()
                    log_job(job, f'Fetched {cve_id} from Vulnerability Lookup.', event='progress')
                else:
                    log_job(job, f'CIRCL API {resp.status_code} for {cve_id}.', level='warning', event='warning')
                    cve_data[cve_id] = {}
            except Exception as exc:
                log_job(job, f'Could not fetch {cve_id}: {exc}', level='warning', event='warning')
                cve_data[cve_id] = {}

        # 2. Match rules / bundles
        matched_rule_ids, matched_bundle_ids = [], []
        if include_rules:
            q = Rule.query.filter(Rule.is_deleted == False)
            if formats:
                q = q.filter(Rule.format.in_(formats))
            for cve_id in cve_ids:
                for r in q.filter(Rule.cve_id.ilike(f'%{cve_id}%')).all():
                    if r.id not in matched_rule_ids:
                        matched_rule_ids.append(r.id)
            log_job(job, f'{len(matched_rule_ids)} matching rule(s) found.', event='progress')

        if include_bundles:
            for cve_id in cve_ids:
                for b in Bundle.query.filter(
                    Bundle.vulnerability_identifiers.ilike(f'%{cve_id}%')
                ).all():
                    if b.id not in matched_bundle_ids:
                        matched_bundle_ids.append(b.id)
            log_job(job, f'{len(matched_bundle_ids)} matching bundle(s) found.', event='progress')

        # 3. Cover image — use the bundled Vulnerability Lookup default
        cover_url = '/static/images/blog/vulnerability_to_rulezet.png'

        # 4. Parse v5 format + fetch EPSS for each CVE
        parsed_data = {}
        epss_map    = {}
        for cve_id in cve_ids:
            raw = cve_data.get(cve_id, {})
            parsed_data[cve_id] = _parse_circl_v5(raw) if raw else {}
            try:
                er = _req.get(
                    f'https://vulnerability.circl.lu/api/epss/{cve_id}',
                    timeout=8,
                    headers={'Accept': 'application/json', 'User-Agent': 'Rulezet/1.0'},
                )
                if er.ok:
                    edata = er.json().get('data') or []
                    if edata:
                        sc = edata[0].get('epss') or edata[0].get('score')
                        if sc:
                            epss_map[cve_id] = float(sc) * 100
            except Exception:
                pass

        def _make_title(cve_id, parsed, epss_pct, rule_count, bundle_count):
            """Generate a compelling, specific blog post title."""
            sev       = parsed.get('cvss_sev', '') or _circl_severity(parsed.get('cvss_score', ''))
            cvss      = parsed.get('cvss_score', '')
            cna_title = parsed.get('cna_title', '')
            affected  = parsed.get('affected', [])
            prod_names = [a['product'] for a in affected if a['product']]

            sev_label = {
                'Critical': 'Critical',
                'High':     'High-Severity',
                'Medium':   'Medium-Severity',
                'Low':      'Low-Risk',
            }.get(sev, sev)

            # Subject = cna_title or first product
            subject = cna_title or (prod_names[0] if prod_names else '')

            if epss_pct is not None and epss_pct > 50:
                exploit_note = ' — Active Exploitation Risk'
            elif epss_pct is not None and epss_pct > 10:
                exploit_note = ' — High Exploitation Probability'
            else:
                exploit_note = ''

            if rule_count or bundle_count:
                det_parts = []
                if rule_count:
                    det_parts.append(f'{rule_count} Rule{"s" if rule_count != 1 else ""}')
                if bundle_count:
                    det_parts.append(f'{bundle_count} Bundle{"s" if bundle_count != 1 else ""}')
                det = f' | {" & ".join(det_parts)} in Rulezet'
            else:
                det = ' | What You Need to Know'

            if subject:
                title = f'{cve_id} ({sev_label} CVSS {cvss}): {subject}{exploit_note}{det}'
            else:
                title = f'{cve_id} ({sev_label} CVSS {cvss}){exploit_note}{det}'

            return title[:500]

        def _make_excerpt(cve_id, parsed, epss_pct, rule_count, bundle_count):
            sev     = parsed.get('cvss_sev', '')
            cvss    = parsed.get('cvss_score', '')
            summary = (parsed.get('summary', '') or '')[:300]
            det = ''
            if rule_count or bundle_count:
                parts = []
                if rule_count:
                    parts.append(f'{rule_count} detection rule{"s" if rule_count != 1 else ""}')
                if bundle_count:
                    parts.append(f'{bundle_count} bundle{"s" if bundle_count != 1 else ""}')
                det = f' Rulezet contains {" and ".join(parts)} to protect your environment.'
            epss_note = f' EPSS: {epss_pct:.1f}% exploitation probability.' if epss_pct else ''
            intro = (
                f'{cve_id} is a {sev.lower()} vulnerability (CVSS {cvss}).'
                if cvss else f'Security advisory for {cve_id}.'
            )
            return f'{intro}{epss_note} {summary}{"…" if len(summary) == 300 else ""}{det}'.strip()

        # 5. Generate content
        nr, nb = len(matched_rule_ids), len(matched_bundle_ids)
        if len(cve_ids) == 1:
            cid     = cve_ids[0]
            parsed  = parsed_data.get(cid, {})
            epss_pct = epss_map.get(cid)
            title   = _make_title(cid, parsed, epss_pct, nr, nb)
            excerpt = _make_excerpt(cid, parsed, epss_pct, nr, nb)
            content = _render_cve_section(cid, parsed, epss_pct=epss_pct, rule_count=nr, bundle_count=nb)
        else:
            cids_str  = ', '.join(cve_ids)
            all_sevs  = [p.get('cvss_sev', '') for p in parsed_data.values() if p.get('cvss_sev')]
            worst_sev = next((s for s in ['Critical', 'High', 'Medium', 'Low'] if s in all_sevs), '')
            title     = (
                f'Security Advisory: {cids_str[:70]}{"…" if len(cids_str) > 70 else ""}'
                + (f' ({worst_sev})' if worst_sev else '')
                + (f' | {nr} Detection Rule{"s" if nr != 1 else ""} in Rulezet' if nr else '')
            )
            excerpt = (
                f'Combined vulnerability advisory covering {len(cve_ids)} CVEs: {cids_str[:200]}.'
                + (f' {nr} detection rule{"s" if nr != 1 else ""} available in Rulezet.' if nr else '')
            )
            sections = []
            for cid in cve_ids:
                parsed   = parsed_data.get(cid, {})
                epss_pct = epss_map.get(cid)
                sections.append(
                    f'# {cid}\n\n'
                    + _render_cve_section(cid, parsed, epss_pct=epss_pct,
                                          rule_count=nr, bundle_count=nb)
                )
            content = '\n\n---\n\n'.join(sections)

        # 5. Update the draft post
        post.title           = title[:500]
        post.slug            = _make_slug(title, exclude_id=post.id)
        post.excerpt         = excerpt
        post.content         = content
        post.cover_image_url = cover_url
        post.cve_ids         = cve_ids
        post.external_links  = [
            {'url': f'https://vulnerability.circl.lu/vuln/{c.lower()}',
             'label': f'{c} — Vulnerability Lookup'}
            for c in cve_ids
        ]
        post.updated_at = datetime.datetime.utcnow()
        db.session.flush()

        _sync_tags(post, ['vulnerability', 'cve'] + [c.lower() for c in cve_ids])
        _sync_rules(post, matched_rule_ids)
        _sync_bundles(post, matched_bundle_ids)
        db.session.commit()

        log_job(job, f'Post "{title[:80]}" ready.', level='success', event='done')


# ─── rule_test_bulk ───────────────────────────────────────────────────────────

@register_handler('rule_test_bulk')
def handle_rule_test_bulk(job, app):
    import time as _time
    from app.core.db_class.rule_tester import RuleTest
    from app.features.rule_tester import rule_tester_core as TesterModel
    from app.features.rule_tester.drivers import registry

    payload    = job.payload or {}
    test_uuid  = payload.get('test_uuid')
    fmt        = payload.get('format', '').lower()
    input_type = payload.get('input_type', 'string')
    input_data = payload.get('input_data', '')
    filters    = payload.get('bulk_filters', {})

    test = RuleTest.query.filter_by(uuid=test_uuid).first()
    if not test:
        raise ValueError(f'RuleTest {test_uuid} not found')

    driver = registry.get_driver(fmt)
    if not driver:
        raise ValueError(f'No driver for format: {fmt}')

    rule_query = _build_rule_query(filters)
    if fmt:
        rule_query = rule_query.filter(Rule.format.ilike(f'%{fmt}%'))

    # Load only IDs first — avoids pulling 100k ORM objects into memory at once
    rule_ids = [row[0] for row in rule_query.with_entities(Rule.id).all()]
    total    = len(rule_ids)

    job.total = total
    job.done  = 0
    db.session.commit()

    log_job(job, f'Bulk {fmt.upper()} test — {total} rule(s) found', level='info', event='started')
    TesterModel.mark_test_running(test)

    if total == 0:
        log_job(job, 'No rules matched the filters.', level='warning', event='done')
        TesterModel.mark_test_done(test, matched_count=0, total_rules=0)
        return

    input_dict    = {'type': input_type, 'value': input_data}
    matched_count = 0

    # ── YARA: mini-batches of 500 with resume support + 4 checkpoint logs ─────
    if fmt == 'yara':
        from app.features.rule_tester.drivers.yara_driver import YaraDriver

        MINI_BATCH  = 500
        resume_from = (job.payload or {}).get('_resume_offset', 0)
        if resume_from:
            log_job(job, f'Resuming from offset {resume_from}', level='info')
            matched_count = TesterModel.count_matched_results(test.id)

        logged_pcts = set()
        offset      = resume_from

        while offset < total:
            _reload(job)
            if _is_cancelled(job):
                log_job(job, 'Job cancelled.', level='warning', event='cancelled')
                return
            while _should_pause(job):
                _time.sleep(1)
                _reload(job)

            batch_ids   = rule_ids[offset:offset + MINI_BATCH]
            batch_rules = rule_query.filter(Rule.id.in_(batch_ids)).all()

            sources = {str(r.id): r.to_string or '' for r in batch_rules}
            try:
                batch_results = YaraDriver.run_batch(sources, input_dict)
            except Exception as e:
                log_job(job, f'Compile error at offset {offset}: {e}', level='error')
                batch_results = {}

            for rule in batch_rules:
                detail = batch_results.get(str(rule.id))
                if detail is None:
                    d_matched, d_score, d_details, d_hints, d_err, d_ms = \
                        False, 0.0, {}, [], 'No result', 0
                else:
                    d_matched  = detail.matched
                    d_score    = detail.score
                    d_details  = detail.details
                    d_hints    = detail.quality_hints
                    d_err      = detail.error
                    d_ms       = detail.execution_time_ms

                TesterModel.create_result(
                    test_id=test.id, rule_id=rule.id, rule_title=rule.title,
                    rule_uuid=rule.uuid, rule_format=rule.format,
                    matched=d_matched, score=d_score,
                    details=d_details, quality_hints=d_hints,
                    execution_time_ms=d_ms, error=d_err,
                )
                if d_matched:
                    matched_count += 1

            offset   += len(batch_rules)
            job.done  = offset

            # persist resume point so a server restart can continue here
            p = dict(job.payload or {})
            p['_resume_offset'] = offset
            job.payload = p

            # log every 2500 rules + at 25/50/75/100% checkpoints
            LOG_EVERY = 2500
            prev_log  = ((offset - len(batch_rules)) // LOG_EVERY) * LOG_EVERY
            curr_log  = (offset // LOG_EVERY) * LOG_EVERY
            if curr_log > prev_log or offset >= total:
                log_job(job,
                        f'{offset:,}/{total:,} rules — {matched_count} match(es) so far',
                        level='info', event='batch')

            for pct in [25, 50, 75, 100]:
                if pct not in logged_pcts and offset >= int(total * pct / 100):
                    log_job(job,
                            f'{pct}% checkpoint — {offset:,}/{total:,} processed, '
                            f'{matched_count} match(es)',
                            level='info', event='batch')
                    logged_pcts.add(pct)

            db.session.commit()

    # ── Other formats: rule-by-rule ────────────────────────────────────────────
    else:
        all_rules = rule_query.all()
        for i, rule in enumerate(all_rules):
            _reload(job)
            if _is_cancelled(job):
                log_job(job, 'Job cancelled.', level='warning', event='cancelled')
                return
            while _should_pause(job):
                _time.sleep(1)
                _reload(job)

            log_lines = []
            def _log_fn(level, message):
                log_lines.append(message)

            try:
                detail = driver.run_test(rule.to_string or '', input_dict, _log_fn)
            except Exception as e:
                TesterModel.create_result(
                    test_id=test.id, rule_id=rule.id, rule_title=rule.title,
                    rule_uuid=rule.uuid, rule_format=rule.format,
                    matched=False, score=0.0, details={}, quality_hints=[],
                    execution_time_ms=0, error=str(e),
                )
                log_job(job, f'[{rule.uuid[:8]}] ERROR: {e}', level='error')
                job.done += 1
                db.session.commit()
                continue

            TesterModel.create_result(
                test_id=test.id, rule_id=rule.id, rule_title=rule.title,
                rule_uuid=rule.uuid, rule_format=rule.format,
                matched=detail.matched, score=detail.score,
                details=detail.details, quality_hints=detail.quality_hints,
                execution_time_ms=detail.execution_time_ms, error=detail.error,
            )
            if detail.matched:
                matched_count += 1

            job.done += 1
            if (i + 1) % 10 == 0 or (i + 1) == total:
                log_job(job, f'Progress: {job.done}/{total} — {matched_count} match(es)',
                        level='info', event='batch')
            db.session.commit()

    test.matched_count = matched_count
    test.total_rules   = total
    TesterModel.mark_test_done(test, matched_count=matched_count, total_rules=total)
    log_job(job, f'Done — {matched_count}/{total} rules matched.',
            level='success', event='done')


# ─────────────────────────────────────────────────────────────────────────────
#  github_sync_schedule_run — execute one firing of a recurring Sync Schedule
# ─────────────────────────────────────────────────────────────────────────────

REPO_SYNC_TIMEOUT_SECONDS = 1800  # 30 min per repo — one hung repo must never block the rest of the schedule


def _git_update_repo(job, repo_url, editor, initiated_by, auto_accept, auto_add, is_generic=False, owner_id=None):
    """The Git Sources update check of one repository (Update_class, the same as the manual "Check for
    updates"), then — when asked — the same "Accept all" (never an update with invalid syntax) and
    "Add all new rules" as the buttons. Shared by Sync Schedules, the Workflows task
    git_sources_update and git rule feeds. Returns {sid, error, updates, new, accepted, rejected, added}."""
    from app.features.rule.rule_core import (
        get_updater_result, get_rule_update_list_filtered, accept_all_update,
        get_valid_new_rules_by_sid, import_single_new_rule, resolve_new_rule_owner,
    )
    from app.features.rule.rule_from_github.update_rule import update_class as UpdateModel
    out = {'sid': None, 'error': None, 'updates': 0, 'new': 0, 'accepted': None, 'rejected': None, 'added': None}
    log_job(job, f"Checking '{repo_url}'…", level='info', event='progress')
    info = {'mode': 'by_url', 'repo_url': repo_url, 'initiated_by': initiated_by,
            'author': (editor.last_name if editor else None), 'license': None, 'description': None}
    session = UpdateModel.Update_class([repo_url], editor, info, mode='by_url', is_generic_source=is_generic)
    UpdateModel.sessions.append(session)   # before start(): a quick end removes it from the list
    session.start()
    if not session._save_done.wait(timeout=REPO_SYNC_TIMEOUT_SECONDS):
        out['error'] = f'Timed out after {REPO_SYNC_TIMEOUT_SECONDS}s.'
        log_job(job, f"'{repo_url}' timed out.", level='error', event='progress')
        return out
    out['sid'] = session.uuid
    if not get_updater_result(session.uuid):
        out['error'] = 'Update session finished but produced no result (see server logs).'
        log_job(job, f"'{repo_url}' produced no result.", level='error', event='progress')
        return out
    rule_list, count = get_rule_update_list_filtered(session.uuid)
    out['updates'] = count
    if auto_accept and count:
        # accept_all_update force-rejects rule_syntax_valid == False rows — never an invalid update
        out['accepted'] = sum(1 for r in rule_list if r.rule_syntax_valid)
        out['rejected'] = sum(1 for r in rule_list if not r.rule_syntax_valid)
        accept_all_update(rule_list)
        log_job(job, f"'{repo_url}': auto-accepted {out['accepted']} update(s), auto-rejected {out['rejected']} "
                     f"invalid-syntax update(s).", level='success', event='progress')
    new_rules = get_valid_new_rules_by_sid(session.uuid)
    out['new'] = len(new_rules)
    if auto_add and new_rules:
        # owner of the new rules: chosen for this repo, else the owner of the source's rules, else the editor
        owner = resolve_new_rule_owner(editor, repo_url, owner_id)
        added = 0
        for nr in new_rules:
            ok, _message = import_single_new_rule(nr, editor, owner)
            added += 1 if ok else 0
        out['added'] = added
        log_job(job, f"'{repo_url}': auto-added {added}/{len(new_rules)} new rule(s).", level='success', event='progress')
    elif auto_add:
        out['added'] = 0
    return out


@register_handler('git_sources_update')
def handle_git_sources_update(job, app):
    """A Workflows task: the Git Sources update check, as on the Git Sources page, on the chosen
    repositories (or every Git Source): changed rules found, accepted when asked (never an invalid
    one); new rules found, added when asked. What is not accepted / added waits on the Git Sources
    page for review. Payload: scope (chosen | all), repos [urls], auto_accept_update, auto_add_new_rule."""
    from app.core.db_class.git import GithubRepo
    from app.features.rule.rule_format.utils_format.utils_import_update import valider_repo_github
    payload = job.payload or {}
    editor = User.query.get(job.created_by)
    if payload.get('scope') == 'all':
        urls = [r.url for r in GithubRepo.query.order_by(GithubRepo.url).all()]
    else:
        known = {r.url for r in GithubRepo.query.all()}
        urls = [u for u in (payload.get('repos') or []) if u in known]
    if not urls or not editor:
        msg = 'No Git Source chosen (or none exists any more).' if editor else 'The user who launched this task no longer exists.'
        log_job(job, msg, level='error', event='failed')
        job.status, job.error = 'failed', msg
        db.session.commit()
        return
    auto_accept, auto_add = bool(payload.get('auto_accept_update')), bool(payload.get('auto_add_new_rule'))
    job.total, job.done = len(urls), 0
    db.session.commit()
    log_job(job, f'Checking {len(urls)} Git Source(s) for updates…', level='info', event='start')
    totals = {'updates': 0, 'new': 0, 'accepted': 0, 'added': 0, 'errors': 0}
    for url in urls:
        if _is_cancelled(job):
            log_job(job, f'Cancelled at {job.done}/{job.total}.', level='warning', event='cancelled')
            return
        out = _git_update_repo(job, url, editor, f'Workflow — {job.title or "Git Sources update"}', auto_accept, auto_add,
                               is_generic=not valider_repo_github(url))
        totals['errors'] += 1 if out['error'] else 0
        for k in ('updates', 'new', 'accepted', 'added'):
            totals[k] += out.get(k) or 0
        job.done += 1
        db.session.commit()
    waiting = []
    if totals['updates'] - totals['accepted'] > 0:
        waiting.append(f"{totals['updates'] - totals['accepted']} update(s)")
    if totals['new'] - totals['added'] > 0:
        waiting.append(f"{totals['new'] - totals['added']} new rule(s)")
    log_activity('git.sources_update', f"Git Sources update: {totals['updates']} changed, {totals['new']} new "
                                       f"({totals['accepted']} accepted, {totals['added']} added)",
                 target_type='github_repo', extra={'job_uuid': job.uuid}, is_public=False, actor_id=editor.id)
    log_job(job, f"Done — {len(urls)} source(s): {totals['updates']} changed rule(s), {totals['new']} new; "
                 f"{totals['accepted']} accepted, {totals['added']} added"
                 + (f"; waiting for review on the Git Sources page: {', '.join(waiting)}" if waiting else '')
                 + (f"; {totals['errors']} source(s) failed" if totals['errors'] else '') + '.',
            level='warning' if totals['errors'] else 'success', event='done')
    if totals['errors'] == len(urls):
        job.status, job.error = 'failed', 'Every Git Source failed (see the log).'
        db.session.commit()


@register_handler('github_sync_schedule_run')
def handle_github_sync_schedule_run(job, app):
    """
    One firing of a GithubSyncSchedule. Loops its repos, reusing the exact
    same mechanism as a manual GitHub update check (Update_class) for each
    one, then — per repo — reuses the exact same core functions the manual
    "Accept all" / "Add all new rules" buttons call if that repo has
    auto_accept_update / auto_add_new_rule enabled.

    IMPORTANT: there is exactly one global job_worker thread (job_worker.py).
    This handler must never enqueue another BackgroundJob and wait for it —
    that would deadlock, since this very thread is the only one that could
    ever pick it up. All per-rule decision logic is called in-process here.

    No nested `with app.app_context()` — see the comment on
    handle_bulk_update_decision() for why that silently breaks progress
    tracking.

    Payload: schedule_uuid, run_uuid.
    job.total is set to len(schedule.repos) when the run was created
    (scheduler_engine._fire_schedule) — progress is one unit per repo, not
    per rule, matching the fix already applied to Update_class/Session_class
    (a per-rule progress bar across N repos would reintroduce the exact
    "0→N jump" bug the whole GitHub import/update rework started from).
    """
    from app.core.db_class.git import GithubSyncRun, GithubSyncRunRepo, GithubSyncSchedule
    from app.features.rule.rule_core import (
        get_updater_result, get_rule_update_list_filtered, accept_all_update,
        get_valid_new_rules_by_sid, import_single_new_rule, resolve_new_rule_owner,
    )
    from app.features.rule.rule_from_github.update_rule import update_class as UpdateModel

    payload      = job.payload or {}
    schedule_uuid = payload.get('schedule_uuid')
    run_uuid      = payload.get('run_uuid')

    run = GithubSyncRun.query.filter_by(uuid=run_uuid).first()
    schedule = GithubSyncSchedule.query.filter_by(uuid=schedule_uuid).first()

    if not run or not schedule:
        job.status = 'failed'
        job.error = 'Sync Schedule or run not found (deleted before the job started?).'
        log_job(job, job.error, level='error', event='failed')
        db.session.commit()
        return

    try:
        run.status = 'running'
        db.session.commit()

        repos = list(schedule.repos)
        job.total = max(len(repos), 1)

        for i, repo_cfg in enumerate(repos):
            if _is_cancelled(job):
                log_job(job, f"Cancelled at {job.done}/{job.total} repo(s).", level='warning', event='cancelled')
                run.status = 'failed'
                db.session.commit()
                return
            if _should_pause(job):
                db.session.commit()
                log_job(job, f"Paused at {job.done}/{job.total} repo(s). Click Resume to continue.",
                        level='info', event='paused')
                return

            run_repo = GithubSyncRunRepo(run_id=run.id, repo_url=repo_cfg.repo_url, status='running')
            db.session.add(run_repo)
            db.session.commit()

            out = _git_update_repo(job, repo_cfg.repo_url, schedule.editor, f"Sync Schedule — {schedule.title}",
                                   repo_cfg.auto_accept_update, repo_cfg.auto_add_new_rule,
                                   repo_cfg.is_generic_source, repo_cfg.new_rule_owner_id)
            run_repo.update_result_uuid = out.get('sid')
            if out['error']:
                run_repo.status = 'error'
                run_repo.error_message = out['error']
                job.done = i + 1
                db.session.commit()
                continue
            if out['accepted'] is not None:
                run_repo.auto_accepted, run_repo.auto_rejected = out['accepted'], out['rejected']
            if out['added'] is not None:
                run_repo.auto_added = out['added']

            run_repo.status = 'done'
            job.done = i + 1
            db.session.commit()

        run.status = 'done'
        run.finished_at = datetime.datetime.utcnow()
        schedule.last_run_at = run.finished_at
        job.status = 'done'
        db.session.commit()

        log_job(job, f'Sync Schedule run finished — {len(repos)} repo(s) processed.', level='success', event='done')

        try:
            from app.features.notification.notification_core import notify_admins_sync_run_finished
            notify_admins_sync_run_finished(run)
        except Exception as e:
            print(f"[job_handlers] notify_admins_sync_run_finished error: {e}")

    except Exception as e:
        job.status = 'failed'
        job.error = str(e)
        run.status = 'failed'
        log_job(job, str(e), level='error', event='failed')
        db.session.commit()


# ─── Velociraptor: push a generated artifact to a connected server ───────────

@register_handler('velociraptor_push')
def handle_velociraptor_push(job, app):
    """
    Generate the Velociraptor artifact YAML for a rule and push it to a
    configured Velociraptor server over gRPC (mutual TLS).

    Payload:
        server_id : int — local VelociraptorServer.id to push to
        rule_id   : int — local Rule.id to generate the artifact from
    """
    from app.core.db_class.velociraptor import VelociraptorServer
    from app.features.rule import rule_core as RuleModel
    from app.features.velociraptor import velociraptor_core as VelociraptorModel
    from app.features.rule.exporters.velociraptor_exporter import (
        generate_velociraptor_artifact, SUPPORTED_FORMATS,
    )

    payload   = job.payload or {}
    server_id = payload.get('server_id')
    rule_id   = payload.get('rule_id')

    server = VelociraptorServer.query.get(server_id)
    if not server or not server.is_active:
        log_job(job, 'Velociraptor server not found or disabled.', level='error', event='done')
        job.status = 'failed'
        job.error  = 'Server not found or disabled.'
        db.session.commit()
        return

    rule = RuleModel.get_rule(rule_id)
    if not rule:
        log_job(job, f'Rule {rule_id} not found (deleted?).', level='error', event='done')
        job.status = 'failed'
        job.error  = 'Rule not found.'
        db.session.commit()
        return

    if (rule.format or '').lower() not in SUPPORTED_FORMATS:
        msg = f"Velociraptor export is not supported for format '{rule.format}'."
        log_job(job, msg, level='error', event='done')
        job.status = 'failed'
        job.error  = msg
        db.session.commit()
        return

    log_job(job, f"Generating artifact for '{rule.title}'…", level='info', event='started')
    try:
        # No active `request` in a background job (unlike the route-based
        # generation, which uses request.host_url) — FLASK_URL/FLASK_PORT are
        # just a bare host/port, so reconstruct a real URL for the artifact's
        # "Source:" link.
        host = app.config.get('FLASK_URL', '127.0.0.1')
        port = app.config.get('FLASK_PORT', 7009)
        base_url = f"http://{host}:{port}"
        artifact_yaml = generate_velociraptor_artifact(rule, base_url=base_url)
    except Exception as e:
        log_job(job, f"Artifact generation failed: {e}", level='error', event='done')
        job.status = 'failed'
        job.error  = str(e)
        db.session.commit()
        return

    log_job(job, f"Pushing artifact to '{server.name}'…", level='info', event='progress')
    ok, msg = VelociraptorModel.push_artifact(server, artifact_yaml)

    job.done   = 1
    job.total  = 1
    job.status = 'done' if ok else 'failed'
    if not ok:
        job.error = msg
    db.session.commit()

    log_job(job, msg, level='success' if ok else 'error', event='done')
    log_activity('velociraptor.push_done', f"Push to '{server.name}': {msg}",
                 target_type='velociraptor_server', target_id=server.id, target_uuid=server.uuid,
                 actor_id=job.created_by,
                 extra={'rule_id': rule.id, 'rule_uuid': rule.uuid, 'rule_title': rule.title, 'success': ok,
                        'job_id': job.id, 'job_uuid': job.uuid})


# ─── MISP: push a rule's MISP Object/Event to a connected instance ──────────

@register_handler('misp_push')
def handle_misp_push(job, app):
    """
    Build a rule's MISP Object/Event, or a bundle's MISP Event, and push it to
    a configured MISP instance over its REST API.

    Payload:
        server_id : int — local MispServer.id to push to
        rule_id   : int — local Rule.id to build the object/event from (rule push)
        bundle_id : int — local Bundle.id to build the event from (bundle push)
        push_type : 'object' | 'event' — bundles only support 'event'
    """
    from app.core.db_class.misp import MispServer
    from app.features.rule import rule_core as RuleModel
    from app.features.bundle import bundle_core as BundleModel
    from app.features.misp import misp_connector_core as MispModel
    from app.features.misp.rule.misp_object import (
        get_rule_misp_object_base, get_rule_misp_event_object,
    )
    from app.features.misp.bundle.misp_object import get_bundle_misp_event_object

    payload   = job.payload or {}
    server_id = payload.get('server_id')
    rule_id   = payload.get('rule_id')
    bundle_id = payload.get('bundle_id')
    push_type = payload.get('push_type', 'object')

    server = MispServer.query.get(server_id)
    if not server or not server.is_active:
        log_job(job, 'MISP server not found or disabled.', level='error', event='done')
        job.status = 'failed'
        job.error  = 'Server not found or disabled.'
        db.session.commit()
        return

    if bundle_id:
        target = BundleModel.get_bundle_by_id(bundle_id)
        target_kind, target_label = 'Bundle', target.name if target else None
    else:
        target = RuleModel.get_rule(rule_id)
        target_kind, target_label = 'Rule', target.title if target else None

    if not target:
        log_job(job, f'{target_kind} not found (deleted?).', level='error', event='done')
        job.status = 'failed'
        job.error  = f'{target_kind} not found.'
        db.session.commit()
        return

    log_job(job, f"Building MISP {push_type} for '{target_label}'…", level='info', event='started')
    try:
        if bundle_id:
            event = get_bundle_misp_event_object(bundle_id)
        else:
            event = (get_rule_misp_event_object(rule_id) if push_type == 'event'
                     else get_rule_misp_object_base(rule_id))
        if event is None or not event.objects:
            raise ValueError(f'Could not build a MISP {push_type} for this {target_kind.lower()}.')
    except Exception as e:
        log_job(job, f"MISP {push_type} generation failed: {e}", level='error', event='done')
        job.status = 'failed'
        job.error  = str(e)
        db.session.commit()
        return

    log_job(job, f"Pushing to '{server.name}'…", level='info', event='progress')
    ok, msg = MispModel.push_to_misp(server, event)

    job.done   = 1
    job.total  = 1
    job.status = 'done' if ok else 'failed'
    if not ok:
        job.error = msg
    db.session.commit()

    log_job(job, msg, level='success' if ok else 'error', event='done')
    extra = {'push_type': push_type, 'success': ok}
    if bundle_id:
        extra.update({'bundle_id': target.id, 'bundle_uuid': target.uuid, 'bundle_title': target.name})
    else:
        extra.update({'rule_id': target.id, 'rule_uuid': target.uuid, 'rule_title': target.title})
    extra.update({'job_id': job.id, 'job_uuid': job.uuid})
    log_activity('misp.push_done', f"Push to '{server.name}': {msg}",
                 target_type='misp_server', target_id=server.id, target_uuid=server.uuid,
                 actor_id=job.created_by,
                 extra=extra)


# ─────────────────────────────────────────────────────────────────────────────
# db_backup — run backup/scripts/backup_rulezet.sh as a background job with
# live logs, so an admin can take a fresh backup right before testing a risky
# bulk operation (e.g. platform tagging) without leaving the admin page.
# ─────────────────────────────────────────────────────────────────────────────

BACKUP_SCRIPT_TIMEOUT = 600  # 10 minutes — pg_dump on a very large DB could be slow


@register_handler('db_backup')
def handle_db_backup(job, app):
    script_path = os.path.join(os.getcwd(), 'backup', 'scripts', 'backup_rulezet.sh')
    if not os.path.exists(script_path):
        log_job(job, f'Backup script not found: {script_path}', level='error', event='error')
        job.status = 'failed'
        job.error  = 'Backup script not found'
        db.session.commit()
        return

    job.total = 1
    job.done  = 0
    db.session.commit()
    log_job(job, f'Running {script_path} …', level='info', event='start')

    try:
        proc = subprocess.run(
            ['bash', script_path],
            capture_output=True, text=True, timeout=BACKUP_SCRIPT_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        log_job(job, f'Backup timed out after {BACKUP_SCRIPT_TIMEOUT}s.', level='error', event='error')
        job.status = 'failed'
        job.error  = 'Timed out'
        db.session.commit()
        return
    except Exception as e:
        log_job(job, f'Failed to run backup script: {e}', level='error', event='error')
        job.status = 'failed'
        job.error  = str(e)
        db.session.commit()
        return

    for line in (proc.stdout or '').splitlines():
        if line.strip():
            log_job(job, line.strip(), level='info', event='output')

    if proc.returncode != 0:
        for line in (proc.stderr or '').splitlines():
            if line.strip():
                log_job(job, line.strip(), level='error', event='output')
        log_job(job, f'Backup script exited with code {proc.returncode}.', level='error', event='error')
        job.status = 'failed'
        job.error  = f'Exit code {proc.returncode}'
        db.session.commit()
        return

    job.done = 1
    db.session.commit()
    log_job(job, 'Backup complete — the dump is in the backup folder on the server.', level='success', event='done')


@register_handler('db_backup_rotate')
def handle_db_backup_rotate(job, app):
    """New backup → checked → oldest automatic backups deleted to keep N (backup_rotation.py).
    On any problem nothing is deleted, the job fails and every admin is alerted."""
    from app.features.admin.task_scheduler import backup_rotation as BR
    keep = (job.payload or {}).get('keep') or BR.DEFAULT_KEEP
    try:
        keep = max(BR.MIN_KEEP, min(365, int(keep)))
    except (TypeError, ValueError):
        keep = BR.DEFAULT_KEEP
    job.total, job.done = 3, 0
    db.session.commit()

    def log(msg, level='info'):
        log_job(job, msg, level=level, event='output')

    def fail(reason):
        log_job(job, f'Backup failed: {reason} — no old backup was deleted.', level='error', event='error')
        job.status, job.error = 'failed', reason[:500]
        db.session.commit()
        try:
            from app.features.notification.notification_core import _get_all_admin_ids, create_notification
            for admin_id in _get_all_admin_ids():
                create_notification(user_id=admin_id, notif_type='backup_failed',
                                    title='Database backup FAILED', body=f'{reason[:250]} — no old backup was deleted.',
                                    link=f'/jobs/detail/{job.uuid}', icon='fa-solid fa-triangle-exclamation')
        except Exception:
            pass

    log_job(job, f'Backup into {BR.backup_dir()} — keeping the {keep} newest automatic backups.', level='info', event='start')
    path, err = BR.make_backup(log)
    if err:
        return fail(err)
    job.done = 1
    db.session.commit()

    problem = BR.check_dump(path)
    if problem:
        if path and os.path.isfile(path):
            os.replace(path, path + '.failed')            # kept for a look, out of the rotation
            log(f'Bad file kept as {os.path.basename(path)}.failed', 'warning')
        return fail(problem)
    log_job(job, f'New backup checked: {os.path.basename(path)} ({os.path.getsize(path) / 1048576:.1f} MB)',
            level='success', event='output')
    job.done = 2
    db.session.commit()

    result = BR.rotate(keep, path, log)
    job.done = 3
    db.session.commit()
    log_job(job, f"Done — {result['kept']} automatic backup(s) kept, {len(result['deleted'])} deleted "
                 f"({result['freed'] / 1048576:.1f} MB freed).", level='success', event='done')


# ─── rule_validation_run ───────────────────────────────────────────────────────

RULE_VALIDATION_MIRROR_DIR = ROOT_DIR / 'data' / 'rulezet_validation'


@register_handler('rule_validation_run')
def handle_rule_validation_run(job, app):
    """
    Run rulezet-validation's sync+gate pipeline against this instance:
    pull the rules from `RULE_VALIDATION_URL` (or `INSTANCE_PUBLIC_URL` if
    that's not set), scan them against a local known-clean binary baseline,
    and quarantine any rule that fires — a false-positive risk. Falls back
    to rulezet_validation's own default (the public rulezet.org) with a
    loud warning when neither is set, rather than failing outright —
    harmless when this instance *is* rulezet.org, a useful stand-in target
    on a local/dev box otherwise.

    rulezet-validation is imported as a library rather than shelled out to:
    `sync()` already accepts a `log=` callable (its own extension point for
    exactly this), so plugging in log_job() gives structured, granular
    progress instead of scraping CLI stdout.

    Payload:
        full  : bool — ignore the last-sync date, re-check every rule
        limit : int  — trial run, stop after N rules fetched
    """
    from app.features.rule.rule_core import _active
    from app.core.utils.utils import force_ipv4_resolution
    from rulezet_validation import config as rv_config
    from rulezet_validation.sync import sync as rv_sync

    payload = job.payload or {}
    full    = bool(payload.get('full', False))
    limit   = payload.get('limit') or None

    settings = rv_config.load()
    settings['mirror_dir'] = str(RULE_VALIDATION_MIRROR_DIR)

    # RULE_VALIDATION_URL takes priority over INSTANCE_PUBLIC_URL — an
    # instance that IS its own public URL (e.g. rulezet.org validating
    # itself) often can't route to its own public IP from inside itself
    # ("hairpin NAT", unsupported by plenty of cloud/VPS providers — even
    # with IPv4 forced, see force_ipv4_resolution below, that shows up as
    # exactly this handler's "no route to host"). Point this at a
    # loopback/internal address in .env to fetch over the local network
    # instead, without changing INSTANCE_PUBLIC_URL itself (still needed
    # correct elsewhere: email links, telemetry, etc.).
    instance_url = os.environ.get('RULE_VALIDATION_URL') or os.environ.get('INSTANCE_PUBLIC_URL')
    if instance_url:
        settings['url'] = instance_url
    else:
        # Neither configured (unset on plenty of legitimate setups: local
        # dev boxes, instances with no public URL yet) — fall back to
        # rulezet_validation's own default (the public rulezet.org) rather
        # than failing the job outright, but say so loudly so nobody
        # mistakes "rulezet.org's rules" for "this instance's rules".
        log_job(job,
                f"Neither RULE_VALIDATION_URL nor INSTANCE_PUBLIC_URL is set — "
                f"falling back to {settings['url']} instead of validating this "
                f"instance's own rules. Set one of them in .env to fix this.",
                level='warning', event='progress')

    paths = rv_config.paths(settings)

    job.total = 1
    job.done  = 0
    db.session.commit()

    log_job(job,
            f"Validating rules from {settings['url']} against "
            f"{len(settings.get('baseline_dirs', []))} baseline dir(s)"
            f"{' (full re-sync)' if full else ''}"
            f"{f', limit={limit}' if limit else ''} …",
            level='info', event='started')

    try:
        with force_ipv4_resolution():
            rv_sync(settings, paths, full=full, limit=limit,
                    log=lambda msg: log_job(job, msg, level='info', event='progress'))
    except Exception as e:
        log_job(job, f'Validation run failed: {e}', level='error', event='error')
        job.status = 'failed'
        job.error  = str(e)
        db.session.commit()
        return

    # ── Read the merged quarantine.json and match against local rules ─────────
    # Read defensively (.get everywhere) — this file is owned by
    # rulezet-validation, and its schema is free to grow keys over time.
    try:
        doc     = json.loads(paths['quarantine_json'].read_text())
        entries = doc.get('quarantined') or {}
    except (OSError, ValueError):
        entries = {}

    quarantined_uuids = [u for u, e in entries.items() if e.get('status') == 'quarantined']

    quarantined = []
    if quarantined_uuids:
        rules_by_uuid = {
            r.uuid: r for r in _active().filter(Rule.uuid.in_(quarantined_uuids)).all()
        }
        for u in quarantined_uuids:
            e    = entries[u]
            rule = rules_by_uuid.get(u)
            quarantined.append({
                'uuid':         u,
                'rule_id':      rule.id if rule else None,
                'title':        rule.title if rule else e.get('rule', u),
                'hits':         e.get('hits', 0),
                'first_seen':   e.get('first_seen'),
                # Since rulezet-validation 6eac375: a risk level derived purely
                # from how many known-clean binaries this rule fired on
                # ("false-positive:risk=high/medium/low/cannot-be-judged" —
                # matches the MISP "false-positive" taxonomy's "risk" predicate
                # already imported here, just without the value's quotes).
                # upstream_tag is only present when the rule already carried a
                # risk tag of its own before this run — a disagreement between
                # what the rule claims and what was actually observed is the
                # case most worth a reviewer's attention.
                'proposed_tag': e.get('proposed_tag'),
                'upstream_tag': e.get('upstream_tag'),
                # Which known-clean binaries this rule actually fired on —
                # the concrete evidence behind `hits`, not just its count.
                'matched_files': [
                    {'file': m.get('file'), 'path': m.get('path')}
                    for m in (e.get('matched') or []) if isinstance(m, dict)
                ],
            })

    p = dict(job.payload or {})
    p['result'] = {'quarantined': quarantined, 'quarantined_count': len(quarantined)}
    job.payload = p
    job.done    = 1
    db.session.commit()

    log_job(job, f'Done — {len(quarantined)} rule(s) currently quarantined.',
            level='success', event='done')


# ─── ai_generate (rule_analysis) ────────────────────────────────────────────
# AI_02_RULE_ANALYSIS.md Phase 1. Runs in the background worker lane
# (job_worker.py's _BACKGROUND_LANE_TYPES) — see AI_00_FOUNDATION.md §8 and
# AI_02 §5/§9 for why: at production-measured throughput
# (~110s/rule on qwen2.5:7b), a one-shot sweep over the whole catalog would
# take months and, on the old single-lane worker, would have stalled every
# other job type for that entire time.
#
# Deliberately bounded per invocation (batch_size / max_seconds) instead of
# processing the full target set — meant to run as a small recurring task
# via the Admin Task Scheduler (e.g. nightly), not as one unbounded job.
# Resumability falls out for free: the target query always excludes rules
# that already have an AIGeneration row, so a later invocation (or one
# resumed after a mid-batch server restart) naturally continues wherever
# the last one left off — no _resume_offset bookkeeping needed, unlike the
# OFFSET-based bulk jobs elsewhere in this file (whose target set doesn't
# shrink as they run).

AI_GENERATE_LOG_EVERY = 5  # rules, not batches — a single rule can take tens of seconds
AI_GENERATE_LOG_EVERY_BULK = 50  # progress line cadence on a catalog-wide run
AI_GENERATE_CHUNK = 200  # rules loaded per query — keeps a 600k-rule run's memory flat


@register_handler('ai_generate')
def handle_rule_analysis(job, app):
    """Generate an AIGeneration Markdown report for a bounded batch of
    rules via RuleAnalysisAgent. See app/features/ai/agents/
    rule_analysis_agent.py for the prompt/validation logic."""
    import time as _time
    from types import SimpleNamespace

    from app.core.db_class.ai import AIGeneration
    from app.core.db_class.attack import AttackTechnique, RuleAttackAssociation
    from app.features.ai.ai_core import get_agent

    payload = job.payload or {}
    # rule_ids/format live under 'filters' when this job comes from the Admin
    # Task Scheduler's <rule-list mode="select"> picker (same convention as
    # compute_rule_quality_score) — also accepted at the top level for a
    # direct/manual trigger (e.g. the rule-detail page's own "Regenerate"
    # button), which only ever needs a single rule id.
    filters        = payload.get('filters') or {}
    rule_ids       = filters.get('rule_ids', payload.get('rule_ids', 'ALL'))
    format_filter  = filters.get('format') or filters.get('rule_type') or payload.get('format_filter') or None
    regenerate     = bool(payload.get('regenerate_existing'))
    pinned         = payload.get('pinned') or {}     # {rule_id: {content, hash, request_id, …}} — requests
    default_public = payload.get('default_public', True)
    model          = payload.get('model')
    # Which Rule Analysis script: 'standard' (compact structured breakdown,
    # rule_analysis_agent.py) or 'deep' (long in-depth report with CVE /
    # ATT&CK context, rule_deep_analysis_agent.py). Both store
    # agent_key='rule_analysis' rows, told apart by meta['script'].
    script         = 'deep' if payload.get('script') == 'deep' else 'standard'
    # Both caps can be lifted from the AI admin ("No limit") for a one-off
    # run over the whole catalog — rules are then streamed in chunks of
    # AI_GENERATE_CHUNK so memory stays flat whatever the backlog size.
    unlimited_batch = bool(payload.get('unlimited_batch'))
    unlimited_time  = bool(payload.get('unlimited_time'))
    batch_size_raw  = payload.get('batch_size')
    max_seconds_raw = payload.get('max_seconds')
    batch_size      = None if unlimited_batch else (int(batch_size_raw) if batch_size_raw is not None else 50)
    max_seconds     = None if unlimited_time else (int(max_seconds_raw) if max_seconds_raw is not None else 900)

    q = Rule.query.filter(Rule.is_deleted == False)
    if rule_ids != 'ALL':
        q = q.filter(Rule.id.in_(rule_ids))
    else:
        # "Select all matching" sends the RuleList's full filter set (search,
        # tags, sources, licenses, CVEs, authors...) — scope to exactly the
        # rules the admin saw on screen, not just their format. Only the ids
        # are taken from _build_rule_query so its sort/distinct don't leak
        # into the keyset pagination below.
        scope = {k: v for k, v in filters.items() if k != 'rule_ids'}
        if format_filter and not (scope.get('format') or scope.get('rule_type')):
            scope['format'] = format_filter
        if any(v for v in scope.values()):
            matching_ids = _build_rule_query(scope).with_entities(Rule.id).order_by(None)
            q = q.filter(Rule.id.in_(matching_ids))

    if not regenerate:
        already = db.session.query(AIGeneration.rule_id).filter(AIGeneration.agent_key == 'rule_analysis')
        if script == 'deep':
            # A standard report doesn't count — the in-depth one is still missing.
            already = already.filter(AIGeneration.meta['script'].as_string() == 'deep')
        q = q.filter(~Rule.id.in_(already))

    remaining = q.count()

    # Rules to handle this run. job.total / job.done may count report sections
    # instead (in-depth script, see _section_progress) — always loop on this.
    total_rules = remaining if batch_size is None else min(remaining, batch_size)
    job.total = total_rules
    job.done  = 0
    db.session.commit()

    if total_rules == 0:
        log_job(job, 'Nothing to do — every targeted rule already has an analysis.',
                level='info', event='done')
        return

    log_job(job,
            f'Starting — {"all " if batch_size is None else "up to "}{total_rules} rule(s) this run '
            f'({remaining} left in the backlog), {"in-depth report" if script == "deep" else "standard"} script, '
            f'model "{model}", '
            f'{"no time limit" if max_seconds is None else f"max {max_seconds}s"} …',
            level='info', event='start')

    # A per-rule "Generating…" line only helps a small ad-hoc batch look
    # alive; on a catalog-wide run it would double the log volume for nothing.
    log_each_rule = total_rules <= AI_GENERATE_CHUNK

    agent          = get_agent('rule_deep_analysis' if script == 'deep' else 'rule_analysis')
    admin_user     = User.query.get(job.created_by)
    started        = _time.monotonic()
    generated      = 0
    failed         = 0
    processed      = 0
    rules_since_log = 0
    last_id        = 0
    acquire_timeout = max_seconds if max_seconds is not None else 600
    sections       = 1     # sections per in-depth report, known once the first one starts

    def _section_progress(rule_id, stage, text):
        # The in-depth report is written section by section ("Writing “X” (3/14)…"):
        # report that on the job, so one rule shows 3/14 = 21 % instead of
        # sitting at 0/1 for several minutes.
        nonlocal sections
        m = re.search(r'\((\d+)/(\d+)\)…?$', text) if stage == 'writing' else None
        if m:
            sections  = max(1, int(m.group(2)))
            job.total = total_rules * sections
            job.done  = processed * sections + int(m.group(1)) - 1
            db.session.commit()
        if stage == 'retry':        # an empty answer: always say why, whatever the batch size
            log_job(job, f'Rule #{rule_id}: {text}', level='warning', event='progress')
        elif log_each_rule:
            log_job(job, f'Rule #{rule_id}: {text}', level='info', event='progress')

    while processed < total_rules:
        chunk_limit = min(AI_GENERATE_CHUNK, total_rules - processed)
        # Keyset pagination on Rule.id: rules analysed in earlier chunks are
        # past last_id, so the "already analysed" filter never shifts pages.
        rows = (
            q.filter(Rule.id > last_id)
            .order_by(Rule.id.asc())
            .with_entities(Rule.id, Rule.title, Rule.format, Rule.description,
                             Rule.to_string, Rule.cve_id)
            .limit(chunk_limit)
            .all()
        )
        if not rows:
            break
        last_id = rows[-1][0]
        batch_ids = [r[0] for r in rows]

        tags_by_rule = {}
        for rid, tag_name in (
            db.session.query(RuleTagAssociation.rule_id, Tag.name)
            .join(Tag, RuleTagAssociation.tag_id == Tag.id)
            .filter(RuleTagAssociation.rule_id.in_(batch_ids)).all()
        ):
            tags_by_rule.setdefault(rid, []).append(tag_name)

        attack_by_rule = {}
        for rid, technique_id, technique_name in (
            db.session.query(RuleAttackAssociation.rule_id, RuleAttackAssociation.technique_id,
                              AttackTechnique.name)
            .join(AttackTechnique, RuleAttackAssociation.technique_id == AttackTechnique.technique_id)
            .filter(RuleAttackAssociation.rule_id.in_(batch_ids)).all()
        ):
            attack_by_rule.setdefault(rid, []).append(f"{technique_id} ({technique_name})")

        for row in rows:
            if _is_cancelled(job):
                log_job(job, 'Cancelled.', level='warning', event='cancelled')
                return
            while _should_pause(job):
                _time.sleep(2)

            if max_seconds is not None and _time.monotonic() - started > max_seconds:
                log_job(job,
                        f'Time budget ({max_seconds}s) reached — stopping early, '
                        f'{total_rules - processed} rule(s) left for the next scheduled run.',
                        level='info', event='progress')
                _ai_generate_finish(job, generated, failed)
                return

            rule_id, title, fmt, description, to_string, cve_id_raw = row
            # A request pinned the revision it asked about (#88 / #89): analyse THAT content, never a
            # newer one; its request follows the run (running → completed / failed)
            pin = pinned.get(str(rule_id))
            if pin:
                to_string = pin.get('content') or to_string
                _set_request_execution(pin.get('request_id'), 'running')
            try:
                cve_ids = json.loads(cve_id_raw) if cve_id_raw else []
                if not isinstance(cve_ids, list):
                    cve_ids = []
            except (ValueError, TypeError):
                cve_ids = []

            stub = SimpleNamespace(
                id=rule_id, title=title, format=fmt, description=description, to_string=to_string,
                tags=tags_by_rule.get(rule_id, []),
                attack_techniques=attack_by_rule.get(rule_id, []),
                cve_ids=cve_ids,
            )

            # Unlike the thousands-of-rows-per-second bulk jobs elsewhere in this
            # file, a single rule here can take tens of seconds to minutes — log
            # before starting, not just after finishing, or a small batch (the
            # common case for an ad-hoc admin trigger) shows no progress at all
            # until the very first rule completes, which reads as hung.
            if log_each_rule:
                log_job(job, f'Generating rule #{rule_id} ({processed + 1}/{total_rules})…',
                        level='info', event='progress')

            if script == 'deep':
                from app.features.rule.rule_ai_core import build_rule_deep_context
                if log_each_rule:
                    log_job(job, f'Rule #{rule_id}: gathering context (ATT&CK, CVE details from '
                                 f'Vulnerability Lookup, quality checks, linked rules)…',
                            level='info', event='progress')
                rule_context, snapshot = build_rule_deep_context(rule_id)
                result = agent.run(
                    user=admin_user, rule_id=rule_id,
                    input_summary=f"Rule #{rule_id}: {title or '(untitled)'}",
                    rule_context=rule_context or '', rule_content=to_string or '',
                    has_cves=bool(snapshot and snapshot['cves']),
                    has_attack=bool(snapshot and snapshot['techniques']),
                    acquire_timeout=acquire_timeout, model=model or None,
                    progress=lambda stage, text, _rid=rule_id: _section_progress(_rid, stage, text),
                    should_stop=lambda: _is_cancelled(job),
                )
            else:
                snapshot = None
                result = agent.run(
                    user=admin_user, rule_id=rule_id,
                    input_summary=f"Rule #{rule_id}: {title or '(untitled)'}",
                    rule_stub=stub, acquire_timeout=acquire_timeout, model=model or None,
                )

            if result.ok:
                from app.features.ai.ai_provenance import content_hash, scope_for
                meta = dict(result.meta or {})
                meta.pop('status', None)
                meta['script'] = script
                meta['scope'] = scope_for(script)
                if snapshot:
                    meta['snapshot'] = snapshot
                gen = AIGeneration(
                    uuid=str(uuid_mod.uuid4()), agent_key='rule_analysis', rule_id=rule_id,
                    user_id=job.created_by, content=result.content, meta=meta,
                    model=result.model_used, is_public=bool(default_public),
                    # provenance (#88): the revision analysed, where the run came from, who did what
                    content_hash=(pin or {}).get('hash') or content_hash(to_string),
                    request_id=(pin or {}).get('request_id'), job_uuid=job.uuid,
                    requested_by_id=(pin or {}).get('requested_by_id'),
                    approved_by_id=(pin or {}).get('approved_by_id'),
                    initiated_by_id=job.created_by,
                )
                db.session.add(gen)
                db.session.commit()
                if pin:
                    _set_request_execution(pin.get('request_id'), 'completed', generation_id=gen.id)
                generated += 1
                if log_each_rule:
                    log_job(job, f'Rule #{rule_id}: generated ({len(result.content or "")} chars, model {result.model_used}).',
                            level='info', event='progress')
            else:
                status = result.meta.get('status')
                if status in ('disabled', 'busy', 'budget'):
                    # Systemic, not per-rule — every remaining rule would fail
                    # identically this run. Stop entirely; nothing to resume,
                    # the next scheduled run just tries again.
                    for p in pinned.values():           # their requests won't run in this job
                        _set_request_execution(p.get('request_id'), 'failed', only_if_open=True)
                    log_job(job, f'Stopping: {result.error}', level='error', event='error')
                    job.status = 'failed'
                    job.error  = result.error
                    db.session.commit()
                    return
                failed += 1
                if pin:
                    _set_request_execution(pin.get('request_id'), 'failed')
                log_job(job, f'Rule #{rule_id}: {result.error}', level='warning', event='rule_failed')

            processed += 1
            job.total = total_rules * sections
            job.done  = processed * sections
            db.session.commit()

            rules_since_log += 1
            if rules_since_log >= (AI_GENERATE_LOG_EVERY if log_each_rule else AI_GENERATE_LOG_EVERY_BULK):
                rules_since_log = 0
                log_job(job, f'{processed}/{total_rules} rule(s) processed — {generated} generated, {failed} failed.',
                        level='info', event='progress')

    _ai_generate_finish(job, generated, failed)


def _ai_generate_finish(job, generated, failed):
    # Nothing generated and something failed = the run failed: the worker
    # would otherwise mark it "done", which hid crashes such as an empty
    # model response. A partial run stays done, with a warning.
    if failed and not generated:
        log_job(job, f'Failed — {failed} rule(s) failed, nothing generated this run.',
                level='error', event='error')
        job.status = 'failed'
        job.error  = f'{failed} rule(s) failed, nothing generated — see the log.'
        db.session.commit()
        return
    log_job(job, f'Done — {generated} generated, {failed} failed this run.',
            level='warning' if failed else 'success', event='done')


# ─── ai_tag_suggest (Tag Suggestions on many rules) ─────────────────────────
# The Tag Suggestions agent run over a filtered set of rules (Workflows task
# "AI Tag Suggestions — tag rules", e.g. every rule with a CVE first), in the
# background lane like ai_generate, bounded per run (batch_size / max_seconds)
# and resumable the same way: a rule already handled by a real (non dry-run)
# bulk run has an AIGeneration row with meta.source == 'bulk' and is skipped.
# Per rule: trie candidates + generic tags of its format -> the model keeps the
# relevant ones -> the picks whose confidence the task allows (and generic or
# not) are added to the rule, with a rule-history entry, like bulk tagging.
# Dry run: the same, but nothing is added — only the job log and the history
# row say what would have been.

AI_TAG_LOG_EVERY_BULK = 50
_AI_TAG_CONFIDENCES = ('high', 'medium', 'low')


@register_handler('ai_tag_suggest')
def handle_ai_tag_suggest(job, app):
    import time as _time

    from app.core.db_class.ai import AIGeneration
    from app.features.ai import tag_suggest_core as TagSuggest
    from app.features.ai.ai_core import get_agent

    payload        = job.payload or {}
    filters        = payload.get('filters') or {}
    rule_ids       = filters.get('rule_ids', payload.get('rule_ids', 'ALL'))
    model          = payload.get('model') or None
    dry_run        = bool(payload.get('dry_run'))
    redo           = bool(payload.get('redo_done'))
    with_generic   = payload.get('include_generic', True) is not False
    confidences    = [c for c in (payload.get('confidences') or ['high']) if c in _AI_TAG_CONFIDENCES] or ['high']
    batch_size     = None if payload.get('unlimited_batch') else int(payload.get('batch_size') or 100)
    max_seconds    = None if payload.get('unlimited_time') else int(payload.get('max_seconds') or 1800)

    q = Rule.query.filter(Rule.is_deleted == False)
    if rule_ids != 'ALL':
        q = q.filter(Rule.id.in_(rule_ids))
    else:
        scope = {k: v for k, v in filters.items() if k != 'rule_ids'}
        if any(v for v in scope.values()):
            q = q.filter(Rule.id.in_(_build_rule_query(scope).with_entities(Rule.id).order_by(None)))
    if not redo:
        done = (db.session.query(AIGeneration.rule_id)
                .filter(AIGeneration.agent_key == 'tag_suggest', AIGeneration.rule_id.isnot(None),
                        AIGeneration.meta['source'].as_string() == 'bulk'))
        q = q.filter(~Rule.id.in_(done))

    remaining = q.count()
    total = remaining if batch_size is None else min(remaining, batch_size)
    job.total, job.done = total, 0
    db.session.commit()
    if total == 0:
        log_job(job, 'Nothing to do — every targeted rule was already handled by a bulk run '
                     '(tick "Run again on rules already done" to redo them).', level='info', event='done')
        return

    agent = get_agent('tag_suggest')
    actor = User.query.get(job.created_by)
    cfg = TagSuggest._settings()
    allowed_levels = ', '.join(confidences) + (' (generic tags too)' if with_generic else ' (no generic tags)')
    log_job(job, f'Starting — {"all " if batch_size is None else "up to "}{total} rule(s) this run '
                 f'({remaining} left), adding {allowed_levels}'
                 f'{" — DRY RUN, nothing is added" if dry_run else ""}, '
                 f'{"simulated AI" if cfg["simulate_ai"] else f"model {model or chr(34) + chr(34)}"}, '
                 f'{"no time limit" if max_seconds is None else f"max {max_seconds}s"} …',
            level='info', event='start')

    started, processed, last_id = _time.monotonic(), 0, 0
    tagged_rules = tags_added = failed = 0
    log_each = total <= 50

    while processed < total:
        rows = (q.filter(Rule.id > last_id).order_by(Rule.id.asc())
                .with_entities(Rule.id, Rule.title, Rule.format, Rule.description, Rule.to_string, Rule.user_id)
                .limit(min(200, total - processed)).all())
        if not rows:
            break
        last_id = rows[-1][0]
        existing = {}
        for rid, tid in (db.session.query(RuleTagAssociation.rule_id, RuleTagAssociation.tag_id)
                         .filter(RuleTagAssociation.rule_id.in_([r[0] for r in rows]))):
            existing.setdefault(rid, set()).add(tid)

        for rule_id, title, fmt, description, content, owner_id in rows:
            if _is_cancelled(job):
                log_job(job, 'Cancelled.', level='warning', event='cancelled')
                return
            while _should_pause(job):
                _time.sleep(2)
            if max_seconds is not None and _time.monotonic() - started > max_seconds:
                log_job(job, f'Time budget ({max_seconds}s) reached — {total - processed} rule(s) left '
                             f'for the next run.', level='info', event='progress')
                return _ai_tag_suggest_finish(job, processed, tagged_rules, tags_added, failed, dry_run)

            text = {'title': title or '', 'description': description or '', 'content': content or '', 'format': fmt or ''}
            found = TagSuggest.candidates(exclude_ids=existing.get(rule_id, ()), **text)
            picks = []
            if found:
                result = agent.run(user=actor, rule_id=rule_id, input_summary=f"Rule #{rule_id}: {title or '(untitled)'}",
                                   candidates=found, max_suggestions=cfg['max_ai_suggestions'],
                                   simulate=cfg['simulate_ai'], model=model, acquire_timeout=max_seconds or 600, **text)
                if not result.ok:
                    if result.meta.get('status') in ('disabled', 'busy', 'budget'):
                        log_job(job, f'Stopping: {result.error}', level='error', event='error')
                        job.status, job.error = 'failed', result.error
                        db.session.commit()
                        return
                    failed += 1
                    processed += 1
                    job.done = processed
                    db.session.commit()
                    log_job(job, f'Rule #{rule_id}: {result.error}', level='warning', event='rule_failed')
                    continue
                by_id = {c['id']: c for c in found}
                picks = [{**by_id[p['id']], 'confidence': p['confidence'], 'reason': p['reason']}
                         for p in result.meta.get('suggestions', [])]

            kept = [p for p in picks if p['confidence'] in confidences and (with_generic or not p.get('generic'))]
            if kept and not dry_run:
                now = _now()
                db.session.bulk_insert_mappings(RuleTagAssociation, [
                    {'uuid': str(uuid_mod.uuid4()), 'rule_id': rule_id, 'tag_id': p['id'],
                     'user_id': job.created_by, 'added_at': now} for p in kept])
                names = sorted(p['name'] for p in kept)
                create_rule_history({
                    'id': rule_id, 'title': title, 'success': True, 'manual_submit': False,
                    'message': f"AI Tag Suggestions added: {', '.join(names)}",
                    'new_content': content, 'old_content': content,
                    'old_snapshot': {'tags': []}, 'new_snapshot': {'tags': names},
                    'change_type': 'metadata', 'analyzed_by_user_id': job.created_by,
                })
                if job.created_by and job.created_by != owner_id:
                    add_contributor(job.created_by, rule_id)
                _refresh_quality_scores([rule_id])
                tagged_rules += 1
                tags_added += len(kept)
            elif kept:
                tagged_rules += 1
                tags_added += len(kept)
            TagSuggest._save_history(actor, text, 'rule', rule_id, found, picks, model or 'simulated',
                                     extra_meta={'source': 'bulk_dry_run' if dry_run else 'bulk', 'job_uuid': job.uuid,
                                                 'applied': [] if dry_run else [p['name'] for p in kept],
                                                 'would_apply': [p['name'] for p in kept] if dry_run else []})
            processed += 1
            job.done = processed
            db.session.commit()
            if log_each or kept:
                verb = 'would add' if dry_run else 'added'
                log_job(job, f"Rule #{rule_id} {(title or '')[:60]}: "
                             + (f"{verb} {', '.join(p['name'] + ' (' + p['confidence'] + ')' for p in kept)}" if kept
                                else f"nothing kept ({len(picks)} pick(s), {len(found)} candidate(s))"),
                        level='info', event='progress')
            if processed % AI_TAG_LOG_EVERY_BULK == 0:
                log_job(job, f'{processed}/{total} rule(s) — {tagged_rules} tagged, {tags_added} tag(s), '
                             f'{failed} failed.', level='info', event='progress')

    _ai_tag_suggest_finish(job, processed, tagged_rules, tags_added, failed, dry_run)


def _ai_tag_suggest_finish(job, processed, tagged_rules, tags_added, failed, dry_run):
    if failed and not processed - failed:
        log_job(job, f'Failed — {failed} rule(s) failed, nothing done.', level='error', event='error')
        job.status, job.error = 'failed', f'{failed} rule(s) failed — see the log.'
        db.session.commit()
        return
    verb = 'would be added' if dry_run else 'added'
    log_job(job, f'Done — {processed} rule(s) handled, {tags_added} tag(s) {verb} on {tagged_rules} rule(s)'
                 f'{f", {failed} failed" if failed else ""}.', level='success', event='done')
    if not dry_run and tags_added:
        log_activity('ai.tag_suggest_bulk', f'AI Tag Suggestions added {tags_added} tag(s) on {tagged_rules} rule(s)',
                     extra={'job_uuid': job.uuid}, is_public=False, icon='fa-solid fa-tags',
                     actor_id=job.created_by)


# ─── ai_bundle_analysis (bundle_analysis) ───────────────────────────────────
# One long narrative review of a whole bundle (BundleAnalysisAgent). Runs in
# the background lane like ai_generate — a detailed report on a 7B model can
# take several minutes. Progress is logged with event="step:<stage>" so the
# bundle page can replay it as Rulezy's thinking steps (ai-thinking-steps).

def _bundle_step(job, stage, text, level='info'):
    log_job(job, text, level=level, event=f'step:{stage}')


@register_handler('ai_bundle_analysis')
def handle_bundle_analysis(job, app):
    from app.core.db_class.ai import AIGeneration
    from app.core.db_class.bundle import Bundle
    from app.features.ai.ai_core import get_agent
    from app.features.bundle.bundle_ai_core import build_bundle_context

    payload   = job.payload or {}
    bundle_id = payload.get('bundle_id')
    model     = payload.get('model') or None
    is_public = bool(payload.get('default_public', True))

    job.total, job.done = 3, 0
    db.session.commit()

    bundle = db.session.get(Bundle, bundle_id) if bundle_id else None
    if not bundle:
        _bundle_step(job, 'failed', 'This bundle no longer exists.', level='error')
        job.status, job.error = 'failed', 'Bundle not found'
        db.session.commit()
        return

    _bundle_step(job, 'reading', f'Reading “{bundle.name}” — rules, structure, documents…')
    context, snapshot = build_bundle_context(bundle_id)
    _bundle_step(job, 'searching',
                 f'Cross-checking {snapshot["rule_count"]} rules against ATT&CK coverage, health checks, '
                 f'community notes and releases…')
    job.done = 1
    db.session.commit()

    if _is_cancelled(job):
        log_job(job, 'Cancelled.', level='warning', event='cancelled')
        return

    _bundle_step(job, 'thinking', 'Reading all of that and thinking it through — on a CPU this first read takes a few minutes…')
    agent = get_agent('bundle_analysis')
    result = agent.run(
        user=User.query.get(job.created_by),
        input_summary=f"Bundle #{bundle.id}: {bundle.name}",
        bundle_context=context, acquire_timeout=900, model=model,
        progress=lambda stage, text: _bundle_step(job, stage, text,
                                                   level='warning' if stage == 'retry' else 'info'),
        should_stop=lambda: _is_cancelled(job),
    )
    job.done = 2
    db.session.commit()

    if not result.ok:
        _bundle_step(job, 'failed', result.error or 'The analysis failed.', level='error')
        job.status, job.error = 'failed', result.error
        db.session.commit()
        return

    _bundle_step(job, 'validating', 'Checking the report and saving it…')
    meta = dict(result.meta or {})
    meta.pop('status', None)
    meta['snapshot'] = snapshot
    from app.core.db_class.ai import AIAnalysisRequest
    req = AIAnalysisRequest.query.filter_by(job_uuid=job.uuid).order_by(AIAnalysisRequest.created_at).first()
    gen = AIGeneration(
        uuid=str(uuid_mod.uuid4()), agent_key='bundle_analysis', bundle_id=bundle.id,
        user_id=job.created_by, content=result.content, meta=meta,
        model=result.model_used, is_public=is_public,
        # provenance (#88): where the run came from and who did what
        job_uuid=job.uuid, initiated_by_id=job.created_by, request_id=req.id if req else None,
        requested_by_id=req.user_id if req else None, approved_by_id=req.decided_by_id if req else None,
    )
    db.session.add(gen)
    p = dict(job.payload or {})
    job.done = 3
    db.session.commit()
    p['result'] = {'generation_id': gen.id, 'generation_uuid': gen.uuid}
    job.payload = p
    db.session.commit()

    _bundle_step(job, 'done', f'Done — {len(result.content):,} characters of analysis with {result.model_used}.',
                 level='success')


# ─── Rule Git Mirror (see docs/design/rule_git_mirror.md) ───────────────────

@register_handler('rule_git_mirror_sync')
def handle_rule_git_mirror_sync(job, app):
    """Runs a Rulesets sync pass — off by default, admin-configured per
    instance (RuleMirrorConfig, possibly several rows). See
    rule_mirror_core.sync_mirror() for the actual git plumbing; this
    handler is just the BackgroundJob glue.

    job.payload may carry a specific 'config_id' (set by that config's own
    "Run now" button); when absent (e.g. a generic recurring Task
    Scheduler entry, which has no notion of which config to target),
    sync_mirror() loops over every currently-enabled config itself."""
    from app.features.admin.rule_mirror import rule_mirror_core as RuleMirrorModel

    config_id = (job.payload or {}).get('config_id')

    def _log_fn(level, message):
        log_job(job, message, level=level, event='progress')

    try:
        result = RuleMirrorModel.sync_mirror(config_id=config_id, job=job, log_fn=_log_fn)
    except Exception as e:
        # Full traceback (not just str(e)) — this failure mode has been hard
        # to pin down from the one-line message alone across a couple of
        # earlier reports; keep the real location on the job row itself.
        import traceback
        tb = traceback.format_exc()
        print(f"[rule_git_mirror_sync] {tb}")
        log_job(job, f'Rulesets sync failed: {e}', level='error', event='error')
        job.status = 'failed'
        job.error  = tb
        db.session.commit()
        if config_id:
            log_activity(
                'admin.rule_mirror_sync_failed',
                f"Rulesets sync failed: {e}",
                target_type='rule_mirror_config', target_id=config_id, is_public=False,
            )
        return

    if result.get('interrupted'):
        # Paused/cancelled mid-sync — rule_mirror_core already logged exactly
        # why and saved a resume offset. Nothing else to report: this is not
        # a completion, so no "Sync complete" line, and job.status is left
        # alone (it's already 'paused'/'cancelled', set by whatever action
        # triggered this in the first place).
        return

    if 'configs_synced' in result:
        message = (
            f"Sync complete across {result['configs_synced']} config(s) — "
            f"{result['written']} rule(s) written, {result['deleted']} removed."
        )
        if result.get('configs_failed'):
            message += f" Skipped (failed): {', '.join(result['configs_failed'])}."
    else:
        message = (
            f"Sync complete — {result['written']} rule(s) written, {result['deleted']} removed"
            + (' (initial load).' if result['first_sync'] else '.')
        )
    log_job(job, message, level='success', event='done')


# ─── Gamification recompute ─────────────────────────────────────────────────

@register_handler('recompute_gamification')
def handle_recompute_gamification(job, app):
    """Bulk resync of every user's gamification profile — replaces the old
    admin "Refresh" button's synchronous update_gamification_profiles(),
    which looped every user with several unbatched queries each. Same
    paginated/resumable/pausable shape as compute_rule_quality_score;
    account_core.recompute_gamification_batch() does one GROUP BY query
    per metric for the whole batch instead of per user — see its
    docstring for why that matters at this instance's user-base scale."""
    from app.features.account import account_core as AccountModel

    offset = (job.payload or {}).get('_resume_offset', 0)

    if job.total == 0:
        job.total = User.query.count()
        db.session.commit()
        log_job(job, f"Job started — {job.total} user(s) to recompute.", level='info', event='started')
    elif offset > 0:
        log_job(job,
            f"Resuming from offset {offset} ({offset}/{job.total} already processed, {job.progress_pct}% done)",
            level='info', event='resumed')

    if job.total == 0:
        log_job(job, "No users to recompute — nothing to do.", level='warning', event='done')
        return

    batch_num = 0
    recomputed = 0

    while True:
        if _is_cancelled(job):
            log_job(job,
                f"Job cancelled at offset {offset} ({job.progress_pct}% done — {recomputed} user(s) recomputed so far).",
                level='warning', event='cancelled')
            return

        if _should_pause(job):
            _save_offset(job, offset)
            db.session.commit()
            log_job(job,
                f"Job paused at offset {offset} ({job.progress_pct}% done — {recomputed} user(s) recomputed so far). "
                f"Click Resume to continue.",
                level='info', event='paused')
            return

        batch_ids = [uid for (uid,) in
                     db.session.query(User.id).order_by(User.id).offset(offset).limit(BATCH_SIZE).all()]
        if not batch_ids:
            break

        try:
            recomputed += AccountModel.recompute_gamification_batch(batch_ids)
        except Exception as e:
            log_job(job, f"Batch at offset {offset} failed: {e}", level='error', event='batch_error')
            db.session.rollback()

        offset    += len(batch_ids)
        batch_num += 1
        job.done   = offset
        _save_offset(job, offset)
        db.session.commit()

        if batch_num % LOG_EVERY == 0:
            log_job(job,
                f"Progress: {job.done}/{job.total} users ({job.progress_pct}%) — {recomputed} recomputed so far.",
                level='info', event='progress')

    from app.features.account.account_core import reset_leaderboard_cache
    reset_leaderboard_cache()
    log_job(job, f"Gamification recompute complete — {recomputed} user(s) processed.", level='success', event='done')


# ─────────────────────────────────────────────────────────────────────────────
# reparse_rule_metadata — fill / refresh rule_references and extra_metadata of
# existing rules from their text (new and edited rules get theirs from Rule's
# `set` events). Launched from Admin → Bulk parse fields → References & metadata.
# ─────────────────────────────────────────────────────────────────────────────

@register_handler('reparse_rule_metadata')
def handle_reparse_rule_metadata(job, app):
    """Re-read references and other metadata from each rule's text
    (rule_metadata_core.extract_rule_metadata). Only these two columns are written —
    never the text, last_modif or any other field — so it is safe to re-run, and
    re-running repairs rules parsed by an older version of the extractor.

    Payload:
        formats  : 'ALL' | list[str] — rule formats to scan
        rule_ids : 'ALL' | list[int] — optional restriction to some rules
    """
    from sqlalchemy import func
    from app.features.rule.rule_metadata_core import detect_platforms, encode_platforms, extract_rule_metadata
    from types import SimpleNamespace
    from app.features.rule.rule_core import sync_marking_tags

    payload  = job.payload or {}
    formats  = payload.get('formats', 'ALL')
    if isinstance(formats, str) and formats != 'ALL':     # one format, from the Workflows format picker
        formats = [formats] if formats.strip() else 'ALL'
    rule_ids = payload.get('rule_ids', 'ALL')
    offset   = payload.get('_resume_offset', 0)

    # deleted rules too: a rule restored from the trash must not come back without them
    q = Rule.query.order_by(Rule.id.asc())
    if formats != 'ALL':
        q = q.filter(func.lower(Rule.format).in_([str(f).lower() for f in formats or []] or ['']))
    if rule_ids != 'ALL':
        q = q.filter(Rule.id.in_(rule_ids or [-1]))

    if job.total == 0:
        job.total = q.count()
        db.session.commit()
        scope = 'all formats' if formats == 'ALL' else ', '.join(formats)
        log_job(job, f'Starting — reading references and metadata of {job.total} rule(s) ({scope}).',
                level='info', event='start')
    else:
        log_job(job, f'Resuming from offset {offset}.', level='info', event='resume')

    changed = with_refs = with_extra = markings = 0
    batch_num = 0
    while True:
        if _is_cancelled(job):
            log_job(job, 'Cancelled.', level='warning', event='cancelled')
            return
        while _should_pause(job):
            import time; time.sleep(2)

        rows = (q.with_entities(Rule.id, Rule.format, Rule.to_string, Rule.rule_references, Rule.extra_metadata, Rule.platforms, Rule.user_id, Rule.locked_fields)
                .offset(offset).limit(FIELD_PARSE_BATCH).all())
        if not rows:
            break
        for rule_id, fmt, content, old_refs, old_extra, old_platforms, owner_id, locked in rows:
            found = extract_rule_metadata(fmt, content)
            refs, extra = found['references'] or None, found['extra'] or None
            # platforms set by hand on the rule's form stay as they are
            platforms = old_platforms if '|platforms|' in (locked or '') else encode_platforms(detect_platforms(extra))
            with_refs += bool(refs)
            with_extra += bool(extra)
            if refs != old_refs or extra != old_extra or platforms != old_platforms:
                # a plain UPDATE of these columns: no ORM events, last_modif untouched
                Rule.query.filter(Rule.id == rule_id).update(
                    {'rule_references': refs, 'extra_metadata': extra, 'platforms': platforms}, synchronize_session=False)
                changed += 1
            # tlp = "AMBER" / pap = "RED" in the text: that tag instead of the default tlp:clear / PAP:CLEAR
            if extra and sync_marking_tags(SimpleNamespace(id=rule_id, user_id=owner_id, extra_metadata=extra)):
                markings += 1
        db.session.commit()
        offset += len(rows)
        job.done = offset
        _save_offset(job, offset)
        db.session.commit()

        batch_num += 1
        if batch_num % FIELD_PARSE_LOG_EVERY == 0:
            log_job(job, f'{offset}/{job.total} rules read, {changed} updated.', level='info', event='progress')

    log_job(job, f'Done — {offset} rules read, {changed} updated; {with_refs} with references, '
                 f'{with_extra} with other metadata, {markings} with their TLP / PAP tag set from the text.', level='success', event='done')


# ─────────────────────────────────────────────────────────────────────────────
# detect_rule_malware — fill / refresh Rule.malware (malware families and tools
# named in the title, description and metadata: malware_core.detect_malware)
# for existing rules. New and edited rules get it from the ORM events; this job
# catches up after the setting rule.malware_families changed.
#
# Built for 600 000+ rules: keyset pages on the primary key (no OFFSET), only
# the columns it reads (never to_string), one executemany UPDATE per page with
# only the rows whose value changed, no ORM events, last_modif untouched.
# ─────────────────────────────────────────────────────────────────────────────
MALWARE_BATCH = 2000


@register_handler('detect_rule_malware')
def handle_detect_rule_malware(job, app):
    """Payload: formats : 'ALL' | list[str] | str — rule formats to scan (deleted rules too:
    a rule restored from the trash comes back with its value); rule_ids : 'ALL' | list[int];
    replace : bool (default false) — false: only adds what is newly found, keeps what a rule
    already has (no duplicate, nothing removed); true: the value is what is found now."""
    from sqlalchemy import func, bindparam
    from app.features.rule.malware_core import detect_malware, encode_malware, merge_malware

    payload = job.payload or {}
    formats = payload.get('formats', 'ALL')
    if isinstance(formats, str) and formats != 'ALL':
        formats = [formats] if formats.strip() else 'ALL'
    last_id = int(payload.get('_resume_offset', 0) or 0)     # here: the last rule id done
    replace = payload.get('replace') in (True, 'true', 1)

    # malware set by hand on the rule's form (Rule.locked_fields) is left alone
    base = Rule.query.filter(db.or_(Rule.locked_fields.is_(None), ~Rule.locked_fields.contains('|malware|')))
    if formats != 'ALL':
        base = base.filter(func.lower(Rule.format).in_([str(f).lower() for f in formats or []] or ['']))
    rule_ids = payload.get('rule_ids', 'ALL')
    if rule_ids != 'ALL':
        base = base.filter(Rule.id.in_(rule_ids or [-1]))

    if job.total == 0:
        job.total = base.count()
        db.session.commit()
        scope = 'all formats' if formats == 'ALL' else ', '.join(formats)
        log_job(job, f'Starting — looking for malware families and tools in {job.total} rule(s) ({scope}), '
                     f'{"replacing" if replace else "adding to (nothing removed)"} what each rule has.',
                level='info', event='start')
    else:
        log_job(job, f'Resuming after rule #{last_id}.', level='info', event='resume')

    table = Rule.__table__
    stmt = table.update().where(table.c.id == bindparam('_id')).values(malware=bindparam('_malware'))
    changed = with_malware = 0
    done = job.done or 0
    batch_num = 0
    while True:
        if _is_cancelled(job):
            log_job(job, 'Cancelled.', level='warning', event='cancelled')
            return
        while _should_pause(job):
            import time; time.sleep(2)
        rows = (base.with_entities(Rule.id, Rule.title, Rule.description, Rule.extra_metadata, Rule.malware)
                .filter(Rule.id > last_id).order_by(Rule.id.asc()).limit(MALWARE_BATCH).all())
        if not rows:
            break
        updates = []
        for rule_id, title, description, extra, old in rows:
            found = detect_malware(title, description, extra)
            value = encode_malware(found) if replace else merge_malware(old, found)
            with_malware += bool(value)
            if value != old:
                updates.append({'_id': rule_id, '_malware': value})
        if updates:
            db.session.execute(stmt, updates)
            changed += len(updates)
        last_id = rows[-1][0]
        done += len(rows)
        job.done = done
        _save_offset(job, last_id)
        db.session.commit()
        batch_num += 1
        if batch_num % 10 == 0:
            log_job(job, f'{done}/{job.total} rules read, {changed} updated.', level='info', event='progress')

    try:
        from app import memory_cache
        memory_cache.clear()          # the Malware filter's counts are cached for a minute
    except Exception:
        pass
    log_job(job, f'Done — {done} rules read, {with_malware} name a malware family or a tool, {changed} updated.',
            level='success', event='done')


@register_handler('disabled_upstream_rules')
def handle_disabled_upstream_rules(job, app):
    """Suricata / Sagan rules commented out where they come from but imported as active (issue #62) —
    see app/features/rule/disabled_upstream_core.py. dry_run (default true): report only; otherwise
    the rules go to the trash in one batch (Rules › Trash, restorable together).

    Payload: dry_run (bool), formats (list), source (optional repository URL / upload source),
    reference_urls (list, default ET Open's emerging-all.rules), user_id (who trashes them).
    """
    from app.features.rule.disabled_upstream_core import ET_OPEN_URL, FORMATS, find_disabled_upstream
    from app.features.rule.rule_core import soft_delete_rule_list
    payload = job.payload or {}
    dry_run = payload.get('dry_run', True) not in (False, 'false', 0)
    formats = [f for f in (payload.get('formats') or FORMATS) if f in FORMATS] or list(FORMATS)
    refs = payload.get('reference_urls')
    if refs is None:
        refs = [ET_OPEN_URL]
    elif isinstance(refs, str):
        refs = [u.strip() for u in refs.splitlines() if u.strip()]
    log_job(job, f"{'Dry run — nothing will be changed. ' if dry_run else ''}Looking for {', '.join(formats)} rules "
                 f"commented out upstream…", level='info', event='started')
    found = find_disabled_upstream(formats, payload.get('source') or None, refs, log=lambda m: log_job(job, m))
    ids = found['git'] + found['reference']
    job.total, job.done = max(found['checked'], 1), max(found['checked'], 1)
    db.session.commit()
    log_job(job, f"{found['checked']} rule(s) checked, {found['unreadable_files']} source file(s) not readable — "
                 f"{len(found['git'])} commented out in their git repository, {len(found['reference'])} in a reference "
                 f"ruleset.", level='info')
    for example in found['examples']:
        log_job(job, f"  e.g. {example}")
    if dry_run or not ids:
        log_job(job, f"{len(ids)} rule(s) would go to the trash." if dry_run else "Nothing to do.",
                level='success', event='done')
        return
    batch = str(uuid_mod.uuid4())
    count = soft_delete_rule_list(ids, payload.get('user_id') or job.created_by, batch_uuid=batch)
    log_activity('rule.trash_disabled_upstream', f'{count} rule(s) commented out upstream sent to the trash',
                 target_type='rule', extra={'batch_uuid': batch, 'count': count}, is_public=False)
    log_job(job, f"{count} rule(s) sent to the trash (batch {batch} — Rules › Trash restores them together).",
            level='success', event='done')


def _set_request_execution(request_id, status, generation_id=None, only_if_open=False):
    """The execution status of an AI analysis request (issue #89), set by the job that runs it."""
    if not request_id:
        return
    from app.core.db_class.ai import AIAnalysisRequest
    try:
        req = db.session.get(AIAnalysisRequest, request_id)
        if not req or (only_if_open and req.execution_status in ('completed', 'failed')):
            return
        req.execution_status = status
        if status in ('completed', 'failed'):
            req.executed_at = datetime.datetime.now(datetime.timezone.utc)
        if generation_id:
            req.generation_id = generation_id
        db.session.commit()
    except Exception:
        db.session.rollback()


@register_handler('purge_unverified_users')
def handle_purge_unverified_users(job, app):
    """Delete the accounts whose email was never verified, older than the grace period — never an admin, a
    system account (Rulezet Official) or the account running it (app/features/account/unverified_cleanup_core.py). Their sign-up log entries become
    private first. Payload: grace_hours (default 24), max_per_run (default 200), dry_run (default true)."""
    from app.features.account.unverified_cleanup_core import purge
    payload = job.payload or {}
    dry_run = payload.get('dry_run', True) not in (False, 'false', 0)
    try:
        grace = max(int(payload.get('grace_hours') or 24), 1)
        cap = max(int(payload.get('max_per_run') or 200), 1)
    except (TypeError, ValueError):
        grace, cap = 24, 200
    log_job(job, f"{'Dry run — nothing will be deleted. ' if dry_run else ''}Accounts with an unverified email, "
                 f"older than {grace} h…", level='info', event='started')
    report = purge(grace, cap, dry_run, log=lambda m: log_job(job, m), protect_ids=[job.created_by])
    for example in report['examples']:
        log_job(job, f"  {'would delete' if dry_run or report['aborted'] else 'deleted'}: {example}")
    job.total = job.done = max(report['candidates'], 1)
    db.session.commit()
    if report['aborted']:
        try:
            from app.features.notification.notification_core import create_notification, _get_all_admin_ids
            for uid in _get_all_admin_ids():
                create_notification(uid, 'job_failed', 'Unverified accounts clean-up stopped',
                                    f"{report['candidates']} accounts matched, more than the limit of {cap} — "
                                    f"nothing was deleted. Check them before raising the limit.", link=f'/jobs/detail/{job.uuid}')
        except Exception:
            db.session.rollback()
        log_job(job, 'Stopped: too many accounts at once — nothing deleted, admins notified.', level='warning', event='done')
        return
    if not dry_run and report['deleted']:
        log_activity('user.purge_unverified', f"{report['deleted']} account(s) with an unverified email deleted",
                     target_type='user', extra={'count': report['deleted']}, is_public=False)
    log_job(job, (f"{report['candidates']} account(s) would be deleted." if dry_run else
                  f"{report['deleted']} account(s) deleted, {report['logs_private']} log entr(ies) made private.")
            + f" {report['kept_protected']} kept (admin, system account or the account running this).", level='success', event='done')


# ─── Bundle: import a folder (bundle_folder_import.py) ───────────────────────
# The rules (and plain files) kept in the review window of Edit Structure →
# Import a folder, added to the bundle; the invalid rules picked go to the
# user's bad rules. One rule at a time, progress = rules processed.

@register_handler('bundle_folder_import')
def handle_bundle_folder_import(job, app):
    from app.core.db_class.bundle import Bundle
    from app.features.bundle.bundle_folder_import import add_folder_to_bundle, save_bad_rules

    payload = job.payload or {}
    data = payload.get('data') or {}
    user = db.session.get(User, job.created_by)
    bundle = db.session.get(Bundle, payload.get('bundle_id'))
    if not user or not bundle:
        raise RuntimeError("The bundle or the user no longer exists.")
    if user.id != bundle.user_id and not user.is_admin():
        raise RuntimeError("You can no longer edit this bundle.")
    name = (data.get('bundle') or {}).get('name') or 'folder'
    rules = data.get('rules') or []
    job.total = len(rules)
    db.session.commit()
    log_job(job, f"Importing the folder {name} into bundle '{bundle.name}': {len(rules)} rule(s), "
                 f"{len(data.get('folder_files') or [])} file(s).", event='started')

    bad = save_bad_rules(payload.get('bad_rules') or [], user)
    if bad:
        log_job(job, f"{bad} invalid rule(s) saved to the bad rules.")

    def progress(n):
        job.done = n
        if n % 10 == 0 or n == len(rules):
            db.session.commit()

    report = add_folder_to_bundle(bundle, data, user, progress=progress)
    job.done = len(rules)
    db.session.commit()
    for item in report['skipped'][:50]:
        log_job(job, f"Skipped “{item.get('title')}”: {item.get('reason')}", level='warning')
    # the summary the review window shows (GET /bundle/<id>/import_folder/status/<job>);
    # the folder itself is no longer needed in the payload
    job.payload = {"bundle_id": bundle.id, "report": {
        "added": report['added'], "created": len(report['created']), "updated": len(report['updated']),
        "reused": len(report['reused']), "files": report['files'], "bad_rules": bad,
        "skipped": [{"title": i.get('title'), "reason": i.get('reason')} for i in report['skipped'][:100]],
        "skipped_count": len(report['skipped']),
    }}
    db.session.commit()
    log_job(job, f"{report['added']} rule(s) added to the bundle — {len(report['created'])} created, "
                 f"{len(report['updated'])} updated, {len(report['reused'])} already on Rulezet, "
                 f"{report['files']} file(s), {len(report['skipped'])} skipped"
                 + (f", {bad} to the bad rules" if bad else "") + ".", level='success', event='done')
