
import json
from collections import Counter
import io
import os
import re
from typing import Any, Dict, List, Optional, Tuple
import uuid
import datetime
import zipfile
import requests
from sqlalchemy.exc import SQLAlchemyError
from flask import current_app, jsonify, request, send_file, Response
from flask_login import current_user
from sqlalchemy import and_, case, or_, text
from sqlalchemy.orm import joinedload, Session
from sqlalchemy import event, inspect
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
from sqlalchemy.orm import aliased
from app.features.rule.rule_format.abstract_rule_type.rule_type_abstract import RuleType, ValidationResult, load_all_rule_formats

from ... import db
from sqlalchemy import func
from app.core.db_class.attack import RuleAttackAssociation
from app.core.db_class.comment import RuleCommentReaction
from app.core.db_class.rule_relation import RuleRelation
from app.core.db_class.user import User
from app.core.db_class.bundle import BundleRuleAssociation
from app.core.db_class.comment import Comment, purge_unified_comments
from app.core.db_class.git import GithubRepo, ImporterResult, NewRule, RuleStatus, UpdateResult
from app.core.db_class.report import RepportRule
from app.core.db_class.rule import (
    compute_rule_content_hash, FormatRule, RequestOwnerRule, Rule, RuleFavoriteUser, RuleScope,
    RuleUpdateHistory, RuleVote,
)
from app.core.db_class.rule_proposal import RuleEditComment, RuleEditContribution, RuleEditProposal
from app.core.db_class.similarity import RuleSimilarity, SimilarResult
from app.core.db_class.tag import RuleTagAssociation, Tag

from ..account import account_core as AccountModel
from app.core.utils.utils import as_db_id, bump_version

###################
#   Rule action   #
###################

def _active():
    """Base query that excludes soft-deleted rules — use for all user-facing lookups."""
    return Rule.query.filter(Rule.is_deleted == False)


_EXPORT_NAME = re.compile(r'^.+?_([0-9a-f]{8})-?([0-9a-f]{4})-?([0-9a-f]{4})-?([0-9a-f]{4})-?([0-9a-f]{12})(?:\.\w{1,5})?$', re.I)


def export_name_uuid(search):
    """The Rulezet uuid at the end of a name an export gave a rule (rule_export_names.py): a YARA rule name
    `nemesis_6f3c…` (uuid without dashes), a Sigma title or a file `<title>_<uuid>.yar`. As stored, with dashes; None
    for any other search."""
    m = _EXPORT_NAME.match((search or '').strip())
    return '-'.join(m.groups()).lower() if m else None


def search_rules_lite(query: str, limit: int = 5) -> list[dict]:
    """Lightweight rule lookup for the global nav search — public, no auth gate.

    Returns at most `limit` rules: an exact id/uuid/original_uuid hit first
    (if the query matches one), followed by title/uuid/original_uuid
    substring matches, deduplicated. original_uuid is what an imported
    rule's source repo called it before Rulezet assigned its own uuid.
    """
    query = export_name_uuid(query) or query          # "nemesis_<uuid>" from an export: that rule
    like_pattern = f"%{query}%"
    is_numeric = query.isdigit()

    fuzzy_filters = [Rule.title.ilike(like_pattern)]
    # A short numeric query (e.g. an id like "13") or a short string coincidentally
    # matches somewhere inside plenty of unrelated UUIDs — pure noise, not a real
    # id/uuid lookup. Only fuzzy-match against uuid for longer, uuid-shaped queries
    # (a partial UUID paste), and never for a pure id query — that's what the exact
    # id match below is for.
    if not is_numeric and len(query) >= 8:
        fuzzy_filters.append(Rule.uuid.ilike(like_pattern))
        fuzzy_filters.append(Rule.original_uuid.ilike(like_pattern))

    fuzzy = (
        _active()
        .filter(or_(*fuzzy_filters))
        .order_by(Rule.last_modif.desc())
        .limit(limit)
        .all()
    )

    exact = None
    if is_numeric:
        # a number beyond the id column's range can't be an id (and overflows the query)
        from app.core.utils.utils import as_db_id
        rule_id = as_db_id(query)
        exact = _active().filter(Rule.id == rule_id).first() if rule_id else None
    else:
        exact = (
            _active()
            .filter(or_(Rule.uuid == query, Rule.original_uuid == query))
            .first()
        )

    results = []
    seen_ids = set()
    for rule in ([exact] if exact else []) + fuzzy:
        if not rule or rule.id in seen_ids:
            continue
        seen_ids.add(rule.id)
        results.append({
            "id": rule.id,
            "uuid": rule.uuid,
            "original_uuid": rule.original_uuid,
            "title": rule.title,
            "format": rule.format,
        })
        if len(results) >= limit:
            break
    return results


# ── Soft delete / restore ──────────────────────────────────────────────────────

def soft_delete_rule(rule_id: int, user_id: int, batch_uuid: str = None) -> bool:
    """Mark a single rule as deleted without removing it from the DB."""
    rule = Rule.query.get(rule_id)
    if not rule or rule.is_deleted:
        return False
    source = rule.source
    rule.is_deleted        = True
    rule.deleted_at        = datetime.datetime.now(tz=datetime.timezone.utc)
    rule.deleted_by_id     = user_id
    rule.delete_batch_uuid = batch_uuid
    db.session.commit()
    try:
        from app.features.rule.github_repo_core import apply_delta
        apply_delta(source, -1, rule=rule)
    except Exception:
        db.session.rollback()
    return True


def soft_delete_rule_list(rule_ids: list, user_id: int, batch_uuid: str = None) -> int:
    """Soft-delete a list of rules. Returns the count actually deleted."""
    if not rule_ids:
        return 0
    # Snapshot per-source counts of exactly what's about to be deleted
    # BEFORE the bulk UPDATE runs (same filter) — see
    # github_repo_core.apply_deltas_for_rule_ids.
    try:
        from app.features.rule.github_repo_core import apply_deltas_for_rule_ids
        apply_deltas_for_rule_ids(rule_ids, sign=-1, is_deleted=False)
    except Exception:
        db.session.rollback()

    now = datetime.datetime.now(tz=datetime.timezone.utc)
    updated = Rule.query.filter(
        Rule.id.in_(rule_ids),
        Rule.is_deleted == False,
    ).update(
        {"is_deleted": True, "deleted_at": now, "deleted_by_id": user_id, "delete_batch_uuid": batch_uuid},
        synchronize_session=False,
    )
    db.session.commit()
    return updated


def _normalize_url_branch_items(items) -> list[tuple[str, str | None]]:
    """Normalize a bulk-action selection into (url, branch) pairs — each
    item is either a plain url string (every branch of that repo) or a
    {'url':, 'branch':} dict (branch may be None/absent, same as a plain
    string). Used by soft_delete_all_by_url / export_rules_by_urls_as_zip
    so a repo split into per-branch rows (see get_optimized_github_data)
    can have just one branch targeted instead of always sweeping every
    branch of that url."""
    if isinstance(items, str):
        items = [items]
    pairs = []
    for it in items or []:
        if isinstance(it, dict):
            url = (it.get('url') or '').strip()
            branch = it.get('branch') or None
        else:
            url = (it or '').strip()
            branch = None
        if url:
            pairs.append((url, branch))
    return pairs


def soft_delete_all_by_url(urls: list, user_id: int) -> tuple[bool, str, int]:
    """Soft-delete all rules matching the given GitHub source selections, as
    one batch. Each selection is a url string (every branch) or a
    {'url':, 'branch':} dict (that exact branch only)."""
    try:
        pairs = _normalize_url_branch_items(urls)
        if not pairs:
            return False, "No URL provided", 0
        batch_uuid = str(uuid.uuid4())
        conditions = [
            and_(Rule.source == url, Rule.branch == branch) if branch else (Rule.source == url)
            for url, branch in pairs
        ]
        rule_ids = [r[0] for r in db.session.query(Rule.id).filter(
            or_(*conditions), Rule.is_deleted == False
        ).all()]
        count = soft_delete_rule_list(rule_ids, user_id, batch_uuid=batch_uuid)
        return True, f"{count} rules moved to trash", count
    except Exception as e:
        db.session.rollback()
        return False, str(e), 0


def restore_rule(rule_id: int):
    """Restore a single soft-deleted rule.

    Returns:
        True                          — restored OK
        False                         — not found / not deleted
        ("CONFLICT", active_rule)     — same content already exists in active rules
    """
    rule = Rule.query.get(rule_id)
    if not rule or not rule.is_deleted:
        return False
    # Check if an active rule with the same content already exists
    if rule.to_string:
        conflict = get_rule_by_content(rule.to_string)  # uses _active()
        if conflict and conflict.id != rule_id:
            return "CONFLICT", conflict
    rule.is_deleted        = False
    rule.deleted_at        = None
    rule.deleted_by_id     = None
    rule.delete_batch_uuid = None
    db.session.commit()
    try:
        from app.features.rule.github_repo_core import apply_delta
        apply_delta(rule.source, +1, rule=rule)
    except Exception:
        db.session.rollback()
    return True


def restore_rules_bulk(rule_ids: list) -> int:
    """Restore multiple soft-deleted rules. Returns count restored."""
    if not rule_ids:
        return 0
    try:
        from app.features.rule.github_repo_core import apply_deltas_for_rule_ids
        apply_deltas_for_rule_ids(rule_ids, sign=+1, is_deleted=True)
    except Exception:
        db.session.rollback()

    updated = Rule.query.filter(
        Rule.id.in_(rule_ids), Rule.is_deleted == True
    ).update(
        {"is_deleted": False, "deleted_at": None, "deleted_by_id": None, "delete_batch_uuid": None},
        synchronize_session=False,
    )
    db.session.commit()
    return updated


def restore_batch(batch_uuid: str) -> int:
    """Restore all rules sharing the same delete_batch_uuid."""
    if not batch_uuid:
        return 0
    try:
        from app.features.rule.github_repo_core import apply_deltas_for_rule_ids
        batch_rule_ids = [r[0] for r in db.session.query(Rule.id).filter(
            Rule.delete_batch_uuid == batch_uuid, Rule.is_deleted == True
        ).all()]
        apply_deltas_for_rule_ids(batch_rule_ids, sign=+1, is_deleted=True)
    except Exception:
        db.session.rollback()

    updated = Rule.query.filter(
        Rule.delete_batch_uuid == batch_uuid, Rule.is_deleted == True
    ).update(
        {"is_deleted": False, "deleted_at": None, "deleted_by_id": None, "delete_batch_uuid": None},
        synchronize_session=False,
    )
    db.session.commit()
    return updated


def get_deleted_rules(page: int = 1, search: str = None, source: str = None,
                      batch_uuid: str = None, fmt: str = None, per_page: int = 30,
                      deleted_from: str = None, deleted_to: str = None):
    """Paginated list of soft-deleted rules for the admin trash page."""
    query = Rule.query.filter(Rule.is_deleted == True)
    if search:
        pattern = f"%{search}%"
        query = query.filter(Rule.title.ilike(pattern) | Rule.author.ilike(pattern))
    if source:
        query = query.filter(Rule.source.ilike(f"%{source}%"))
    if batch_uuid:
        query = query.filter(Rule.delete_batch_uuid == batch_uuid)
    if fmt:
        query = query.filter(Rule.format == fmt)
    if deleted_from:
        try:
            dt = datetime.datetime.strptime(deleted_from, '%Y-%m-%d')
            query = query.filter(Rule.deleted_at >= dt)
        except ValueError:
            pass
    if deleted_to:
        try:
            dt = datetime.datetime.strptime(deleted_to, '%Y-%m-%d') + datetime.timedelta(days=1)
            query = query.filter(Rule.deleted_at < dt)
        except ValueError:
            pass
    query = query.order_by(Rule.deleted_at.desc())
    pagination = query.paginate(page=page, per_page=per_page, max_per_page=100)
    return pagination


def get_deleted_batches():
    """Return distinct batch UUIDs with counts and source info for the trash grouped view."""
    rows = (
        db.session.query(
            Rule.delete_batch_uuid,
            Rule.source,
            db.func.count(Rule.id).label('count'),
            db.func.min(Rule.deleted_at).label('deleted_at'),
        )
        .filter(Rule.is_deleted == True, Rule.delete_batch_uuid.isnot(None))
        .group_by(Rule.delete_batch_uuid, Rule.source)
        .order_by(db.func.min(Rule.deleted_at).desc())
        .all()
    )
    return [{"batch_uuid": r.delete_batch_uuid, "source": r.source,
             "count": r.count, "deleted_at": r.deleted_at.strftime('%Y-%m-%d %H:%M') if r.deleted_at else None}
            for r in rows]


def _wipe_rule_children(rule_ids: list) -> None:
    """Delete all FK-dependent rows for the given rule IDs before removing the rules.

    Uses the ORM query.delete(synchronize_session=False) pattern throughout so
    that SQLAlchemy correctly serializes the deletes within the open transaction
    without identity-map conflicts.

    No commit is issued here — the caller commits after deleting the rules.
    """
    if not rule_ids:
        return
    ids = list(rule_ids)

    # 1. Comment reactions reference both rule.id and comment.id — delete first
    RuleCommentReaction.query.filter(RuleCommentReaction.rule_id.in_(ids)).delete(synchronize_session=False)

    # 2. Comments have a self-referencing parent_comment_id FK.
    #    Null it out for the affected rows first to avoid FK cycles, then delete.
    Comment.query.filter(Comment.rule_id.in_(ids)).update({'parent_comment_id': None}, synchronize_session=False)
    Comment.query.filter(Comment.rule_id.in_(ids)).delete(synchronize_session=False)

    # 3. Tag associations — the table causing the FK violation
    RuleTagAssociation.query.filter(RuleTagAssociation.rule_id.in_(ids)).delete(synchronize_session=False)

    # 3b. ATT&CK technique associations — same shape as tag associations, same
    # missing ondelete=CASCADE on rule_id, same permanent-delete FK violation.
    RuleAttackAssociation.query.filter(RuleAttackAssociation.rule_id.in_(ids)).delete(synchronize_session=False)

    # 4. Bundle ↔ rule associations (no ondelete=CASCADE on this FK)
    BundleRuleAssociation.query.filter(BundleRuleAssociation.rule_id.in_(ids)).delete(synchronize_session=False)

    # 5. Favorites
    RuleFavoriteUser.query.filter(RuleFavoriteUser.rule_id.in_(ids)).delete(synchronize_session=False)

    # 6. Votes
    RuleVote.query.filter(RuleVote.rule_id.in_(ids)).delete(synchronize_session=False)

    # 7. Edit contributions reference both rule.id and proposal.id — delete before proposals
    RuleEditContribution.query.filter(RuleEditContribution.rule_id.in_(ids)).delete(synchronize_session=False)

    # 8. Edit comments only reference proposal.id — delete before proposals
    proposal_ids = [r for (r,) in
                    db.session.query(RuleEditProposal.id).filter(RuleEditProposal.rule_id.in_(ids)).all()]
    if proposal_ids:
        RuleEditComment.query.filter(RuleEditComment.proposal_id.in_(proposal_ids)).delete(synchronize_session=False)

    # 9. Edit proposals
    RuleEditProposal.query.filter(RuleEditProposal.rule_id.in_(ids)).delete(synchronize_session=False)

    # 9b. comment_v2 targets rules/proposals via object_type/object_id, not a
    #     real FK, so it can't cascade automatically — clean it up explicitly.
    purge_unified_comments('rule', ids)
    if proposal_ids:
        purge_unified_comments('proposal', proposal_ids)

    # 10. Reports
    RepportRule.query.filter(RepportRule.rule_id.in_(ids)).delete(synchronize_session=False)

    # 11. Ownership requests
    RequestOwnerRule.query.filter(RequestOwnerRule.rule_id.in_(ids)).delete(synchronize_session=False)

    # 12. Update history
    RuleUpdateHistory.query.filter(RuleUpdateHistory.rule_id.in_(ids)).delete(synchronize_session=False)

    # 13. Similarity pairs (has ondelete=CASCADE but be explicit)
    RuleSimilarity.query.filter(
        or_(RuleSimilarity.rule_id.in_(ids), RuleSimilarity.similar_rule_id.in_(ids))
    ).delete(synchronize_session=False)

    # 13b. Personal folder items (features/collection)
    from app.features.collection.collection_core import purge_objects
    purge_objects('rule', ids)

    # 14. Rule-to-rule relations (has ondelete=CASCADE but be explicit — same
    # reasoning as step 13)
    RuleRelation.query.filter(
        or_(RuleRelation.source_rule_id.in_(ids), RuleRelation.target_rule_id.in_(ids))
    ).delete(synchronize_session=False)

    db.session.flush()


def permanent_delete_rule(rule_id: int) -> bool:
    """Physically delete a soft-deleted rule (admin only — irreversible)."""
    rule = Rule.query.filter(Rule.id == rule_id, Rule.is_deleted == True).first()
    if not rule:
        return False
    _wipe_rule_children([rule_id])
    db.session.delete(rule)
    db.session.commit()
    return True


def permanent_delete_bulk(rule_ids: list) -> int:
    """Physically delete multiple soft-deleted rules."""
    if not rule_ids:
        return 0
    valid_ids = [r.id for r in Rule.query.filter(Rule.id.in_(rule_ids), Rule.is_deleted == True)
                 .with_entities(Rule.id).all()]
    if not valid_ids:
        return 0
    _wipe_rule_children(valid_ids)
    Rule.query.filter(Rule.id.in_(valid_ids), Rule.is_deleted == True).delete(synchronize_session=False)
    db.session.commit()
    return len(valid_ids)


def count_deleted_rules() -> int:
    return Rule.query.filter(Rule.is_deleted == True).count()


def _default_tag_names() -> list:
    """Tags automatically attached to every new rule — `auto_attach` of the
    tags.defaults setting (app/config/tags.defaults.json, editable in
    Admin → Configuration)."""
    from app.core.utils.app_settings import get_setting
    return get_setting('tags.defaults').get('auto_attach', [])


def _attach_default_tags(rule, user_id):
    """Silently attach default tags to a newly created rule if they exist in the DB."""
    existing_ids = {
        row.tag_id
        for row in RuleTagAssociation.query.filter_by(rule_id=rule.id).all()
    }
    for name in _default_tag_names():
        tag = Tag.query.filter(Tag.name.ilike(name)).first()
        if tag and tag.id not in existing_ids:
            db.session.add(RuleTagAssociation(
                uuid=str(uuid.uuid4()),
                rule_id=rule.id,
                tag_id=tag.id,
                user_id=user_id,
                added_at=datetime.datetime.now(tz=datetime.timezone.utc),
            ))
            existing_ids.add(tag.id)

_MARKING_KEYS = {"tlp": "tlp", "sharing": "tlp", "pap": "PAP"}
_MARKING_VALUE = re.compile(r"^\s*(?:(tlp|pap)\s*[:\-_ ]\s*)?([a-z]+(?:\+strict)?)\s*$", re.I)


def marking_tags_from_metadata(extra) -> dict:
    """{namespace: tag name} for the TLP / PAP the rule's metadata declares (tlp = "TLP:AMBER",
    sharing = "green", pap = "PAP:RED"…) — only names that are real tags of this instance."""
    out = {}
    for key, value in (extra or {}).items():
        namespace = _MARKING_KEYS.get(str(key).lower())
        if not namespace:
            continue
        for v in (value if isinstance(value, list) else [value]):
            m = _MARKING_VALUE.match(str(v))
            if not m:
                continue
            ns = "PAP" if (m.group(1) or "").lower() == "pap" else ("tlp" if m.group(1) else namespace)
            # a real tag of the TLP / PAP taxonomy only, never a custom tag with the same name
            tag = Tag.query.filter(Tag.name.ilike(f"{ns}:{m.group(2)}"), Tag.namespace.ilike(ns)).first()
            if tag and ns.lower() not in {k.lower() for k in out}:
                out[ns] = tag
    return out


def sync_marking_tags(rule, extra=None) -> bool:
    """The TLP / PAP written in the rule's metadata replaces the rule's tag of that namespace
    (the default tlp:clear / PAP:CLEAR, or an older marking): a rule declaring tlp = "AMBER" is
    tagged tlp:amber, never tlp:clear. Nothing changes when the metadata declares none.
    True when a tag changed."""
    wanted = marking_tags_from_metadata(rule.extra_metadata if extra is None else extra)
    if not wanted or not rule.id:
        return False
    changed = False
    with db.session.no_autoflush:
        current = (db.session.query(RuleTagAssociation, Tag)
                   .join(Tag, Tag.id == RuleTagAssociation.tag_id)
                   .filter(RuleTagAssociation.rule_id == rule.id).all())
        for ns, tag in wanted.items():
            same_ns = [(a, t) for a, t in current if t.name.lower().startswith(ns.lower() + ":")]
            if any(t.id == tag.id for _, t in same_ns):
                stale = [a for a, t in same_ns if t.id != tag.id]
            else:
                stale = [a for a, _ in same_ns]
                db.session.add(RuleTagAssociation(
                    uuid=str(uuid.uuid4()), rule_id=rule.id, tag_id=tag.id, user_id=rule.user_id,
                    added_at=datetime.datetime.now(tz=datetime.timezone.utc)))
                changed = True
            for a in stale:
                db.session.delete(a)
                changed = True
    return changed


@event.listens_for(Session, "before_flush")
def _rule_marking_tags_on_edit(session, flush_context, instances):
    """A rule whose text (so its metadata) changed: its TLP / PAP tags follow what the text declares."""
    for obj in list(session.dirty):
        if isinstance(obj, Rule) and obj.id and inspect(obj).attrs.extra_metadata.history.has_changes():
            try:
                sync_marking_tags(obj)
            except Exception:
                current_app.logger.exception("TLP / PAP tags of rule %s not synced", obj.id)


# CRUD

def _find_in_trash_by_content(content: str):
    """Return a soft-deleted rule with identical content, or None."""
    if not content:
        return None
    content_hash = compute_rule_content_hash(content)
    return Rule.query.filter(
        Rule.is_deleted == True,
        Rule.content_hash == content_hash
    ).first()

# ref A4/A6/A7: a duplicate Suricata SID, YARA rule name, or Wazuh rule ID
# across independently authored rules can crash an aggregating engine at
# load time or cause a silent overwrite, depending on the engine — reject
# the submission at the source rather than let the corpus accumulate them.
_CORPUS_IDENTIFIER_LABEL = {
    'suricata': 'Suricata SID',
    'sagan': 'Sagan SID',
    'yara': 'YARA rule name',
    'wazuh': 'Wazuh rule ID',
}

# Every format's parse_metadata() falls back to a placeholder string like
# "Unknown" for original_uuid when the source rule has no native id/uuid
# field (most formats besides Sigma/ATR) — these are NOT real external
# identifiers, so add_rule_core()'s uuid-duplicate check must not treat two
# unrelated uuid-less rules as duplicates of each other just because they
# share the same placeholder.
EMPTY_UUID_VALUES = {"none", "null", "unknown", "n/a", "na", ""}

# Formats whose parse_metadata() sets original_uuid to a real, stable
# per-rule identifier — needed for relation resolution (KunaiRule's
# rule(name) cross-references) and repo re-sync matching — but one that is
# only meaningful within its own ruleset, not guaranteed unique across
# every different author/repo ever imported into this instance (Kunai's
# dotted rule `name`, e.g. "kill.critical.service", is a community
# convention of uniqueness *within one ruleset*, not a global id).
# add_rule_core()'s uuid-duplicate check below is otherwise instance-wide
# and format-agnostic — for these formats it's skipped entirely so two
# same-named-but-different-content rules from unrelated sources are
# compared on content instead (see get_rule_by_content below), rather than
# the second one being wrongly rejected before its content is ever looked at.
_LOCALLY_SCOPED_ORIGINAL_UUID_FORMATS = {"kunai"}


def _extract_corpus_identifier(rule_format: str, content: str) -> Optional[str]:
    """Extract the identifier that must be unique within its format's corpus."""
    fmt = (rule_format or '').lower()
    content = content or ''
    if fmt in ('suricata', 'sagan'):
        m = re.search(r'\bsid\s*:\s*(\d+)', content, re.IGNORECASE)
        return m.group(1) if m else None
    if fmt == 'yara':
        m = re.search(r'\brule\s+(\w+)', content)
        return m.group(1) if m else None
    if fmt == 'wazuh':
        m = re.search(r'<rule\b[^>]*\bid\s*=\s*"([^"]+)"', content)
        return m.group(1) if m else None
    return None


def check_identifier_uniqueness(rule_format: str, content: str, exclude_rule_id: int = None) -> tuple[bool, str]:
    """
    Reject a submission whose format-specific identifier (Suricata SID,
    YARA rule name, Wazuh rule ID) collides with an existing, non-deleted
    rule of the same format.

    Formats with no corpus-identifier check defined, or a rule whose
    identifier can't be extracted, pass through unchecked — this only
    guards the case the identifier is actually present and comparable.

    Returns (True, "") if unique or not applicable, (False, error_message)
    on collision.
    """
    fmt = (rule_format or '').lower()
    if fmt not in _CORPUS_IDENTIFIER_LABEL:
        return True, ""

    identifier = _extract_corpus_identifier(fmt, content)
    if not identifier:
        return True, ""

    # corpus_identifier is denormalized onto the row (kept in sync by the
    # `set` events on Rule.to_string/Rule.format in db.py) specifically so
    # this can be an indexed lookup — this used to re-parse every existing
    # rule of the same format on every single submission, which turned a
    # large bulk import into an O(N^2) crawl as the corpus grew.
    candidates = _active().filter(Rule.format == fmt, Rule.corpus_identifier == identifier)
    if exclude_rule_id:
        candidates = candidates.filter(Rule.id != exclude_rule_id)

    existing = candidates.first()
    if existing is not None:
        return False, (
            f"{_CORPUS_IDENTIFIER_LABEL[fmt]} '{identifier}' is already used by rule "
            f"'{existing.title}' (id={existing.id})."
        )

    return True, ""


# ref A1 / A2 (corpus part): shared engine for named resources that multiple
# independently-authored rules can reference by name — Suricata dataset
# filenames (ref A1, wired in below) and flowbit/xbit/hostbit names (ref A2
# corpus part, Step 8) both fit this shape.
#
# Data model: a resource is identified by its name alone, scoped to a rule
# format. Each rule referencing it is either a 'read' (looks up existing
# data, e.g. dataset 'load' / flowbit 'isset') or a 'write' (creates or
# replaces it, e.g. dataset 'save'/'state' / flowbit 'set'). This function
# does not persist an index — it re-scans _active() rules of the given
# format on every call, extracting each one's entries with the same
# `extractor(content) -> list[(name, mode)]` used for the submitted rule.
# That keeps it always in sync with live content, at the cost of a
# full-format scan per submission; acceptable at this corpus's current
# scale — a real index table would be the next step if that stops holding.
#
# A new 'write' colliding with any existing entry (read or write) on the
# same name is rejected — writing can wipe or replace data another source
# depends on either way. A new 'read' colliding with an existing entry
# (read or write) is only a warning — reading doesn't destroy anything, but
# cross-source overlap on the same name is still worth surfacing.
def corpus_resource_collision_risk(rule_format: str, new_entries: list, extractor, exclude_rule_id: int = None) -> dict:
    """
    Returns {'rejected': bool, 'reasons_reject': list[str], 'reasons_warn': list[str]}.
    """
    if not new_entries:
        return {'rejected': False, 'reasons_reject': [], 'reasons_warn': []}

    candidates = _active().filter(Rule.format == (rule_format or '').lower())
    if exclude_rule_id:
        candidates = candidates.filter(Rule.id != exclude_rule_id)

    # Grouped by (name -> other_rule.id -> {'rule': other, 'modes': set()}) so
    # a rule that both sets and later checks the same resource in one
    # submission (e.g. a two-stage flowbit rule) produces one reason per
    # colliding rule, not one per mode it happens to use internally.
    existing_by_name: dict = {}
    for existing in candidates:
        for name, mode in extractor(existing.to_string or ''):
            by_rule = existing_by_name.setdefault(name, {})
            by_rule.setdefault(existing.id, {'rule': existing, 'modes': set()})['modes'].add(mode)

    reasons_reject, reasons_warn = [], []
    for name, mode in new_entries:
        for other_id, info in existing_by_name.get(name, {}).items():
            other, other_modes = info['rule'], info['modes']
            if mode == 'write':
                reasons_reject.append(
                    f"Writes to '{name}', which rule '{other.title}' (id={other.id}) already "
                    f"{'writes to' if 'write' in other_modes else 'reads from'} — this can wipe or "
                    "replace that source's data."
                )
            elif 'write' in other_modes:
                reasons_warn.append(
                    f"Reads '{name}', which rule '{other.title}' (id={other.id}) writes to — this "
                    "rule's lookups depend on another source's data."
                )
            else:
                reasons_warn.append(
                    f"Reads '{name}', the same resource rule '{other.title}' (id={other.id}) also "
                    "reads — if the overlap is coincidental rather than intentional sharing, verify "
                    "both rules mean the same thing by it."
                )

    seen_reject, seen_warn = set(), set()
    reasons_reject = [r for r in reasons_reject if not (r in seen_reject or seen_reject.add(r))]
    reasons_warn = [r for r in reasons_warn if not (r in seen_warn or seen_warn.add(r))]

    return {'rejected': bool(reasons_reject), 'reasons_reject': reasons_reject, 'reasons_warn': reasons_warn}


def check_dataset_collision_risk(rule_format: str, content: str, exclude_rule_id: int = None) -> dict:
    """
    ref A1: corpus-wide Suricata dataset filename collision check. Only
    applies to the 'suricata' format — other formats pass through
    unaffected. See corpus_resource_collision_risk() above for the shared
    comparison engine.
    """
    if (rule_format or '').lower() != 'suricata':
        return {'rejected': False, 'reasons_reject': [], 'reasons_warn': []}

    from app.features.rule.rule_format.available_format.suricata_format import extract_dataset_entries
    new_entries = extract_dataset_entries(content)
    return corpus_resource_collision_risk('suricata', new_entries, extract_dataset_entries,
                                           exclude_rule_id=exclude_rule_id)


def check_bit_collision_risk(rule_format: str, content: str, exclude_rule_id: int = None) -> dict:
    """
    ref A2 (corpus part): corpus-wide Suricata flowbit/xbit/hostbit
    collision check, reusing corpus_resource_collision_risk() (ref A1).
    Only applies to the 'suricata' format — other formats pass through
    unaffected.
    """
    if (rule_format or '').lower() != 'suricata':
        return {'rejected': False, 'reasons_reject': [], 'reasons_warn': []}

    from app.features.rule.rule_format.available_format.suricata_format import extract_bit_entries
    new_entries = extract_bit_entries(content)
    return corpus_resource_collision_risk('suricata', new_entries, extract_bit_entries,
                                           exclude_rule_id=exclude_rule_id)


