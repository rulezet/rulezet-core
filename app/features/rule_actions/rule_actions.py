"""Rule actions page: pick rules, then the modules your role allows — see rule_actions_core.py."""
from flask import Blueprint, abort, render_template
from flask_login import current_user, login_required

from . import rule_actions_core as RuleActionsModel

rule_actions_blueprint = Blueprint('rule_actions', __name__, url_prefix='/rule-actions')


@rule_actions_blueprint.route('/', methods=['GET'])
@login_required
def hub():
    modules = RuleActionsModel.modules_for(current_user)
    if not modules:
        abort(403)
    keys = {m['key'] for m in modules}
    is_admin = current_user.is_admin()
    # "All rules" only means something for the job modules (a permission, every rule)
    has_all = any(m['scope'] == 'any' and RuleActionsModel.get_module(m['key']).get('permission') for m in modules)
    ctx = {'modules': modules, 'is_admin': is_admin, 'has_all': has_all,
           'can_lift_ai_caps': is_admin or current_user.has_permission('ai.manage'),
           'field_meta': {}, 'parseable_fields': [], 'imported_tag_formats': [], 'metadata_formats': []}
    if 'fields' in keys:
        from app.features.rule.field_parser_core import FIELD_META, PARSEABLE_FIELD_KEYS
        ctx.update(field_meta=FIELD_META, parseable_fields=PARSEABLE_FIELD_KEYS)
    if 'imported' in keys:
        from app.features.tags.imported_tags_core import FORMAT_TAG_SOURCES, format_rule_counts
        counts = format_rule_counts()
        ctx['imported_tag_formats'] = [{'format': fmt, 'where': where, 'rules': counts.get(fmt, 0)}
                                       for fmt, where in FORMAT_TAG_SOURCES.items()]
    if 'metadata' in keys:
        from app.features.rule.rule_metadata_core import FORMAT_METADATA_SOURCES, format_rule_counts as metadata_counts
        counts = metadata_counts()
        ctx['metadata_formats'] = [{'format': fmt, 'rules': n,
                                    'where': FORMAT_METADATA_SOURCES.get(fmt, 'well-known "# key: value" header comments')}
                                   for fmt, n in sorted(counts.items(), key=lambda kv: -kv[1])]
    return render_template('rule_actions/hub.html', **ctx)


def _body():
    from app.core.utils.utils import json_object
    return json_object() or {}


@rule_actions_blueprint.route('/resolve', methods=['POST'])
@login_required
def resolve():
    """What a module would act on: {count, refused, ids} — ids only up to MAX_RULES (null above);
    `refused` = rules left out because they are not the user's own (module limited to them).
    rule_ids: a list, "MINE" or "ALL" (+ filters: "all matching" of the rule picker)."""
    from flask import jsonify
    data = _body()
    count, refused, ids, error = RuleActionsModel.count_scope(
        current_user, str(data.get('module') or ''), data.get('rule_ids'), data.get('filters'))
    if error:
        return jsonify({'success': False, 'message': error}), 400
    return jsonify({'success': True, 'ids': ids, 'count': count, 'refused': refused,
                    'max': RuleActionsModel.MAX_RULES})


@rule_actions_blueprint.route('/run/delete', methods=['POST'])
@login_required
def run_delete():
    """Move the user's own rules (admins: any) to the trash — one batch, restorable from the trash."""
    import uuid as _uuid
    from flask import jsonify
    from app.core.utils.activity_log import log_activity
    from app.features.rule import rule_core as RuleModel
    from app.features.account import account_core as AccountModel
    from app.core.db_class.rule import Rule

    data = _body()
    if data.get('rule_ids') == 'ALL' and not RuleActionsModel.clean_filters(data.get('filters')) and current_user.is_admin():
        return jsonify({'success': False, 'message': 'Not every rule at once: pick the rules or filter them.',
                        'toast_class': 'danger-subtle'}), 400
    count, refused, ids, error = RuleActionsModel.count_scope(current_user, 'delete', data.get('rule_ids'), data.get('filters'))
    if not error and ids is None:
        error = f'{count:,} rules: at most {RuleActionsModel.MAX_RULES:,} at once — narrow them down.'
    if error:
        return jsonify({'success': False, 'message': error, 'toast_class': 'danger-subtle'}), 400
    if not ids:
        return jsonify({'success': False, 'message': 'None of these rules is yours to delete.', 'toast_class': 'warning-subtle'}), 400
    owner_ids = {u for (u,) in Rule.query.with_entities(Rule.user_id).filter(Rule.id.in_(ids)).distinct()}
    batch_uuid = str(_uuid.uuid4())
    count = RuleModel.soft_delete_rule_list(ids, current_user.id, batch_uuid=batch_uuid)
    for user_id in owner_ids:
        profil = AccountModel.get_or_create_gamification_profile(user_id) if user_id else None
        if profil:
            AccountModel.update_rules_owned_gamification(profil.id, user_id)
    log_activity('rule.bulk_delete', f'Moved {count} rule(s) to trash (Rule actions)',
                 extra={'count': count, 'batch_uuid': batch_uuid})
    msg = f'{count} rule(s) moved to the trash.' + (f' {refused} not yours, left as they are.' if refused else '')
    return jsonify({'success': True, 'count': count, 'refused': refused, 'batch_uuid': batch_uuid,
                    'message': msg, 'toast_class': 'success-subtle'})


