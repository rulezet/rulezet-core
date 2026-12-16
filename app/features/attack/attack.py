from flask import Blueprint, jsonify, redirect, request, render_template, abort
from flask_login import login_required, current_user
from app import cache, memory_cache
from app.core.utils.utils import as_db_id, json_object
from . import attack_core as AttackModel
from . import attack_kit_core as AttackKit
from ..jobs import jobs_core as JobModel

attack_blueprint = Blueprint('attack_blueprint', __name__)


# ── Technique catalogue ───────────────────────────────────────────────────────

@attack_blueprint.route('/techniques')
def list_techniques():
    tactic = request.args.get('tactic')
    return jsonify(AttackModel.get_all_techniques(tactic))


@attack_blueprint.route('/techniques/search')
def search_techniques():
    q = request.args.get('q', '')
    limit = request.args.get('limit', 20, type=int) or 20   # not a number → default
    limit = max(1, min(limit, 50))
    return jsonify(AttackModel.search_techniques(q, limit))


@attack_blueprint.route('/stats')
def stats():
    return jsonify(AttackModel.get_stats())


@attack_blueprint.route('/techniques/usage')
@memory_cache.cached(timeout=60, query_string=True)
def techniques_usage():
    """Techniques associated with at least one rule matching every currently
    active RuleList filter (format, tags, sources, licenses, CVEs, author...),
    with counts scoped to that filtered set. Used by the RuleList ATT&CK
    filter dropdown — this is what keeps its counts accurate as other
    filters are applied (e.g. picking format=suricata).

    Cached 60s (see the comment above get_rules_sources_usage in rule.py
    for the same pattern/reasoning) — this refetches on every other filter
    change too."""
    from app.core.db_class.attack import AttackTechnique, RuleAttackAssociation
    from app.core.db_class.rule import Rule
    from app import db
    from sqlalchemy import func
    from app.features.rule import rule_core as RuleModel

    if request.args.get('all'):
        # every technique, with its rule count (0 for none): a picker on a rule form, not a filter
        used = dict(db.session.query(RuleAttackAssociation.technique_id, func.count(func.distinct(RuleAttackAssociation.rule_id)))
                    .join(Rule, Rule.id == RuleAttackAssociation.rule_id).filter(Rule.is_deleted == False)  # noqa: E712
                    .group_by(RuleAttackAssociation.technique_id).all())
        techs = AttackTechnique.query.with_entities(AttackTechnique.technique_id, AttackTechnique.name, AttackTechnique.tactic_keys).all()
        return jsonify({'techniques': sorted(({'id': t.technique_id, 'name': t.name, 'tactic_keys': t.tactic_keys or [],
                                               'count': used.get(t.technique_id, 0)} for t in techs), key=lambda x: (-x['count'], x['id']))})
    filters = RuleModel.parse_facet_filters(request.args, exclude=['attacks'])
    base_ids = RuleModel.filter_rules(**filters).order_by(None).with_entities(Rule.id).subquery()

    rows = (
        db.session.query(
            AttackTechnique.technique_id,
            AttackTechnique.name,
            func.count(func.distinct(RuleAttackAssociation.rule_id)).label('count'),
        )
        .join(RuleAttackAssociation, RuleAttackAssociation.technique_id == AttackTechnique.technique_id)
        .filter(RuleAttackAssociation.rule_id.in_(db.session.query(base_ids)))
        .group_by(AttackTechnique.technique_id, AttackTechnique.name)
        .order_by(func.count(func.distinct(RuleAttackAssociation.rule_id)).desc())
        .all()
    )
    # Fetch tactic_keys separately to avoid GROUP BY on JSON column
    tech_ids = [r.technique_id for r in rows]
    tactic_map = {}
    if tech_ids:
        tac_rows = (
            db.session.query(AttackTechnique.technique_id, AttackTechnique.tactic_keys)
            .filter(AttackTechnique.technique_id.in_(tech_ids))
            .all()
        )
        tactic_map = {r.technique_id: r.tactic_keys or [] for r in tac_rows}
    return jsonify({'techniques': [
        {'id': r.technique_id, 'name': r.name, 'tactic_keys': tactic_map.get(r.technique_id, []), 'count': r.count}
        for r in rows
    ]})


