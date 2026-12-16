"""
log_action_defaults.py — How activity-log actions are sorted (category, level) from their name.

Title, icon and public visibility of each action are the setting logs.actions
(app/config/logs.actions.json, Admin → Configuration); an action missing there gets
a title and icon made from its name and stays private.
"""

from __future__ import annotations

# Known category prefixes (first segment of action)
KNOWN_CATEGORIES = frozenset({
    'rule', 'bundle', 'bundle_comment', 'user', 'tag', 'job',
    'github', 'admin', 'comment', 'connector', 'api', 'chatbot', 'blog', 'proposal', 'alert',
})

# Prefix to display category mapping
CATEGORY_MAP: dict[str, str] = {
    'bundle_comment': 'comment',
    'proposal': 'rule',
}

WARNING_KEYWORDS = (
    'delete', 'trash', 'demote', 'reject', 'ban', 'bulk_delete', 'logs_bulk_delete',
    'source_deleted', 'remove_user', 'family_delete',
)
SUCCESS_KEYWORDS = (
    'create', 'register', 'add', 'approved', 'promote', 'import_started', 'pull_done',
    'restore', 'verified',
)