@rule_actions_blueprint.route('/run/tags', methods=['POST'])
@login_required
def run_tags():
    """Add or remove tags on the user's own rules (admins: any) — a background job."""
    from flask import jsonify
    from app.core.utils.activity_log import log_activity
    from app.core.db_class.tag import Tag
    from app.features.jobs.jobs_core import create_job

    data = _body()
    mode = data.get('mode') if data.get('mode') in ('add', 'remove') else None
    tag_ids = data.get('tag_ids')
    if not mode or not isinstance(tag_ids, list) or not tag_ids or not all(isinstance(i, int) for i in tag_ids) or len(tag_ids) > 50:
        return jsonify({'success': False, 'message': 'Pick add or remove and 1 to 50 tags.'}), 400
    tags = Tag.query.filter(Tag.id.in_(tag_ids)).all()
    if not tags:
        return jsonify({'success': False, 'message': 'None of these tags exists.'}), 400
    count, refused, _ids, error = RuleActionsModel.count_scope(current_user, 'tags', data.get('rule_ids'), data.get('filters'))
    filters, error2 = (None, error) if error else RuleActionsModel.scope_filters(current_user, 'tags', data.get('rule_ids'), data.get('filters'))
    if error2:
        return jsonify({'success': False, 'message': error2}), 400
    if not count:
        return jsonify({'success': False, 'message': 'None of these rules is yours to tag.'}), 400
    names = ', '.join(t.name for t in tags)[:120]
    job = create_job(job_type='bulk_add_tag_to_rules' if mode == 'add' else 'bulk_remove_tag_from_rules',
                     label=f"{'Add' if mode == 'add' else 'Remove'} {names} — {count} rule(s)"[:200],
                     payload={'tag_ids': [t.id for t in tags], 'filters': filters, 'user_id': current_user.id},
                     created_by=current_user.id)
    if not job:
        return jsonify({'success': False, 'message': 'Failed to create job'}), 500
    log_activity(f'rule.bulk_tag_{mode}', f'{mode.title()} tags {names} on {count} rule(s) (Rule actions)',
                 target_type='job', target_id=job.id, target_uuid=job.uuid)
    return jsonify({'success': True, 'job': job.to_json(), 'refused': refused,
                    'message': f'Tag job queued for {count:,} rule(s).' + (f' {refused} not yours, skipped.' if refused else '')})


# ── Job modules: one job type each, on the picked rules (`filters` of jobs' _build_rule_query) ──

def _ownership_payload(data):
    from app.core.db_class.user import User
    from app.core.utils.utils import as_db_id
    owner = User.query.get(as_db_id(data.get('new_owner_id')) or 0)
    if not owner:
        return None, 'Pick the new owner.'
    return {'new_owner_id': owner.id}, None


def _ai_analysis_payload(data):
    payload = {
        'agent_key': 'rule_analysis',
        'script': 'deep' if data.get('script') == 'deep' else 'standard',
        'regenerate_existing': bool(data.get('regenerate_existing')),
        'default_public': bool(data.get('default_public')),
    }
    # lifting the run caps is an AI admin decision (same rule as /jobs/create)
    if current_user.is_admin() or current_user.has_permission('ai.manage'):
        payload.update(unlimited_batch=bool(data.get('unlimited_batch')), unlimited_time=bool(data.get('unlimited_time')),
                       batch_size=max(1, min(int(data.get('batch_size') or 50), 100_000)),
                       max_seconds=max(1, min(int(data.get('max_seconds') or 900), 7 * 86400)))
    return payload, None


JOB_MODULES = {
    # key: (job type, label, extra payload from the request → (payload, error))
    'quality':     ('compute_rule_quality_score', 'Analyze quality', lambda d: ({}, None)),
    'ownership':   ('bulk_transfer_ownership', 'Transfer ownership', _ownership_payload),
    'ai_analysis': ('ai_generate', 'AI rule analysis', _ai_analysis_payload),
}


@rule_actions_blueprint.route('/run/job/<key>', methods=['POST'])
@login_required
def run_job(key):
    """Queue the job of a job module on the picked rules (ids, My rules, or all matching + filters)."""
    from flask import jsonify
    from app.core.utils.activity_log import log_activity
    from app.features.jobs.jobs_core import create_job

    spec = JOB_MODULES.get(key)
    if not spec:
        return jsonify({'success': False, 'message': 'Unknown module.'}), 404
    job_type, label, build = spec
    data = _body()
    count, _refused, _ids, error = RuleActionsModel.count_scope(current_user, key, data.get('rule_ids'), data.get('filters'))
    if error:
        return jsonify({'success': False, 'message': error}), 400
    if not count:
        return jsonify({'success': False, 'message': 'No rule to work on.'}), 400
    filters, error = RuleActionsModel.scope_filters(current_user, key, data.get('rule_ids'), data.get('filters'))
    if error:
        return jsonify({'success': False, 'message': error}), 400
    try:
        extra, error = build(data)
    except (TypeError, ValueError):
        extra, error = None, 'Invalid settings.'
    if error:
        return jsonify({'success': False, 'message': error}), 400
    job = create_job(job_type=job_type, label=f'{label} — {count:,} rule(s)',
                     payload={**extra, 'filters': filters, 'user_id': current_user.id}, created_by=current_user.id)
    if not job:
        return jsonify({'success': False, 'message': 'Failed to create job'}), 500
    log_activity(f'rule_actions.{key}', f'{label} on {count:,} rule(s) (Rule actions)',
                 target_type='job', target_id=job.id, target_uuid=job.uuid)
    return jsonify({'success': True, 'job': job.to_json(), 'message': f'{label}: job queued for {count:,} rule(s).'})