# ── Per-rule associations ─────────────────────────────────────────────────────

def _active_rule(rule_id):
    """The active rule `rule_id`, or None — also for an id no database row
    can have (an out-of-range number would crash the lookup)."""
    from app.features.rule import rule_core as RuleModel
    return RuleModel.get_rule(rule_id) if as_db_id(rule_id) else None


@attack_blueprint.route('/rule/<int:rule_id>')
def get_rule_techniques(rule_id):
    if not _active_rule(rule_id):
        return jsonify({'error': 'Rule not found'}), 404
    return jsonify(AttackModel.get_techniques_for_rule(rule_id))


@attack_blueprint.route('/rule/<int:rule_id>/add', methods=['POST'])
@login_required
def add_to_rule(rule_id):
    from app.core.utils.activity_log import log_activity
    from app.features.rule import rule_core as RuleModel
    rule = _active_rule(rule_id)
    if not rule:
        return jsonify({'error': 'Rule not found'}), 404
    is_owner_or_admin = rule.user_id == current_user.id or current_user.is_admin()
    if not is_owner_or_admin and not current_user.has_permission('rule.tag_any'):
        return jsonify({'error': 'Forbidden'}), 403

    technique_id = json_object().get('technique_id')
    if not isinstance(technique_id, str) or not technique_id.strip():
        return jsonify({'error': 'technique_id required'}), 400

    old_snapshot = RuleModel.rule_metadata_snapshot(rule)
    assoc, status = AttackModel.add_technique_to_rule(rule_id, technique_id, current_user.id, 'manual')
    if status == 'technique_not_found':
        return jsonify({'error': 'Technique not found'}), 404

    if not is_owner_or_admin and status == 'created':
        # Credit + audit trail for a non-owner change — same treatment as
        # tags/CVEs via edit_rule's restricted branch, so a Tag Manager's
        # ATT&CK edits show up in the rule's contribution/history too.
        RuleModel.add_contributor(current_user.id, rule_id)
        new_snapshot = RuleModel.rule_metadata_snapshot(rule)
        log_activity("rule.quick_meta", f"Updated ATT&CK techniques on rule '{rule.title}' (id={rule_id})",
                     target_type="rule", target_id=rule_id, target_uuid=rule.uuid)
        RuleModel.create_rule_history({
            "id": rule_id, "title": rule.title, "success": True, "manual_submit": False,
            "message": "ATT&CK techniques updated",
            "new_content": rule.to_string, "old_content": rule.to_string,
            "old_snapshot": old_snapshot, "new_snapshot": new_snapshot,
            "change_type": "metadata",
        })

    return jsonify({'success': True, 'status': status, 'assoc': assoc.to_json() if assoc else None})


@attack_blueprint.route('/rule/<int:rule_id>/remove/<technique_id>', methods=['DELETE'])
@login_required
def remove_from_rule(rule_id, technique_id):
    from app.core.utils.activity_log import log_activity
    from app.features.rule import rule_core as RuleModel
    rule = _active_rule(rule_id)
    if not rule:
        return jsonify({'error': 'Rule not found'}), 404
    is_owner_or_admin = rule.user_id == current_user.id or current_user.is_admin()
    if not is_owner_or_admin and not current_user.has_permission('rule.tag_any'):
        return jsonify({'error': 'Forbidden'}), 403

    old_snapshot = RuleModel.rule_metadata_snapshot(rule)
    removed = AttackModel.remove_technique_from_rule(rule_id, technique_id)

    if not is_owner_or_admin and removed:
        RuleModel.add_contributor(current_user.id, rule_id)
        new_snapshot = RuleModel.rule_metadata_snapshot(rule)
        log_activity("rule.quick_meta", f"Updated ATT&CK techniques on rule '{rule.title}' (id={rule_id})",
                     target_type="rule", target_id=rule_id, target_uuid=rule.uuid)
        RuleModel.create_rule_history({
            "id": rule_id, "title": rule.title, "success": True, "manual_submit": False,
            "message": "ATT&CK techniques updated",
            "new_content": rule.to_string, "old_content": rule.to_string,
            "old_snapshot": old_snapshot, "new_snapshot": new_snapshot,
            "change_type": "metadata",
        })

    return jsonify({'success': removed})


# ── Heatmap & technique detail ────────────────────────────────────────────────