# Create
def _existing_tag_ids(raw) -> list:
    """Ids of tags that exist, from untrusted form/API input: a list (or JSON
    list) of {"id": …} objects or bare ids. Anything else is ignored — a
    non-numeric id, or the id of a tag that doesn't exist (which PostgreSQL
    would refuse on the foreign key)."""
    from app.core.utils.utils import as_db_id
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return []
    if not isinstance(raw, list):
        return []
    wanted = []
    for item in raw:
        tag_id = as_db_id(item.get('id') if isinstance(item, dict) else item)
        if tag_id and tag_id not in wanted:
            wanted.append(tag_id)
    if not wanted:
        return []
    existing = {row.id for row in Tag.query.filter(Tag.id.in_(wanted)).with_entities(Tag.id)}
    return [i for i in wanted if i in existing]


def _parse_vulnerabilities(value) -> list:
    """Vulnerability ids from a form/API value: a list, a JSON list (the
    vulnerability picker's hidden field), or the plain "CVE" text field
    ("CVE-2024-1, CVE-2024-2" — comma / semicolon / space separated)."""
    if isinstance(value, list):
        return value
    if not isinstance(value, str) or value.strip() in ('', 'None', 'null', '[]'):
        return []
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, list) else []
    except (json.JSONDecodeError, TypeError):
        return [v for v in re.split(r'[\s,;]+', value.strip()) if v]


def add_rule_core(form_dict, user, record_activity: bool = True) -> tuple[bool, str] | tuple[Rule, str]:
    """
    Add a rule safely with error handling.

    Rules handling logic:
    - If an active rule already has the same uuid/original_uuid as form_dict's
      original_uuid → reject as a duplicate (identifies a specific external
      rule that's already been imported), regardless of content.
    - Else if an active rule already has identical to_string content →
      reject as a duplicate, regardless of title/uuid.
    - Otherwise → insert as a new rule.

    record_activity=False skips the site-wide "rule.create" activity-log entry
    (the rule's own version history is still recorded either way) — set by
    bulk callers (GitHub/zip import, connector pull) that create many rules
    in one go and instead log a single aggregate entry for the whole batch.
    """
    try:
        title = form_dict["title"].strip()
        new_to_string = form_dict.get("to_string", "").strip()
        new_original_uuid = str(form_dict.get("original_uuid") or "").strip()  # Normalize to string

        # A provided uuid/original_uuid identifies a specific external rule —
        # if it's already been imported, that's a stronger duplicate signal
        # than content and is checked first. Centralized here (rather than
        # left to individual callers) so the REST API, GitHub import, and
        # connector sync all get the same protection as the web JSON-paste form.
        # Placeholder values (a format's fallback for "this rule has no
        # native uuid") are excluded — otherwise every uuid-less rule ever
        # imported, across every format and source, would collide with the
        # first one and never import again.
        if (new_original_uuid and new_original_uuid.lower() not in EMPTY_UUID_VALUES
                and (form_dict.get("format") or "").lower() not in _LOCALLY_SCOPED_ORIGINAL_UUID_FORMATS):
            existing_by_uuid = _active().filter(
                or_(Rule.uuid == new_original_uuid, Rule.original_uuid == new_original_uuid)
            ).first()
            if existing_by_uuid is not None:
                return False, f"UUID_DUPLICATE:{existing_by_uuid.uuid}:{existing_by_uuid.id}:{existing_by_uuid.title}"

        existing_rule = get_rule_by_content(new_to_string)
        if existing_rule is not None:
            return False, f"DUPLICATE:{existing_rule.uuid}:{existing_rule.id}:{existing_rule.title}"

        # Check if the same content exists in the trash — offer restore instead
        trashed_rule = _find_in_trash_by_content(new_to_string)
        if trashed_rule is not None:
            return False, f"TRASH_CONFLICT:{trashed_rule.uuid}:{trashed_rule.id}:{trashed_rule.title}"

        # A fork's copy of a rule (bundle_fork_core.fork_rule_copy) keeps the original's identifier on purpose
        if not form_dict.get("_fork_copy_of"):
            unique_ok, unique_error = check_identifier_uniqueness(form_dict.get("format"), new_to_string)
            if not unique_ok:
                return False, unique_error

        dataset_risk = check_dataset_collision_risk(form_dict.get("format"), new_to_string)
        if dataset_risk['rejected']:
            return False, "; ".join(dataset_risk['reasons_reject'])

        bit_risk = check_bit_collision_risk(form_dict.get("format"), new_to_string)
        if bit_risk['rejected']:
            return False, "; ".join(bit_risk['reasons_reject'])

        # The owner: the user given (every caller passes the acting user, except a GitHub update's
        # new rules given to someone else: resolve_new_rule_owner), else whoever is logged in
        if user is not None:
            user_id = user.id
        elif current_user and current_user.is_authenticated:
            user_id = current_user.id
        else:
            user_id = None

        # Resolve vulnerabilities to a clean Python list, handling all input forms:
        # - Python list (from format parsers)
        # - JSON string like '["CVE-2024-1234"]' (from Vue hidden input or detect_cve)
        # - "None" / None / "" (empty)
        vuln_list = (
            _parse_vulnerabilities(form_dict.get("vulnerabilities"))
            or _parse_vulnerabilities(form_dict.get("cve_id"))
        )
        # strip empty/whitespace-only entries
        vuln_list = [v for v in vuln_list if isinstance(v, str) and v.strip()]

        # Create the new rule

        new_rule = Rule(
            format=form_dict["format"],
            title=title,
            license=form_dict.get("license", "unknown"),
            description=form_dict.get("description", ""),
            uuid=str(uuid.uuid4()),
            original_uuid=new_original_uuid,
            source=form_dict.get("source"),
            author=form_dict.get("author"),
            version=form_dict.get("version", "1.0"),
            user_id=user_id,
            creation_date=datetime.datetime.now(tz=datetime.timezone.utc),
            last_modif=datetime.datetime.now(tz=datetime.timezone.utc),
            vote_up=0,
            vote_down=0,
            to_string=new_to_string,
            cve_id=json.dumps(vuln_list),
            github_path=form_dict.get("github_path") or None,
            branch=form_dict.get("branch") or None
        )
        if form_dict.get("references"):
            from app.features.rule.rule_metadata_core import set_manual_references
            set_manual_references(new_rule, form_dict.get("references"))
        from app.features.rule.rule_metadata_core import apply_hand_fields
        apply_hand_fields(new_rule, form_dict)

        db.session.add(new_rule)
        db.session.flush()
        

        for tag_id in _existing_tag_ids(form_dict.get("tags")):
            db.session.add(RuleTagAssociation(
                uuid=str(uuid.uuid4()),
                rule_id=new_rule.id,
                tag_id=tag_id,
                user_id=user.id if user else None,
                added_at=datetime.datetime.now(tz=datetime.timezone.utc)
            ))

        _attach_default_tags(new_rule, user_id)
        db.session.flush()
        sync_marking_tags(new_rule)          # tlp = "AMBER" in the rule: tlp:amber, not the default tlp:clear

        # The author's own tags written in the rule (YARA `rule X : a b`,
        # Sigma `tags:`…) as "Imported" tags — GitHub #70. In a savepoint:
        # a problem there must never cost the rule itself.
        try:
            from app.features.tags.imported_tags_core import attach_imported_tags
            with db.session.begin_nested():
                attach_imported_tags(new_rule, user_id)
        except Exception:
            pass

        db.session.commit()

        try:
            from app.features.rule.github_repo_core import apply_delta
            apply_delta(new_rule.source, +1, rule=new_rule)
        except Exception:
            # GithubRepo is a cache — never let a sync failure block rule
            # creation, but DO roll back: an uncaught IntegrityError here
            # leaves the session unusable for the rest of the request
            # (e.g. the notify_followers_new_rule call right after this).
            db.session.rollback()

        # Record the creation itself as v1 of the version history + a visible
        # "Rule created" timeline entry — centralized here (not left to each
        # caller) so every creation path (manual form, private API, auto-parse
        # import) gets consistent tracking.
        try:
            if record_activity:
                from app.core.utils.activity_log import log_activity
                log_activity("rule.create", f"Created rule '{new_rule.title}' [{new_rule.format}]",
                             target_type="rule", target_id=new_rule.id, target_uuid=new_rule.uuid)
            create_rule_history({
                "id": new_rule.id,
                "title": new_rule.title,
                "success": True,
                "message": "Rule created",
                "new_content": new_rule.to_string,
                "old_content": None,
                # NOT a manual content submission — was_last_history_manuel()
                # gates GitHub auto-sync updates on this flag, and creation
                # shouldn't permanently block future syncs for the rule.
                "manual_submit": False,
                "new_snapshot": rule_metadata_snapshot(new_rule),
                "change_type": "created",
            })
        except Exception:
            pass

        # Notify followers of the rule author
        if user_id:
            try:
                from app.features.notification.notification_core import notify_followers_new_rule
                notify_followers_new_rule(new_rule, user_id)
            except Exception:
                pass

        # Auto-extract ATT&CK technique associations from rule content
        try:
            from app.features.attack.attack_core import auto_parse_rule
            auto_parse_rule(new_rule.id, user_id)
        except Exception:
            pass

        # YARA: record which rule(s) this one needs to compile (and what those
        # need in turn) as auto "yara_condition_ref" links — Linked Rules page.
        try:
            from app.features.rule.rule_format.available_format.yara_format import sync_yara_dependency_relations
            sync_yara_dependency_relations(new_rule)
        except Exception:
            db.session.rollback()

        # Quality score — computed last so it sees the tags/ATT&CK associations
        # attached just above, not a stale pre-attach snapshot.
        try:
            from app.features.rule.rule_quality.quality_score_core import recompute_rule_quality_score
            recompute_rule_quality_score(new_rule)
        except Exception:
            pass

        all_warnings = dataset_risk['reasons_warn'] + bit_risk['reasons_warn']
        message = "rule created"
        if all_warnings:
            message += " (warning: " + "; ".join(all_warnings) + ")"

        return new_rule, message

    except Exception as e:
        return False, e

def get_rule_by_uuid(uuid, include_deleted=False):
    q = Rule.query if include_deleted else _active()
    return q.filter(Rule.uuid == uuid).first()

def get_rule_by_content(content):
    if not content:
        return None

    content_hash = compute_rule_content_hash(content)
    return _active().filter(Rule.content_hash == content_hash).first()

def rule_exists(Metadata: dict) -> tuple[bool, int]:
    """
    Check if a rule already exists.
    - If a valid original_uuid is provided: check by original_uuid.
    - If not: check by content.
    """
    original_uuid = str(Metadata.get("original_uuid") or "").strip()

    if original_uuid.lower() not in EMPTY_UUID_VALUES:
        existing_rule = Rule.query.filter_by(original_uuid=original_uuid).first()
        if existing_rule:
            return True, existing_rule.id
        return False, None

    to_string = Metadata.get("to_string", "").strip()
    if not to_string:
        return False, None

    existing_rule = get_rule_by_content(to_string)
    if existing_rule:
        return True, existing_rule.id

    return False, None

# Delete

def delete_rule_core(id, user_id=None, batch_uuid=None) -> bool:
    """Soft-delete a rule (moves it to the trash)."""
    return soft_delete_rule(id, user_id or 0, batch_uuid=batch_uuid)

# Update

def edit_rule_core(form_dict, id) -> tuple[bool, Rule]:
    """Edit the rule in the DB with proper Tag synchronization"""
    rule = get_rule(id)
    if not rule:
        return False, None

    # Captured before being overwritten below — source/format/license/cve_id
    # are all plain editable form fields, and GithubRepo's per-repo
    # aggregates need the before/after of each to stay accurate. See
    # github_repo_core.sync_rule_edit.
    old_source = rule.source
    old_snapshot = {'format': rule.format, 'license': rule.license, 'cve_id': rule.cve_id, 'branch': rule.branch}

    rule.format = form_dict["format"]
    rule.title = form_dict["title"]
    rule.license = form_dict["license"]
    rule.description = form_dict["description"]
    rule.source = form_dict["source"]
    rule.version = form_dict["version"]
    rule.to_string = form_dict["to_string"]
    rule.author = form_dict["author"]
    rule.original_uuid = form_dict["original_uuid"]
    vuln_edit = (
        _parse_vulnerabilities(form_dict.get("vulnerabilities"))
        or _parse_vulnerabilities(form_dict.get("cve_id"))
    )
    vuln_edit = [v for v in vuln_edit if isinstance(v, str) and v.strip()]
    rule.cve_id = json.dumps(vuln_edit)
    rule.last_modif = datetime.datetime.now(tz=datetime.timezone.utc)
    if "references" in form_dict:
        from app.features.rule.rule_metadata_core import set_manual_references
        set_manual_references(rule, form_dict.get("references"))
    from app.features.rule.rule_metadata_core import apply_hand_fields
    apply_hand_fields(rule, form_dict)


    if "tags" in form_dict:
        try:
            new_tag_ids = set(_existing_tag_ids(form_dict.get("tags")))

            current_associations = RuleTagAssociation.query.filter_by(rule_id=rule.id).all()
            current_tag_ids = {assoc.tag_id for assoc in current_associations}

            for assoc in current_associations:
                if assoc.tag_id not in new_tag_ids:
                    db.session.delete(assoc)

            for tag_id in new_tag_ids:
                if tag_id not in current_tag_ids:
                    new_assoc = RuleTagAssociation(
                        uuid=str(uuid.uuid4()),
                        rule_id=rule.id,
                        tag_id=tag_id,
                        user_id=current_user.id,
                        added_at=datetime.datetime.now(tz=datetime.timezone.utc)
                    )
                    db.session.add(new_assoc)
                    
        except Exception as e:
            pass

    if "related_rules" in form_dict:
        try:
            from app.features.rule_relation.rule_relation_core import sync_manual_relations
            sync_manual_relations(rule.id, form_dict.get("related_rules"), user_id=current_user.id)
        except Exception:
            pass

    db.session.commit()

    try:
        from app.features.rule.github_repo_core import sync_rule_edit
        new_snapshot = {'format': rule.format, 'license': rule.license, 'cve_id': rule.cve_id, 'branch': rule.branch}
        sync_rule_edit(old_source, rule.source, old_snapshot, new_snapshot)
    except Exception:
        db.session.rollback()

    # YARA: record which rule(s) this one needs to compile (and what those
    # need in turn) as auto "yara_condition_ref" links — Linked Rules page.
    try:
        from app.features.rule.rule_format.available_format.yara_format import sync_yara_dependency_relations
        sync_yara_dependency_relations(rule)
    except Exception:
        db.session.rollback()

    try:
        from app.features.rule.rule_quality.quality_score_core import recompute_rule_quality_score
        recompute_rule_quality_score(rule)
    except Exception:
        pass

    return True, rule


def apply_restricted_metadata_edit(rule_id, user_id, tags_input, vulnerabilities_input, related_rules_input=None) -> Rule:
    """Update ONLY a rule's tags + CVE/vulnerability list — the counterpart
    to edit_rule_core's full-field update, used by the rule.tag_any-scoped
    branch of edit_rule() so a non-owner Tag Manager visiting that page can
    never touch title/content/format/etc no matter what a crafted POST body
    contains, since this never reads or writes any other field.
    """
    rule = get_rule(rule_id)
    if not rule:
        return None

    try:
        tags_data_list = json.loads(tags_input) if isinstance(tags_input, str) else (tags_input or [])
    except (json.JSONDecodeError, TypeError):
        tags_data_list = []

    new_tag_ids = set()
    for t in tags_data_list:
        if isinstance(t, dict) and t.get('id'):
            new_tag_ids.add(int(t.get('id')))
        elif isinstance(t, (int, str)):
            new_tag_ids.add(int(t))

    current_associations = RuleTagAssociation.query.filter_by(rule_id=rule.id).all()
    current_tag_ids = {assoc.tag_id for assoc in current_associations}

    for assoc in current_associations:
        if assoc.tag_id not in new_tag_ids:
            db.session.delete(assoc)
    for tag_id in new_tag_ids:
        if tag_id not in current_tag_ids:
            db.session.add(RuleTagAssociation(
                uuid=str(uuid.uuid4()),
                rule_id=rule.id,
                tag_id=tag_id,
                user_id=user_id,
                added_at=datetime.datetime.now(tz=datetime.timezone.utc),
            ))

    try:
        vuln_edit = json.loads(vulnerabilities_input) if isinstance(vulnerabilities_input, str) else (vulnerabilities_input or [])
        if not isinstance(vuln_edit, list):
            vuln_edit = []
    except (json.JSONDecodeError, TypeError):
        vuln_edit = []
    vuln_edit = [v for v in vuln_edit if isinstance(v, str) and v.strip()]
    rule.cve_id = json.dumps(vuln_edit)
    rule.last_modif = datetime.datetime.now(tz=datetime.timezone.utc)

    db.session.commit()

    if related_rules_input is not None:
        try:
            from app.features.rule_relation.rule_relation_core import sync_manual_relations
            sync_manual_relations(rule.id, related_rules_input, user_id=user_id)
        except Exception:
            pass

    try:
        from app.features.rule.rule_quality.quality_score_core import recompute_rule_quality_score
        recompute_rule_quality_score(rule)
    except Exception:
        pass

    return rule


# Read

def get_count_rules_by_user_id(user_id) -> int:
    """Get the count of active (non soft-deleted) rules for a specific user"""
    return _active().filter(Rule.user_id == user_id).count()



    

def get_rule_history_count(rule_id) -> int:
    """Get the count of reports for a specific rule"""
    return  RuleUpdateHistory.query.filter(
        RuleUpdateHistory.rule_id == rule_id,
        RuleUpdateHistory.message == "accepted"
    ).count()

from urllib.parse import urlparse

def is_valid_github_url(url: str) -> bool:
    """
    Check if a URL is a git repository URL (GitHub, GitLab, Gitea, any known
    git host) — name kept for callers.
    """
    from app.features.rule.rule_format.utils_format.git_provider import is_git_repo_url
    return is_git_repo_url(url)

def get_sources_from_ids(rule_ids: List[int]) -> List[str]:
    """
    Given a list of rule IDs, retrieve the 'source' for each rule from the DB,
    but only if the source is a git repository URL and not already added.
    Returns a deduplicated list of sources.
    """
    if not rule_ids:
        return []

    rules = Rule.query.filter(Rule.id.in_(rule_ids)).all()

    sources = []
    seen_sources = set()

    for rule in rules:
        src = rule.source
        if src and src not in seen_sources and is_valid_github_url(src):
            sources.append(src)
            seen_sources.add(src)

    return sources

def get_rules() -> Rule:
    """Get all the rules"""
    return Rule.query.all()
def get_rules_page(page) -> Rule:
    """Return all active rules by page"""
    return _active().paginate(page=page, per_page=20, max_per_page=20)

def get_rules_of_user_with_id(user_id) -> Rule:
    """Get all the rule made by the user (with id)"""
    return Rule.query.filter(Rule.user_id == user_id).all()

def get_rules_of_user_with_id_page(user_id, page, search, sort_by, rule_type) -> Rule:
    """Get all the page rule made by the user (with id) — active rules only"""
    query = _active().filter(Rule.user_id == user_id)

    if search:
        search_lower = f"%{search.lower()}%"
        query = query.filter(
            or_(
                Rule.title.ilike(search_lower),
                Rule.description.ilike(search_lower),
                Rule.format.ilike(search_lower),
                Rule.author.ilike(search_lower),
                Rule.to_string.ilike(search_lower)
            )
        )

    if rule_type:
        query = query.filter(Rule.format.ilike(rule_type))  # use ilike for case-insensitive match

    # Sorting
    if sort_by == "newest":
        query = query.order_by(Rule.creation_date.desc())
    elif sort_by == "oldest":
        query = query.order_by(Rule.creation_date.asc())
    elif sort_by == "most_likes":
        query = query.order_by(Rule.vote_up.desc())
    elif sort_by == "least_likes":
        query = query.order_by(Rule.vote_down.desc())
    else:
        query = query.order_by(Rule.creation_date.desc())

    return query.paginate(page=page, per_page=20, max_per_page=20)

def get_rule(id, include_deleted=False) -> Rule:
    """Return the rule from id"""
    if include_deleted:
        return Rule.query.get(id)
    return _active().filter(Rule.id == id).first()

def get_rule_type_count(user_id):
    """Return JSON of the different rule types and total"""
    rules = _active().filter_by(user_id=user_id).all()
    if not rules:
        return jsonify({
            "total": 0,
            "types": {}
        })

    format_counts = {}
    total = 0

    for rule in rules:
        if rule.format:
            fmt = rule.format.strip().upper()
            total += 1
            if fmt in format_counts:
                format_counts[fmt] += 1
            else:
                format_counts[fmt] = 1

    return jsonify({
        "total": total,
        "types": format_counts
    })

def get_all_editor_from_rules_list(rules):
    """
    Get a list of unique editors (user_id) from a list of rules.
    
    :param rules: A list of Rule objects.
    :return: A list of unique authors.
    """
    return list({rule.user_id for rule in rules if rule.user_id})

def get_rules_by_title(title) -> str:
    """Return the rule from the title"""
    return Rule.query.filter_by(title=title).all()

def get_rule_by_title(title) -> Rule | None:
    """Return the rule from the title"""
    return Rule.query.filter_by(title=title).first()

def _normalize_github_url(url: str) -> str:
    """Strip trailing slash and .git suffix for consistent URL comparison."""
    if not url:
        return url
    url = url.rstrip('/')
    if url.endswith('.git'):
        url = url[:-4]
    return url.rstrip('/')


def get_rule_from_a_github(title, filepath_in_the_repo, repo_source, original_uuid, content=None) -> tuple[Rule | None, str]:
    clean_uuid = str(original_uuid).strip().lower()
    forbidden = ["none", "null", "unknown", "n/a", "undefined", ""]

    if original_uuid and clean_uuid not in forbidden:
        rule = _active().filter_by(original_uuid=original_uuid).first()
        if rule:
            return rule, "Rule found in Rulezet with this original_uuid"

    # Content match is the strongest signal available — a rule renamed or
    # moved to a different path/file upstream still has byte-identical
    # content. Checking this before the title/path heuristics below is what
    # keeps "new rule found" from flagging something add_rule_core() would
    # immediately reject as "already exists (content matches)".
    if content:
        rule = get_rule_by_content(content)
        if rule:
            return rule, "Rule found in Rulezet with matching content"

    # Build a set of equivalent URLs to handle .git suffix mismatches
    norm_source = _normalize_github_url(repo_source)
    source_variants = list({repo_source, norm_source}) if norm_source != repo_source else [repo_source]

    # check by github_path first — most reliable for NSE/formats without uuid.
    # The title must match too: one file often holds many rules (a .yar with 70
    # rules), and matching on the path alone tied every rule of that file to the
    # first Rulezet rule from it, each one then read as an "update" of that rule.
    if filepath_in_the_repo:
        # normalize: use only the filename as fallback
        normalized = os.path.basename(filepath_in_the_repo)
        rule = _active().filter(
            Rule.source.in_(source_variants), Rule.title == title
        ).filter(
            db.or_(
                Rule.github_path == filepath_in_the_repo,
                Rule.github_path == normalized,
                Rule.github_path.like(f"%{normalized}")
            )
        ).first()
        if rule:
            return rule, "Rule found in Rulezet with this github_path"

    # check by title + source
    query = _active().filter(Rule.title == title, Rule.source.in_(source_variants))
    count_title = query.count()

    if count_title == 0:
        return None, "[new rule]"
    if count_title == 1:
        rule = query.first()
        # Compare normalized paths to avoid absolute-vs-relative mismatches
        stored_basename = os.path.basename(rule.github_path) if rule.github_path else None
        repo_basename = os.path.basename(filepath_in_the_repo) if filepath_in_the_repo else None
        if rule.github_path and filepath_in_the_repo:
            if rule.github_path != filepath_in_the_repo and stored_basename != repo_basename:
                return None, "[new rule]"
        return rule, "Rule found in Rulezet with this title"

    query_path = query.filter(
        db.or_(
            Rule.github_path == filepath_in_the_repo,
            Rule.github_path.like(f"%{os.path.basename(filepath_in_the_repo)}") if filepath_in_the_repo else False
        )
    )
    count_path = query_path.count()

    if count_path == 1:
        return query_path.first(), "Rule found in Rulezet with this title and this github_path"
    if count_path > 1:
        return None, "Impossible to find the real rule — multiple rules found"

    return None, "[new rule]"


def get_rule_by_source(source_) -> str:
    """Return all active (non-deleted) rules from the source."""
    return _active().filter(Rule.source == source_).all()

def get_related_rules_meta(rule):
    """Check whether other active rules share this rule's source, falling back to
    its author when the source doesn't match anything else.
    Returns (matched_field, matched_value, total_count) — matched_field is 'source',
    'author' or None. Uses the same substring (ILIKE) matching as filter_rules()/
    get_rules_data_table() so total_count matches what /rule/data_table will
    paginate over when the detail page points its <rule-list> widget at it."""
    base = _active().filter(Rule.id != rule.id)
    if rule.source:
        total = base.filter(Rule.source.ilike(f"%{rule.source}%")).count()
        if total:
            return 'source', rule.source, total
    if rule.author:
        total = base.filter(Rule.author.ilike(f"%{rule.author}%")).count()
        if total:
            return 'author', rule.author, total
    return None, None, 0

def get_rule_id_by_title(title) -> int:
    """Return the rule ID from the title"""
    rule = Rule.query.filter_by(title=title).first()
    return rule.id if rule else None

def get_total_rules_count() -> int:
    """Return the count of active (non-deleted) rules."""
    return _active().count()

def get_rule_user_id(rule_id: int) -> int:
    """Return the user id (the user who import or create this rule) of the rule """
    rule = get_rule(rule_id)
    if rule:
        return rule.user_id  
    return None  

def get_last_rules_from_db(limit=12) -> Rule:
    """Get last rules (non-deleted only)."""
    return _active().order_by(
        case(
            (Rule.creation_date > Rule.last_modif, Rule.creation_date),
            else_=Rule.last_modif
        ).desc()
    ).limit(limit).all()

def get_history_rule(page, rule_id) -> list:
    """Get all the accepted edit history of a rule by its ID, paginated."""
    return RuleEditProposal.query.filter_by(rule_id=rule_id, status="accepted") \
        .filter(RuleEditProposal.old_content.isnot(None)) \
        .order_by(RuleEditProposal.timestamp.desc()) \
        .paginate(page=page, per_page=20, max_per_page=20)

def get_concerned_rules_page(source, page):
    return _active().filter(Rule.source == source, Rule.user_id == current_user.id).paginate(page=page, per_page=30, max_per_page=30)

def get_concerned_rule_count(source):
    return _active().filter(Rule.source == source, Rule.user_id == current_user.id).count()

def get_concerned_rules_admin_page(source, page, user_id_concerned):
    return _active().filter(Rule.source == source, Rule.user_id == user_id_concerned).paginate(page=page, per_page=30, max_per_page=30)

def get_all_rules_by_user(user_id) -> Rule:
    return _active().filter(Rule.user_id == user_id).all()

def get_concerned_rule_admin_count(source, page, user_id_concerned):
    return _active().filter(Rule.source == source, Rule.user_id == user_id_concerned).count()

def get_concerned_rules(source):
    return _active().filter(Rule.source == source, Rule.user_id == current_user.id).all()

def get_concerned_rules_admin(source, user_id_to_send):
    return _active().filter(Rule.source == source, Rule.user_id == user_id_to_send).all()

def get_rules_by_ids(rule_ids) -> list:
    """Get all the rules with id"""
    rule_list = []
    for rule_id in rule_ids:
        rule = get_rule(rule_id)
        if rule:
            rule_list.append(rule)
        
    return rule_list
            

def get_all_rule_update(search=None, rule_type=None, sourceFilter=None) -> List[Rule]:
    """Select all current user's rules with optional filters: search, rule_type, and sourceFilter.
       If no sourceFilter is provided, return only rules with a valid GitHub source.
    """
    query = Rule.query.filter_by(user_id=current_user.id)

    if search:
        search_lower = f"%{search.lower()}%"
        query = query.filter(
            or_(
                Rule.title.ilike(search_lower),
                Rule.description.ilike(search_lower),
                Rule.format.ilike(search_lower),
                Rule.author.ilike(search_lower),
                Rule.to_string.ilike(search_lower)
            )
        )

    if rule_type:
        query = query.filter(Rule.format == rule_type)

    if sourceFilter:
        # A bare "owner/repo" matches that repo on any git host.
        if not sourceFilter.startswith("http"):
            sourceFilter = "/" + sourceFilter.strip("/")

        sourceFilter = sourceFilter.rstrip("/")
        if sourceFilter.endswith(".git"):
            sourceFilter = sourceFilter[:-4]

        query = query.filter(
            or_(
                Rule.source.ilike(f"%{sourceFilter}%"),
                Rule.source.ilike(f"%{sourceFilter}.git%")
            )
        )
    else:
        query = query.filter(Rule.source.isnot(None))
        all_rules = query.all()
        return [rule for rule in all_rules if is_valid_github_url(rule.source)]

    return query.all()

def get_all_rule_sources_by_user():
    """
    Return a list of distinct non-null rule sources for a given user.
    """
    sources = db.session.query(Rule.source)\
        .filter(Rule.user_id == current_user.id)\
        .filter(Rule.source.isnot(None))\
        .distinct().all()

    return [s[0] for s in sources]


#################
#   Owner Rule  #
#################

def get_rules_page_owner(page) -> Rule:
    """Return all owner rules by page where the user_id matches the current logged-in user"""
    return _active().filter_by(user_id=current_user.id).paginate(page=page, per_page=30, max_per_page=30)

def get_total_rules_count_owner() -> int:
    """Return the total count of active rules created by the current logged-in user"""
    return _active().filter_by(user_id=current_user.id).count()