@attack_blueprint.route('/heatmap')
def heatmap():
    # Never cache this page itself: it renders the logged-in user (navbar,
    # menus) — a cached copy served one user's page to the next visitor.
    # The heavy part, /heatmap_data, stays cached (same for everyone).
    from app.features.ui.ui_core import render_ui
    return render_ui('attack/heatmap.html')


@attack_blueprint.route('/heatmap_data')
@cache.cached(timeout=60 * 60 * 6)
def heatmap_data():
    """Global ATT&CK coverage across every active rule — same for every
    visitor (no request.args, no current_user) and expensive to build (scans
    every Rule + RuleAttackAssociation). Cached 6h: a handful of rules
    changing their technique tags is invisible against the whole catalogue,
    so a few hours of staleness costs nothing worth avoiding this query on
    every page view for."""
    from app.features.attack.attack_core import get_global_coverage
    return jsonify(get_global_coverage())


@attack_blueprint.route('/gaps_data')
@cache.cached(timeout=60 * 60 * 6)
def gaps_data():
    """Techniques no active rule covers, by tactic — the "No rule yet" tab of the v2 ATT&CK page. Public like
    /heatmap_data (it only says what that page leaves out), same 6h cache."""
    from app.features.attack.attack_core import get_coverage_gaps
    return jsonify(get_coverage_gaps())


@attack_blueprint.route('/technique/<string:technique_id>')
def technique_detail(technique_id):
    """Public technique page — built like the CVE response kit (attack_kit_core.py)."""
    tech = AttackKit.get_technique(technique_id)
    if not tech:
        abort(404)
    from app.core.utils.share_card import share_card
    card = share_card(f'{tech.technique_id} {tech.name} — ATT&CK detection rules',
                      tech.description or f'Every detection rule on Rulezet for ATT&CK technique {tech.technique_id}.')
    return render_template('attack/technique_detail.html', technique=tech, card=card)


@attack_blueprint.route('/technique/<string:technique_id>/kit_data')
def technique_kit_data(technique_id):
    tech = AttackKit.get_technique(technique_id)
    if not tech:
        abort(404)
    data = AttackKit.build_kit(tech)
    from app.features.rule.rule import can_draft_with_ai
    data['ai_draft'] = {'available': can_draft_with_ai(),
                        'format': 'yara', 'prompt': AttackKit.ai_draft_prompt(tech)}
    return jsonify(data)


@attack_blueprint.route('/technique/<string:technique_id>/kit_stats')
def technique_kit_stats(technique_id):
    """The Coverage card's charts — fetched only when the card is opened."""
    tech = AttackKit.get_technique(technique_id)
    if not tech:
        abort(404)
    return jsonify(AttackKit.build_stats(tech))


@attack_blueprint.route('/technique/<string:technique_id>/download')
def technique_download(technique_id):
    from flask import send_file
    from app.core.utils.activity_log import log_activity
    tech = AttackKit.get_technique(technique_id)
    if not tech:
        abort(404)
    buffer, count = AttackKit.build_zip(tech)
    if not count:
        return jsonify({'success': False, 'message': 'There is no rule for this technique yet.'}), 404
    log_activity('attack.kit_download', f'Downloaded the {tech.technique_id} detection kit ({count} rules)',
                 extra={'technique_id': tech.technique_id, 'rules': count}, is_public=False, icon='fa-solid fa-file-zipper')
    return send_file(buffer, mimetype='application/zip', as_attachment=True,
                     download_name=f'{tech.technique_id}-rulezet-kit.zip')


@attack_blueprint.route('/technique/<string:technique_id>/bundle', methods=['POST'])
@login_required
def technique_bundle(technique_id):
    from app.core.utils.activity_log import log_activity
    tech = AttackKit.get_technique(technique_id)
    if not tech:
        abort(404)
    public = (request.get_json(silent=True) or {}).get('public', True) is not False
    bundle, message = AttackKit.create_kit_bundle(tech, current_user, public=public)
    if not bundle:
        return jsonify({'success': False, 'message': message}), 400
    log_activity('attack.kit_bundle', f'Created the bundle "{bundle.name}" from the {tech.technique_id} technique page',
                 target_type='bundle', target_id=bundle.id, target_uuid=bundle.uuid,
                 extra={'technique_id': tech.technique_id, 'public': public}, is_public=public, icon='fa-solid fa-boxes-stacked')
    return jsonify({'success': True, 'message': message, 'bundle_id': bundle.id, 'url': f'/bundle/detail/{bundle.id}'})


@attack_blueprint.route('/technique/<string:technique_id>/stats')
def technique_stats(technique_id):
    """Per-technique stats: rules by format + rules over time."""
    import datetime
    from collections import defaultdict
    from app import db
    from app.core.db_class.attack import AttackTechnique, RuleAttackAssociation
    from app.core.db_class.rule import Rule

    tid = technique_id.upper()
    tech = AttackTechnique.query.filter_by(technique_id=tid).first()
    if not tech:
        return jsonify({'error': 'not found'}), 404

    from sqlalchemy import func

    # Rules by format
    fmt_rows = (
        db.session.query(Rule.format, func.count(Rule.id))
        .join(RuleAttackAssociation, RuleAttackAssociation.rule_id == Rule.id)
        .filter(RuleAttackAssociation.technique_id == tid)
        .filter(Rule.is_deleted == False)
        .group_by(Rule.format)
        .order_by(func.count(Rule.id).desc())
        .all()
    )

    # Rules added over time (last 12 months, by month)
    now = datetime.datetime.utcnow()
    cutoff = now - datetime.timedelta(days=365)
    date_rows = (
        db.session.query(Rule.creation_date)
        .join(RuleAttackAssociation, RuleAttackAssociation.rule_id == Rule.id)
        .filter(RuleAttackAssociation.technique_id == tid)
        .filter(Rule.is_deleted == False)
        .filter(Rule.creation_date >= cutoff)
        .all()
    )
    bucket = defaultdict(int)
    for (dt,) in date_rows:
        if dt:
            if isinstance(dt, str):
                try: dt = datetime.datetime.fromisoformat(dt)
                except: continue
            bucket[dt.strftime('%Y-%m')] += 1

    labels, vals = [], []
    d = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    month_keys = []
    for _ in range(12):
        month_keys.append(d.strftime('%Y-%m'))
        d = (d - datetime.timedelta(days=1)).replace(day=1)
    month_keys.reverse()
    for mk in month_keys:
        try:
            nice = datetime.datetime.strptime(mk, '%Y-%m').strftime('%b %Y')
        except:
            nice = mk
        labels.append(nice)
        vals.append(bucket.get(mk, 0))

    # Sub-techniques count if this is a parent
    sub_count = AttackTechnique.query.filter_by(parent_technique_id=tid).count()

    return jsonify({
        'total_rules': sum(r[1] for r in fmt_rows),
        'sub_techniques': sub_count,
        'formats': {
            'title': 'Rules by Format',
            'categories': [r[0] or 'Unknown' for r in fmt_rows],
            'series': [{'values': [r[1] for r in fmt_rows]}],
        },
        'over_time': {
            'title': 'Rules covering this technique',
            'subtitle': 'Last 12 months',
            'categories': labels,
            'series': [{'name': 'Rules', 'values': vals}],
        },
    })


@attack_blueprint.route('/admin/analytics')
@login_required
def admin_analytics():
    if not current_user.is_admin():
        return jsonify({'error': 'Forbidden'}), 403
    from app.features.attack.attack_core import get_analytics_data
    return jsonify(get_analytics_data())


@attack_blueprint.route('/admin/gaps')
@login_required
def admin_gaps():
    if not current_user.is_admin():
        return jsonify({'error': 'Forbidden'}), 403
    from app.features.attack.attack_core import get_coverage_gaps
    return jsonify({'gaps': get_coverage_gaps()})


# ── Admin: trigger jobs ───────────────────────────────────────────────────────

@attack_blueprint.route('/admin/list')
@login_required
def admin_list():
    if not current_user.is_admin():
        abort(403)
    from app.features.ui.ui_core import current_ui
    if current_ui() == 'v2':
        # v2 has no ATT&CK admin page: the techniques are on the public one, the MITRE update and the parsing of the
        # rules are tasks of Admin › Workflows (attack_update_data, attack_parser)
        return redirect('/attack/heatmap')
    return render_template('admin/attack_list.html')