def give_all_right_to_admin(rules) -> None:
    """give all right for admin for each rule"""
    # Called right before the previous owner's account is deleted (see
    # delete_user_core) — not crediting them as a contributor here, since
    # their User row (and any contributions) is about to be removed anyway.
    id_default =  AccountModel.get_default_user()
    old_snapshots = {rule.id: rule_metadata_snapshot(rule) for rule in rules}
    for rule in rules:
        rule.user_id = id_default.id
    db.session.commit()

    from app.core.utils.activity_log import log_activity

    default_owner_name = f"{id_default.first_name} {id_default.last_name}".strip()
    for rule in rules:
        old_snap = old_snapshots[rule.id]
        new_snap = {**old_snap, "owner_id": id_default.id, "owner_name": default_owner_name}
        create_rule_history({
            "id": rule.id,
            "title": rule.title,
            "success": True,
            "manual_submit": False,
            "message": f"Ownership reassigned to {default_owner_name} (previous owner's account was removed)",
            "old_snapshot": old_snap,
            "new_snapshot": new_snap,
            "change_type": "ownership",
        })
        log_activity("rule.ownership_transfer",
                     f"Ownership of '{rule.title}' reassigned to {default_owner_name} (previous owner's account was removed)",
                     target_type="rule", target_id=rule.id, target_uuid=rule.uuid,
                     icon="fa-solid fa-user-shield", category="rule")

#####################
#   Favorite rule   #
#####################

def get_rules_page_favorite(page, id_user, search=None, author=None, sort_by=None, rule_type=None, per_page=30):
    """Get paginated favorite rules of a user with optional filters"""

    # Base query: select favorite rules for the user
    query = _active()\
        .join(RuleFavoriteUser, Rule.id == RuleFavoriteUser.rule_id)\
        .filter(RuleFavoriteUser.user_id == id_user)

    # Apply search filter
    if search:
        search_lower = f"%{search.lower()}%"
        query = query.filter(
            or_(
                Rule.title.ilike(search_lower),
                Rule.description.ilike(search_lower),
                Rule.format.ilike(search_lower),
                Rule.author.ilike(search_lower),
                Rule.to_string.ilike(search_lower)
            )
        )

    # Apply author filter
    if author:
        query = query.filter(Rule.author.ilike(f"%{author.lower()}%"))

    # Apply rule type filter
    if rule_type:
        query = query.filter(Rule.format.ilike(f"%{rule_type.lower()}%"))

    # Apply sorting
    if sort_by == "newest":
        query = query.order_by(Rule.creation_date.desc())
    elif sort_by == "oldest":
        query = query.order_by(Rule.creation_date.asc())
    elif sort_by == "most_likes":
        query = query.order_by(Rule.vote_up.desc())
    elif sort_by == "least_likes":
        query = query.order_by(Rule.vote_down.desc())
    else:
        # Default sort: order by favorite added time (most recent first)
        query = query.order_by(RuleFavoriteUser.created_at.desc())

    return query.paginate(page=page, per_page=per_page, error_out=False)


##########################
#   Voted (liked) rule   #
##########################

def get_rules_page_voted(page, id_user, vote_type=None, search=None, author=None, rule_type=None, per_page=30):
    """Get paginated rules the user has liked/disliked.

    vote_type: 'up' (liked), 'down' (disliked), or None/'both' for either.
    """
    query = _active()\
        .join(RuleVote, Rule.id == RuleVote.rule_id)\
        .filter(RuleVote.user_id == id_user)

    if vote_type in ('up', 'down'):
        query = query.filter(RuleVote.vote_type == vote_type)

    if search:
        search_lower = f"%{search.lower()}%"
        query = query.filter(
            or_(
                Rule.title.ilike(search_lower),
                Rule.description.ilike(search_lower),
                Rule.format.ilike(search_lower),
                Rule.author.ilike(search_lower),
                Rule.to_string.ilike(search_lower)
            )
        )

    if author:
        query = query.filter(Rule.author.ilike(f"%{author.lower()}%"))

    if rule_type:
        query = query.filter(Rule.format.ilike(f"%{rule_type.lower()}%"))

    query = query.order_by(RuleVote.created_at.desc())

    return query.paginate(page=page, per_page=per_page, error_out=False)


#########################
#   Propose edit rule   #
#########################

# CRUD

# Create
def propose_edit_core(form , user_id) -> bool:
    """create an issue for a rule"""
    if not form or not user_id:
        return False , None
    rule_id = form.get("rule_id")
    if not rule_id:
        return False , None
    rule = get_rule(rule_id)
    if not rule:
        return False , None
    
    proposed_content = form.get("proposed_content") or rule.to_string or "No content provided"
    message = form.get("message") or "No message provided"
    timestamp = datetime.datetime.now(tz=datetime.timezone.utc) or form.get("timestamp")
    status = form.get("status") or "pending"
    edit_type = form.get("edit_type") or "content_update"
    change_score = calculate_diff_score(rule.to_string or "", proposed_content)
    

    new_proposal = RuleEditProposal(
        rule_id=rule_id,
        user_id=user_id,
        proposed_content=proposed_content,
        old_content =rule.to_string,
        edit_type=edit_type,
        message=message,
        timestamp=timestamp,
        status=status,
        change_score=change_score or 0.0,
    )
    db.session.add(new_proposal)
    db.session.commit()
    return True , new_proposal.id


def save_rule_edit(rule, rule_dict: dict, editor_id: int, history_message: str = "simple edit") -> Rule:
    """Save an already-validated full edit of a rule by its owner or an admin —
    shared by the web edit page and the API (POST /api/rule/private/edit/<id>).

    rule_dict holds every field edit_rule_core writes (format, title, license,
    description, source, version, to_string, author, original_uuid, cve_id or
    vulnerabilities; tags / related_rules / references only if they change).
    When the content changes: version bumped if unchanged, a history entry
    ("accepted") with the old/new content and the metadata diff. Metadata-only
    change: a "Metadata updated" history entry. The editor is credited as a
    contributor when not the owner. Returns the saved rule."""
    from app.core.utils.utils import bump_version
    from app.core.utils.activity_log import log_activity

    content_changed = (rule.to_string or "").strip() != (rule_dict["to_string"] or "").strip()
    old_snapshot = rule_metadata_snapshot(rule)
    history = None

    if content_changed:
        if rule_dict["version"] == rule.version:
            rule_dict["version"] = bump_version(rule_dict["version"])
        history_id = create_rule_history({
            "id": rule.id,
            "title": rule.title,
            "success": True,
            "manual_submit": True,
            "message": history_message,
            "new_content": rule_dict["to_string"],
            "old_content": rule.to_string,
            "old_snapshot": old_snapshot,
        })
        history = get_history_rule_by_id(history_id)
        history.message = "accepted"

    _ok, current_rule = edit_rule_core(rule_dict, rule.id)
    log_activity("rule.edit", f"Edited rule '{current_rule.title}' (id={rule.id})",
                 target_type="rule", target_id=rule.id, target_uuid=current_rule.uuid,
                 actor_id=editor_id)

    # Someone other than the owner (an admin, typically) touched this rule — credit them.
    if editor_id != current_rule.user_id:
        add_contributor(editor_id, rule.id)

    new_snapshot = rule_metadata_snapshot(current_rule)
    metadata_changed = new_snapshot != old_snapshot

    if history is not None:
        # Content already tracked above — attach the metadata diff to the same version.
        history.new_snapshot = new_snapshot
        history.change_type = "mixed" if metadata_changed else "content"
        db.session.commit()
    elif metadata_changed:
        # No content change, but title/author/owner/tags/etc changed — still worth a version.
        # manual_submit=False: was_last_history_manuel() gates GitHub auto-sync on this
        # flag and a metadata-only edit shouldn't block future content syncs for the rule.
        create_rule_history({
            "id": rule.id,
            "title": current_rule.title,
            "success": True,
            "manual_submit": False,
            "message": "Metadata updated",
            "new_content": current_rule.to_string,
            "old_content": current_rule.to_string,
            "old_snapshot": old_snapshot,
            "new_snapshot": new_snapshot,
            "change_type": "metadata",
        })
    return current_rule


def submit_edit_proposal(rule, user_id: int, proposed_content: str, message: str = None,
                         edit_type: str = "content_update", source: str = "web") -> tuple:
    """Create an edit proposal on a rule — the whole flow of the web "Propose an
    edit" (POST /rule/propose_edit/<id>), shared with the API: content checks,
    syntax validation, the proposal row, gamification, the owner's notification
    and the activity log.

    Returns (proposal_id, None, 201) on success, (None, error_message, http_code)
    otherwise."""
    from app.features.rule.rule_format.main_format import verify_syntax_rule_by_format
    from app.core.utils.activity_log import log_activity

    if not proposed_content or not proposed_content.strip():
        return None, "Proposed content cannot be empty.", 400

    if "".join((rule.to_string or "").split()) == "".join(proposed_content.split()):
        return None, "Proposed content is the same as the current content (ignoring formatting).", 400

    open_duplicate = find_open_duplicate(rule.id, proposed_content)
    if open_duplicate:
        return None, (f"An open proposal (#{open_duplicate.id}) already proposes this exact content — "
                      f"comment on it or revise it instead."), 409

    rule_dict = rule.to_json()
    rule_dict['to_string'] = proposed_content
    valide, error = verify_syntax_rule_by_format(rule_dict, rule=rule)
    if not valide:
        return None, f"Syntax error in proposed content: {error}", 400

    success, proposal_id = propose_edit_core({
        "rule_id": rule.id,
        "proposed_content": proposed_content,
        "message": message,
        "edit_type": edit_type or "content_update",
    }, user_id)
    if not success:
        return None, "Failed to save proposal.", 500

    from app.features.account import account_core as AccountModel
    gamification = AccountModel.get_or_create_gamification_profile(user_id)
    if gamification:
        AccountModel.update_propose_edit_gamification(gamification.id, "add_one_to_suggested")

    try:
        from app.features.notification.notification_core import notify_proposal_submitted
        proposal_obj = RuleEditProposal.query.get(proposal_id)
        if proposal_obj:
            notify_proposal_submitted(proposal_obj, rule)
    except Exception as _e:
        print(f"[rule] notify_proposal_submitted error: {_e}")

    extra = {"proposal_id": proposal_id, "message": message or ""}
    if source != "web":
        extra["source"] = source
    log_activity(
        "rule.propose_edit",
        f"Submitted an edit proposal for rule '{rule.title}' (id={rule.id})",
        target_type="rule", target_id=rule.id, target_uuid=rule.uuid,
        extra=extra, is_public=False, actor_id=user_id,
    )
    return proposal_id, None, 201


def create_proposal_revision(previous_proposal_id, proposed_content, message, edit_type, user_id):
    """Create a proposal that continues a prior one (discussion-driven revision).

    The prior proposal is left exactly as-is (still "pending"/"rejected") and
    stays decidable until a version of its thread is accepted (the others are
    then superseded, see decide_proposal). Any number of revisions can be
    created from the same proposal — a thread can branch.
    """
    previous = RuleEditProposal.query.get(previous_proposal_id)
    if not previous:
        return False, None, "Proposal not found"
    if previous.status not in PROPOSAL_REVISABLE_STATUSES:
        return False, None, "Cannot revise a decided proposal"

    change_score = calculate_diff_score(previous.proposed_content or "", proposed_content)

    new_proposal = RuleEditProposal(
        rule_id=previous.rule_id,
        user_id=user_id,
        proposed_content=proposed_content,
        old_content=previous.proposed_content,
        edit_type=edit_type or "content_update",
        message=message or "No message provided",
        status="pending",
        change_score=change_score or 0.0,
        previous_proposal_id=previous.id,
    )
    db.session.add(new_proposal)
    db.session.commit()

    return True, new_proposal.id, None


def bulk_manage_proposals(action: str, mode: str, selected_ids: list, excluded_ids: list, reviewed_by_id: int,
                          is_admin: bool = False, search: str = '', edit_type: str = '', **columns) -> dict:
    """Bulk accept or reject proposals.

    Non-admins may only ever affect proposals against rules they own — this
    is enforced at the query level (not just checked-and-skipped per item)
    so "mode=all" for a regular user means "all of my rules' pending
    proposals", never every pending proposal system-wide. Each proposal goes
    through decide_proposal, so accepting one supersedes the rest of its
    thread — a proposal superseded earlier in the same batch is skipped.
    "mode=all" covers the pending proposals matching the list's `search` /
    `edit_type` filters and its column filters (`columns`: author_id /
    reviewer_id / rule_id), as the Proposals page shows them.
    """
    try:
        if mode == "all":
            query = _proposal_list_query(owned_by=None if is_admin else reviewed_by_id, search=search,
                                         status="pending", edit_type=edit_type, **columns).order_by(None)
            if excluded_ids:
                query = query.filter(~RuleEditProposal.id.in_(excluded_ids))
            proposals = query.order_by(RuleEditProposal.timestamp.asc()).all()
        else:
            query = RuleEditProposal.query.filter(
                RuleEditProposal.id.in_(selected_ids),
                RuleEditProposal.status == "pending"
            )
            if not is_admin:
                query = query.join(Rule, Rule.id == RuleEditProposal.rule_id).filter(Rule.user_id == reviewed_by_id)
            proposals = query.order_by(RuleEditProposal.timestamp.asc()).all()

        if not proposals:
            return {"success": False, "message": "No proposals found."}

        decision = "accepted" if action == "accept" else "rejected"
        count = 0
        for proposal in proposals:
            if proposal.status != "pending":
                continue
            ok, _ = decide_proposal(proposal, decision, reviewed_by_id)
            if ok:
                count += 1

        return {"success": True, "message": f"{count} proposal(s) {decision} successfully.", "count": count}

    except Exception as e:
        db.session.rollback()
        return {"success": False, "message": f"Error: {str(e)}"}


def calculate_diff_score(old_content, new_content) -> float:
    from rapidfuzz import fuzz
    return round(fuzz.ratio(old_content, new_content), 2)

# Read

def get_rules_edit_propose_page(page) -> RuleEditProposal:
    return RuleEditProposal.query.join(RuleEditProposal.rule).filter(
        Rule.user_id == current_user.id,
        Rule.is_deleted == False,
        RuleEditProposal.status != 'pending'
    ).paginate(page=page, per_page=20, max_per_page=20)

def get_rules_edit_propose_page_pending(page) -> RuleEditProposal:
    return RuleEditProposal.query.join(Rule).filter(
        Rule.user_id == current_user.id,
        Rule.is_deleted == False,
        RuleEditProposal.status == 'pending'
    ).options(joinedload(RuleEditProposal.rule)).paginate(page=page, per_page=20, max_per_page=20)

def get_rules_edit_propose_page_admin(page) -> RuleEditProposal:
    return RuleEditProposal.query.join(RuleEditProposal.rule).filter(
        Rule.is_deleted == False,
        RuleEditProposal.status != 'pending'
    ).paginate(page=page, per_page=20, max_per_page=20)

def get_rules_edit_propose_page_pending_admin(page) -> RuleEditProposal:
    return RuleEditProposal.query.join(RuleEditProposal.rule).filter(
        Rule.is_deleted == False,
        RuleEditProposal.status == 'pending'
    ).paginate(page=page, per_page=20, max_per_page=20)

def get_all_rules_edit_propose_page(page, rule_id) -> RuleEditProposal:
    return RuleEditProposal.query.join(RuleEditProposal.rule).filter(
        RuleEditProposal.rule_id == rule_id,
        Rule.is_deleted == False,
    ).paginate(page=page, per_page=20, max_per_page=20)
PROPOSAL_THREADS_PER_PAGE = 10


def _proposal_time(proposal):
    """A proposal's timestamp, comparable whether it was stored naive or aware."""
    ts = proposal.timestamp or datetime.datetime.min
    return ts.replace(tzinfo=None)


PROPOSAL_THREAD_STATUSES = ("open", "accepted", "closed")
PROPOSAL_THREAD_SORTS = ("recent", "oldest", "versions")
# A version can be revised while it is still open or after a plain rejection —
# never once it (or another version of its thread) was accepted.
PROPOSAL_REVISABLE_STATUSES = ("pending", "rejected")


def _proposal_tree(rule_id):
    """The proposals of a rule as (thread roots, {parent id: [revisions]})."""
    proposals = RuleEditProposal.query.filter_by(rule_id=rule_id).all()
    by_id = {p.id: p for p in proposals}
    children = {}
    roots = []
    for p in proposals:
        # A revision whose parent is gone (or belongs to another rule) starts its own thread
        if p.previous_proposal_id in by_id and p.previous_proposal_id != p.id:
            children.setdefault(p.previous_proposal_id, []).append(p)
        else:
            roots.append(p)
    return roots, children


def _build_thread(root, children):
    """One thread: the root and its revisions in reading order — depth-first,
    oldest revision first — each with its depth and version number: its level
    in the tree (v1 = the first proposal, v2 = any revision of it…), so two
    revisions of the same version share a number."""
    ordered, stack, seen = [], [(root, 0)], set()
    while stack:
        node, depth = stack.pop()
        if node.id in seen:          # never loop on corrupted links
            continue
        seen.add(node.id)
        ordered.append((node, depth))
        for child in sorted(children.get(node.id, []), key=_proposal_time, reverse=True):
            stack.append((child, depth + 1))
    statuses = {p.status for p, _ in ordered}
    return {
        "root": root,
        "proposals": [(p, depth, depth + 1) for p, depth in ordered],
        "last_activity": max(_proposal_time(p) for p, _ in ordered),
        "status": "accepted" if "accepted" in statuses else "open" if "pending" in statuses else "closed",
    }


def get_proposal_thread(proposal):
    """The thread `proposal` belongs to (see _build_thread)."""
    roots, children = _proposal_tree(proposal.rule_id)
    parent_of = {child.id: parent_id for parent_id, kids in children.items() for child in kids}
    root_id, seen = proposal.id, set()
    while root_id in parent_of and root_id not in seen:
        seen.add(root_id)
        root_id = parent_of[root_id]
    root = next((r for r in roots if r.id == root_id), proposal)
    return _build_thread(root, children)


def with_thread_positions(proposal_dicts):
    """Add to each proposal (as to_json() returns it) where it sits in its
    thread: `thread_root_id`, `thread_version`, `thread_depth` and
    `thread_size` — so a list can be grouped by thread."""
    positions = {}
    for rule_id in {d["rule_id"] for d in proposal_dicts}:
        roots, children = _proposal_tree(rule_id)
        for root in roots:
            thread = _build_thread(root, children)
            for p, depth, version in thread["proposals"]:
                positions[p.id] = (root.id, version, depth, len(thread["proposals"]))
    for d in proposal_dicts:
        root_id, version, depth, size = positions.get(d["id"], (d["id"], 1, 0, 1))
        d.update(thread_root_id=root_id, thread_version=version, thread_depth=depth, thread_size=size)
    return proposal_dicts


def _same_content(a, b):
    """Rule contents compared ignoring formatting (all whitespace)."""
    return "".join((a or "").split()) == "".join((b or "").split())


def find_thread_duplicate(proposal, content):
    """Where `content` already exists in the thread of `proposal` — any
    version on any branch, or the rule as it was when the thread started
    (going back to it after a few revisions is not a change). Returns a
    message, or None when the content is new to the thread."""
    thread = get_proposal_thread(proposal)
    for p, _, version in thread["proposals"]:
        if _same_content(p.proposed_content, content):
            return f"It is identical to v{version} (proposal #{p.id}) of this thread."
    if thread["root"].old_content is not None and _same_content(thread["root"].old_content, content):
        return "It is identical to the rule as it was when this thread started."
    return None


def find_open_duplicate(rule_id, content):
    """A pending proposal on the rule that already proposes `content`."""
    for p in RuleEditProposal.query.filter_by(rule_id=rule_id, status="pending").all():
        if _same_content(p.proposed_content, content):
            return p
    return None


def can_revise_proposal(user, proposal):
    """A version is revised by its author, the rule's owner or an admin,
    while it is still open or was plainly rejected."""
    if not user or not user.is_authenticated or proposal.status not in PROPOSAL_REVISABLE_STATUSES:
        return False
    rule = get_rule(proposal.rule_id)
    if not rule:
        return False
    return user.id in (proposal.user_id, rule.user_id) or user.is_admin()


def _thread_matches(thread, *, status=None, edit_type=None, q=None):
    """Filters of the Proposals page — a thread matches when it has the
    status, and when one of its proposals has the edit type / the text
    (in its justification, its author's name or its #id)."""
    if status and thread["status"] != status:
        return False
    proposals = [p for p, _, _ in thread["proposals"]]
    if edit_type and not any((p.edit_type or "other") == edit_type for p in proposals):
        return False
    if q:
        needle = q.lower().lstrip("#")
        def text(p):
            author = f"{p.user.first_name} {p.user.last_name}" if p.user else ""
            return f"{p.id} {p.message or ''} {author}".lower()
        if not any(needle in text(p) for p in proposals):
            return False
    return True


def get_proposal_threads(rule_id, page=1, per_page=PROPOSAL_THREADS_PER_PAGE,
                         status=None, edit_type=None, q=None, sort="recent"):
    """The edit proposals of an active rule grouped into threads.

    A thread is a first proposal plus every revision made from it (and from
    those revisions — revisions can branch). Within a thread the proposals
    come in reading order: depth-first, oldest revision first, each with its
    version number (v1 = the first proposal, then by date) and its depth.
    Threads are filtered (see _thread_matches), sorted — latest activity
    first ("recent", the default), first proposal first ("oldest") or most
    versions first ("versions") — and paginated (a thread is never split
    across pages).

    Returns (threads of the page, total_pages, number of matching threads,
    {status: number of threads} before filtering); each thread is a dict
    {root, proposals: [(proposal, depth, version)], last_activity, status},
    status being "accepted" (a version was merged), "open" (one still
    pending) or "closed".
    """
    rule = _active().filter(Rule.id == rule_id).first()
    if not rule:
        return [], 0, 0, {s: 0 for s in PROPOSAL_THREAD_STATUSES}
    roots, children = _proposal_tree(rule_id)
    threads = [_build_thread(root, children) for root in roots]

    counts = {s: sum(t["status"] == s for t in threads) for s in PROPOSAL_THREAD_STATUSES}
    threads = [t for t in threads if _thread_matches(t, status=status, edit_type=edit_type, q=q)]
    if sort == "oldest":
        threads.sort(key=lambda t: _proposal_time(t["root"]))
    elif sort == "versions":
        threads.sort(key=lambda t: (len(t["proposals"]), t["last_activity"]), reverse=True)
    else:
        threads.sort(key=lambda t: t["last_activity"], reverse=True)
    total_pages = max(1, -(-len(threads) // per_page))
    page = min(max(page, 1), total_pages)
    return threads[(page - 1) * per_page: page * per_page], total_pages, len(threads), counts


def get_rule_proposal(id) -> RuleEditProposal:
    """Return the rule"""
    return RuleEditProposal.query.get(id)

def get_rule_proposal_user_id(proposal_id) -> id:
    """Get the user id of a proposal"""
    rule_proposal = get_rule_proposal(proposal_id)
    if not rule_proposal:
        return None
    return rule_proposal.user_id

def get_all_rule_proposal_user_id(user_id) -> RuleEditProposal:
    """Get all the rule edit porposal where the current user has part of """
    return RuleEditProposal.query.filter(RuleEditProposal.user_id == user_id).all()

PROPOSAL_LIST_STATUSES = ('pending', 'accepted', 'rejected', 'superseded')
PROPOSAL_LIST_SORTS = ('recent', 'oldest', 'score', 'rule')


def _proposal_list_query(user_id=None, *, owned_by=None, search='', status='', edit_type='', sort='recent',
                         author_id=None, reviewer_id=None, rule_id=None):
    """Edit proposals on active rules, for the Proposals page — submitted by
    `user_id` and/or on rules owned by `owned_by`, filtered by status, edit
    type and text (rule title, justification, author's name or #id)."""
    query = RuleEditProposal.query.join(Rule, RuleEditProposal.rule_id == Rule.id) \
        .filter(Rule.is_deleted == False)
    if user_id is not None:
        query = query.filter(RuleEditProposal.user_id == user_id)
    if owned_by is not None:
        query = query.filter(Rule.user_id == owned_by)
    if search:
        needle = search.strip().lstrip('#')
        author = aliased(User)
        query = query.join(author, RuleEditProposal.user_id == author.id)
        clauses = [Rule.title.ilike(f'%{needle}%'),
                   RuleEditProposal.message.ilike(f'%{needle}%'),
                   (author.first_name + ' ' + author.last_name).ilike(f'%{needle}%')]
        if needle.isdigit():
            clauses.append(RuleEditProposal.id == int(needle))
        query = query.filter(or_(*clauses))
    if status in PROPOSAL_LIST_STATUSES:
        query = query.filter(RuleEditProposal.status == status)
    if edit_type:
        query = query.filter(RuleEditProposal.edit_type == edit_type)
    if author_id:
        query = query.filter(RuleEditProposal.user_id == author_id)
    if reviewer_id:
        query = query.filter(RuleEditProposal.reviewed_by_id == reviewer_id)
    if rule_id:
        query = query.filter(RuleEditProposal.rule_id == rule_id)
    order = {
        'oldest': [RuleEditProposal.timestamp.asc()],
        'score': [RuleEditProposal.change_score.desc().nullslast(), RuleEditProposal.timestamp.desc()],
        'rule': [Rule.title.asc(), RuleEditProposal.timestamp.desc()],
    }.get(sort, [RuleEditProposal.timestamp.desc()])
    return query.order_by(*order)


def _per_page(per_page):
    return min(max(per_page or 10, 1), 100)


def get_my_proposals_page(page: int, user_id: int, search: str = '', status: str = '',
                          edit_type: str = '', sort: str = 'recent', per_page: int = 10, **columns):
    """Proposals submitted by `user_id` (`columns`: author_id / reviewer_id / rule_id filters)."""
    query = _proposal_list_query(user_id, search=search, status=status, edit_type=edit_type, sort=sort, **columns)
    return query.paginate(page=page, per_page=_per_page(per_page), error_out=False)


def get_proposal_list_threads(page: int, *, user_id: int = None, owned_by: int = None,
                              per_page: int = 10, **filters):
    """The Proposals page, grouped by thread: the threads holding at least
    one proposal that matches (see _proposal_list_query), in the list's
    order, paginated by thread — a thread is never split across pages. Each
    thread comes whole (every version, every branch); the versions that do
    not match the filters are flagged `in_filter=False`.

    Returns (proposal dicts in thread order with their thread fields,
    total_pages, number of threads, number of matching pending proposals).
    """
    matching = _proposal_list_query(user_id, owned_by=owned_by, **filters).all()
    trees, root_of, order, matched = {}, {}, [], set()
    for p in matching:
        if p.rule_id not in trees:
            roots, children = _proposal_tree(p.rule_id)
            parent_of = {c.id: parent for parent, kids in children.items() for c in kids}
            trees[p.rule_id] = ({r.id: r for r in roots}, children, parent_of)
        _, _, parent_of = trees[p.rule_id]
        root_id, seen = p.id, set()
        while root_id in parent_of and root_id not in seen:
            seen.add(root_id)
            root_id = parent_of[root_id]
        if root_id not in root_of:
            root_of[root_id] = p.rule_id
            order.append(root_id)
        matched.add(p.id)

    per_page = _per_page(per_page)
    total_pages = max(1, -(-len(order) // per_page))
    page = min(max(page or 1, 1), total_pages)
    rows = []
    for root_id in order[(page - 1) * per_page: page * per_page]:
        roots, children, _ = trees[root_of[root_id]]
        if root_id not in roots:
            continue
        thread = _build_thread(roots[root_id], children)
        size = len(thread["proposals"])
        for p, depth, version in thread["proposals"]:
            d = p.to_json()
            d.update(thread_root_id=root_id, thread_version=version, thread_depth=depth,
                     thread_size=size, thread_status=thread["status"], in_filter=p.id in matched)
            rows.append(d)
    pending = sum(1 for p in matching if p.status == "pending")
    return rows, total_pages, len(order), pending


def get_proposal_stats(user_id: int, is_admin: bool = False) -> dict:
    """Number of proposals per status — in the review queue (every proposal
    for an admin, those on the user's rules otherwise) and among the user's
    own submissions."""
    def counts(query):
        rows = query.with_entities(RuleEditProposal.status, db.func.count(RuleEditProposal.id)) \
            .group_by(RuleEditProposal.status).order_by(None).all()
        out = {s: 0 for s in PROPOSAL_LIST_STATUSES}
        for st, n in rows:
            if st in out:
                out[st] = n
        out['total'] = sum(out.values())
        return out
    review = _proposal_list_query(owned_by=None if is_admin else user_id)
    return {"review": counts(review), "mine": counts(_proposal_list_query(user_id))}


def get_rules_propose_edit_page(page: int, user_id: int, is_admin: bool = False):
    """Pending proposals — admin sees all, owner sees only proposals on their rules"""
    query = RuleEditProposal.query.filter_by(status='pending')
    if not is_admin:
        owned_rule_ids = db.session.query(Rule.id).filter_by(user_id=user_id)
        query = query.filter(RuleEditProposal.rule_id.in_(owned_rule_ids))
    return query.order_by(RuleEditProposal.timestamp.desc()).paginate(page=page, per_page=10, error_out=False)
def get_all_rules_edit_propose_user_part_from_page(page: int, user_id: int, search: str = '', status: str = '') -> list:
    """Get all proposals where the user participated (submitted or commented)"""

    # proposals submitted by the user
    submitted_ids = db.session.query(RuleEditProposal.id).filter_by(user_id=user_id)

    # proposals where the user commented
    commented_ids = db.session.query(RuleEditComment.proposal_id).filter_by(user_id=user_id)

    query = RuleEditProposal.query.filter(
        db.or_(
            RuleEditProposal.id.in_(submitted_ids),
            RuleEditProposal.id.in_(commented_ids)
        )
    )

    if search:
        query = query.join(Rule, RuleEditProposal.rule_id == Rule.id).filter(
            db.or_(
                Rule.title.ilike(f'%{search}%'),
                RuleEditProposal.message.ilike(f'%{search}%')
            )
        )

    if status:
        query = query.filter(RuleEditProposal.status == status)

    return query.order_by(RuleEditProposal.timestamp.desc()).paginate(page=page, per_page=10, error_out=False)

def get_rules_propose_edit_history_page(page: int, search: str = '', status: str = '',
                                         user_id: int = None, is_admin: bool = False,
                                         edit_type: str = '', sort: str = 'recent', per_page: int = 10,
                                         **columns):
    """Review queue: every proposal for an admin, those on the user's rules
    otherwise. Returns (page, number of pending proposals matching the text,
    type and column filters)."""
    owned_by = None if is_admin or not user_id else user_id
    query = _proposal_list_query(owned_by=owned_by, search=search, status=status,
                                 edit_type=edit_type, sort=sort, **columns)
    total_pending = _proposal_list_query(owned_by=owned_by, search=search, status='pending',
                                         edit_type=edit_type, **columns).order_by(None).count()
    return query.paginate(page=page, per_page=_per_page(per_page), error_out=False), total_pending

PROPOSAL_FACETS = ('author', 'reviewer', 'rule', 'type', 'status')


def get_proposal_facet(facet: str, *, user_id: int = None, owned_by: int = None, q: str = '',
                       offset: int = 0, limit: int = 50, **filters):
    """Options of one column filter menu of the Proposals page, with how many
    proposals each holds under the other filters (that column's own filter is
    left out, as GitHub does). Returns (items, has_more); an item is
    {value, label, count} (+ user_id / avatar for a person)."""
    own = {'author': 'author_id', 'reviewer': 'reviewer_id', 'rule': 'rule_id', 'type': 'edit_type', 'status': 'status'}[facet]
    filters = {**filters, own: '' if own in ('edit_type', 'status') else None}
    filters.pop('sort', None)
    base = _proposal_list_query(user_id, owned_by=owned_by, **filters).order_by(None)
    ids = base.with_entities(RuleEditProposal.id).subquery()
    count = func.count(RuleEditProposal.id)
    query = db.session.query(RuleEditProposal).filter(RuleEditProposal.id.in_(db.select(ids.c.id)))
    needle = (q or '').strip()
    if facet in ('author', 'reviewer'):
        col = RuleEditProposal.user_id if facet == 'author' else RuleEditProposal.reviewed_by_id
        name = User.first_name + ' ' + User.last_name
        query = query.join(User, User.id == col).with_entities(User.id, name, count) \
            .group_by(User.id, User.first_name, User.last_name)
        if needle:
            query = query.filter(name.ilike(f'%{needle}%'))
        rows = query.order_by(count.desc(), name).offset(offset).limit(limit + 1).all()
        items = [{'value': uid, 'label': label, 'count': n, 'user_id': uid} for uid, label, n in rows]
    elif facet == 'rule':
        query = query.join(Rule, Rule.id == RuleEditProposal.rule_id) \
            .with_entities(Rule.id, Rule.title, count).group_by(Rule.id, Rule.title)
        if needle:
            query = query.filter(Rule.title.ilike(f'%{needle}%'))
        rows = query.order_by(count.desc(), Rule.title).offset(offset).limit(limit + 1).all()
        items = [{'value': rid, 'label': title, 'count': n} for rid, title, n in rows]
    else:
        col = RuleEditProposal.edit_type if facet == 'type' else RuleEditProposal.status
        rows = query.with_entities(col, count).group_by(col).order_by(count.desc()).all()
        items = [{'value': v, 'label': v, 'count': n} for v, n in rows if v]
        return items, False
    return items[:limit], len(items) > limit

# Update

def set_to_string_rule(rule_id, proposed_content) -> json:
    """Set a new content to the rule"""
    rule = Rule.query.get(rule_id)
    if not rule:
        return {"message": "Rule not found"}, 404
    rule.last_modif = datetime.datetime.now(tz=datetime.timezone.utc)
    rule.to_string = proposed_content  
    db.session.commit()
    return {"message": "Rule updated successfully"}, 200
    
def _supersede_thread(proposal, reviewed_by_id, now):
    """Once `proposal` is accepted, every other open or rejected version of
    its thread is closed as "superseded" — its content was never the one
    merged. Versions already accepted on their own (old data) are left alone.
    Returns the superseded proposals."""
    superseded = []
    for other, _, _ in get_proposal_thread(proposal)["proposals"]:
        if other.id != proposal.id and other.status in PROPOSAL_REVISABLE_STATUSES:
            other.status = "superseded"
            other.reviewed_by_id = reviewed_by_id
            other.reviewed_at = now
            superseded.append(other)
    return superseded


def decide_proposal(proposal, decision, reviewed_by_id, reason=None):
    """Accept or reject a pending proposal, with an optional reason.

    Accepting applies its content to the rule (history entry, contribution,
    version bump) and supersedes the rest of its thread. The author and the
    thread's participants are notified. Returns (True, {"new_version",
    "superseded"}) or (False, error message).
    """
    if decision not in ("accepted", "rejected"):
        return False, "Invalid decision."
    if proposal.status != "pending":
        return False, "This proposal was already decided."
    rule = get_rule(proposal.rule_id)
    if not rule:
        return False, "Rule not found."

    now = datetime.datetime.now(tz=datetime.timezone.utc)
    proposal.status = decision
    proposal.reviewed_by_id = reviewed_by_id
    proposal.reviewed_at = now
    # the reviewer's note, for an acceptance as for a rejection (the column
    # kept its historical name)
    proposal.rejection_reason = reason or None
    result = {"new_version": None, "superseded": []}

    if decision == "accepted":
        result["superseded"] = _supersede_thread(proposal, reviewed_by_id, now)
        previous_content = rule.to_string
        rule.to_string = proposal.proposed_content
        rule.last_modif = now
        current_v = rule.version or "1.0"
        try:
            result["new_version"] = bump_version(current_v) or current_v
        except Exception:
            result["new_version"] = current_v
        rule.version = result["new_version"]
        db.session.commit()

        create_contribution(proposal.user_id, proposal.id)
        create_rule_history({
            "id": rule.id,
            "title": rule.title,
            "success": True,
            "message": "accepted",
            "new_content": proposal.proposed_content,
            "old_content": previous_content,
            "manual_submit": True,
            "analyzed_by_user_id": reviewed_by_id,
        })
    else:
        db.session.commit()

    gamification = AccountModel.get_or_create_gamification_profile(proposal.user_id)
    if gamification:
        AccountModel.update_propose_edit_gamification(
            gamification.id, "add_one_to_accepted" if decision == "accepted" else "add_one_to_rejected")

    try:
        from app.features.notification.notification_core import (
            notify_proposal_status_change, notify_proposal_participants)
        notify_proposal_status_change(proposal, decision, rule.title, reason=proposal.rejection_reason)
        notify_proposal_participants(
            proposal, actor_id=reviewed_by_id, exclude={proposal.user_id},
            title=f'A proposal you follow was {decision}',
            body=rule.title, pref="pref_proposal_accepted")
    except Exception as e:
        print(f"[rule_core] decide_proposal notification error: {e}")

    return True, result


def update_proposal_message(proposal_id, new_message):
    """Update (or, with an empty message, delete) the author justification of
    a proposal — whatever its status: it is the author's text, not the edit."""
    proposal = db.session.get(RuleEditProposal, proposal_id)
    if not proposal:
        return {'success': False, 'message': 'Proposal not found'}, 404
    proposal.message = new_message
    db.session.commit()
    return {'success': True, 'message': proposal.message}, 200

##############
#   discuss  #
##############


def get_comments_by_proposal_id(proposal_id) -> RuleEditComment:
    """Get all the discuss"""
    return RuleEditComment.query \
        .filter_by(proposal_id=proposal_id) \
        .order_by(RuleEditComment.created_at.asc()) \
        .all()

def create_comment_discuss(proposal_id, user_id, content) -> RuleEditComment:
        """Create a new comment in the discuss"""
        new_comment = RuleEditComment(
            proposal_id=proposal_id,
            user_id=user_id,
            content=content
        )
        db.session.add(new_comment)
        db.session.commit()
        return new_comment

def delete_comment_discuss(comment_id, user_id) -> bool:
        """Delete a comment in the discuss"""
        comment = RuleEditComment.query.get(comment_id)
        if comment and comment.user_id == user_id:
            db.session.delete(comment)
            db.session.commit()
            return True
        return False

####################
#   Vote section   #
####################

def has_already_vote(rule_id, user_id):
    """Return (already_voted: bool, vote_type: str|None)"""
    vote = RuleVote.query.filter_by(rule_id=rule_id, user_id=user_id).first()
    if vote:
        return True, vote.vote_type
    return False, None

def process_vote(rule_id, user_id, vote_type):
    """
    Handle a vote in a single DB round-trip + single commit.
    Returns (vote_up, vote_down, like_delta, dislike_delta).
    """
    rule = get_rule(rule_id)
    if not rule:
        return None

    existing_vote = RuleVote.query.filter_by(rule_id=rule_id, user_id=user_id).first()

    like_delta = 0
    dislike_delta = 0

    if vote_type == 'up':
        if existing_vote is None:
            rule.vote_up += 1
            db.session.add(RuleVote(rule_id=rule_id, user_id=user_id, vote_type='up'))
            like_delta = 1
        elif existing_vote.vote_type == 'up':
            rule.vote_up -= 1
            db.session.delete(existing_vote)
            like_delta = -1
        else:
            # switch down → up
            rule.vote_up += 1
            rule.vote_down -= 1
            existing_vote.vote_type = 'up'
            like_delta = 1
            dislike_delta = -1

    elif vote_type == 'down':
        if existing_vote is None:
            rule.vote_down += 1
            db.session.add(RuleVote(rule_id=rule_id, user_id=user_id, vote_type='down'))
            dislike_delta = 1
        elif existing_vote.vote_type == 'down':
            rule.vote_down -= 1
            db.session.delete(existing_vote)
            dislike_delta = -1
        else:
            # switch up → down
            rule.vote_down += 1
            rule.vote_up -= 1
            existing_vote.vote_type = 'down'
            dislike_delta = 1
            like_delta = -1

    db.session.commit()

    try:
        from app.features.rule.rule_quality.quality_score_core import refresh_engagement_boost
        refresh_engagement_boost(rule)
    except Exception:
        pass

    return rule.vote_up, rule.vote_down, like_delta, dislike_delta


#############
#   Filter  #
#############

def parse_facet_filters(args, exclude=()) -> dict:
    """Build filter_rules() kwargs from Flask's request.args — this is what
    lets every sidebar facet (tags, sources, licenses, CVEs, ATT&CK,
    authors/editors) stay scoped to the rules matching every OTHER currently
    active filter, instead of counting across the whole table.

    `exclude` names the dimension a given facet endpoint is itself counting
    (e.g. 'tags' for the tags endpoint) — that dimension's own filter must
    never be applied to its own count, or picking one value would hide every
    other value in the same dropdown.
    """
    def _csv(key):
        v = (args.get(key) or '').strip()
        return [x.strip() for x in v.split(',') if x.strip()] or None

    ids_csv = _csv('ids')

    filters = {
        'search':          args.get('search') or None,
        'search_field':    args.get('search_field') or 'all',
        'exact_match':     args.get('exact_match') == 'true',
        'rule_type':       args.get('rule_type') or None,
        'source':          _csv('sources'),
        'branch':          _csv('branches'),
        'license':         _csv('licenses'),
        'platforms':       _csv('platforms'),
        'malware':         _csv('malware'),
        'tags':            _csv('tags'),
        'vulnerabilities': _csv('vulnerabilities'),
        'attacks':         _csv('attacks'),
        'author':          _csv('authors'),
        'editor_names':    _csv('editors'),
        'user_id':         args.get('user_id', type=int),
        'ids':             [int(i) for i in ids_csv if i.isdigit()] if ids_csv else None,
    }
    for key in exclude:
        filters[key] = None
    return filters


def filter_rules(search=None, search_field="all", author=None, sort_by=None, rule_type=None, vulnerabilities: list[str] | None = None, source=None, user_id=None, license=None, tags: list[str] | None = None, exact_match=False, editor_names: list[str] | None = None, bundle_id=None, attacks: list[str] | None = None, status=None, workspace_uuid=None, exclude_workspace_uuid=None, ids: list[int] | None = None, branch: str | None = None, platforms: list[str] | None = None, malware: list[str] | None = None, deleted: bool = False) -> Rule:
    """Filter the rules with specific field targeting (deleted=True: the ones in the trash instead)"""
    query = Rule.query.filter(Rule.is_deleted.is_(True)) if deleted else _active()

    # Platform ("Windows") or one of its details ("Windows:Sysmon"), from Rule.platforms "|Windows|Windows:Sysmon|"
    if platforms:
        tokens = [str(p).replace('|', ' ').replace('%', '').replace('_', '\\_').strip() for p in platforms if str(p).strip()]
        if tokens:
            query = query.filter(or_(*[Rule.platforms.like(f'%|{t}|%', escape='\\') for t in tokens]))

    # Malware kind ("Ransomware") or one family ("Ransomware:LockBit"), from Rule.malware (trigram index)
    if malware:
        tokens = [str(p).replace('|', ' ').replace('%', '').replace('_', '\\_').strip() for p in malware if str(p).strip()]
        if tokens:
            query = query.filter(or_(*[Rule.malware.like(f'%|{t}|%', escape='\\') for t in tokens]))

    if ids:
        query = query.filter(Rule.id.in_(ids))

    # Exact match — unlike `source` (ILIKE substring), a branch name is an
    # exact value, not free text (see Rule.branch / GithubRepo.branch_counts).
    # Accepts a single branch (the pinned-source-detail-page use case) or a
    # CSV string / list (the interactive multi-select Sources filter).
    if branch:
        branch_list = [b.strip() for b in branch.split(',')] if isinstance(branch, str) else branch
        query = query.filter(Rule.branch.in_(branch_list))

    if search and export_name_uuid(search):
        # a name an export made unique ("nemesis_<uuid>", a file "<title>_<uuid>.yar"): the rule it came from
        u = export_name_uuid(search)
        query = query.filter(or_(Rule.uuid == u, Rule.original_uuid == u))
        search = None

    if search:
        search = search.strip()

        if exact_match is True:

            if search_field == "title":
                # Strict case-sensitive equality
                query = query.filter(Rule.title == search)

            elif search_field == "content":
                # Case-sensitive exact substring match
                query = query.filter(Rule.to_string.like(f"%{search}%"))

            elif search_field == "uuid":
                id_filters = [Rule.uuid == search, Rule.original_uuid == search]
                if search.isdigit():
                    id_filters.append(Rule.id == int(search))
                query = query.filter(or_(*id_filters))

            else:
                # If "all":
                # Title = strict equality
                # Content = case-sensitive substring
                query = query.filter(
                    or_(
                        Rule.title == search,
                        Rule.to_string.like(f"%{search}%")
                    )
                )

        search_lower = f"%{search.lower()}%"

        if search_field == "title":
            query = query.filter(Rule.title.ilike(search_lower))
        elif search_field == "content":
            query = query.filter(Rule.to_string.ilike(search_lower))
        elif search_field == "uuid":
            # UUID / ID / Original UUID — original_uuid is what an imported rule's
            # source repo called it before Rulezet assigned its own uuid, so a
            # user pasting either identifier should find the rule.
            id_filters = [Rule.uuid.ilike(search_lower), Rule.original_uuid.ilike(search_lower)]
            if search.isdigit():
                id_filters.append(Rule.id == int(search))
            query = query.filter(or_(*id_filters))
        else:
            all_filters = [
                Rule.title.ilike(search_lower),
                Rule.description.ilike(search_lower),
                Rule.format.ilike(search_lower),
                Rule.author.ilike(search_lower),
                Rule.to_string.ilike(search_lower),
                Rule.uuid.ilike(search_lower),
                Rule.original_uuid.ilike(search_lower),
            ]
            if search.isdigit():
                all_filters.append(Rule.id == int(search))
            query = query.filter(or_(*all_filters))

    if vulnerabilities:
        vuln_filters = []
        for v in vulnerabilities:
            search_pattern = '%"' + v + '"%'
            vuln_filters.append(Rule.cve_id.ilike(search_pattern))
        query = query.filter(or_(*vuln_filters))

    if tags:
        tags_lowercase = [t.lower() for t in tags]

        found_tags = Tag.query.filter(
            func.lower(Tag.name).in_(tags_lowercase)
        ).all()
        
        tag_ids = [tag.id for tag in found_tags]

        if tag_ids:
            query = query.filter(
                Rule.id.in_(
                    db.session.query(RuleTagAssociation.rule_id).filter(
                        RuleTagAssociation.tag_id.in_(tag_ids)
                    )
                )
            )
        else:
            # Tag requested but doesn't exist in DB → no rules can match
            query = query.filter(False)

    if attacks:
        from app.core.db_class.attack import RuleAttackAssociation as _RAA
        upper = [a.upper() for a in attacks]
        query = query.filter(
            Rule.id.in_(
                db.session.query(_RAA.rule_id).filter(_RAA.technique_id.in_(upper))
            )
        )

    if source:
        source_list = [s.strip() for s in source.split(',')] if isinstance(source, str) else source
        query = query.filter(or_(*[Rule.source.ilike(f"%{s}%") for s in source_list]))

    if license:
        license_list = [l.strip() for l in license.split(',')] if isinstance(license, str) else license
        query = query.filter(or_(*[Rule.license.ilike(f"%{l}%") for l in license_list]))

    if author:
        author_list = author if isinstance(author, list) else [author]
        query = query.filter(or_(*[Rule.author.ilike(f"%{a}%") for a in author_list]))

    if editor_names:
        editor_col = func.coalesce(User.username, func.concat(User.first_name, ' ', User.last_name))
        query = (query
                 .join(User, User.id == Rule.user_id)
                 .filter(or_(*[editor_col.ilike(f"%{e}%") for e in editor_names])))

    if rule_type:
        query = query.filter(Rule.format.ilike(f"%{rule_type.lower()}%"))

    if sort_by == "newest":
        query = query.order_by(Rule.creation_date.desc())
    elif sort_by == "oldest":
        query = query.order_by(Rule.creation_date.asc())
    elif sort_by == "most_likes":
        query = query.order_by(Rule.vote_up.desc())
    elif sort_by == "least_likes":
        query = query.order_by(Rule.vote_down.desc())
    else:
        query = query.order_by(Rule.creation_date.desc())

    if user_id:
        query = query.filter(Rule.user_id == user_id)

    if bundle_id:
        query = query.join(BundleRuleAssociation, BundleRuleAssociation.rule_id == Rule.id).filter(
            BundleRuleAssociation.bundle_id == bundle_id
        )

    if workspace_uuid:
        from app.core.db_class.workspace import Workspace, WorkspaceRule
        from sqlalchemy import false as _false
        ws = Workspace.query.filter_by(uuid=workspace_uuid).first()
        if ws:
            ws_rule_ids = [wr.rule_id for wr in WorkspaceRule.query.filter_by(workspace_id=ws.id).all()]
            query = query.filter(Rule.id.in_(ws_rule_ids))
        else:
            query = query.filter(_false())

    if exclude_workspace_uuid:
        from app.core.db_class.workspace import Workspace, WorkspaceRule
        ex_ws = Workspace.query.filter_by(uuid=exclude_workspace_uuid).first()
        if ex_ws:
            ex_ids = [wr.rule_id for wr in WorkspaceRule.query.filter_by(workspace_id=ex_ws.id).all()]
            if ex_ids:
                query = query.filter(~Rule.id.in_(ex_ids))

    if status:
        query = query.filter(Rule.status == status)

    return query




def get_rules_page_filter_bundle_page(search=None, author=None, sort_by=None, rule_type=None,page=1, bundle_id=None, per_page=10) -> Rule:
    """Filter the rules"""
    query = _active()
    if search:
        search_lower = f"%{search.lower()}%"
        query = query.filter(
            or_(
                Rule.title.ilike(search_lower),
                Rule.description.ilike(search_lower),
                Rule.format.ilike(search_lower),
                Rule.author.ilike(search_lower),
                Rule.to_string.ilike(search_lower),
                Rule.uuid.ilike(search_lower)
            )
        )
    if author:
        query = query.filter(Rule.author.ilike(f"%{author.lower()}%"))
    if rule_type:
        query = query.filter(Rule.format.ilike(f"%{rule_type.lower()}%"))  
    if sort_by == "newest":
        query = query.order_by(Rule.creation_date.desc())
    elif sort_by == "oldest":
        query = query.order_by(Rule.creation_date.asc())
    elif sort_by == "most_likes":
        query = query.order_by(Rule.vote_up.desc())
    elif sort_by == "least_likes":
        query = query.order_by(Rule.vote_down.desc())
    else:
        query = query.order_by(Rule.creation_date.desc())


   # if bundle id, we want to return all the rules which are not part of the bundle
    if bundle_id:
       # get all the rule ids of the bundle
       # from BundleRuleAssociation
        bundle_rule_ids = BundleRuleAssociation.query.filter(BundleRuleAssociation.bundle_id == bundle_id).all()
        bundle_rule_ids = [b.rule_id for b in bundle_rule_ids]
        query = query.filter(Rule.id.notin_(bundle_rule_ids))
    query = query.paginate(page=page, per_page=per_page)
    return query , query.total

def filter_rules_owner(search=None, author=None, sort_by=None, rule_type=None, source=None) -> Rule:
    """Filter the rules"""
    query = _active().filter(Rule.user_id == current_user.id)
    if search:
        search_lower = f"%{search.lower()}%"
        query = query.filter(
            or_(
                Rule.title.ilike(search_lower),
                Rule.description.ilike(search_lower),
                Rule.format.ilike(search_lower),
                Rule.author.ilike(search_lower),
                Rule.to_string.ilike(search_lower)
            )
        )


    if author:
        query = query.filter(Rule.author.ilike(f"%{author.lower()}%"))
    if rule_type:
        query = query.filter(Rule.format.ilike(f"%{rule_type.lower()}%"))  
    if source:    
        query = query.filter(Rule.source.ilike(f"%{source.lower()}%"))
    if sort_by == "newest":
        query = query.order_by(Rule.creation_date.desc())
    elif sort_by == "oldest":
        query = query.order_by(Rule.creation_date.asc())
    elif sort_by == "most_likes":
        query = query.order_by(Rule.vote_up.desc())
    elif sort_by == "least_likes":
        query = query.order_by(Rule.vote_down.desc())
    else:
        query = query.order_by(Rule.creation_date.desc())
    return query



def filter_rules_owner_github(search=None, author=None, sort_by=None, rule_type=None, source=None) -> Rule:
    """Filter the rules"""
    query = _active().filter(Rule.user_id == current_user.id)

    if search:
        search_lower = f"%{search.lower()}%"
        query = query.filter(
            or_(
                Rule.title.ilike(search_lower),
                Rule.description.ilike(search_lower),
                Rule.format.ilike(search_lower),
                Rule.author.ilike(search_lower),
                Rule.to_string.ilike(search_lower)
            )
        )
    
    if author:
        query = query.filter(Rule.author.ilike(f"%{author.lower()}%"))

    if rule_type:
        query = query.filter(Rule.format.ilike(f"%{rule_type.lower()}%"))  
    
    if source:    
        query = query.filter(Rule.source.ilike(f"%{source.lower()}%"))

    from app.features.rule.github_repo_core import git_source_filter
    query = query.filter(git_source_filter())

    # Tri
    if sort_by == "newest":
        query = query.order_by(Rule.creation_date.desc())
    elif sort_by == "oldest":
        query = query.order_by(Rule.creation_date.asc())
    elif sort_by == "most_likes":
        query = query.order_by(Rule.vote_up.desc())
    elif sort_by == "least_likes":
        query = query.order_by(Rule.vote_down.desc())
    else:
        query = query.order_by(Rule.creation_date.desc())

    return query




############################
#   Owner Request section  #
############################

def get_total_change_to_check() -> int:
    """Return the count of pending RuleEdit proposals for rules owned by current user."""
    return RuleEditProposal.query.join(Rule, RuleEditProposal.rule_id == Rule.id) \
        .filter(
            Rule.user_id == current_user.id,
            RuleEditProposal.status == "pending"
        ).count()

def get_total_change_to_check_admin() -> int:
    """Return the total count of all pending rule edit proposals (for admins)."""
    return RuleEditProposal.query.filter_by(status="pending").count()

########################
#    Comment section   #
########################

# CRUD

# Create

def add_comment_core(rule_id, content, user, parent_comment_id=None):
    if not content.strip():
        return False, "Comment cannot be empty."
    comment = Comment(
        uuid=str(uuid.uuid4()),
        rule_id=rule_id,
        user_id=user.id,
        user_name=user.first_name + " " + (user.last_name or ""),
        content=content.strip(),
        created_at=datetime.datetime.now(tz=datetime.timezone.utc),
        updated_at=datetime.datetime.now(tz=datetime.timezone.utc),
        parent_comment_id=parent_comment_id,
    )
    db.session.add(comment)
    db.session.commit()

    try:
        rule = _active().filter_by(id=rule_id).first()
        link = f'/rule/detail_rule/{rule_id}'
        from app.features.notification.notification_core import (
            notify_owner_new_comment, notify_followers_new_comment, notify_comment_reply)
        if rule:
            notify_owner_new_comment(rule.user_id, user.id, 'rule_comment', rule.title, link)
        notify_followers_new_comment(user.id, rule.title if rule else '', link, is_public=True)
        if parent_comment_id:
            parent = Comment.query.get(parent_comment_id)
            if parent:
                notify_comment_reply(parent.user_id, user.id, rule.title if rule else '', link)
    except Exception as _e:
        print(f"[rule_core] add_comment_core notification error: {_e}")

    return True, "Comment posted successfully."


def get_comment_by_id(comment_id) -> Comment | None:
    return Comment.query.get(comment_id)


def get_comments_for_rule(rule_id, page, user_id=None):
    """Paginated top-level comments (no replies) — mirrors bundle system."""
    pagination = (Comment.query
                  .filter_by(rule_id=rule_id, parent_comment_id=None)
                  .order_by(Comment.created_at.desc())
                  .paginate(page=page, per_page=10))
    return pagination, [c.to_json(user_id=user_id) for c in pagination.items]


def get_comment_page(page, rule_id) -> object:
    return Comment.query.filter_by(rule_id=rule_id).paginate(page=page, per_page=20, max_per_page=20)


def get_total_comments_count() -> int:
    return Comment.query.count()


def get_latest_comment_for_user_and_rule(user_id: int, rule_id: int) -> Comment | None:
    return Comment.query.filter_by(user_id=user_id, rule_id=rule_id).order_by(Comment.id.desc()).first()


def update_comment(comment_id, new_content) -> Comment | None:
    comment = get_comment_by_id(comment_id)
    if comment:
        comment.content = new_content
        comment.updated_at = datetime.datetime.now(tz=datetime.timezone.utc)
        db.session.commit()
    return comment


def delete_comment(comment_id) -> bool:
    comment = get_comment_by_id(comment_id)
    if comment:
        db.session.delete(comment)
        db.session.commit()
        return True
    return False


def add_reaction_to_rule_comment(comment_id, user_id, reaction_type):
    from app.core.db_class.comment import RuleCommentReaction
    comment = get_comment_by_id(comment_id)
    if not comment:
        return False, "Comment not found"

    existing = RuleCommentReaction.query.filter_by(
        comment_id=comment_id, user_id=user_id, reaction_type=reaction_type).first()

    if existing:
        # toggle off
        db.session.delete(existing)
        if reaction_type == 'like':
            comment.likes = max(0, (comment.likes or 0) - 1)
        elif reaction_type == 'dislike':
            comment.dislikes = max(0, (comment.dislikes or 0) - 1)
        db.session.commit()
        return True, f"Removed {reaction_type}"

    # remove opposite vote first
    if reaction_type in ('like', 'dislike'):
        opposite = 'dislike' if reaction_type == 'like' else 'like'
        opp = RuleCommentReaction.query.filter_by(
            comment_id=comment_id, user_id=user_id, reaction_type=opposite).first()
        if opp:
            db.session.delete(opp)
            if opposite == 'like':
                comment.likes = max(0, (comment.likes or 0) - 1)
            else:
                comment.dislikes = max(0, (comment.dislikes or 0) - 1)

    db.session.add(RuleCommentReaction(
        uuid=str(uuid.uuid4()),
        rule_id=comment.rule_id,
        comment_id=comment_id,
        user_id=user_id,
        reaction_type=reaction_type,
    ))
    if reaction_type == 'like':
        comment.likes = (comment.likes or 0) + 1
    elif reaction_type == 'dislike':
        comment.dislikes = (comment.dislikes or 0) + 1
    db.session.commit()
    return True, f"Added {reaction_type}"

###################
#   contributor   #
###################

# CRUD

# Create

def create_contribution(user_id, proposal_id) -> bool:
    """Add a user to the contributor"""
    if not user_id or not proposal_id:
        return False

    rule_id = get_rule_id_with_edit_disccuss(proposal_id)
    contribution = RuleEditContribution(user_id=user_id, proposal_id=proposal_id , rule_id=rule_id , created_at=datetime.datetime.now(tz=datetime.timezone.utc))
    db.session.add(contribution)
    db.session.commit()
    return True , contribution


def add_contributor(user_id, rule_id) -> bool:
    """Credit a user as a contributor to a rule with no edit proposal involved —
    e.g. an admin/non-owner directly editing the rule, or the previous owner
    right after an ownership transfer. No-op if already credited for this rule.
    """
    if not user_id or not rule_id:
        return False

    already = RuleEditContribution.query.filter_by(user_id=user_id, rule_id=rule_id).first()
    if already:
        return True

    contribution = RuleEditContribution(
        user_id=user_id, proposal_id=None, rule_id=rule_id,
        created_at=datetime.datetime.now(tz=datetime.timezone.utc),
    )
    db.session.add(contribution)
    db.session.commit()
    return True

# Read

def get_rule_id_with_edit_disccuss(proposal_id)-> id:
    """Get the id of the reel rule"""
    rule = get_rule_proposal(proposal_id)
    return rule.rule_id
def get_all_contributions_with_rule_id(rule_id) -> list:
    """
    Get all unique contributors for a given rule_id.
    """
    contributions = (
        RuleEditContribution.query
        .filter(RuleEditContribution.rule_id == rule_id)
        .all()
    )
    users_id = []
    seen_user_ids = set()
    for contribution in contributions:
        if contribution.user_id not in seen_user_ids:
            seen_user_ids.add(contribution.user_id)
            users_id.append(contribution)
    return users_id

#######################
#   Repport section   #
#######################

# CRUD

# Create

def create_repport(user_id, rule_id, message, reason):
    """Create a new report, unless an identical one already exists.
    Returns (report, is_new): is_new=False when a duplicate was found."""

    existing = RepportRule.query.filter_by(
        user_id=user_id,
        rule_id=rule_id,
        message=message,
        reason=reason
    ).first()

    if existing:
        return existing, False

    repport = RepportRule(
        user_id=user_id,
        rule_id=rule_id,
        message=message,
        reason=reason,
        created_at=datetime.datetime.now(datetime.timezone.utc)
    )
    db.session.add(repport)
    db.session.commit()
    return repport, True



# Read 

def get_repported_rule(page) -> RepportRule:
    """Get all the page for reported"""
    return RepportRule.query.paginate(
        page=page,
        per_page=20,
        max_per_page=20
    )

def get_total_repport_to_check_admin() -> int:
    """Get the total count of reports to check (admin view)"""
    return RepportRule.query.count()

def get_repport_by_id(repport_id) -> RepportRule:
    """Read a report by ID"""
    return RepportRule.query.get(repport_id)

# Delete

def delete_report(repport_id) -> bool:
    """Delete a repport"""
    repport = get_repport_by_id(repport_id)
    if not repport:
        return False
    db.session.delete(repport)
    db.session.commit()
    return True

#######################
#   history section   #
#######################

def create_rule_history(data: dict) -> bool:
    """Create a history entry for a rule update, unless it already exists. Returns the created RuleUpdateHistory.id or None if duplicate or error.

    Optional `old_snapshot`/`new_snapshot` (dicts from `rule_metadata_snapshot()`) and
    `change_type` ('created'|'content'|'metadata'|'ownership'|'mixed') are always stored
    as given.
    """
    try:
        rule_id = data.get("id")
        rule_title = data.get("title", "Unknown Title")
        success = data.get("success", False)
        message = data.get("message", "")
        new_content = data.get("new_content", "")
        old_content = data.get("old_content", "")
        change_type = data.get("change_type")


        if not data.get("manual_submit"):
            _submit_content = False
        else:
            _submit_content = data.get("manual_submit")

        rule = get_rule(rule_id)
        if rule:
            if data.get("analyzed_by_user_id") is not None:
                # Explicit override — needed by background jobs/connectors where
                # current_user isn't the one who actually made the change.
                user_id = data.get("analyzed_by_user_id")
            elif current_user:
                user_id = current_user.id
            else:
                user_id = rule.user_id

        # 'created'/'metadata'/'ownership' entries always carry identical
        # old_content/new_content (content never changes) and often an
        # identical static message ("Metadata updated", ...) — dedup on those
        # fields alone would treat every distinct metadata/ownership edit
        # after the first as a "duplicate" of it and silently drop it. The
        # old_snapshot/new_snapshot pair is what actually distinguishes them,
        # so skip the content/message dedup entirely for these change types.
        if change_type not in ("created", "metadata", "ownership"):
            existing_entry = RuleUpdateHistory.query.filter_by(
                rule_id=rule_id,
                rule_title=rule_title,
                success=success,
                message=message,
                new_content=new_content,
                old_content=old_content,
                analyzed_by_user_id=user_id,
            ).first()

            if existing_entry:
                return existing_entry.id


        history_entry = RuleUpdateHistory(
            rule_id=rule_id,
            rule_title=rule_title,
            success=success,
            message=message,
            new_content=new_content,
            old_content=old_content,
            analyzed_by_user_id=user_id,
            analyzed_at=datetime.datetime.now(tz=datetime.timezone.utc),
            manuel_submit=_submit_content,
            old_snapshot=data.get("old_snapshot"),
            new_snapshot=data.get("new_snapshot"),
            change_type=data.get("change_type"),
        )

        db.session.add(history_entry)
        db.session.commit()

        # Users who favorited it: only when the content really changed (issue #84)
        if success and (old_content or '') != (new_content or '') and change_type not in ("created", "metadata", "ownership"):
            try:
                from app.features.notification.notification_core import notify_favorite_rule_updated
                rule = _active().filter(Rule.id == rule_id).first()
                if rule:
                    notify_favorite_rule_updated(rule, actor_id=user_id, history_id=history_entry.id)
            except Exception:
                pass

        return history_entry.id

    except Exception as e:
        db.session.rollback()
        return None


def rule_metadata_snapshot(rule) -> dict:
    """Serialize the rule fields/tags that matter for a human-readable history diff.

    Used to detect and display changes that don't touch rule content at all —
    e.g. an admin reassigning the owner, or a title/tag edit — which the plain
    old_content/new_content diff can never show.
    """
    owner = User.query.get(rule.user_id) if rule.user_id else None
    tags = sorted(a.tag.name for a in rule.rule_tags_assocs if a.tag)

    try:
        cve_ids = json.loads(rule.cve_id) if rule.cve_id else []
        if not isinstance(cve_ids, list):
            cve_ids = []
    except (TypeError, ValueError):
        cve_ids = []

    attack_techniques = sorted(a.technique_id for a in rule.attack_assocs)

    return {
        "title": rule.title,
        "author": rule.author,
        "owner_id": rule.user_id,
        "owner_name": (f"{owner.first_name} {owner.last_name}".strip() if owner else None),
        "license": rule.license,
        "description": rule.description,
        "status": rule.status,
        "format": rule.format,
        "version": rule.version,
        "source": rule.source,
        "original_uuid": rule.original_uuid,
        "tags": tags,
        "cve_ids": sorted(cve_ids),
        "attack_techniques": attack_techniques,
    }


_SNAPSHOT_FIELD_LABELS = {
    "title":         "Title",
    "author":        "Author",
    "license":       "License",
    "description":   "Description",
    "status":        "Status",
    "format":        "Format",
    "version":       "Version",
    "source":        "Source",
    "original_uuid": "Original UUID",
}

_SNAPSHOT_LIST_FIELD_LABELS = {
    "tags":              "Tags",
    "cve_ids":           "Vulnerabilities",
    "attack_techniques": "ATT&CK techniques",
}


def diff_rule_snapshots(old_snapshot, new_snapshot) -> list:
    """Turn two `rule_metadata_snapshot()` dicts into a list of human-readable
    field changes — so the frontend can render "Owner: X -> Y" style rows
    instead of ever having to parse/display raw JSON.
    """
    if not old_snapshot or not new_snapshot:
        return []

    changes = []
    for field, label in _SNAPSHOT_FIELD_LABELS.items():
        old_val = old_snapshot.get(field)
        new_val = new_snapshot.get(field)
        if old_val != new_val:
            changes.append({"field": field, "label": label, "type": "scalar", "old": old_val, "new": new_val})

    if old_snapshot.get("owner_id") != new_snapshot.get("owner_id"):
        def _owner_label(snap):
            return snap.get("owner_name") or (f"user #{snap['owner_id']}" if snap.get("owner_id") else "—")
        changes.insert(0, {
            "field": "owner", "label": "Owner", "type": "scalar",
            "old": _owner_label(old_snapshot), "new": _owner_label(new_snapshot),
        })

    for field, label in _SNAPSHOT_LIST_FIELD_LABELS.items():
        old_set = set(old_snapshot.get(field) or [])
        new_set = set(new_snapshot.get(field) or [])
        if old_set != new_set:
            changes.append({
                "field": field, "label": label, "type": "list",
                "added": sorted(new_set - old_set),
                "removed": sorted(old_set - new_set),
            })

    return changes


# Internal RuleUpdateHistory.message values that read fine in logs/dedup
# queries but are too terse for the history UI — mapped to a full sentence.
# Anything not in this map (dynamic messages like "Ownership transferred to
# X", or connector/GitHub sync messages) is already a proper sentence and
# passes through unchanged.
_MESSAGE_DISPLAY_OVERRIDES = {
    "accepted":                     "Content changes were reviewed and accepted.",
    "simple edit":                  "A content edit was submitted.",
    "Rule created":                 "Rule created.",
    "Metadata updated":             "Rule metadata was updated.",
    "Tags/vulnerabilities updated": "Tags and vulnerabilities were updated.",
}


def humanize_history_message(message: str) -> str:
    """Turn a RuleUpdateHistory.message value into a display-friendly sentence.
    Falsy input passes through unchanged so callers keep their own empty-value fallback."""
    if not message:
        return message
    return _MESSAGE_DISPLAY_OVERRIDES.get(message, message)


def was_last_history_manuel(rule_id):
    """
    Return True if the last history entry for the given rule_id was a manual submission, False otherwise.
    """
    history_rule = RuleUpdateHistory.query.filter_by(rule_id=rule_id)\
                                          .order_by(RuleUpdateHistory.id.desc())\
                                          .first()
    if history_rule and history_rule.manuel_submit:
        return True
    return False

def manage_history_rule(rule_id: int, manual_submit: bool) -> bool:
    """Set the manual_submit flag on the last history entry for the given rule."""
    history_rule = RuleUpdateHistory.query.filter_by(rule_id=rule_id)\
                                          .order_by(RuleUpdateHistory.id.desc())\
                                          .first()
    if not history_rule:
        return False

    history_rule.manuel_submit = manual_submit
    db.session.commit()
    return history_rule.manuel_submit

def get_history_rule_by_id(history_id):
    """Return an history for a rule by id"""
    return RuleUpdateHistory.query.get(history_id)


def get_history_rule_(page, rule_id, per_page) -> list:
    """Get all meaningful version-history entries for a rule — accepted content
    edits, plus creation/ownership/metadata changes — paginated."""
    return RuleUpdateHistory.query.filter(
        RuleUpdateHistory.rule_id == rule_id,
        RuleUpdateHistory.success == True,
        or_(
            RuleUpdateHistory.message == "accepted",
            RuleUpdateHistory.change_type.in_(["created", "ownership", "metadata", "mixed"]),
        ),
    ).paginate(page=page, per_page=per_page, max_per_page=per_page)


# change_type values that are never a pending GitHub-update decision awaiting
# accept/reject — they're plain history records (creation, metadata edit,
# ownership transfer) that never enter the accepted/rejected life cycle at
# all, so a naive "message not in (accepted, rejected)" filter would treat
# them as permanently pending. Excluded from both queries below.
_NON_PENDING_CHANGE_TYPES = ('created', 'metadata', 'ownership')


def get_old_rule_choice(page , search=None) -> list:
    """Get all the old choice to make"""
    base_filters = [
        RuleUpdateHistory.message != "accepted",
        RuleUpdateHistory.message != "rejected",
        or_(
            RuleUpdateHistory.change_type.is_(None),
            RuleUpdateHistory.change_type.notin_(_NON_PENDING_CHANGE_TYPES),
        ),
    ]
    if current_user.is_admin():
        query = RuleUpdateHistory.query.filter(*base_filters)
    else:
        query = RuleUpdateHistory.query.filter(
            *base_filters, RuleUpdateHistory.analyzed_by_user_id == current_user.id
        )
    if search:
        query = query.filter(RuleUpdateHistory.rule_title.ilike(f"%{search}%"))
    return query.paginate(page=page, per_page=20, max_per_page=20)


def _pending_updates_base_query(search=None, rule_format=None, repo=None, state=None, checked_by=None):
    """Shared filter behind every "pending GitHub update" listing/bulk-action
    below — same rule as get_old_rule_choice's base_filters, plus an optional
    Rule.format join-filter for the Pending Updates page's format dropdown.
    state 'ready' (new content found) | 'failed'; checked_by = who ran the check (admins only)."""
    base_filters = [
        RuleUpdateHistory.message != "accepted",
        RuleUpdateHistory.message != "rejected",
        or_(
            RuleUpdateHistory.change_type.is_(None),
            RuleUpdateHistory.change_type.notin_(_NON_PENDING_CHANGE_TYPES),
        ),
    ]
    if current_user.is_admin():
        query = RuleUpdateHistory.query.filter(*base_filters)
    else:
        query = RuleUpdateHistory.query.filter(
            *base_filters, RuleUpdateHistory.analyzed_by_user_id == current_user.id
        )
    if search:
        query = query.filter(RuleUpdateHistory.rule_title.ilike(f"%{search}%"))
    ready = and_(RuleUpdateHistory.success.is_(True), RuleUpdateHistory.new_content.isnot(None))
    if state == 'ready':
        query = query.filter(ready)
    elif state == 'failed':
        query = query.filter(~ready)
    if checked_by and current_user.is_admin():
        query = query.filter(RuleUpdateHistory.analyzed_by_user_id == checked_by)
    if rule_format or repo:
        query = query.join(Rule, Rule.id == RuleUpdateHistory.rule_id)
        if rule_format:
            query = query.filter(Rule.format == rule_format)
        if repo:
            query = query.filter(Rule.source == repo)
    return query


_PENDING_UPDATES_SORTABLE = {
    'rule_title':   RuleUpdateHistory.rule_title,
    'analyzed_at':  RuleUpdateHistory.analyzed_at,
    'success':      RuleUpdateHistory.success,
}


def get_pending_updates_page(page: int = 1, per_page: int = 20, search: str = None,
                              rule_format: str = None, sort: str = None, direction: str = None,
                              repo: str = None, state: str = None, checked_by: int = None):
    """Paginated feed for the Pending Updates page's DataTable (fetchUrl
    contract: page/per_page/search/sort/dir -> {items, total, total_pages})."""
    query = _pending_updates_base_query(search=search, rule_format=rule_format, repo=repo, state=state, checked_by=checked_by)
    sort_col = _PENDING_UPDATES_SORTABLE.get(sort, RuleUpdateHistory.analyzed_at)
    query = query.order_by(sort_col.desc() if direction != 'asc' else sort_col.asc())
    return query.paginate(page=page, per_page=min(per_page or 20, 100), max_per_page=100)


def get_pending_updates_stats() -> dict:
    """Counts for the Pending Updates KPIs: total, ready (new content
    found), failed, rules / repositories concerned, and per format."""
    query = _pending_updates_base_query()
    total = query.count()
    ready = query.filter(RuleUpdateHistory.success.is_(True),
                         RuleUpdateHistory.new_content.isnot(None)).count()
    joined = query.join(Rule, Rule.id == RuleUpdateHistory.rule_id)
    rules = joined.with_entities(func.count(func.distinct(Rule.id))).scalar() or 0
    repos = joined.with_entities(func.count(func.distinct(Rule.source))).scalar() or 0
    by_format = [
        {"format": fmt or "", "count": count}
        for fmt, count in joined.with_entities(Rule.format, func.count(RuleUpdateHistory.id))
                                 .group_by(Rule.format).order_by(func.count(RuleUpdateHistory.id).desc()).all()
    ]
    return {"total": total, "ready": ready, "failed": total - ready,
            "rules": rules, "repositories": repos, "by_format": by_format}


def get_pending_updates_by_repo() -> list:
    """Repositories that changed since their rules were imported: one row per
    rule source with its pending updates (total / ready), rules concerned,
    formats and the last check — the "Out-of-date repositories" panel."""
    from app.core.db_class.git import GithubRepo
    ready_expr = case((and_(RuleUpdateHistory.success.is_(True),
                            RuleUpdateHistory.new_content.isnot(None)), 1), else_=0)
    rows = (_pending_updates_base_query()
            .join(Rule, Rule.id == RuleUpdateHistory.rule_id)
            .with_entities(Rule.source,
                           func.count(RuleUpdateHistory.id),
                           func.sum(ready_expr),
                           func.count(func.distinct(Rule.id)),
                           func.max(RuleUpdateHistory.analyzed_at),
                           func.max(Rule.git_provider),
                           func.max(Rule.branch))
            .group_by(Rule.source)
            .order_by(func.count(RuleUpdateHistory.id).desc())
            .all())
    formats = {}
    for src, fmt in (_pending_updates_base_query()
                     .join(Rule, Rule.id == RuleUpdateHistory.rule_id)
                     .with_entities(Rule.source, Rule.format).distinct().all()):
        if fmt:
            formats.setdefault(src, []).append(fmt)
    known = {r.url for r in GithubRepo.query.filter(
        GithubRepo.url.in_([r[0] for r in rows if r[0]])).with_entities(GithubRepo.url).all()} if rows else set()
    return [{
        "source": src or "",
        "pending": total,
        "ready": int(ready or 0),
        "rules": rules,
        "last_check": last.strftime('%Y-%m-%d %H:%M') if last else None,
        "git_provider": provider,
        "branch": branch,
        "formats": sorted(formats.get(src, [])),
        "has_detail_page": src in known,
    } for src, total, ready, rules, last, provider, branch in rows]


def get_pending_updates_ids(search: str = None, rule_format: str = None, repo: str = None,
                            state: str = None, checked_by: int = None) -> list:
    """Every id currently matching the Pending Updates filters — used to
    resolve the DataTable's 'ALL' bulk-action sentinel (select all N items
    matching the current filter, not just the current page)."""
    return [row.id for row in _pending_updates_base_query(search=search, rule_format=rule_format, repo=repo,
                                                          state=state, checked_by=checked_by)
            .with_entities(RuleUpdateHistory.id).all()]


def pending_updates_facet(field: str, filters: dict) -> list:
    """Values of one filter of the Pending updates page (v2) with their count, among the updates matching
    every OTHER filter — a menu only offers what the list would show. field 'format' | 'repo' | 'state' | 'who'.
    Returns [{value, count}] (+ label / avatar for 'who'), most frequent first."""
    f = {k: v for k, v in (filters or {}).items() if k != field}
    q = _pending_updates_base_query(search=f.get('search'), rule_format=f.get('format'), repo=f.get('repo'),
                                    state=f.get('state'), checked_by=f.get('who'))
    if field == 'state':
        ready = and_(RuleUpdateHistory.success.is_(True), RuleUpdateHistory.new_content.isnot(None))
        out = [{"value": "ready", "count": q.filter(ready).count()}, {"value": "failed", "count": q.filter(~ready).count()}]
    elif field == 'who':
        if not current_user.is_admin():
            return []
        from app.core.db_class.user import User
        rows = (q.join(User, User.id == RuleUpdateHistory.analyzed_by_user_id)
                 .with_entities(User.id, User.first_name, User.last_name, func.count(RuleUpdateHistory.id))
                 .group_by(User.id, User.first_name, User.last_name).all())
        users = {u.id: u for u in User.query.filter(User.id.in_([r[0] for r in rows])).all()} if rows else {}
        out = [{"value": str(uid), "count": n, "label": f"{first or ''} {last or ''}".strip() or f"User {uid}",
                "user_id": uid, "avatar": users[uid].get_avatar_url() if uid in users else None}
               for uid, first, last, n in rows]
    elif field in ('format', 'repo'):
        col = Rule.format if field == 'format' else Rule.source
        if not (f.get('format') or f.get('repo')):   # the base query joins Rule only when it filters on it
            q = q.join(Rule, Rule.id == RuleUpdateHistory.rule_id)
        out = [{"value": v, "count": n} for v, n in q.with_entities(col, func.count(RuleUpdateHistory.id)).group_by(col).all()]
    else:
        return []
    out = [r for r in out if r["value"] and r["count"]]
    out.sort(key=lambda r: -r["count"])
    return out


def accept_update_history(history_id: int) -> tuple[bool, str]:
    """Apply one pending update: writes history.new_content onto the live
    rule and marks the history row 'accepted' — same logic the single-row
    Accept button on the Pending Updates page already used, extracted here
    so bulk/background-job callers share it instead of re-deriving it."""
    history = RuleUpdateHistory.query.get(history_id)
    if not history:
        return False, 'Not found'
    if history.message in ('accepted', 'rejected'):
        return True, history.message

    rule = get_rule(history.rule_id)
    if not rule:
        return False, 'Rule not found'

    validation = verify_rule_syntaxe(rule, history.new_content)
    if not validation or not validation.ok:
        history.message = 'rejected'
        db.session.commit()
        return False, 'Invalid syntax'

    rule.to_string = history.new_content
    history.message = 'accepted'
    db.session.commit()
    return True, 'accepted'


def reject_update_history(history_id: int) -> tuple[bool, str]:
    history = RuleUpdateHistory.query.get(history_id)
    if not history:
        return False, 'Not found'
    if history.message not in ('accepted', 'rejected'):
        history.message = 'rejected'
        db.session.commit()
    return True, 'rejected'


def delete_update_history(history_id: int) -> bool:
    """Removes the pending-update entry itself (no accept/reject decision
    recorded) — for the Delete bulk action, distinct from Reject."""
    history = RuleUpdateHistory.query.get(history_id)
    if not history:
        return False
    db.session.delete(history)
    db.session.commit()
    return True


def get_update_pending():
    """Number of pending git updates, same scope as the Pending Updates page
    (every one for an admin, the user's own otherwise) — the navbar badge."""
    return _pending_updates_base_query().count()

#####################
#   Format rules    #
#####################

def get_all_rule_format():
    """Return all rule formats sorted alphabetically, excluding 'no format'."""
    counts = dict(
        db.session.query(
            func.lower(func.trim(Rule.format)),
            func.count(Rule.id)
        )
        .group_by(func.lower(func.trim(Rule.format)))
        .all()
    )

    formats = (
        FormatRule.query
        .filter(FormatRule.name != 'no format')
        .order_by(FormatRule.name.asc())
        .all()
    )

    result = []
    for fmt in formats:
        data = fmt.to_json_light()  
        data['number_of_rule_with_this_format'] = counts.get(fmt.name.lower(), 0)
        result.append(data)

    return result

# def get_last_cve_rules(limit: int = 12) -> list:
#    
#     return (
#         Rule.query
#         .filter(
#             Rule.cve_id.isnot(None),
#             ~Rule.cve_id.in_(['', '[]', 'null', '[""]'])
#         )
#         .order_by(Rule.last_modif.desc())
#         .limit(limit)
#         .all()
#     )


def get_last_cve_rules(limit: int = 12) -> list:

    def extract_max_cve_year(rule):
        if not rule.cve_id:
            return 0
        years = re.findall(r'CVE-(\d{4})-', rule.cve_id, re.IGNORECASE)
        return max((int(y) for y in years), default=0)

    rules = (
        _active()
        .filter(
            Rule.cve_id.isnot(None),
            ~Rule.cve_id.in_(['', '[]', 'null', '[""]'])
        )
        .all()
    )

    rules.sort(
        key=lambda r: (extract_max_cve_year(r), r.last_modif or datetime.datetime.min),
        reverse=True
    )

    return rules[:limit]

def get_all_rule_format_with_count():
    """Return formats as dicts with rule count — for API use only."""
    from sqlalchemy import func
    counts = dict(
        db.session.query(
            func.lower(func.trim(Rule.format)),
            func.count(Rule.id)
        )
        .group_by(func.lower(func.trim(Rule.format)))
        .all()
    )
    formats = get_all_rule_format()
    result = []
    for fmt in formats:
        data = fmt.to_json_light()
        data['number_of_rule_with_this_format'] = counts.get(fmt.name.lower(), 0)
        result.append(data)
    return result


def get_formats_overview():
    """Every known format with its catalog description (format_catalog.py) and
    its number of active rules — for the public "Rule formats" page. Formats
    are those registered in FormatRule plus any format still used by a rule;
    sorted by rule count, 'no format' last."""
    from app.features.rule.rule_format.format_catalog import get_format_info
    counts = dict(
        _active()
        .with_entities(func.lower(func.trim(Rule.format)), func.count(Rule.id))
        .group_by(func.lower(func.trim(Rule.format)))
        .all()
    )
    executable = {
        (f.name or '').strip().lower(): f.can_be_execute
        for f in FormatRule.query.all()
    }
    names = {n for n in set(executable) | set(counts) if n}
    formats = []
    for name in names:
        info = get_format_info(name)
        info['rule_count'] = counts.get(name, 0)
        info['can_be_execute'] = bool(executable.get(name, False))
        formats.append(info)
    formats.sort(key=lambda f: (f['key'] == 'no format', -f['rule_count'], f['key']))
    return formats


def get_all_rule_format_page(page):
    """Get all rule format in page (20 per pages)"""
    return FormatRule.query.paginate(page=page, per_page=20, error_out=False)


def get_rule_format_with_id(id):
    """Get the rule format with id"""
    return FormatRule.query.get(id)

def add_format_rule(format_name: str, user_id: int, can_be_execute: bool) -> tuple[bool, str]:
        existing_format = FormatRule.query.filter_by(name=format_name).first()
        if existing_format:
            return False, "This format name already exists."

        new_format = FormatRule(
            name=format_name.strip(),
            user_id=user_id,
            creation_date=datetime.datetime.now(tz=datetime.timezone.utc),
            can_be_execute=can_be_execute
        )

        db.session.add(new_format)
        db.session.commit()

        return True, "Format created successfully!"

def delete_format(id):
    """Check admin user somewhere before calling this function"""

    format_rule = FormatRule.query.get(id)
    if not format_rule:
        return False

    try:
        db.session.delete(format_rule)
        db.session.commit()
        return True
    except Exception as e:
        db.session.rollback()
        return False

def get_all_rule_with_this_format(format_name):
    """Get all rules using the given format name (case-insensitive)"""
    return Rule.query.filter(Rule.format.ilike(format_name)).all()

def get_all_format() -> list[dict]:
    """
    Get all rule formats from the database.

    Returns:
        list[dict]: list of formats with their attributes and rule count.
    """
    formats = FormatRule.query.all()
    return [fmt.to_json() for fmt in formats]

def get_all_github_urls_matching(search: str = None, search_field: str = 'url', format_filter: str = None, author_filter: str = None, provider_filter: str = None):
    """Unpaginated list of distinct git repository URLs (any host) matching
    the same filters as get_optimized_github_data — backs 'select all N
    matching this filter' bulk actions (Sync Schedule repo picker), where the
    full matching set (not just the current page) must be resolved server-side."""
    author_expr = func.substring(Rule.source, r'^https?://[^/]+/([^/]+)')
    query = db.session.query(Rule.source.label("url")).filter(
        _git_source_filter(), Rule.is_deleted == False
    )

    if format_filter:
        query = query.filter(Rule.format == format_filter)
    if author_filter:
        query = query.filter(author_expr.ilike(f"%{author_filter}%"))
    if provider_filter:
        query = query.filter(Rule.git_provider == provider_filter)
    if search:
        if search_field == 'url':
            query = query.filter(Rule.source.ilike(f"%{search}%"))
        else:
            query = query.filter(
                or_(
                    Rule.source.ilike(f"%{search}%"),
                    Rule.format.ilike(f"%{search}%"),
                    Rule.title.ilike(f"%{search}%")
                )
            )

    query = query.group_by(Rule.source)
    return [row.url for row in query.all()]


# Shared by get_optimized_github_data() and the facet-usage helpers below —
# a repo's rules are whatever matches this against Rule.source.


def _circl_keywords():
    from app.core.utils.app_settings import get_setting
    conf = get_setting('git.org_badge') or {}
    return [k.strip().lower() for k in (conf.get('keywords') or []) if isinstance(k, str) and k.strip()]


def has_circl_badge(repo):
    """CIRCL badge of a git repository: the admin's choice, else its url or author holds a keyword."""
    if repo.circl_badge is not None:
        return repo.circl_badge
    text = f"{repo.url or ''} {repo.author or ''}".lower()
    return any(k in text for k in _circl_keywords())


def circl_badge_expr():
    """SQL version of has_circl_badge(), for the CIRCL filter."""
    from sqlalchemy import false
    auto = or_(*[or_(GithubRepo.url.ilike(f"%{k}%"), GithubRepo.author.ilike(f"%{k}%")) for k in _circl_keywords()]) \
        if _circl_keywords() else false()
    return or_(GithubRepo.circl_badge == True, and_(GithubRepo.circl_badge.is_(None), auto))


def set_circl_badge(url, value):
    """Admin: force the badge on (True) / off (False), or back to automatic (None)."""
    repo = GithubRepo.query.filter_by(url=url).first()
    if not repo:
        return None
    repo.circl_badge = value
    db.session.commit()
    reset_org_badge_owners()
    return repo


_ORG_BADGE_KEY = 'org_badge_owners'


def org_badge_owners() -> dict:
    """Who carries the organisation badge (setting git.org_badge, CIRCL by default) on rules:
    only the git repositories with the badge (Git Sources). Being a member of the organisation
    does not put the badge on a user's own rules.
    {"label", "logo", "urls": [...]} — cached, reset when a badge changes."""
    from app import cache
    try:
        hit = cache.get(_ORG_BADGE_KEY)
        if hit is not None and "user_ids" not in hit:
            return hit
    except Exception:
        hit = None
    from app.core.utils.app_settings import get_setting
    conf = get_setting('git.org_badge') or {}
    label = conf.get('label') or 'Organisation'
    logo = conf.get('logo') or ''
    if logo and not logo.lower().startswith('https://'):
        logo = '/static/' + logo.lstrip('/').removeprefix('static/')
    urls = [r.url for r in GithubRepo.query.filter(circl_badge_expr()).all() if r.url]
    data = {"label": label, "logo": logo, "urls": urls}
    try:
        cache.set(_ORG_BADGE_KEY, data, timeout=600)
    except Exception:
        pass
    return data


def reset_org_badge_owners():
    try:
        from app import cache
        cache.delete(_ORG_BADGE_KEY)
    except Exception:
        pass


def rule_org_badge(rule):
    """{"label", "logo"} when this rule carries the organisation badge, else None."""
    if not rule:
        return None
    data = org_badge_owners()
    if rule.source and rule.source in data["urls"]:
        return {"label": data["label"], "logo": data["logo"]}
    return None


def get_optimized_github_data(page: int = 1, search: str = None, search_field: str = 'url', format_filter: str = None, author_filter: str = None, author_names: list = None, editor_names: list = None, license_filter: str = None, conflicts_only: bool = False, sort: str = None, sort_dir: str = 'asc', provider_filter: str = None, circl_only: bool = False, quality_filter: str = None, per_page: int = 20, favorites_of: int = None, include_private: bool = False, private_only: bool = False):
    """Paginates AND filters/sorts entirely off GithubRepo (a small,
    incrementally-synced table — see github_repo_core.py) instead of
    running a live GROUP BY / per-rule scan over the whole Rule table.
    format/license/cve_count/conflicts all live directly on GithubRepo now
    (format_counts/license_counts/cve_count/conflict_count), so those
    filters and the cve_count sort are plain WHERE/ORDER BY on this table —
    no Rule query at all for them.

    editor_names is the one exception left touching Rule (via an EXISTS
    semi-join) — which Rulezet user owns a rule is inherently per-rule
    data, not something GithubRepo aggregates; same for the free-text
    title search when search_field != 'url'."""
    from sqlalchemy import func, exists

    # Rule.source is stored without a trailing ".git" — a URL pasted straight
    # from GitHub's own "Clone" button has one, which otherwise never matches
    # anything even though the repo is right there.
    if search:
        search = search.strip().rstrip('/')
        if search.lower().endswith('.git'):
            search = search[:-4]

    query = GithubRepo.query

    if format_filter:
        # .as_integer() > 0 rather than [key].isnot(None): on SQLite the
        # generic JSON comparator wraps a missing key in JSON_QUOTE(), which
        # turns SQL NULL into the *string* "null" — so isnot(None) is always
        # true there. as_integer() casts before that happens and behaves
        # identically on Postgres.
        query = query.filter(GithubRepo.format_counts[format_filter].as_integer() > 0)

    if author_filter and author_filter != "":
        query = query.filter(GithubRepo.author.ilike(f"%{author_filter}%"))

    # author_names/editor_names come from MultiPersonFilter — exact names
    # picked from get_github_authors_usage()/get_github_editors_usage(),
    # not free text, hence .in_() rather than ILIKE.
    if author_names:
        query = query.filter(GithubRepo.author.in_(author_names))

    if editor_names:
        editor_col = func.coalesce(User.username, func.concat(User.first_name, ' ', User.last_name))
        query = query.filter(exists().where(and_(
            Rule.source == GithubRepo.url, Rule.is_deleted == False,
            Rule.user_id == User.id, editor_col.in_(editor_names)
        )))

    if provider_filter:
        query = query.filter(GithubRepo.git_provider == provider_filter)

    if license_filter:
        query = query.filter(GithubRepo.license_counts[license_filter].as_integer() > 0)

    if search:
        if search_field == 'url':
            query = query.filter(or_(GithubRepo.url.ilike(f"%{search}%"),
                                     GithubRepo.description.ilike(f"%{search}%")))
        else:
            query = query.filter(or_(
                GithubRepo.url.ilike(f"%{search}%"),
                GithubRepo.description.ilike(f"%{search}%"),
                exists().where(and_(
                    Rule.source == GithubRepo.url, Rule.is_deleted == False,
                    or_(Rule.format.ilike(f"%{search}%"), Rule.title.ilike(f"%{search}%"))
                ))
            ))

    if conflicts_only:
        query = query.filter(GithubRepo.conflict_count > 0)

    if circl_only:
        query = query.filter(circl_badge_expr())

    if not include_private:  # private sources: admins and git managers only
        query = query.filter(GithubRepo.is_private.is_(False))
    elif private_only:
        query = query.filter(GithubRepo.is_private.is_(True))

    if favorites_of:  # the user's favourite sources only (git_repo_favorite)
        from app.core.db_class.git import GitRepoFavorite
        query = query.filter(GithubRepo.id.in_(
            db.session.query(GitRepoFavorite.repo_id).filter(GitRepoFavorite.user_id == favorites_of)))

    # quality band of the source (same thresholds as the badge colours in githubSelectionTable.js)
    q = GithubRepo.quality_score
    quality_bands = {'excellent': q >= 80, 'good': and_(q >= 60, q < 80), 'fair': and_(q >= 40, q < 60),
                     'poor': q < 40, 'none': q.is_(None)}
    if quality_filter in quality_bands:
        query = query.filter(quality_bands[quality_filter])

    if sort in ('url', 'author', 'rule_count', 'cve_count', 'quality_score', 'stars', 'pushed_at'):
        sort_column = getattr(GithubRepo, sort)
    else:
        sort_column = GithubRepo.url
    order_expr = sort_column.desc() if sort_dir == 'desc' else sort_column.asc()
    if sort in ('quality_score', 'stars', 'pushed_at'):
        order_expr = order_expr.nullslast()       # never scored at the end, either way
    query = query.order_by(order_expr)

    per_page = min(max(int(per_page or 20), 10), 100)
    pagination = query.paginate(page=page, per_page=per_page)

    urls = [row.url for row in pagination.items]

    # Batched: this used to run 2 extra ILIKE-scan queries PER row (40 for a
    # single page of 20), which dominated this endpoint's response time.
    # One query per result type instead, matched back to each url in Python
    # (each ordered newest-first, so the first match found per url is still
    # the same "latest" result the old per-row .first() picked).
    last_imports_by_url = {}
    last_updates_by_url = {}
    if urls:
        importer_rows = (
            ImporterResult.query
            .filter(or_(*[ImporterResult.info.ilike(f"%{u}%") for u in urls]))
            .order_by(ImporterResult.query_date.desc())
            .all()
        )
        for r in importer_rows:
            info_lower = (r.info or '').lower()
            for u in urls:
                if u not in last_imports_by_url and u.lower() in info_lower:
                    last_imports_by_url[u] = r

        update_rows = (
            UpdateResult.query
            .filter(or_(*[
                or_(UpdateResult.info.ilike(f"%{u}%"), UpdateResult.repo_sources.ilike(f"%{u}%"))
                for u in urls
            ]))
            .order_by(UpdateResult.query_date.desc())
            .all()
        )
        for r in update_rows:
            info_lower    = (r.info or '').lower()
            sources_lower = (r.repo_sources or '').lower()
            for u in urls:
                if u not in last_updates_by_url and (u.lower() in info_lower or u.lower() in sources_lower):
                    last_updates_by_url[u] = r

    github_data = []
    for repo in pagination.items:
        url = repo.url
        last_import = last_imports_by_url.get(url)
        last_update = last_updates_by_url.get(url)
        branch_names = sorted(b for b in (repo.branch_counts or {}).keys() if b)

        base_row = {
            **repo.meta_json(),
            "uuid": repo.uuid,
            "registered_at": repo.created_at.strftime('%Y-%m-%d %H:%M') if repo.created_at else None,
            "format_counts": repo.format_counts or {},
            "url": url,
            "git_provider": repo.git_provider,
            "author": repo.author,
            "formats": sorted((repo.format_counts or {}).keys()),
            "licenses": sorted((repo.license_counts or {}).keys()),
            "branches": branch_names,
            "cve_count": repo.cve_count,
            "quality_score": repo.quality_score,
            "quality_computed_at": repo.quality_computed_at.strftime('%Y-%m-%d %H:%M') if repo.quality_computed_at else None,
            "has_conflicts": repo.conflict_count > 0,
            "circl": has_circl_badge(repo),
            "circl_badge": repo.circl_badge,
            "last_import": {
                "date": last_import.query_date.strftime('%Y-%m-%d %H:%M') if last_import else None,
                "url_imported": "/rule/import_loading/"+ last_import.uuid if last_import else None,
                "imported": last_import.imported if last_import else 0,
                "bad_rules": last_import.bad_rules if last_import else 0,
                "total": last_import.total if last_import else 0
            } if last_import else None,
            "last_update": {
                "date": last_update.query_date.strftime('%Y-%m-%d %H:%M') if last_update else None,
                "updated": last_update.updated if last_update else 0,
                "url_updated": "/rule/update_loading/"+ last_update.uuid if last_update else None,
                "new_rules_count": len(last_update.new_rules) if last_update else 0,
                "found": last_update.found if last_update else 0
            } if last_update else None
        }

        # A repo imported from more than one branch gets one row per branch
        # (same url/name, its own rule_count) instead of one row hiding a
        # combined total — the two rows are visually "linked" purely by
        # showing the same url, distinguished only by a branch badge.
        if len(branch_names) > 1:
            for branch_name in branch_names:
                github_data.append({
                    **base_row,
                    "branch": branch_name,
                    "rule_count": (repo.branch_counts or {}).get(branch_name, 0),
                })
        else:
            github_data.append({
                **base_row,
                "branch": branch_names[0] if branch_names else None,
                "rule_count": repo.rule_count,
            })

    return github_data, pagination.total, pagination.pages


def _visible_repos(query, include_private: bool):
    """Private sources are for admins and git managers: never a trace of them in the menus and counts of others."""
    return query if include_private else query.filter(GithubRepo.is_private.is_(False))


def get_github_authors_usage(search_query: str = None, include_private: bool = False):
    """Distinct GitHub repo owners with rule counts, summed straight off
    GithubRepo (author + rule_count are already tracked there — see
    github_repo_core.py) instead of a live regex-extract scan over Rule —
    feeds the Author mode of MultiPersonFilter on the GitHub Sources page."""
    query = (
        db.session.query(GithubRepo.author.label('author'), func.sum(GithubRepo.rule_count).label('count'))
        .filter(GithubRepo.author.isnot(None))
    )
    query = _visible_repos(query, include_private)
    if search_query:
        query = query.filter(GithubRepo.author.ilike(f'%{search_query}%'))

    rows = query.group_by(GithubRepo.author).order_by(func.sum(GithubRepo.rule_count).desc()).all()
    return [{"name": r.author, "count": r.count} for r in rows if r.author]


def _git_source_filter():
    from app.features.rule.github_repo_core import git_source_filter
    return git_source_filter()


def get_github_editors_usage(search_query: str = None):
    """Distinct Rulezet users who own rules imported from a git repo, with
    counts — feeds the Editor mode of MultiPersonFilter on the same page."""
    editor_col = func.coalesce(User.username, func.concat(User.first_name, ' ', User.last_name))
    query = (
        db.session.query(editor_col.label('name'), func.count(Rule.id).label('count'))
        .join(User, User.id == Rule.user_id)
        .filter(_git_source_filter(), Rule.is_deleted == False)
    )

    if search_query:
        query = query.filter(editor_col.ilike(f'%{search_query}%'))

    rows = query.group_by(editor_col).order_by(func.count(Rule.id).desc()).all()
    return [{"name": r.name, "count": r.count} for r in rows]


def get_github_licenses_usage(include_private: bool = False):
    """Distinct licenses in use across GitHub-sourced rules, with counts —
    summed from GithubRepo.license_counts (already tracked per repo)
    instead of a live scan over Rule. Feeds the License filter on the
    GitHub Sources page. GithubRepo is small (one row per repo), so
    summing its per-repo license_counts dicts in Python is cheap and
    avoids a DB-side JSON-unnest just for this."""
    totals = {}
    for (license_counts,) in _visible_repos(db.session.query(GithubRepo.license_counts), include_private).all():
        for name, count in (license_counts or {}).items():
            totals[name] = totals.get(name, 0) + count
    return [{"name": name, "count": count}
            for name, count in sorted(totals.items(), key=lambda kv: kv[1], reverse=True)]


def get_github_providers_usage(include_private: bool = False):
    """[{name, label, icon, count}] — repositories per git host type."""
    from app.features.rule.rule_format.utils_format.git_provider import PROVIDER_LABELS, PROVIDER_ICONS
    rows = (_visible_repos(db.session.query(GithubRepo.git_provider, func.count(GithubRepo.id)), include_private)
            .group_by(GithubRepo.git_provider).all())
    return [{"name": p, "label": PROVIDER_LABELS.get(p, p), "icon": PROVIDER_ICONS.get(p), "count": c}
            for p, c in sorted(rows, key=lambda r: -r[1]) if p]


def get_rule_count_by_github_page(page: int = 1, search: str = None):
        """Return paginated list of git repository URLs (any host) with how many rules are linked to each."""

        query = (
            db.session.query(
                Rule.source.label("url"),
                func.count(Rule.id).label("rule_count")
            )
            .filter(Rule.source.isnot(None))
            .filter(_git_source_filter())
            .filter(Rule.is_deleted == False)
        )

        if search:
            query = query.filter(Rule.source.ilike(f"%{search}%"))

        query = query.group_by(Rule.source).order_by(func.count(Rule.id).desc())

        total_count = query.count()
        pagination = query.paginate(page=page, per_page=20, max_per_page=20)

        return pagination, total_count

_DATA_TABLE_SORT_KEYS = {
    'title':         Rule.title,
    'author':        Rule.author,
    'format':        Rule.format,
    'license':       Rule.license,
    'creation_date': Rule.creation_date,
    'last_modif':    Rule.last_modif,
    'vote_up':       Rule.vote_up,
    'quality_score': Rule.quality_score,
}


# License values that mean "no license given" rather than an actual license.
_PLACEHOLDER_LICENSES = ('', 'unknown', 'none', 'n/a', 'na', 'noassertion', 'null')


# Marking tags every rule gets by default (_attach_default_tags) — they say
# nothing about the rule's content, so "has tags" ignores them.
_MARKING_TAG_PREFIXES = ('tlp:', 'pap:')


def presence_conditions(has_cve=False, has_tags=False, has_license=False, has_attack=False) -> list:
    """SQL conditions for the "has at least one CVE / tag / license / ATT&CK
    technique" filters. Shared by the rule listing, the background jobs
    (_build_rule_query) and the alerts engine, so all three agree on what
    "has a CVE" means."""
    conds = []
    if has_cve:
        conds.append(and_(Rule.cve_id.isnot(None), ~Rule.cve_id.in_(['', '[]', 'null', '[""]'])))
    if has_tags:
        tagged_rule_ids = (
            db.session.query(RuleTagAssociation.rule_id)
            .join(Tag, Tag.id == RuleTagAssociation.tag_id)
            .filter(*[~db.func.lower(Tag.name).like(f'{p}%') for p in _MARKING_TAG_PREFIXES])
        )
        conds.append(Rule.id.in_(tagged_rule_ids))
    if has_license:
        conds.append(and_(
            Rule.license.isnot(None),
            ~db.func.lower(db.func.trim(Rule.license)).in_(_PLACEHOLDER_LICENSES),
        ))
    if has_attack:
        conds.append(Rule.id.in_(db.session.query(RuleAttackAssociation.rule_id)))
    return conds


def apply_presence_filters(query, has_cve=False, has_tags=False, has_license=False, has_attack=False):
    """Applies presence_conditions() to a Rule query (every flag is ANDed)."""
    conds = presence_conditions(has_cve=has_cve, has_tags=has_tags,
                                has_license=has_license, has_attack=has_attack)
    return query.filter(*conds) if conds else query


def get_rules_data_table(page=1, per_page=10, **filters):
    """Generic paginated / searchable / sortable rule listing consumed by the
    rule-data-table component. Filtering is delegated to filter_rules() so the
    advanced filter bar (tags, licenses, vulnerabilities, sources, exact
    match…) works identically everywhere. Returns a pagination object."""
    per_page = max(1, min(100, per_page))
    return build_rules_data_table_query(**filters).paginate(page=page, per_page=per_page, error_out=False)


def build_rules_data_table_query(search=None, sort=None,
                         direction='asc', source=None, user_id=None,
                         search_field='all', exact_match=False, rule_type=None,
                         author=None, vulnerabilities=None, licenses=None,
                         tags=None, editor_names=None, bundle_id=None, attacks=None,
                         status=None, workspace_uuid=None, exclude_workspace_uuid=None,
                         ids=None, has_cve=False, quality_score_min=None, quality_score_max=None,
                         has_ai_analysis=False, has_relations=False, branch=None,
                         has_tags=False, has_license=False, has_attack=False, platforms=None, malware=None,
                         org_badge=False, deleted=False):
    """Unpaginated query behind get_rules_data_table — also used wherever the
    exact RuleList filter set must be applied server-side (e.g. bundle from
    filters), so both always agree on which rules "match"."""
    query = filter_rules(
        search=search,
        search_field=search_field or 'all',
        author=author,
        sort_by='newest',
        rule_type=rule_type,
        vulnerabilities=vulnerabilities,
        source=source,
        user_id=user_id,
        license=licenses,
        tags=tags,
        exact_match=exact_match,
        editor_names=editor_names,
        bundle_id=bundle_id,
        attacks=attacks,
        status=status,
        workspace_uuid=workspace_uuid,
        exclude_workspace_uuid=exclude_workspace_uuid,
        branch=branch,
        ids=ids,
        platforms=platforms,
        malware=malware,
        deleted=deleted,
    )

    if ids:
        from app.core.db_class.rule import Rule as _Rule
        query = query.filter(_Rule.id.in_(ids))

    query = apply_presence_filters(query, has_cve=has_cve, has_tags=has_tags,
                                   has_license=has_license, has_attack=has_attack)

    if quality_score_min is not None:
        query = query.filter(Rule.quality_score.isnot(None), Rule.quality_score >= quality_score_min)
    if quality_score_max is not None:
        query = query.filter(Rule.quality_score.isnot(None), Rule.quality_score <= quality_score_max)

    if org_badge:
        # the organisation badge's rules (CIRCL by default): only those from its git repositories
        owners = org_badge_owners()
        from sqlalchemy import false as _false
        query = query.filter(Rule.source.in_(owners["urls"])) if owners["urls"] else query.filter(_false())

    if has_ai_analysis:
        from app.core.db_class.ai import AIGeneration
        analyzed_rule_ids = db.session.query(AIGeneration.rule_id).filter(
            AIGeneration.agent_key == 'rule_analysis',
            AIGeneration.rule_id.isnot(None),
        ).distinct()
        query = query.filter(Rule.id.in_(analyzed_rule_ids))

    if has_relations:
        from app.core.db_class.rule_relation import RuleRelation
        related_rule_ids = db.session.query(RuleRelation.source_rule_id).union(
            db.session.query(RuleRelation.target_rule_id)
        )
        query = query.filter(Rule.id.in_(related_rule_ids))

    col = _DATA_TABLE_SORT_KEYS.get(sort)
    if col is not None:
        # Replace filter_rules' default ordering with the requested column sort
        query = query.order_by(None).order_by(
            col.desc() if direction == 'desc' else col.asc()
        )
    return query


from app.features.rule.rule_metadata_core import platform_badges  # noqa: E402
from app.features.rule.malware_core import malware_badges  # noqa: E402

def serialize_rules_for_data_table(rules: list, current_user_obj=None) -> list:
    """Build the exact per-rule dict shape /rule/data_table returns
    (to_json() + tags + cves + attacks + user_vote), batch-fetching each of
    those rather than one query per rule. Shared by every RuleList consumer
    that needs this shape from a rule set /rule/data_table's own filters
    can't express — e.g. a fixed set of ids pulled from somewhere else
    entirely, like a validation job's quarantine result.
    """
    import json as _json
    from app.core.db_class.attack import AttackTechnique as _AT, RuleAttackAssociation
    from app.core.db_class.rule import RuleVote as _RV

    rule_ids = [r.id for r in rules]
    tags_by_rule = get_tags_for_rules_batch(rule_ids)

    attacks_by_rule: dict = {}
    if rule_ids:
        atk_rows = (
            db.session.query(
                RuleAttackAssociation.rule_id,
                _AT.technique_id, _AT.name, _AT.tactic_keys,
            )
            .join(_AT, RuleAttackAssociation.technique_id == _AT.technique_id)
            .filter(RuleAttackAssociation.rule_id.in_(rule_ids))
            .all()
        )
        for rid, tid, tname, tkeys in atk_rows:
            attacks_by_rule.setdefault(rid, []).append(
                {'technique_id': tid, 'name': tname, 'tactic_keys': tkeys or []}
            )

    votes_map = {}
    if rule_ids and current_user_obj is not None and current_user_obj.is_authenticated:
        rows = _RV.query.filter(
            _RV.rule_id.in_(rule_ids),
            _RV.user_id == current_user_obj.id
        ).all()
        votes_map = {v.rule_id: v.vote_type for v in rows}

    from app.features.rule_relation.rule_relation_core import count_relations_for_rules_batch
    relations_count_by_rule = count_relations_for_rules_batch(rule_ids)

    items = []
    for r in rules:
        d = r.to_json()
        d['tags'] = [t.to_json() for t in tags_by_rule.get(r.id, [])]
        try:
            cves = _json.loads(r.cve_id) if r.cve_id else []
            d['cves'] = cves if isinstance(cves, list) else []
        except (ValueError, TypeError):
            d['cves'] = []
        d['attacks'] = attacks_by_rule.get(r.id, [])
        d['platforms'] = platform_badges(r.platforms)
        d['malware'] = malware_badges(r.malware)
        d['user_vote'] = votes_map.get(r.id)
        d['linked_rules_count'] = relations_count_by_rule.get(r.id, 0)
        items.append(d)
    return items


def get_active_rules_by_ids(ids: list) -> list:
    """Active (non-deleted) rules matching the given id list."""
    if not ids:
        return []
    return _active().filter(Rule.id.in_(ids)).all()


def get_github_source_stats(url: str) -> dict:
    """Aggregate stats about all rules imported from one GitHub source URL —
    feeds the header of the GitHub source dashboard page."""
    url = url.rstrip('/')
    if url.endswith('.git'):
        url = url[:-4]
    source_filter = or_(
        Rule.source.ilike(f"{url}%"),
        Rule.source.ilike(f"{url}.git%"),
    )
    base = _active().filter(source_filter)

    total = base.count()
    formats = (
        db.session.query(Rule.format, func.count(Rule.id))
        .filter(Rule.is_deleted == False, source_filter)
        .group_by(Rule.format)
        .order_by(func.count(Rule.id).desc())
        .all()
    )
    authors_count = (
        db.session.query(func.count(func.distinct(Rule.author)))
        .filter(Rule.is_deleted == False, source_filter)
        .scalar()
    ) or 0
    licenses_count = (
        db.session.query(func.count(func.distinct(Rule.license)))
        .filter(Rule.is_deleted == False, source_filter, Rule.license.isnot(None))
        .scalar()
    ) or 0
    last = base.order_by(Rule.last_modif.desc()).first()
    first = base.order_by(Rule.creation_date.asc()).first()

    # Distinct CVEs referenced by this source's rules — cve_id is a JSON-encoded
    # list per rule (see add_rule_core()), so this can't be a plain SQL DISTINCT;
    # accumulate a set in Python instead. Bounded to this source's rule count,
    # not the whole table, so this stays cheap even on a large instance.
    rule_ids = [r_id for (r_id,) in base.with_entities(Rule.id).all()]
    cve_set = set()
    for (raw,) in base.with_entities(Rule.cve_id).all():
        if not raw:
            continue
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                cve_set.update(v for v in parsed if v)
        except (TypeError, ValueError):
            pass

    attack_count = 0
    if rule_ids:
        attack_count = (
            db.session.query(func.count(func.distinct(RuleAttackAssociation.technique_id)))
            .filter(RuleAttackAssociation.rule_id.in_(rule_ids))
            .scalar()
        ) or 0

    # Every branch that has contributed active rules to this source, with
    # its own count — same source_filter as everything else above (not
    # GithubRepo.branch_counts, which is keyed by exact url and could
    # diverge from this looser .git-suffix-tolerant match). Feeds the
    # branch picker on the GitHub source detail page.
    branch_rows = (
        db.session.query(Rule.branch, func.count(Rule.id))
        .filter(Rule.is_deleted == False, source_filter, Rule.branch.isnot(None))
        .group_by(Rule.branch)
        .order_by(func.count(Rule.id).desc())
        .all()
    )

    return {
        'total_rules':    total,
        'formats':        [{'name': f or 'unknown', 'count': c} for f, c in formats],
        'authors_count':  authors_count,
        'licenses_count': licenses_count,
        'cve_count':      len(cve_set),
        'attack_count':   attack_count,
        'branches':       [{'name': b, 'count': c} for b, c in branch_rows],
        'last_update':    last.last_modif.strftime('%Y-%m-%d %H:%M') if last else None,
        'first_import':   first.creation_date.strftime('%Y-%m-%d %H:%M') if first else None,
    }


def get_all_rule_by_url_github_page(page: int = 1, search: str = None, url: str = None):
    """Get paginated list of Rules whose source matches a specific GitHub project URL."""

    query = _active().filter(Rule.source.isnot(None))

    if url:
        url = url.rstrip("/")
        if url.endswith(".git"):
            url = url[:-4]
        query = query.filter(
            or_(
                Rule.source.ilike(f"{url}%"),
                Rule.source.ilike(f"{url}.git%")
            )
        )
    
    if search:
        search_pattern = f"%{search}%"
        query = query.filter(
            (Rule.title.ilike(search_pattern)) |
            (Rule.description.ilike(search_pattern)) |
            (Rule.author.ilike(search_pattern)) |
            (Rule.cve_id.ilike(search_pattern))
        )
    
    query = query.order_by(Rule.last_modif.desc())
    total_count = query.count()
    
    pagination = query.paginate(page=page, per_page=20, max_per_page=20)
    
    return pagination, total_count

def get_all_rule_by_url_github(url: str = None, current_user_: User = None, branch: str = None):
    """Get list of Rules whose source contains a specific GitHub project URL.

    `branch`, when given, narrows to rules imported from that exact branch —
    a repo imported from more than one branch (see Rule.branch) must never
    have another branch's rules checked/updated against this branch's clone."""
    query = _active().filter(Rule.source.isnot(None))

    if current_user_.is_admin() or current_user_.has_permission('github.manage'):
        if url:
            query = query.filter(Rule.source.ilike(f"%{url}%"))

    else:
        query = query.filter(Rule.user_id == current_user_.id)

        if url:
            query = query.filter(Rule.source.ilike(f"%{url}%"))

    if branch:
        query = query.filter(Rule.branch == branch)

    return query.all()



def get_all_rule_by_github_url_page(search: str = None, page: int = 1):
    """Get paginated list of Rules whose source is a git repository (any host) and belong to the current user."""
    from app.features.rule.github_repo_core import git_source_filter
    per_page = 10

    # Base query: only rules imported from a git repository, owned by the current user
    query = _active().filter(
        Rule.source.isnot(None),
        git_source_filter(),
        Rule.user_id == current_user.id
    )

    # Optional search filter
    if search:
        search_pattern = f"%{search}%"
        query = query.filter(
            or_(
                Rule.title.ilike(search_pattern),
                Rule.description.ilike(search_pattern),
                Rule.author.ilike(search_pattern),
                Rule.cve_id.ilike(search_pattern)
            )
        )
    total_count = query.count()
    # Return paginated results
    pagination = query.paginate(page=page, per_page=per_page)
    return pagination, total_count



def exists_format_in_rules(format_name: str) -> bool:
    """
    Check if a format exists in any rule (case-insensitive).
    Returns True if at least one rule has this format, False otherwise.
    """
    return Rule.query.filter(Rule.format == format_name).first() is not None



def replace_rule_format(old_format_name: str, new_format_name: str) -> int:
    """Replace all occurrences of old_format_name with new_format_name in Rule.format.

    Returns:
        int: Number of rules updated.
    """
    rules_to_update = Rule.query.filter(func.lower(Rule.format) == old_format_name.lower()).all()
    count = 0
    for rule in rules_to_update:
        rule.format = new_format_name
        count += 1
    db.session.commit()
    return count


def get_mistagged_suricata_rule_ids() -> list:
    """Every active format='suricata' rule whose content actually shows
    Sagan-specific evidence — issue #61 (see
    docs/design/suricata_sagan_rework.md). Deferred import: rule_format's
    modules import FROM rule_core (get_rule), so importing back at module
    level here would be circular."""
    from app.features.rule.rule_format.available_format._snort_family_common import looks_like_sagan

    ids = []
    for rule_id, content in (_active().filter(Rule.format == 'suricata')
                              .with_entities(Rule.id, Rule.to_string).yield_per(500)):
        if looks_like_sagan(content or ''):
            ids.append(rule_id)
    return ids


def reclassify_mistagged_suricata_rules(rule_ids: list = None, on_progress=None, should_stop=None) -> int:
    """Flips Rule.format from 'suricata' to 'sagan' for the given ids (or
    every currently-mistagged rule when rule_ids is None) — through the ORM
    so Rule.format's 'set' event listener (db.py) recomputes
    corpus_identifier under its new format-scoped uniqueness bucket.
    Requires 'sagan' to already be registered in _extract_corpus_identifier
    above (it is) — doing this before that lands would silently null out
    corpus_identifier on every affected row.

    on_progress(n, rule) / should_stop() — same contract as
    accept_all_update()/reject_all_update(), for a BackgroundJob caller to
    report live progress and support pause/cancel.

    Returns the number of rows actually updated.
    """
    ids = rule_ids if rule_ids is not None else get_mistagged_suricata_rule_ids()
    count = 0
    for i, rule_id in enumerate(ids):
        if should_stop and should_stop():
            break
        rule = Rule.query.get(rule_id)
        if rule and rule.format == 'suricata':
            rule.format = 'sagan'
            db.session.commit()
            count += 1
        if on_progress:
            on_progress(i + 1, rule)
    return count


def get_sid_collision_groups(formats: tuple = ('suricata', 'sagan')) -> list:
    """Issue #61 suggestion #3: SID collisions predating
    check_identifier_uniqueness() (added 2026-08-11 — this only guards NEW
    submissions, it never retroactively touched what was already in the
    corpus). Groups active rules by (format, corpus_identifier) wherever
    more than one shares it, oldest first per group — the oldest is the one
    a real Suricata/Sagan engine would actually load, per the issue
    ("Suricata rejects all but the first loaded"), so it's a reasonable
    default "keep" when a human reviews the group.

    Returns [{'format', 'sid', 'rules': [{'id','title','source',
    'github_path','creation_date'}, ...]}], sorted by group size descending.
    A human should decide which rule in a group actually keeps the SID —
    some collisions are unrelated rules that all reused an obvious
    "example/dev" SID block (1000001-1000004 in the issue), not real
    errors, so this is a report, not an automatic fix.
    """
    from sqlalchemy import func

    dupes = (
        db.session.query(Rule.format, Rule.corpus_identifier, func.count(Rule.id))
        .filter(Rule.format.in_(formats), Rule.is_deleted == False, Rule.corpus_identifier.isnot(None))
        .group_by(Rule.format, Rule.corpus_identifier)
        .having(func.count(Rule.id) > 1)
        .all()
    )

    groups = []
    for fmt, sid, _count in dupes:
        rules = (
            _active()
            .filter(Rule.format == fmt, Rule.corpus_identifier == sid)
            .order_by(Rule.creation_date.asc())
            .all()
        )
        groups.append({
            'format': fmt,
            'sid': sid,
            'rules': [{
                'id': r.id,
                'title': r.title,
                'source': r.source,
                'github_path': r.github_path,
                'creation_date': r.creation_date.strftime('%Y-%m-%d %H:%M') if r.creation_date else None,
            } for r in rules],
        })

    groups.sort(key=lambda g: len(g['rules']), reverse=True)
    return groups


def get_importer_result(sid: str):
    return ImporterResult.query.filter_by(uuid=sid).first()

def get_updater_result(sid: str):
    return UpdateResult.query.filter_by(uuid=sid).first()

def get_updater_result_new_rule_page(sid: str, page: int, per_page: int = 30,
                                      f_syntax_valid=None,
                                      f_accept=None,
                                      f_error=None):
    """
    Retrieve paginated NewRule entries. Each filter is None (any) | True | False.
    """
    update_result = UpdateResult.query.filter_by(uuid=sid).first()
    if not update_result:
        return None

    q = _new_rule_still_pending_filter(
        NewRule.query.filter_by(update_result_id=update_result.id)
    )
    if f_syntax_valid is not None:
        q = q.filter(NewRule.rule_syntax_valid == f_syntax_valid)
    if f_accept is not None:
        q = q.filter(NewRule.accept == f_accept)
    if f_error is not None:
        q = q.filter(NewRule.error == f_error)
    return q.paginate(page=page, per_page=per_page, error_out=False)


def count_updates_available(sid: str) -> int:
    """Count RuleStatus rows with update_available=True for a session."""
    update_result = UpdateResult.query.filter_by(uuid=sid).first()
    if not update_result:
        return 0
    return RuleStatus.query.filter_by(
        update_result_id=update_result.id, update_available=True
    ).count()


def count_up_to_date(sid: str) -> int:
    """Count RuleStatus rows found with no pending update — i.e. currently up
    to date. Computed live (not the UpdateResult.skipped snapshot column,
    which is only ever set once when the scan itself finishes) so it reflects
    rules the user has since accepted/rejected too."""
    update_result = UpdateResult.query.filter_by(uuid=sid).first()
    if not update_result:
        return 0
    return RuleStatus.query.filter_by(
        update_result_id=update_result.id, found=True, update_available=False
    ).count()


def count_rules_not_found(sid: str) -> int:
    """Count RuleStatus rows never located in the repo. Live, same rationale
    as count_up_to_date()."""
    update_result = UpdateResult.query.filter_by(uuid=sid).first()
    if not update_result:
        return 0
    return RuleStatus.query.filter_by(
        update_result_id=update_result.id, found=False
    ).count()


def count_pending_new_rules(sid: str) -> int:
    """Count NewRule rows not yet imported or rejected for a session."""
    update_result = UpdateResult.query.filter_by(uuid=sid).first()
    if not update_result:
        return 0
    return _new_rule_still_pending_filter(
        NewRule.query.filter_by(update_result_id=update_result.id)
    ).count()


def get_updater_result_rule_page(sid: str, page: int, per_page: int = 30,
                                  f_update_available=None,
                                  f_found=None,
                                  f_error=None,
                                  f_syntax_valid=None):
    """Retrieve paginated RuleStatus entries. Each filter is None (any) | True | False."""
    update_result = UpdateResult.query.filter_by(uuid=sid).first()
    if not update_result:
        return None
    q = RuleStatus.query.filter_by(update_result_id=update_result.id)
    if f_update_available is not None:
        q = q.filter(RuleStatus.update_available == f_update_available)
    if f_found is not None:
        q = q.filter(RuleStatus.found == f_found)
    if f_error is not None:
        q = q.filter(RuleStatus.error == f_error)
    if f_syntax_valid is not None:
        q = q.filter(RuleStatus.rule_syntax_valid == f_syntax_valid)
    return q.order_by(RuleStatus.update_available.desc(), RuleStatus.date.asc())\
             .paginate(page=page, per_page=per_page, error_out=False)


def get_rule_update_list_filtered(sid: str,
                                   f_found=None,
                                   f_error=None,
                                   f_syntax_valid=None):
    """Return RuleStatus with update_available=True, optionally narrowed by extra filters."""
    update_result = UpdateResult.query.filter_by(uuid=sid).first()
    if not update_result:
        return [], 0
    q = RuleStatus.query.filter_by(update_result_id=update_result.id, update_available=True)
    if f_found is not None:
        q = q.filter(RuleStatus.found == f_found)
    if f_error is not None:
        q = q.filter(RuleStatus.error == f_error)
    if f_syntax_valid is not None:
        q = q.filter(RuleStatus.rule_syntax_valid == f_syntax_valid)
    rules = q.all()
    return rules, len(rules)


def _importer_query(search: str = '', source: str = '', host: str = '', user_id: int = None, only: str = ''):
    """Imports the current user may see, narrowed by the filters of the Import history page (all optional):
    source 'git' | 'zip' | 'files' · host (git_provider) · user_id (managers only) ·
    only 'imported' (added rules) | 'nothing' (added none) | 'skipped' | 'unreadable'."""
    manager = current_user.is_admin() or current_user.has_permission('github.manage')
    query = ImporterResult.query if manager else ImporterResult.query.filter_by(user_id=current_user.id)
    if search:
        query = query.filter(ImporterResult.info.ilike(f"%{search}%"))
    # a ZIP or rule files sent from the computer carry 'zip_upload' in their info (see ImporterResult.source_kind)
    if source == 'git':
        query = query.filter(~ImporterResult.info.ilike('%zip_upload%'))
    elif source == 'zip':
        query = query.filter(ImporterResult.info.ilike('%zip_upload%'), ImporterResult.info.ilike('%.zip%'))
    elif source == 'files':
        query = query.filter(ImporterResult.info.ilike('%zip_upload%'), ~ImporterResult.info.ilike('%.zip%'))
    if host:
        query = query.filter(ImporterResult.git_provider == host)
    if manager and user_id:
        query = query.filter(ImporterResult.user_id == user_id)
    if only == 'imported':
        query = query.filter(ImporterResult.imported > 0)
    elif only == 'nothing':
        query = query.filter(or_(ImporterResult.imported == 0, ImporterResult.imported.is_(None)))
    elif only == 'skipped':
        query = query.filter(ImporterResult.skipped > 0)
    elif only == 'unreadable':
        query = query.filter(ImporterResult.bad_rules > 0)
    return query


def get_importer_list_page(page: int = 1, per_page: int = 20, search: str = '', sort: str = 'query_date', direction: str = 'desc',
                           source: str = '', host: str = '', user_id: int = None, only: str = ''):
    per_page = max(1, min(per_page or 20, 100))
    query = _importer_query(search, source, host, user_id, only)
    sort_col = {
        'imported': ImporterResult.imported,
        'bad_rules': ImporterResult.bad_rules,
        'skipped': ImporterResult.skipped,
        'total': ImporterResult.total,
        'info': ImporterResult.info,
        'query_date': ImporterResult.query_date,
    }.get(sort, ImporterResult.query_date)
    query = query.order_by(sort_col.asc() if direction == 'asc' else sort_col.desc())
    return query.paginate(page=page, per_page=per_page, max_per_page=100)


def _updater_query(search: str = '', mode: str = '', host: str = '', user_id: int = None, only: str = ''):
    """Updates the current user may see, narrowed by the filters (all optional): mode 'by_url' | 'by_rule' ·
    host · user_id (managers only) · only 'updated' | 'nothing' | 'gone' (rules the source no longer has)."""
    manager = current_user.is_admin() or current_user.has_permission('github.manage')
    query = UpdateResult.query if manager else UpdateResult.query.filter_by(user_id=str(current_user.id))
    if mode in ('by_url', 'by_rule'):
        query = query.filter(UpdateResult.mode == mode)
    if search:
        query = query.filter(or_(
            UpdateResult.info.ilike(f"%{search}%"),
            UpdateResult.repo_sources.ilike(f"%{search}%"),
        ))
    if host:
        query = query.filter(UpdateResult.git_provider == host)
    if manager and user_id:
        query = query.filter(UpdateResult.user_id == str(user_id))
    if only == 'updated':
        query = query.filter(UpdateResult.updated > 0)
    elif only == 'nothing':
        query = query.filter(or_(UpdateResult.updated == 0, UpdateResult.updated.is_(None)))
    elif only == 'gone':
        query = query.filter(UpdateResult.not_found > 0)
    return query


def get_updater_list_page(page: int = 1, per_page: int = 20, search: str = '', mode: str = '', sort: str = 'query_date', direction: str = 'desc',
                          host: str = '', user_id: int = None, only: str = ''):
    per_page = max(1, min(per_page or 20, 100))
    query = _updater_query(search, mode, host, user_id, only)
    sort_col = {
        'found': UpdateResult.found,
        'updated': UpdateResult.updated,
        'not_found': UpdateResult.not_found,
        'skipped': UpdateResult.skipped,
        'total': UpdateResult.total,
        'mode': UpdateResult.mode,
        'info': UpdateResult.info,
        'query_date': UpdateResult.query_date,
    }.get(sort, UpdateResult.query_date)
    query = query.order_by(sort_col.asc() if direction == 'asc' else sort_col.desc())
    return query.paginate(page=page, per_page=per_page, max_per_page=100)


def history_facet(kind: str, field: str, filters: dict) -> list:
    """Values of one filter of the Import history page with their count, among the entries matching
    every OTHER filter (so a menu only offers what the list would show). kind 'import' | 'update';
    field 'host' | 'source' (imports) | 'mode' (updates). Returns [{value, count}], most frequent first."""
    f = {k: v for k, v in (filters or {}).items() if k != field}
    if kind == 'update':
        q = _updater_query(f.get('search', ''), f.get('mode', ''), f.get('host', ''), f.get('user_id'), f.get('only', ''))
        if field == 'host':
            rows = q.with_entities(UpdateResult.git_provider, func.count(UpdateResult.id)).group_by(UpdateResult.git_provider).all()
        elif field == 'mode':
            rows = q.with_entities(UpdateResult.mode, func.count(UpdateResult.id)).group_by(UpdateResult.mode).all()
        else:
            return []
    else:
        q = _importer_query(f.get('search', ''), f.get('source', ''), f.get('host', ''), f.get('user_id'), f.get('only', ''))
        if field == 'host':
            rows = q.with_entities(ImporterResult.git_provider, func.count(ImporterResult.id)).group_by(ImporterResult.git_provider).all()
        elif field == 'source':
            up = ImporterResult.info.ilike('%zip_upload%')
            rows = [('git', q.filter(~up).count()),
                    ('zip', q.filter(up, ImporterResult.info.ilike('%.zip%')).count()),
                    ('files', q.filter(up, ~ImporterResult.info.ilike('%.zip%')).count())]
        else:
            return []
    out = [{"value": v, "count": n} for v, n in rows if v and n]
    out.sort(key=lambda r: -r["count"])
    return out
#####################
#   Dump all rules  #
#####################
def parse_datetime(value: Optional[str]) -> Optional[datetime.datetime]:
    if not value:
        return None
    try:
        if "T" in value:
            dt = datetime.datetime.fromisoformat(value)
        elif " " in value:
            dt = datetime.datetime.strptime(value, "%Y-%m-%d %H:%M")
        else:
            dt = datetime.datetime.strptime(value, "%Y-%m-%d")
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt
    except Exception:
        return None



def get_arg_filter_dump_rule(data: Dict[str, Any]) -> Dict[str, Any]:
    filters = {}

    def parse_if_needed(val):
        if val is None:
            return None
        if isinstance(val, datetime.datetime):
            return val.isoformat()
        if isinstance(val, str) and "T" in val:
            # Already ISO string, return as-is
            return val
        return parse_datetime(val)

    # --- Dates
    filters["created_after"] = parse_if_needed(data.get("created_after"))
    filters["created_before"] = parse_if_needed(data.get("created_before"))
    filters["updated_after"] = parse_if_needed(data.get("updated_after"))
    filters["updated_before"] = parse_if_needed(data.get("updated_before"))

    # --- Formats
    format_name = data.get("format_name")
    if isinstance(format_name, str):
        filters["format_name"] = None if format_name.lower() == "all" else [format_name]
    elif isinstance(format_name, list):
        lowered = [str(f).lower() for f in format_name]
        filters["format_name"] = None if "all" in lowered else format_name
    else:
        filters["format_name"] = None

    # --- Top liked/disliked
    def safe_int(val):
        try:
            return int(val) if val is not None else None
        except (ValueError, TypeError):
            return None

    filters["top_liked"] = safe_int(data.get("top_liked"))
    filters["top_disliked"] = safe_int(data.get("top_disliked"))

    return filters


def make_json_safe(obj: Any) -> Any:
    """
    Recursively convert datetimes (and dates) to ISO strings so the object
    can be JSON-serialized by Flask/Flask-RESTX.
    Leaves other types intact (primitives, dicts, lists, etc).
    """
    # Datetime / date -> ISO string
    if isinstance(obj, (datetime.datetime, datetime.date)):
        # Prefer full ISO datetime if available
        try:
            # if timezone-aware, isoformat will include it
            return obj.isoformat()
        except Exception:
            return str(obj)

    # dict -> map values
    if isinstance(obj, dict):
        return {k: make_json_safe(v) for k, v in obj.items()}

    # list/tuple/set -> list (JSON will want arrays)
    if isinstance(obj, (list, tuple, set)):
        return [make_json_safe(v) for v in obj]

    # Fallback — leave as-is (primitives are fine)
    return obj

def get_all_rules_in_json_dump(data: Dict[str, Any]) -> dict:
    """
    Retrieve all rules applying the provided filters,
    and organize them in a JSON structure suitable for open data analysis.

    Returns:
        dict: JSON dump containing all rules grouped by format, a summary,
              and export metadata.
    """
    filters = get_arg_filter_dump_rule(data)
    query = Rule.query

    # --- Apply format filter
    if filters["format_name"] is not None:
        query = query.filter(Rule.format.in_(filters["format_name"]))
    # --- Apply date filters
    if filters["created_after"]:
        query = query.filter(Rule.creation_date >= filters["created_after"])
    if filters["created_before"]:
        query = query.filter(Rule.creation_date <= filters["created_before"])

    if filters["updated_after"]:
        query = query.filter(Rule.last_modif >= filters["updated_after"])
    if filters["updated_before"]:
        query = query.filter(Rule.last_modif <= filters["updated_before"])

    # --- Apply top liked/disliked filters
    if filters["top_liked"]:
        query = query.order_by(Rule.vote_up.desc()).limit(filters["top_liked"])
    elif filters["top_disliked"]:
        query = query.order_by(Rule.vote_down.desc()).limit(filters["top_disliked"])

    rules = query.all()

    # --- Build JSON dump
    dump = {
        "rules_by_format": {},
        "summary_by_format": {}
    }

    for rule in rules:
        rule_json = rule.to_json()
        fmt = getattr(rule, "format", "unknown")

        dump["rules_by_format"].setdefault(fmt, []).append(rule_json)
        dump["summary_by_format"][fmt] = dump["summary_by_format"].get(fmt, 0) + 1

    dump["summary_by_format"]["total_rules"] = len(rules)

    # --- Export metadata
    dump["export_info"] = {
        "rulezet_version": "1.1",
        "exported_at": datetime.datetime.now(tz=datetime.timezone.utc).isoformat(),
        "source": "rulezet.org"
    }

    return dump


def search_rules_by_cve_patterns(vulnerabilities: list[str]) -> dict:
    """
    Search rules by matching CVE patterns inside the cve_id string column.

    Same request/response shape as before (an external vulnerability-lookup
    tool depends on it) — only the internals changed:
      - filters out soft-deleted rules (was querying Rule directly instead
        of _active(), so a deleted rule with a matching CVE used to still
        show up in results)
      - batch-fetches submitters once instead of Rule.to_json() issuing one
        User query per matched rule — this can return hundreds/thousands of
        rows for a popular CVE, so that was hundreds/thousands of extra
        queries per call
    The ILIKE '%"..."%' scan itself is still a full table scan (leading
    wildcard defeats any index on cve_id) — fixing that for real needs an
    index/schema change, not just this function; left alone here since it
    doesn't change perf-only, in-place fixes are what's asked for right now.
    """
    base_url = request.url_root.rstrip("/") + "/rule/detail_rule/"
    query = _active()

    if vulnerabilities:
        vuln_filters = []
        for v in vulnerabilities:
            search_pattern = '%"' + v + '"%'
            vuln_filters.append(Rule.cve_id.ilike(search_pattern))

        query = query.filter(or_(*vuln_filters))


    all_rules = query.order_by(Rule.last_modif.desc()).all()

    from app.core.db_class.user import User
    user_ids = {r.user_id for r in all_rules if r.user_id}
    submitters_by_id = {u.id: u for u in User.query.filter(User.id.in_(user_ids)).all()} if user_ids else {}

    final_rules = []
    for rule in all_rules:
        rule_data = rule.to_json(submitter=submitters_by_id.get(rule.user_id))

        rule_data["detail_url"] = f"{base_url}{rule.id}"

        if rule.last_modif:
            rule_data["formatted_date"] = rule.last_modif.strftime('%Y-%m-%d %H:%M:%S')
        else:
            rule_data["formatted_date"] = None

        final_rules.append(rule_data)

    total_count = len(all_rules)

    return {
        "totals": total_count,
        "total_all_rules": total_count,
        "rules": final_rules
    }


def search_rules_by_attack_patterns(technique_ids: list[str]) -> dict:
    """
    Search rules mapped (via RuleAttackAssociation) to one or more MITRE ATT&CK
    technique IDs (e.g. T1059, T1059.001). Mirrors search_rules_by_cve_patterns.
    """

    base_url = request.url_root.rstrip("/") + "/rule/detail_rule/"

    # Distinct rule IDs first: a plain DISTINCT/JOIN on Rule itself fails in
    # Postgres because Rule.quality_score_breakdown is a json column (no
    # equality operator), and a rule can match several requested techniques.
    matching_ids = (
        db.session.query(RuleAttackAssociation.rule_id)
        .filter(RuleAttackAssociation.technique_id.in_(technique_ids))
        .distinct()
    )
    query = Rule.query.filter(Rule.is_deleted == False, Rule.id.in_(matching_ids))

    all_rules = query.order_by(Rule.last_modif.desc()).all()

    final_rules = []
    for rule in all_rules:
        rule_data = rule.to_json()

        rule_data["detail_url"] = f"{base_url}{rule.id}"
        rule_data["matched_techniques"] = sorted({
            a.technique_id for a in rule.attack_assocs if a.technique_id in technique_ids
        })

        if rule.last_modif:
            rule_data["formatted_date"] = rule.last_modif.strftime('%Y-%m-%d %H:%M:%S')
        else:
            rule_data["formatted_date"] = None

        final_rules.append(rule_data)

    total_count = len(all_rules)

    return {
        "totals": total_count,
        "total_all_rules": total_count,
        "rules": final_rules
    }


def get_new_rule(new_rule_id):
    return NewRule.query.get(new_rule_id)




def get_rule_update_list(sid):
    update_result = UpdateResult.query.filter_by(uuid=sid).first()
    if not update_result:
        return None , 0
    # filter by update result update_available == true and the number of rules
    rule_udpate_list = RuleStatus.query.filter_by(update_result_id=update_result.id, update_available=True).all()
    return rule_udpate_list, len(rule_udpate_list)

def accept_all_update(rule_udpate_list, on_progress=None, should_stop=None):
    """on_progress(n, rule), if given, is called after the n-th rule commits —
    lets a caller (e.g. a BackgroundJob) surface real per-rule progress
    instead of only finding out once the entire list is done.
    should_stop(), if given, is checked before each rule — a truthy return
    stops the loop early (already-committed rules stay committed; the caller
    decides what "stopped early" means, e.g. a paused/cancelled job)."""
    # for each rule take the history_id associated
    try:
        for i, rule in enumerate(rule_udpate_list):
            if should_stop and should_stop():
                return True
            rule.update_available = False
            if rule.rule_syntax_valid == True:
                rule.message = "Updated successfully"
            else:
                rule.message = "Rejected successfully because Invalide syntax"


            history_id = rule.history_id
            history = RuleUpdateHistory.query.filter_by(id=history_id).first()

            if not history:
                return False
            if rule.rule_syntax_valid == True:
                # Apply the new content to the live rule — re-validated, the
                # same way a single accept (accept_update_history) does.
                target = get_rule(history.rule_id)
                validation = verify_rule_syntaxe(target, history.new_content) if target and history.new_content else None
                if validation and validation.ok:
                    target.to_string = history.new_content
                    history.message = "accepted"
                else:
                    rule.message = "Rejected successfully because Invalide syntax"
                    history.message = "rejected"
            else:
                history.message = "rejected"
            history.success = True
            if on_progress:
                on_progress(i + 1, rule)
            db.session.commit()
        return True
    except Exception as e:
        return False


def reject_all_update(rule_update_list, on_progress=None, should_stop=None):
    """See accept_all_update() for on_progress / should_stop."""
    try:
        for i, rule in enumerate(rule_update_list):
            if should_stop and should_stop():
                return True
            rule.update_available = False
            rule.message = "Rejected"
            history = RuleUpdateHistory.query.filter_by(id=rule.history_id).first()
            if history:
                history.message = "rejected"
            if on_progress:
                on_progress(i + 1, rule)
            db.session.commit()
        return True
    except Exception:
        db.session.rollback()
        return False


def _new_rule_still_pending_filter(query):
    """A NewRule is "still pending" (needs a decision) unless it was already
    imported/rejected, or add_rule_core() already rejected it as a permanent
    duplicate ("error: ..." — retrying would just fail identically, since the
    content match that caused it doesn't change). Without excluding the
    "error: ..." case here, a duplicate that failed to add keeps reappearing
    in both the pending list and every future "Add all" retry forever."""
    return query.filter(
        NewRule.message != 'imported',
        NewRule.message != 'rejected',
        db.or_(NewRule.message.is_(None), ~NewRule.message.like('error:%')),
    )


def get_valid_new_rules_by_sid(sid):
    updater = get_updater_result(sid)
    if not updater:
        return []
    return _new_rule_still_pending_filter(
        NewRule.query.filter_by(update_result_id=updater.id, rule_syntax_valid=True)
    ).all()


def reject_all_new_rules_by_sid(sid):
    updater = get_updater_result(sid)
    if not updater:
        return False
    rules = NewRule.query.filter_by(update_result_id=updater.id).filter(
        NewRule.message != 'imported'
    ).all()
    for r in rules:
        r.message = 'rejected'
    db.session.commit()
    return True


def get_rule_update_from_updater_by_rule_id_and_change_statue(rule_id, updater_id , decision, updater):
    rule = RuleStatus.query.filter_by(
        rule_id=str(rule_id),
        update_result_id=updater_id
    ).first()

    message = decision

    if rule and rule.rule_syntax_valid == True:
        rule.update_available = False
        rule.message = decision
        db.session.commit()   
    else:
        rule.update_available = False
        rule.message = 'Rejected successfully because Invalide syntax'
        message = 'Rejected'
        db.session.commit()
    
    if updater:
        updater.updated -= 1 if updater.updated > 0 else 0
        db.session.commit()
        return True , message
    else:
        return False , message

def get_format_name(id):
    rule = RuleStatus.query.filter_by(rule_id=id).first()
    reel_rule = get_rule(rule.rule_id, include_deleted=True)
    return reel_rule.format or "no format"

def get_updater_result_by_id(sid: int):
    """Retrieve UpdateResult by its integer ID."""
    return UpdateResult.query.get(sid)


def accept_rule_change(history_id):
    try:
        history = RuleUpdateHistory.query.filter_by(id=history_id).first()
        history.message = "accepted"
        history.success = True
        db.session.commit()

        # rule_id = history.rule_id
        # rule = RuleStatus.query.filter_by(rule_id=rule_id).first()
        # rule.update_available = False

        return True
    except Exception as e:
        return False
    
def get_all_pending_changes():
    base = [
        RuleUpdateHistory.message != "accepted",
        RuleUpdateHistory.message != "rejected",
        RuleUpdateHistory.manuel_submit != True,   # already-applied entries (connector pull etc.)
    ]
    if current_user.is_admin():
        return RuleUpdateHistory.query.filter(*base).all()
    else:
        return RuleUpdateHistory.query.filter(
            *base,
            RuleUpdateHistory.analyzed_by_user_id == current_user.id
        ).all()


def change_message_new_rule(id, new_message):
    if not new_message:
        return False    
    new_rule = get_new_rule(id)

    if not new_rule:
        return False

    new_rule.message = new_message
    db.session.commit()
    return True


def _source_variants(source_url):
    """A repository URL as rules may have stored it: with / without a trailing slash or .git."""
    url = (source_url or '').strip()
    if not url:
        return []
    base = url.rstrip('/')
    base = base[:-4] if base.endswith('.git') else base
    return list({url, base, base + '/', base + '.git'})


def source_owner_suggestion(source_url):
    """Who owns most of the active rules already imported from this source — the natural owner of
    its new rules. {id, name, count} or None."""
    from app.core.db_class.user import User
    variants = _source_variants(source_url)
    if not variants:
        return None
    row = (db.session.query(Rule.user_id, func.count(Rule.id))
           .filter(Rule.is_deleted == False, Rule.source.in_(variants), Rule.user_id.isnot(None))  # noqa: E712
           .group_by(Rule.user_id).order_by(func.count(Rule.id).desc()).first())
    if not row:
        return None
    user = db.session.get(User, row[0])
    if not user:
        return None
    return {'id': user.id, 'name': f"{user.first_name or ''} {user.last_name or ''}".strip() or user.username,
            'count': row[1]}


def can_choose_new_rule_owner(user):
    """Admins and GitHub Managers (full control over GitHub imports) may give the new rules of a
    source to someone else; anyone else owns what they add."""
    return bool(user) and (user.is_admin() or user.has_permission('github.manage'))


def resolve_new_rule_owner(actor, source_url, owner_id=None):
    """The user new rules from `source_url` are created for: the chosen one (owner_id), else the
    owner of most rules of that source, else the actor. Only an admin / GitHub Manager may give
    them to someone else: for anyone else it is always the actor."""
    from app.core.db_class.user import User
    if not can_choose_new_rule_owner(actor):
        return actor
    if owner_id:
        chosen = db.session.get(User, as_db_id(owner_id)) if as_db_id(owner_id) else None
        if chosen:
            return chosen
    suggestion = source_owner_suggestion(source_url)
    if suggestion:
        return db.session.get(User, suggestion['id']) or actor
    return actor


def updater_source_url(updater):
    """The repository URL an update session checked (from its stored info)."""
    import json as _json
    try:
        return _json.loads(updater.info).get('repo_url') if updater else None
    except Exception:
        return None


def import_single_new_rule(nr, user, owner=None):
    """Validate + import one NewRule row exactly like the manual 'Add all new
    rules' bulk action does (handle_bulk_new_rules_decision) — full
    re-validation via parse_rule_by_format, so a syntactically invalid row
    can never become a real Rule regardless of what triggered the import
    (manual click or a Sync Schedule's auto_add_new_rule). Returns
    (added: bool, message: str)."""
    import json as _json
    from app.features.rule.rule_format.main_format import parse_rule_by_format
    import app.features.account.account_core as AccountModel

    source_info = None
    updater = get_updater_result_by_id(nr.update_result_id)
    if updater:
        try:
            info = _json.loads(updater.info)
            source_info = info.get('repo_url')
        except Exception:
            pass

    change_message_new_rule(nr.id, 'imported')
    # owner: who the new rule belongs to (resolve_new_rule_owner), the acting user by default
    success, message, imported = parse_rule_by_format(
        nr.rule_content, owner or user, nr.format, source_info, github_path=nr.github_path
    )
    if success and imported:
        profil = AccountModel.get_or_create_gamification_profile(imported.user_id)
        if profil:
            AccountModel.update_rules_owned_gamification(profil.id, imported.user_id)
        return True, f"Added '{nr.name_rule}'"
    else:
        change_message_new_rule(nr.id, f'error: {message}')
        return False, f"Skipped '{nr.name_rule}': {message}"


def update_all_updater_status(history_id, message):
   # Found in all the UpdateResult all the Rulestatue with rule_id == history.rule_id
   # Reject all the change for the other sectio for this rule
   # Change the message of the history
   # change the number of update available from updater -1

    history = RuleUpdateHistory.query.filter_by(id=history_id).first()
    if not history:
        return False
    
    rules = RuleStatus.query.filter_by(rule_id=str(history.rule_id)).all()

    for rule in rules:
        rule.update_available = False
        if rule.rule_syntax_valid == True:
            rule.message = "Updated successfully"
        else:
            rule.message = "Rejected successfully because Invalide syntax"

        # Get the updater associated to this rule
        updater = UpdateResult.query.filter_by(id=rule.update_result_id).first()
        if not updater:
            return False
        if updater.updated == 0:
            updater.updated = 0
        else:
            updater.updated = updater.updated - 1

        if rule.rule_syntax_valid == True:
            history.message = "accepted"
        else:
            history.message = "rejected"
        history.success = True
        db.session.commit()

    # history.message = message
    # history.success = False
    # db.session.commit()
    return True


def verify_rule_syntaxe(rule: Any , new_content) -> Optional[ValidationResult]:
    """
    Found the good class to verify the rule syntax.

    Args:
        rule: The database rule object containing 'format' and 'to_string' (rule content).

    Returns:
        A ValidationResult object if the format class is found and validation is run, 
        or None if no matching rule format class is found.
    """
    if not hasattr(rule, 'format') or not hasattr(rule, 'to_string'):
        # Handle cases where the input object isn't a valid rule structure
        return None

    rule_format = rule.format.lower()
    load_all_rule_formats() # Ensure all available rule format classes are loaded

    # Get all subclasses of the RuleType abstract class
    # We iterate over classes that inherit from the abstract RuleType to find a match
    rule_classes = RuleType.__subclasses__()
    
    matching_class: Optional[RuleType] = None
    
    # --- 1. Find the correct concrete RuleType implementation ---
    for RuleClass in rule_classes:
        # Instantiate the class to check its 'format' property
        try:
            instance = RuleClass()
            if instance.format.lower() == rule_format:
                matching_class = instance
                break
        except Exception:
            # Skip classes that cannot be instantiated (e.g., if they are still abstract or incomplete)
            continue

    # --- 2. Validate the rule content ---
    if matching_class:
        # Call the validate method on the instance, passing the rule content
        return matching_class.validate(new_content)

    # If no matching class was found
    return None


def validate_rule_syntax(rule_format: str, content: str,
                         resolve_dependencies: bool = False, **trust) -> Optional[ValidationResult]:
    """Run the same per-format syntax check a rule goes through at creation
    time (verify_rule_syntaxe above), without a DB Rule object and without
    ever persisting anything — for a dry-run "would this rule be accepted"
    check (e.g. the public /validate endpoint).

    Returns None when rule_format matches no known RuleType implementation
    (the caller distinguishes "unknown format" from "invalid content").
    """
    load_all_rule_formats()
    wanted = (rule_format or "").strip().lower()
    if not wanted:
        return None

    for RuleClass in RuleType.__subclasses__():
        try:
            instance = RuleClass()
            if instance.format.lower() == wanted:
                # No dependency resolution by default: this backs a public,
                # unauthenticated endpoint — resolving YARA references means
                # database lookups + one compile per referenced rule, per call.
                # trust: rule_id / source / github_path / owner_ids — which referenced
                # rules may be compiled in (see yara_format.find_trusted_dependency_rule)
                return instance.validate(content, resolve_dependencies=resolve_dependencies, **trust)
        except Exception:
            continue
    return None


def get_corpus_identifier_collision_warning(rule: Any) -> Optional[str]:
    """Live check (not the admin-only report's snapshot — see
    get_sid_collision_groups) for whether THIS specific rule's
    corpus_identifier (Suricata/Sagan SID, YARA rule name, Wazuh rule ID —
    see _CORPUS_IDENTIFIER_LABEL) collides with another active rule of the
    same format, so a viewer lands on the warning just by opening the
    rule's own detail page instead of only an admin who happens to run the
    collision report. Returns a plain-text warning (no HTML — rule titles
    are external, untrusted content) or None when there's nothing to warn
    about. Capped at 5 named siblings to keep the banner readable when a
    SID was reused very widely.
    """
    fmt = (rule.format or '').lower()
    identifier = getattr(rule, 'corpus_identifier', None)
    if fmt not in _CORPUS_IDENTIFIER_LABEL or not identifier:
        return None

    siblings = (
        _active()
        .filter(Rule.format == fmt, Rule.corpus_identifier == identifier, Rule.id != rule.id)
        .order_by(Rule.creation_date.asc())
        .all()
    )
    if not siblings:
        return None

    label = _CORPUS_IDENTIFIER_LABEL[fmt]
    named = [f'#{s.id} "{s.title}"' for s in siblings[:5]]
    extra = f' and {len(siblings) - 5} more' if len(siblings) > 5 else ''
    return (f'{label} "{identifier}" is also used by {len(siblings)} other active rule(s): '
            f'{", ".join(named)}{extra}.')


def get_rule_risk_flags(rule: Any) -> dict:
    """
    Compute cross-rule-interference risk flags for a rule's current content.

    Computed on demand (not persisted) by reusing the same per-format
    validate() that already gates rule creation/edit, so this always
    reflects the live content and any format's validate() that populates
    'warnings' (flagged but allowed) or 'errors' (a rejected pattern that
    predates this check, e.g. an older or GitHub-imported rule) shows up
    here automatically — no changes needed here when a new format adds
    its own checks. Also includes a live corpus_identifier collision check
    (issue #61 suggestion #3) — independent of validate(), since a
    duplicate SID/rule-name/rule-ID isn't a syntax problem with this rule's
    own content, it's a cross-rule conflict.

    Returns {'flagged', 'rejected', 'reasons' (errors+warnings, kept for any
    existing caller that doesn't distinguish them), 'errors', 'warnings'}.
    errors/warnings are split out so the UI can title/style them
    differently — lumping them under one "Cross-rule interference risk"
    banner mislabels a routine format warning (e.g. "Missing recommended
    field: rule.false_positives") as the same kind of problem as an actual
    rejected/dangerous content pattern.
    """
    result = verify_rule_syntaxe(rule, rule.to_string)
    errors   = list(result.errors) if result else []
    warnings = list(result.warnings) if result else []

    collision_warning = get_corpus_identifier_collision_warning(rule)
    if collision_warning:
        warnings.append(collision_warning)

    return {
        'flagged':  bool(warnings) or bool(errors),
        'rejected': bool(errors),
        'reasons':  errors + warnings,
        'errors':   errors,
        'warnings': warnings,
    }

    
def get_popular_rules():
    """ Get the ten most popular rules thankt to the like and dislike """
    return Rule.query.order_by(Rule.vote_up.desc(), Rule.vote_down.desc()).limit(10).all()

def get_total_rules():
    return Rule.query.count()

def get_total_formats():
    return Rule.query.distinct(Rule.format).count()

def delete_all_rule_by_url(urls, user_id: int = 0):
    """Soft-delete all rules from the given GitHub source URLs (moves them to trash)."""
    return soft_delete_all_by_url(urls, user_id)

def count_rules_by_url(url):
    if not url:
        return 0
    return _active().filter(Rule.source == url.strip()).count()

def get_all_github_sources(exclude_urls=None):
    """Returns unique active git repository URLs, any host (excludes trash)."""
    from app.features.rule.github_repo_core import git_source_filter
    query = db.session.query(Rule.source).distinct()
    query = query.filter(git_source_filter())
    query = query.filter(Rule.is_deleted == False)
    if exclude_urls:
        query = query.filter(Rule.source.notin_(exclude_urls))
    return [r[0] for r in query.all()]


def export_rules_by_urls_as_zip(urls):
    """
    Exports rules into a ZIP file structure. Each selection is a url string
    (every branch of that repo) or a {'url':, 'branch':} dict (that exact
    branch only) — see _normalize_url_branch_items.
    Structure:
    /repo_name[__branch]/info.json
    /repo_name[__branch]/rules/rule_1.json
    /repo_name[__branch]/rules/rule_2.json
    """
    pairs = _normalize_url_branch_items(urls)

    memory_file = io.BytesIO()

    with zipfile.ZipFile(memory_file, 'w', zipfile.ZIP_DEFLATED) as zf:
        for url, branch in pairs:
            folder_name = url.replace('https://', '').replace('http://', '').replace('/', '_').strip('_')
            if branch:
                folder_name += '__' + branch.replace('/', '_')

            rules_query = _active().filter(Rule.source == url)
            if branch:
                rules_query = rules_query.filter(Rule.branch == branch)
            rules = rules_query.all()


            repo_info = {
                "repository_url": url,
                "branch": branch,
                "exported_at": datetime.datetime.now(tz=datetime.timezone.utc).isoformat(),
                "total_rules_found": len(rules),
                "platform": "rulezet.org"
            }

            zf.writestr(f"{folder_name}/info.json", json.dumps(repo_info, indent=4))
            
            for rule in rules: 
                rule_filename = f"{folder_name}/rules/rule_{rule.title}_{rule.id}.json"
                

                rule_data = rule.to_json() 
                
                zf.writestr(rule_filename, json.dumps(rule_data, indent=4))


    memory_file.seek(0)
    
    return send_file(
        memory_file,
        mimetype='application/zip',
        as_attachment=True,
        download_name=f"github_rules_export_{datetime.date.today()}.zip"
    )


def get_suricata_feed_text():
    """
    Plain-text feed of every active Suricata rule, one per line (a blank
    line between rules) — the shape suricata-update expects for a custom
    source `url:` pointing at a single .rules file (see
    https://suricata-update.readthedocs.io — a source can be a single
    rules file or an archive of many; this is the single-file form).
    No auth, no pagination: meant to be polled unattended by
    suricata-update, same as any other public rule source it consumes.
    """
    rules = (
        _active()
        .filter(Rule.format.ilike('suricata'),
                Rule.to_string.isnot(None), Rule.to_string != '')
        .order_by(Rule.id.asc())
        .all()
    )
    header = (
        f"# Rulezet Suricata rule feed — {len(rules)} rule(s)\n"
        f"# Generated {datetime.datetime.now(tz=datetime.timezone.utc).isoformat()}\n"
        f"# https://rulezet.org\n\n"
    )
    body = "\n\n".join(r.to_string.strip() for r in rules)
    return Response(header + body + "\n", mimetype='text/plain')


def delete_importer_history(id):
    try:
        success = ImporterResult.query.filter_by(uuid=id).delete()
        db.session.commit()

        if success:
            return True, "Importer history deleted"
        else:
            return False, "Importer history not found"

    except Exception as e:
        db.session.rollback()
        return False, f"Importer history not deleted: {e}"
def delete_updater_history(id):
    try:
        success = UpdateResult.query.filter_by(uuid=id).delete()
        db.session.commit()

        if success:
            return True, "Updater history deleted"
        else:
            return False, "Updater history not found"

    except Exception as e:
        db.session.rollback()
        return False, f"Updater history not deleted: {e}"
    
def get_rules_vulnerabilities_usage(filters: dict = None):
    """
    Retrieves and counts vulnerability identifiers from rules matching every
    OTHER currently active filter (see parse_facet_filters — 'vulnerabilities'
    must already be excluded from `filters`).
    """
    base_ids = filter_rules(**(filters or {})).order_by(None).with_entities(Rule.id).subquery()

    query = db.session.query(Rule.cve_id).filter(
        Rule.id.in_(db.session.query(base_ids)),
        Rule.cve_id.isnot(None),
        Rule.cve_id != '',
        Rule.cve_id != '[]'
    )

    all_rules_vulns = query.all()

    vulnerability_counter = Counter()
    for (raw_json,) in all_rules_vulns:
        try:
            vuln_list = json.loads(raw_json) if isinstance(raw_json, str) else raw_json
            if isinstance(vuln_list, list):
                vulnerability_counter.update(vuln_list)
        except (json.JSONDecodeError, TypeError):
            continue

    return [
        {"name": vuln_id, "usage_count": count}
        for vuln_id, count in vulnerability_counter.most_common()
    ]


def migrate_rule_cve_to_json() -> Tuple[bool, str]:
    """Migrate Rule.cve_id to JSON format."""
    rules = Rule.query.all()
    updated_count = 0

    vuln_regex = re.compile(r'(?:CVE|GHSA|PYSEC|RHSA)[\s\-_]\d{4,}[\s\-_]\d{3,}', re.IGNORECASE)

    for rule in rules:
        if rule.cve_id is None:
            rule.cve_id = json.dumps([])
            updated_count += 1
            continue

        original_value = str(rule.cve_id).strip()
        
     
        if original_value.startswith('[') and original_value.endswith(']'):
            continue

      
        matches = vuln_regex.findall(original_value)
        
        if matches:
            cleaned_list = []
            for m in matches:
                normalized = re.sub(r'[\s\_]', '-', m).upper()
                cleaned_list.append(normalized)
            
            final_list = sorted(list(set(cleaned_list)))
            rule.cve_id = json.dumps(final_list)
            updated_count += 1
        else:
            rule.cve_id = json.dumps([])
            updated_count += 1
            
    try:
        db.session.commit()
        return True, f"Success! {updated_count} rules were updated to the standard JSON format."
    except Exception as e:
        db.session.rollback()
        return False, f"Error during migration: {e}"



def get_vulnerabilities_for_rule(rule_id: int):
    """
    Retrieve the list of vulnerability strings stored in the rule.
    """
    rule = get_rule(rule_id)
    if not rule or not rule.cve_id:
        return []
    
    # vulnerability_identifiers is a string like '["CVE-2024-1234", "GHSA-xxxx"]'
    try:
        return json.loads(rule.cve_id)
    except (json.JSONDecodeError, TypeError):
        return []
    


def get_sources_usage_with_filter(search_term, filters: dict = None):
    """
    Groups rules by source and counts them, scoped to rules matching every
    OTHER currently active filter ('source' must already be excluded from
    `filters` — see parse_facet_filters). `search_term` filters the source
    names themselves (the dropdown's own search box), independent of that.
    """
    base_ids = filter_rules(**(filters or {})).order_by(None).with_entities(Rule.id).subquery()

    query = db.session.query(
        Rule.source.label('source'),
        func.count(Rule.id).label('count')
    ).filter(Rule.id.in_(db.session.query(base_ids)), Rule.source != None, Rule.source != '')

    if search_term:
        query = query.filter(Rule.source.ilike(f'%{search_term}%'))

    return query.group_by(Rule.source).order_by(func.count(Rule.id).desc()).all()

def get_platforms_usage_with_filter(filters: dict = None) -> list[dict]:
    """Platforms and their details with the number of rules, scoped to rules matching every OTHER
    active filter ('platforms' already excluded): [{name, label, icon, color, count, details: [{name, count}]}]."""
    base_ids = filter_rules(**(filters or {})).order_by(None).with_entities(Rule.id).subquery()
    rows = (db.session.query(Rule.platforms, func.count(Rule.id))
            .filter(Rule.id.in_(db.session.query(base_ids)), Rule.platforms.isnot(None))
            .group_by(Rule.platforms).all())
    counts = {}
    for column, n in rows:
        for token in {t for t in (column or '').split('|') if t}:
            counts[token] = counts.get(token, 0) + n
    out = []
    for badge in platform_badges('|' + '|'.join(t for t in counts if ':' not in t) + '|'):
        label = badge['label']
        details = sorted(((t.split(':', 1)[1], c) for t, c in counts.items() if t.startswith(label + ':')), key=lambda x: -x[1])
        out.append({**badge, 'name': label, 'count': counts[label],
                    'details': [{'name': f'{label}:{d}', 'label': d, 'count': c} for d, c in details]})
    return sorted(out, key=lambda b: -b['count'])


def get_malware_usage_with_filter(filters: dict = None) -> list[dict]:
    """Malware kinds and their families with the number of rules, scoped to rules matching every
    OTHER active filter ('malware' excluded) — same shape as get_platforms_usage_with_filter.
    Grouped on the stored column: a few hundred distinct values, not one row per rule."""
    base_ids = filter_rules(**(filters or {})).order_by(None).with_entities(Rule.id).subquery()
    rows = (db.session.query(Rule.malware, func.count(Rule.id))
            .filter(Rule.id.in_(db.session.query(base_ids)), Rule.malware.isnot(None))
            .group_by(Rule.malware).all())
    counts = {}
    for column, n in rows:
        for token in {t for t in (column or '').split('|') if t}:
            counts[token] = counts.get(token, 0) + n
    out = []
    for badge in malware_badges('|' + '|'.join(t for t in counts if ':' not in t) + '|'):
        label = badge['label']
        details = sorted(((t.split(':', 1)[1], c) for t, c in counts.items() if t.startswith(label + ':')), key=lambda x: -x[1])
        out.append({**badge, 'name': label, 'count': counts[label],
                    'details': [{'name': f'{label}:{d}', 'label': d, 'count': c} for d, c in details]})
    return sorted(out, key=lambda b: -b['count'])


def get_licenses_usage_with_filter(search_query, filters: dict = None):
    """
    Groups rules by license and counts them, scoped to rules matching every
    OTHER currently active filter ('license' must already be excluded from
    `filters`).
    """
    base_ids = filter_rules(**(filters or {})).order_by(None).with_entities(Rule.id).subquery()

    query = db.session.query(
        Rule.license.label('license'),
        func.count(Rule.id).label('count')
    ).filter(Rule.id.in_(db.session.query(base_ids)),
             Rule.license != None, Rule.license != '', Rule.license != '[]')

    if search_query:
        query = query.filter(Rule.license.ilike(f'%{search_query}%'))

    return query.group_by(Rule.license).order_by(func.count(Rule.id).desc()).all()


def get_branches_usage_with_filter(search_query=None, filters: dict = None):
    """
    Groups rules by git branch and counts them, scoped to rules matching every
    OTHER currently active filter ('branch' must already be excluded from
    `filters`). Rules with no branch (not imported from GitHub, or imported
    before branch tracking existed) are excluded, same as source/license.
    """
    base_ids = filter_rules(**(filters or {})).order_by(None).with_entities(Rule.id).subquery()

    query = db.session.query(
        Rule.branch.label('branch'),
        func.count(Rule.id).label('count')
    ).filter(Rule.id.in_(db.session.query(base_ids)), Rule.branch != None, Rule.branch != '')

    if search_query:
        query = query.filter(Rule.branch.ilike(f'%{search_query}%'))

    return query.group_by(Rule.branch).order_by(func.count(Rule.id).desc()).all()


def get_authors_usage_with_filter(search_query=None, filters: dict = None):
    """Distinct rule authors with usage counts, scoped to rules matching every
    OTHER currently active filter ('author' must already be excluded from
    `filters`)."""
    base_ids = filter_rules(**(filters or {})).order_by(None).with_entities(Rule.id).subquery()

    query = db.session.query(
        Rule.author.label('author'),
        func.count(Rule.id).label('count')
    ).filter(Rule.id.in_(db.session.query(base_ids)),
             Rule.author.isnot(None), Rule.author != '', Rule.author != 'Unknown')

    if search_query:
        query = query.filter(Rule.author.ilike(f'%{search_query}%'))

    return query.group_by(Rule.author).order_by(func.count(Rule.id).desc()).all()


def get_editors_usage_with_filter(search_query=None, filters: dict = None):
    """Distinct Rulezet editors (uploaders) with usage counts, scoped to rules
    matching every OTHER currently active filter ('editor_names' must already
    be excluded from `filters`)."""
    base_ids = filter_rules(**(filters or {})).order_by(None).with_entities(Rule.id).subquery()

    editor_col = func.coalesce(User.username, func.concat(User.first_name, ' ', User.last_name))
    query = (db.session.query(
        editor_col.label('name'),
        func.count(Rule.id).label('count')
    )
    .join(User, User.id == Rule.user_id)
    .filter(Rule.id.in_(db.session.query(base_ids))))

    if search_query:
        query = query.filter(editor_col.ilike(f'%{search_query}%'))

    return query.group_by(editor_col).order_by(func.count(Rule.id).desc()).all()


def get_tags_for_rule(rule_id: int) -> List[Tag]:
    """
    Retrieve a list of active Tag objects associated with a rule.
    Users see only 'public' tags, while Admins see 'public' and 'private' tags.
    """
    query = (
        db.session.query(Tag)
        .join(RuleTagAssociation, RuleTagAssociation.tag_id == Tag.id)
        .filter(
            RuleTagAssociation.rule_id == rule_id,
            Tag.is_active == True
        )
    )

    if current_user.is_authenticated:
        if not current_user.is_admin():
            query = query.filter(
                or_(
                    Tag.visibility.ilike('public'),
                    and_(
                        Tag.visibility.ilike('private'), 
                        Tag.created_by == current_user.id
                    )
                )
            )
    else:
        query = query.filter(Tag.visibility.ilike('public'))

    return query.all()


def get_tags_for_rules_batch(rule_ids: List[int]) -> dict:
    """Return {rule_id: [Tag, ...]} for all given rule IDs in one query."""
    if not rule_ids:
        return {}

    query = (
        db.session.query(RuleTagAssociation.rule_id, Tag)
        .join(Tag, RuleTagAssociation.tag_id == Tag.id)
        .filter(
            RuleTagAssociation.rule_id.in_(rule_ids),
            Tag.is_active == True,
        )
    )

    if current_user.is_authenticated:
        if not current_user.is_admin():
            query = query.filter(
                or_(
                    Tag.visibility.ilike('public'),
                    and_(
                        Tag.visibility.ilike('private'),
                        Tag.created_by == current_user.id,
                    ),
                )
            )
    else:
        query = query.filter(Tag.visibility.ilike('public'))

    result: dict = {}
    for rule_id, tag in query.all():
        result.setdefault(rule_id, []).append(tag)
    return result


TAG_USAGE_CACHE_SECONDS = 60


def tag_usage_snapshot(filters: dict = None) -> list:
    """Every tag used by the rules matching `filters`, with its rule count —
    the base of the lazy tag-filter views (tags_core.usage_view).

    Computed once per filter state and cached briefly: every view of the
    panel (folders, a folder's pages, a search) then reads the cache instead
    of re-aggregating ~1M rule/tag links. Shared by every user — rule counts
    don't depend on who asks; per-user tag visibility is applied afterwards.
    count(*) not count(DISTINCT rule_id): a (rule, tag) pair is only ever
    inserted once, and the DISTINCT made this 5x slower (1.2 s vs 0.25 s).
    """
    import json as _json
    from app import memory_cache
    from app.features.tags.tags_core import usage_snapshot
    key = 'tag_usage_snapshot:' + _json.dumps(filters or {}, sort_keys=True, default=str)
    cached = memory_cache.get(key)
    if cached is not None:
        return cached
    base_ids = filter_rules(**(filters or {})).order_by(None).with_entities(Rule.id).subquery()
    usage = dict(
        db.session.query(RuleTagAssociation.tag_id, func.count(RuleTagAssociation.id))
        .join(base_ids, base_ids.c.id == RuleTagAssociation.rule_id)
        .group_by(RuleTagAssociation.tag_id)
        .all()
    )
    snapshot = usage_snapshot(usage)
    memory_cache.set(key, snapshot, timeout=TAG_USAGE_CACHE_SECONDS)
    return snapshot


def get_all_used_tags_with_counts(filters: dict = None):
    """
    Returns tags with their usage count, scoped to rules matching every OTHER
    currently active filter ('tags' must already be excluded from `filters`
    — see parse_facet_filters).
    """
    base_ids = filter_rules(**(filters or {})).order_by(None).with_entities(Rule.id).subquery()

    query = (
        db.session.query(
            Tag,
            func.count(func.distinct(RuleTagAssociation.rule_id)).label('usage_count')
        )
        .join(RuleTagAssociation, Tag.id == RuleTagAssociation.tag_id)
        .filter(Tag.is_active.is_(True))
        .filter(RuleTagAssociation.rule_id.in_(db.session.query(base_ids)))
    )

    if current_user.is_authenticated:
        if not current_user.is_admin():
            query = query.filter(
                or_(
                    Tag.visibility.ilike('public'),
                    and_(
                        Tag.visibility.ilike('private'),
                        Tag.created_by == current_user.id
                    )
                )
            )
    else:
        query = query.filter(Tag.visibility.ilike('public'))


    results = (
        query.group_by(Tag.id)
        .order_by(func.count(func.distinct(RuleTagAssociation.rule_id)).desc(), Tag.name.asc())
        .all()
    )

    tags_list = []
    for tag_obj, count in results:
        tag_data = tag_obj.to_json()
        tag_data['usage_count'] = count
        tags_list.append(tag_data)
    return tags_list

def get_tags_for_rule(rule_id: int) -> List[Tag]:
    """
    Retrieve a list of active Tag objects associated with a rule.
    Users see only 'public' tags, while Admins see 'public' and 'private' tags.
    """
    query = (
        db.session.query(Tag)
        .join(RuleTagAssociation, RuleTagAssociation.tag_id == Tag.id)
        .filter(
            RuleTagAssociation.rule_id == rule_id,
            Tag.is_active == True
        )
    )

    if current_user and current_user.is_authenticated:
        if not current_user.is_admin():
            query = query.filter(
                or_(
                    Tag.visibility.ilike('public'),
                    and_(
                        Tag.visibility.ilike('private'),
                        Tag.created_by == current_user.id
                    )
                )
            )
    else:
        query = query.filter(Tag.visibility.ilike('public'))


    return query.all()



def get_similarity_result(sid: str):
    return SimilarResult.query.filter_by(uuid=sid).first()

def get_similar_rules_query(rule_id):
    """
    Returns a query object for similarities related to a specific rule.
    """
    RuleSource = aliased(Rule)
    RuleTarget = aliased(Rule)

    # We return the query object itself, WITHOUT .all()
    return db.session.query(RuleSimilarity, RuleSource, RuleTarget)\
        .join(RuleSource, RuleSimilarity.rule_id == RuleSource.id)\
        .join(RuleTarget, RuleSimilarity.similar_rule_id == RuleTarget.id)\
        .filter(RuleSimilarity.rule_id == rule_id)\
        .order_by(RuleSimilarity.score.desc())

def get_top_global_duplicates_query(min_score=0.85, filters=None, search=None):
    RuleA = aliased(Rule)
    RuleB = aliased(Rule)

    query = db.session.query(RuleSimilarity, RuleA, RuleB)\
        .join(RuleA, RuleSimilarity.rule_id == RuleA.id)\
        .join(RuleB, RuleSimilarity.similar_rule_id == RuleB.id)\
        .filter(
            RuleSimilarity.score >= min_score,
            RuleSimilarity.rule_id < RuleSimilarity.similar_rule_id
        )

    if search:
        like = f"%{search}%"
        query = query.filter(or_(
            RuleA.title.ilike(like),
            RuleB.title.ilike(like),
            RuleA.author.ilike(like),
            RuleB.author.ilike(like)
        ))

    if filters:
        if filters.get('format'):
            query = query.filter(or_(
                RuleA.format == filters['format'],
                RuleB.format == filters['format']
            ))
        source_mode = filters.get('source_mode')
        if source_mode == 'same':
            query = query.filter(RuleA.source == RuleB.source)
        elif source_mode == 'different':
            query = query.filter(RuleA.source != RuleB.source)


        author_mode = filters.get('author_mode')
        if author_mode == 'same':
            query = query.filter(RuleA.author == RuleB.author)
        elif author_mode == 'different':
            query = query.filter(RuleA.author != RuleB.author)
        

    return query.order_by(RuleSimilarity.score.desc())

def get_similarity_list_page(page: int = 1, per_page: int = 20, exclude_uuids=None):
    query = SimilarResult.query
    if not current_user.is_admin():
        query = query.filter_by(user_id=str(current_user.id))
    if exclude_uuids:
        # A SimilarResult row is created the moment a scan starts (not once it
        # finishes) so its stats can be filled in at the end — while a scan is
        # still running, its row already exists but with zeroed-out counters.
        # Excluding it here keeps it out of History until it's actually done;
        # it's already visible in the "Running now" panel in the meantime.
        query = query.filter(SimilarResult.uuid.notin_(exclude_uuids))
    return query.paginate(page=page, per_page=per_page, max_per_page=50)


def delete_similarity_history(uuid: str):
    try:
        RuleSimilarity.query.filter_by(result_uuid=uuid).delete()


        SimilarResult.query.filter_by(uuid=uuid).delete()

        db.session.commit()
        try:
            from app.features.rule.github_repo_core import sync_conflict_counts
            sync_conflict_counts()
        except Exception:
            db.session.rollback()
        return True
    except Exception as e:
        db.session.rollback()
        return False
    

def get_similar_rule(rule_id: int = None, number: int = None):
    query = db.session.query(RuleSimilarity, Rule).join(
        Rule, RuleSimilarity.similar_rule_id == Rule.id
    ).order_by(RuleSimilarity.score.desc())

    if rule_id:
        query = query.filter(RuleSimilarity.rule_id == rule_id)
    
    if number:
        query = query.limit(number)
    
    return query.all()
   

# ── Rule Scope ─────────────────────────────────────────────────────────────────

def get_scopes(rule_id: int, current_user_id: int = None, page: int = 1, per_page: int = 20,
               works_filter: str = 'all', search: str = '', criterion: tuple = None,
               notes_only: bool = False, sort: str = 'newest', author_id: int = None):
    """Scope declarations of a rule, one page at a time.

    Returns a dict: the page of declarations (newest first) matching
    `works_filter` ('all' | 'ok' | 'ko'), `search` (author name, notes or
    criterion value, case-insensitive), `criterion` ((key, value) the
    declaration must list), `notes_only`, `author_id` (one member's
    declarations), sorted by `sort` ('newest' | 'oldest'); the pagination
    info, the members who declared (with their number of declarations), the works /
    doesn't-work counts and the reported environments — those two over every
    declaration, whatever the filter — and the current user's own declaration.
    """
    all_scopes = (RuleScope.query.filter_by(rule_id=rule_id)
                  .order_by(RuleScope.created_at.desc(), RuleScope.id.desc()).all())
    works_count  = sum(1 for s in all_scopes if s.works)
    nworks_count = len(all_scopes) - works_count

    # Reported environments: per criterion, per value, how many say works / doesn't.
    groups = {}
    for s in all_scopes:
        for e in (s.entries or []):
            if not isinstance(e, dict) or not e.get('key') or not e.get('value'):
                continue
            v = groups.setdefault(e['key'], {}).setdefault(e['value'], {'value': e['value'], 'ok': 0, 'ko': 0})
            v['ok' if s.works else 'ko'] += 1
    environments = [
        {'key': key, 'values': sorted(values.values(), key=lambda v: -(v['ok'] + v['ko']))}
        for key, values in groups.items()
    ]

    # Members who declared, most declarations first.
    authors = {}
    for s in all_scopes:
        a = authors.setdefault(s.user_id, {'user_id': s.user_id,
                                           'username': s.user.get_username() if s.user else 'Unknown',
                                           'avatar': s.user.get_avatar_url() if s.user else None, 'count': 0})
        a['count'] += 1
    authors = sorted(authors.values(), key=lambda a: (-a['count'], a['username'].lower()))

    matching = all_scopes
    if author_id:
        matching = [s for s in matching if s.user_id == author_id]
    if works_filter in ('ok', 'ko'):
        matching = [s for s in matching if s.works == (works_filter == 'ok')]
    if criterion and criterion[0] and criterion[1]:
        ck, cv = criterion
        matching = [s for s in matching
                    if any(isinstance(e, dict) and e.get('key') == ck and e.get('value') == cv for e in (s.entries or []))]
    if notes_only:
        matching = [s for s in matching if (s.comment or '').strip()]
    q = (search or '').strip().lower()
    if q:
        def _hit(s):
            name = (s.user.get_username() if s.user else '') or ''
            values = ' '.join(str(e.get('value', '')) for e in (s.entries or []) if isinstance(e, dict))
            return q in name.lower() or q in (s.comment or '').lower() or q in values.lower()
        matching = [s for s in matching if _hit(s)]

    if sort == 'oldest':
        matching = list(reversed(matching))
    per_page = max(1, min(per_page, 100))
    total = len(matching)
    total_pages = max(1, -(-total // per_page))
    page = max(1, min(page, total_pages))
    page_items = matching[(page - 1) * per_page: page * per_page]

    # The current user's own declarations (all of them: the page checks a new
    # one isn't an exact duplicate before sending it).
    my_scopes = [s.to_json() for s in all_scopes if current_user_id and s.user_id == current_user_id]

    return {
        'scopes':       [s.to_json() for s in page_items],
        'total':        total,
        'page':         page,
        'total_pages':  total_pages,
        'works_count':  works_count,
        'nworks_count': nworks_count,
        'environments': environments,
        'my_scopes':    my_scopes,
        'authors':      authors,
    }


def scope_signature(works: bool, entries: list, comment: str) -> tuple:
    """What makes two declarations "the same": status, the set of criteria
    (order, case and surrounding spaces ignored) and the notes (trimmed)."""
    crit = sorted(((e.get('key') or '').strip().lower(), (e.get('value') or '').strip().lower())
                  for e in (entries or []) if isinstance(e, dict))
    return bool(works), tuple(crit), (comment or '').strip()


def save_scope(rule_id: int, user_id: int, works: bool, entries: list, comment: str, scope_id: int = None):
    """Create a scope declaration, or update the user's declaration `scope_id`.

    A user can declare several scopes for a rule, but never twice exactly the
    same one (see scope_signature). Returns (scope_json, is_new, error) where
    error is None, 'duplicate' or 'not_found'.
    """
    signature = scope_signature(works, entries, comment)
    mine = RuleScope.query.filter_by(rule_id=rule_id, user_id=user_id).all()
    if any(s.id != scope_id and scope_signature(s.works, s.entries, s.comment) == signature for s in mine):
        return None, False, 'duplicate'

    if scope_id is not None:
        scope = next((s for s in mine if s.id == scope_id), None)
        if not scope:
            return None, False, 'not_found'
        is_new = False
    else:
        scope = RuleScope(uuid=str(uuid.uuid4()), rule_id=rule_id, user_id=user_id)
        db.session.add(scope)
        is_new = True
    scope.works   = works
    scope.entries = entries
    scope.comment = comment or None
    scope.updated_at = datetime.datetime.now(tz=datetime.timezone.utc)
    db.session.commit()
    return scope.to_json(), is_new, None


def delete_scope(rule_id: int, scope_id: int, user):
    """Delete scope declaration `scope_id` of a rule — its author or an admin.
    Returns True if deleted, False if not found or not allowed."""
    scope = RuleScope.query.filter_by(id=scope_id, rule_id=rule_id).first()
    if not scope or (scope.user_id != user.id and not user.is_admin()):
        return False
    db.session.delete(scope)
    db.session.commit()
    return True