@attack_blueprint.route('/admin/techniques')
@login_required
def admin_techniques():
    """Server-side paginated + sorted admin API for ATT&CK techniques."""
    if not current_user.is_admin():
        return jsonify({'error': 'Forbidden'}), 403

    from app import db
    from app.core.db_class.attack import AttackTechnique, RuleAttackAssociation
    from sqlalchemy import func, asc, desc, cast, Text

    search          = request.args.get('search', '').strip()[:AttackModel.MAX_SEARCH_LENGTH + 1]
    tactic          = request.args.get('tactic', '').strip()[:AttackModel.MAX_SEARCH_LENGTH + 1]
    show_deprecated = request.args.get('show_deprecated', 'false').lower() == 'true'
    sort_by         = request.args.get('sort_by', 'technique_id')
    sort_dir        = request.args.get('sort_dir', 'asc').lower()
    try:
        page     = max(1, int(request.args.get('page', 1)))
        per_page = min(500, max(10, int(request.args.get('per_page', 50))))
    except (ValueError, TypeError):
        page, per_page = 1, 50

    count_subq = (
        AttackModel.active_assocs(
            RuleAttackAssociation.technique_id,
            func.count(RuleAttackAssociation.id).label('cnt'),
        )
        .group_by(RuleAttackAssociation.technique_id)
        .subquery()
    )

    q = (
        db.session.query(AttackTechnique, func.coalesce(count_subq.c.cnt, 0).label('rule_count'))
        .outerjoin(count_subq, count_subq.c.technique_id == AttackTechnique.technique_id)
    )

    if not show_deprecated:
        q = q.filter(AttackTechnique.deprecated == False)

    if search:
        like = f'%{search}%'
        q = q.filter(db.or_(
            AttackTechnique.technique_id.ilike(like),
            AttackTechnique.name.ilike(like),
        ))

    if tactic:
        # Works on both PostgreSQL JSON and SQLite TEXT-cast
        q = q.filter(cast(AttackTechnique.tactic_keys, Text).ilike(f'%"{tactic}"%'))

    # Sorting
    _SORT_COLS = {
        'technique_id':  AttackTechnique.technique_id,
        'name':          AttackTechnique.name,
        'rule_count':    count_subq.c.cnt,
        'is_subtechnique': AttackTechnique.is_subtechnique,
        'deprecated':    AttackTechnique.deprecated,
    }
    sort_col = _SORT_COLS.get(sort_by, AttackTechnique.technique_id)
    order_fn = desc if sort_dir == 'desc' else asc
    # Secondary sort by technique_id for stable ordering
    q = q.order_by(order_fn(sort_col), AttackTechnique.technique_id)

    total = q.count()
    pages = max(1, (total + per_page - 1) // per_page)
    page  = min(page, pages)

    rows = q.offset((page - 1) * per_page).limit(per_page).all()

    result = []
    for tech, rule_count in rows:
        d = tech.to_json()
        d['rule_count'] = int(rule_count)
        result.append(d)

    return jsonify({
        'techniques': result,
        'total':      total,
        'page':       page,
        'pages':      pages,
        'per_page':   per_page,
    })


@attack_blueprint.route('/admin/trigger_update', methods=['POST'])
@login_required
def trigger_update():
    if not current_user.is_admin():
        return jsonify({'error': 'Forbidden'}), 403
    job = JobModel.create_job(
        job_type='update_attack_data',
        payload={},
        label='Update MITRE ATT&CK data',
        created_by=current_user.id,
        total=1,
    )
    return jsonify({'success': True, 'job_id': job.id, 'job_uuid': job.uuid})


@attack_blueprint.route('/admin/trigger_parse', methods=['POST'])
@login_required
def trigger_parse():
    if not current_user.is_admin():
        return jsonify({'error': 'Forbidden'}), 403
    fmt = json_object().get('format') or None
    if fmt is not None and not isinstance(fmt, str):
        return jsonify({'error': 'format must be a rule format name'}), 400
    job = JobModel.create_job(
        job_type='bulk_parse_attack_rules',
        payload={'format': fmt},
        label='Auto-parse ATT&CK techniques from rules',
        created_by=current_user.id,
        total=0,
    )
    return jsonify({'success': True, 'job_id': job.id, 'job_uuid': job.uuid})
