import json
import re
import os
from flask import send_from_directory
from app.core.utils.official_instance import is_official_instance
from flask import Blueprint, current_app, flash, jsonify, redirect, render_template, request, send_from_directory, abort
from flask_login import current_user, login_required
from flask import get_flashed_messages
from flask_login import login_required, current_user

from app import cache, db
from app.core.utils.utils import get_version
from app.core.utils.activity_log import log_activity

from .features.rule import rule_core as RuleModel
from .features.account import account_core as AccountModel
from . import home_core as HomeModel
from app.core.utils.app_settings import get_setting


def _format_looks(formats):
    """The home's Browse chips: each format with its logo and colour (setting formats.catalog),
    the same look as the format badge of the rules list (formatChip.js)."""
    catalog = get_setting('formats.catalog') or {}
    out = []
    for fmt in formats:
        name = (fmt.get('name') if isinstance(fmt, dict) else fmt.name) or ''
        entry = catalog.get(name.lower()) or {}
        color = entry.get('color') or ''
        logo = entry.get('logo') or ''
        out.append({
            'name': name,
            'title': entry.get('title') or name.upper(),
            'color': color if re.fullmatch(r'#[0-9a-fA-F]{3,8}', color) else '#6C757D',
            'logo': logo if re.fullmatch(r'[\w.-]+\.(png|svg|webp|jpg)', logo, re.I) else None,
        })
    return out


home_blueprint = Blueprint(
    'home',
    __name__,
    template_folder='templates',
    static_folder='static'
)

#####################
#   Alert section   #
#####################

@home_blueprint.route("/request_to_check")
def inject_requests_to_validate() -> jsonify:
    """Get the number of  request to validate"""
    try:
        if current_user.is_admin():
            count = AccountModel.get_total_requests_to_check_admin()
        else:
            count = AccountModel.get_total_requests_to_check()
    except:
        count = 0
    return jsonify({"count": count})


@home_blueprint.route("/global_search")
def global_search() -> jsonify:
    """Main nav search box — aggregates rules/bundles/users, respecting the
    same visibility rules as their own list pages (see app/home_core.py)."""
    query = request.args.get('q', '', type=str)
    return jsonify(HomeModel.global_search(query))

###################
#   Home section  #
###################
@home_blueprint.route("/why_choose_rulezet")
def why():
    """"Why Rulezet" is now part of the About page."""
    return redirect('/about', 301)


@home_blueprint.route("/roadmap")
def roadmap():
    """Public roadmap — where Rulezet is going (connectors, the Lab, sightings…).
    Kept in sync with docs/future/ROADMAP.md."""
    return render_template("roadmap.html", version=get_version())


@home_blueprint.route("/")
def home() -> render_template:
    """Go to home page"""
    from app.core.db_class.bundle import Bundle
    from app.core.db_class.rule import Rule
    from app.core.db_class.user import User
    get_flashed_messages()
    show_import_hint = (
        current_user.is_authenticated
        and current_user.is_admin()
        and RuleModel.get_total_rules_count() == 0
    )
    from app.core.db_class.attack import AttackTechnique
    from app.core.db_class.git import GithubRepo

    # Platform-wide counts — same for every visitor and barely move given
    # how many rules Rulezet already has (a handful of new/edited rules is
    # invisible in the total). Cached separately from the rest of this view
    # (not via @cache.cached on the whole route) because show_import_hint
    # and the CSRF token below are per-user/per-session and must never be
    # served from a shared cache.
    try:
        platform_stats = cache.get('home_platform_stats_v4')
    except Exception:            # cache backend down (e.g. Redis restarting)
        platform_stats = None
    if platform_stats is None:
        platform_stats = {
            'total_rules':   Rule.query.filter_by(is_deleted=False).count(),
            'total_bundles': Bundle.query.count(),
            'total_attacks': AttackTechnique.query.count(),
            # git repositories the rules come from (GitHub, GitLab, Gitea…), registry kept in sync on import
            'total_repos':   GithubRepo.query.filter(GithubRepo.rule_count > 0).count(),
            'rule_formats':  RuleModel.get_all_rule_format(),
            'total_cves':    sum(1 for v in RuleModel.get_rules_vulnerabilities_usage()
                                 if str(v.get('name', '')).upper().startswith('CVE-')),
            # platforms named by the rules (Windows, Linux, AWS…): logo, colour, number of rules
            'platforms':     [{k: p[k] for k in ('label', 'icon', 'color', 'count')}
                              for p in RuleModel.get_platforms_usage_with_filter({})][:16],
        }
        try:
            cache.set('home_platform_stats_v4', platform_stats, timeout=60 * 60 * 6)
        except Exception:
            pass
    total_rules   = platform_stats['total_rules']
    total_bundles = platform_stats['total_bundles']
    total_attacks = platform_stats['total_attacks']
    total_repos   = platform_stats.get('total_repos', 0)
    rule_formats  = _format_looks(platform_stats['rule_formats'])
    rule_platforms = platform_stats.get('platforms') or []
    total_cves    = platform_stats['total_cves']

    from app.features.blog import blog_core as BlogModel
    from app.core.db_class.blog import BlogPost, BlogPostTagAssociation
    from app.core.db_class.tag import Tag
    # "Open source · vX" badge: the blog post of the latest release (posts made from a GitHub
    # release carry the tag "release"), else the GitHub releases page
    release_post = (BlogPost.query.join(BlogPostTagAssociation, BlogPostTagAssociation.post_id == BlogPost.id)
                    .join(Tag, Tag.id == BlogPostTagAssociation.tag_id)
                    .filter(BlogPost.is_public.is_(True), BlogPost.is_draft.is_(False), db.func.lower(Tag.name) == 'release')
                    .order_by(BlogPost.published_at.desc()).first())
    release_url = f"/blog/post/{release_post.uuid}" if release_post else "https://github.com/rulezet/rulezet-core/releases"
    latest_posts = BlogModel.get_posts_paginated(page=1, per_page=2, is_admin=False)
    latest_blog_posts = [p.to_json() for p in latest_posts.items]

    return render_template("home.html",
        show_import_hint=show_import_hint,
        total_rules=total_rules,
        total_bundles=total_bundles,
        total_attacks=total_attacks,
        total_repos=total_repos,
        rule_formats=rule_formats,
        rule_platforms=rule_platforms,
        total_cves=total_cves,
        release_url=release_url,
        latest_blog_posts=latest_blog_posts,
    )

@home_blueprint.route("/home_charts/<tab>")
@cache.cached(timeout=60 * 60 * 24, query_string=True)
def home_charts(tab):
    """Lazy chart loader — fetches only the requested tab's data.

    Cached a day via Flask-Caching (see the `cache` object in app/__init__.py
    and CACHE_TYPE in config.py): these are homepage overview charts (rule
    counts by month/format/CVE/ATT&CK, the activity calendar), not live data
    anyone needs up-to-the-second, and some of these queries
    (activity_calendar in particular pulls every ActivityLog row in the
    window into Python to bucket by day) are real work to redo on every
    single home page visit. query_string=True so /home_charts/activity_
    calendar?period=month and ?period=year cache separately instead of
    colliding on the same key.
    """
    import datetime, json as _json
    from sqlalchemy import func
    from app.core.db_class.rule import Rule
    from app import db

    if tab == 'total':
        now = datetime.datetime.utcnow()
        labels, nice = [], []
        d = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        for _ in range(6):
            labels.append(d.strftime('%Y-%m'))
            d = (d - datetime.timedelta(days=1)).replace(day=1)
        labels.reverse()
        for l in labels:
            try: nice.append(datetime.datetime.strptime(l, '%Y-%m').strftime('%b %Y'))
            except: nice.append(l)

        window_start = datetime.datetime.strptime(labels[0], '%Y-%m')

        # Net total as of just before the window — every rule ever created,
        # minus every rule still deleted at that point (restores clear
        # deleted_at, so a restored rule is naturally not subtracted).
        baseline_created = Rule.query.filter(Rule.creation_date < window_start).count()
        baseline_deleted = Rule.query.filter(Rule.deleted_at.isnot(None), Rule.deleted_at < window_start).count()
        running_total = baseline_created - baseline_deleted

        created_month_expr = (func.to_char(Rule.creation_date, 'YYYY-MM')
                              if db.engine.dialect.name == 'postgresql'
                              else func.strftime('%Y-%m', Rule.creation_date))
        deleted_month_expr = (func.to_char(Rule.deleted_at, 'YYYY-MM')
                              if db.engine.dialect.name == 'postgresql'
                              else func.strftime('%Y-%m', Rule.deleted_at))

        created_rows = (db.session.query(created_month_expr.label('m'), func.count(Rule.id))
                        .filter(Rule.creation_date >= window_start)
                        .group_by('m').all())
        created_bucket = {r[0]: r[1] for r in created_rows if r[0]}

        deleted_rows = (db.session.query(deleted_month_expr.label('m'), func.count(Rule.id))
                        .filter(Rule.deleted_at.isnot(None), Rule.deleted_at >= window_start)
                        .group_by('m').all())
        deleted_bucket = {r[0]: r[1] for r in deleted_rows if r[0]}

        values = []
        for l in labels:
            running_total += created_bucket.get(l, 0) - deleted_bucket.get(l, 0)
            values.append(running_total)

        return jsonify({'title': 'Total Rules Over Time', 'subtitle': 'Cumulative — last 6 months',
                        'categories': nice, 'series': [{'name': 'Total Rules', 'values': values}]})

    if tab == 'timeline':
        now = datetime.datetime.utcnow()
        labels, nice = [], []
        d = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        for _ in range(6):
            labels.append(d.strftime('%Y-%m'))
            d = (d - datetime.timedelta(days=1)).replace(day=1)
        labels.reverse()
        for l in labels:
            try: nice.append(datetime.datetime.strptime(l, '%Y-%m').strftime('%b %Y'))
            except: nice.append(l)
        cutoff = now - datetime.timedelta(days=186)
        month_expr = (func.to_char(Rule.creation_date, 'YYYY-MM')
                      if db.engine.dialect.name == 'postgresql'
                      else func.strftime('%Y-%m', Rule.creation_date))
        rows = (db.session.query(month_expr.label('m'), func.count(Rule.id))
                .filter(Rule.is_deleted == False, Rule.creation_date >= cutoff)
                .group_by('m').all())
        bucket = {r[0]: r[1] for r in rows if r[0]}
        return jsonify({'title': 'Rules Added / Month', 'subtitle': 'Last 6 months',
                        'categories': nice, 'series': [{'name': 'Rules Added', 'values': [bucket.get(l, 0) for l in labels]}]})

    if tab == 'formats':
        rows = (db.session.query(Rule.format, func.count(Rule.id))
                .filter(Rule.is_deleted == False)
                .group_by(Rule.format)
                .order_by(func.count(Rule.id).desc())
                .limit(10).all())
        return jsonify({'title': 'Rules by Format',
                        'categories': [r[0] or 'Unknown' for r in rows],
                        'series': [{'name': 'Rules', 'values': [r[1] for r in rows]}]})

    if tab == 'top_cve':
        raws = (db.session.query(Rule.cve_id)
                .filter(Rule.is_deleted == False, Rule.cve_id.isnot(None),
                        Rule.cve_id != '[]', Rule.cve_id != '').all())
        counter: dict = {}
        for (raw,) in raws:
            try:
                ids = _json.loads(raw) if raw else []
            except Exception:
                ids = []
            for cid in ids:
                if cid:
                    counter[cid] = counter.get(cid, 0) + 1
        top = sorted(counter.items(), key=lambda x: x[1], reverse=True)[:10]
        return jsonify({'title': 'CVEs with the most rules',
                        'categories': [c[0] for c in top],
                        'series': [{'name': 'Rules', 'values': [c[1] for c in top]}]})

    if tab == 'activity_calendar':
        from app.core.db_class.activity_log import ActivityLog
        period   = request.args.get('period', 'year')
        days_map = {'month': 30, '3months': 90, 'year': 365}
        subtitle_map = {'month': 'Last 30 days', '3months': 'Last 3 months', 'year': 'Last 12 months'}
        days   = days_map.get(period, 365)
        now    = datetime.datetime.utcnow()
        cutoff = now - datetime.timedelta(days=days)

        rows = (db.session.query(ActivityLog.created_at)
                .filter(ActivityLog.created_at >= cutoff).all())
        bucket = {}
        for (dt,) in rows:
            if dt:
                if isinstance(dt, str):
                    try: dt = datetime.datetime.fromisoformat(dt)
                    except Exception: continue
                key = dt.strftime('%Y-%m-%d')
                bucket[key] = bucket.get(key, 0) + 1

        return jsonify({
            'title':         'Platform Activity',
            'subtitle':      subtitle_map.get(period, 'Last 12 months'),
            'calendar_data': [[day, count] for day, count in sorted(bucket.items())],
            'range':         [cutoff.strftime('%Y-%m-%d'), now.strftime('%Y-%m-%d')],
        })

    if tab == 'top_atk':
        from app.core.db_class.attack import RuleAttackAssociation
        rows = (db.session.query(RuleAttackAssociation.technique_id,
                                 func.count(RuleAttackAssociation.id).label('n'))
                .join(Rule, Rule.id == RuleAttackAssociation.rule_id)
                .filter(Rule.is_deleted == False)
                .group_by(RuleAttackAssociation.technique_id)
                .order_by(func.count(RuleAttackAssociation.id).desc())
                .limit(10).all())
        return jsonify({'title': 'ATT&CK techniques with the most rules',
                        'categories': [r[0] for r in rows],
                        'series': [{'name': 'Rules', 'values': [r[1] for r in rows]}]})

    return jsonify({}), 400


@home_blueprint.route("/get_last_rules", methods=['GET'])
def get_last_rules() -> dict:
    """Get the last 10 rules create or update"""
    rules = RuleModel.get_last_rules_from_db()
    rule_ids = [r.id for r in rules]
    serialized = [r.to_json() for r in rules]

    try:
        from app.features.attack.attack_core import get_techniques_for_rules_batch
        atk_map = get_techniques_for_rules_batch(rule_ids)
        for item in serialized:
            item['attacks'] = atk_map.get(item['id'], [])
    except Exception:
        pass

    try:
        tags_map = RuleModel.get_tags_for_rules_batch(rule_ids)
        for item in serialized:
            item['tags'] = [
                {'id': t.id, 'name': t.name, 'color': t.color, 'icon': t.icon}
                for t in tags_map.get(item['id'], [])
            ]
    except Exception:
        for item in serialized:
            item.setdefault('tags', [])

    import json as _json
    for item in serialized:
        raw = item.get('cve_id') or '[]'
        try:
            parsed = _json.loads(raw) if isinstance(raw, str) else []
            item['cves'] = parsed if isinstance(parsed, list) else []
        except Exception:
            item['cves'] = []

    if current_user.is_authenticated:
        from app.core.db_class.rule import RuleVote as _RV
        votes_map = {v.rule_id: v.vote_type for v in _RV.query.filter(
            _RV.rule_id.in_(rule_ids), _RV.user_id == current_user.id
        ).all()}
        for item in serialized:
            item['user_vote'] = votes_map.get(item['id'])
    else:
        for item in serialized:
            item['user_vote'] = None

    return {'rules': serialized, 'success': True}, 200

@home_blueprint.route("/get_current_user_connected", methods=['GET'])
def get_current_user_connected() -> jsonify:
    """Is the current user an admin to vue JS"""
    if current_user.is_authenticated:
        return jsonify({"is_authenticated": True, "user_id": current_user.id})
    else:
        return jsonify({"is_authenticated": False})

######################
#   Request section  #
######################

@home_blueprint.route("/owner_request", methods=["POST", "GET"])
@login_required
def owner_request() -> redirect:
    """Get all the request to validate"""
    choice = request.args.get('choice', 1, type=int)
    if choice == 1:
        # one rule
        rule_id = request.args.get('rule_id')
        if not rule_id:
            return {"success": False, "message": "No rule with this id!" , "toast_class" : "danger-subtle"}, 200
        rule = RuleModel.get_rule(rule_id)
        if current_user.id != rule.user_id:
            request_ = AccountModel.create_request(rule_id=rule_id, source="")
            if request_:
                log_activity(
                    "user.owner_request",
                    f"Requested ownership of rule id={rule_id}",
                    target_type="rule", target_id=int(rule_id),
                    extra={"rule_id": rule_id, "choice": 1},
                    is_public=False,
                )
                try:
                    from app.features.notification.notification_core import notify_ownership_requested
                    notify_ownership_requested(request_, rule, current_user)
                except Exception as _e:
                    print(f"[home] notify_ownership_requested error: {_e}")
                return {"success": True, "message": "Ownership request submitted successfully !" , "toast_class" : "success-subtle"}, 200
        return {"success": False, "message": "You can create a request for your own rule !" , "toast_class" : "danger-subtle"}, 200
    elif choice == 2:
        # with source
        source = request.args.get('source')
        if not source:
            return {"success": False, "message": "No Source given !" , "toast_class" : "danger-subtle"}, 200
        rules = RuleModel.get_rule_by_source(source)
        if not rules:
            return {"success": False, "message": "No rule with this source!" , "toast_class" : "danger-subtle"}, 200
        created_requests = AccountModel.create_request(rule_id=None, source=source)
        log_activity(
            "user.owner_request",
            f"Requested ownership of rules from source '{source}'",
            extra={"source": source, "choice": 2},
            is_public=False,
        )
        try:
            from app.features.notification.notification_core import notify_ownership_requested
            req_list = created_requests if isinstance(created_requests, list) else [created_requests]
            for req in req_list:
                if req:
                    notify_ownership_requested(req, None, current_user)
        except Exception as _e:
            print(f"[home] notify_ownership_requested (source) error: {_e}")
        return {"success": True, "message": "Ownership request submitted successfully !" , "toast_class" : "success-subtle"}, 200
    else:
        return {"success": False, "message": "Error system" , "toast_class" : "danger-subtle"}, 500

    



@home_blueprint.route("/requests", methods=["POST", "GET"])
@login_required
def admin_requests() -> render_template:
    """Ownership request queue — every logged-in user tracks their own
    requests here; the admin nav panel and Manual Ownership tool are
    gated separately (admin-only) inside the template/data endpoints.
    Deliberately not under /admin/ — this is a shared page, not an
    admin-exclusive one."""
    from app.features.ui.ui_core import render_ui
    return render_ui("admin/request.html")


@home_blueprint.route("/requests/data", methods=["GET"])
@login_required
def requests_data() -> json:
    """v2 list: ?view=pending|decided|mine, search, kind, status, dir, page — what this user may see (ownership_core)."""
    from app.features.account import ownership_core
    return jsonify(ownership_core.page(current_user, request.args))


@home_blueprint.route("/requests/facet", methods=["GET"])
@login_required
def requests_facet() -> json:
    """v2 list: the values of one filter menu (view, kind, status) with their count, among what this user may see."""
    from app.features.account import ownership_core
    items = ownership_core.facet(current_user, request.args.get('field', ''), request.args)
    if items is None:
        return jsonify({"message": "Unknown field"}), 400
    return jsonify({"items": items})


@home_blueprint.route("/requests/data/<int:request_id>", methods=["GET"])
@login_required
def request_data(request_id) -> json:
    """v2 page of one request; 404 for one the user may not see."""
    from app.features.account import ownership_core
    found = ownership_core.one(current_user, request_id)
    if not found:
        return jsonify({"success": False, "message": "This request does not exist, or is not yours to see."}), 404
    return jsonify({"success": True, "request": found})


@home_blueprint.route("/requests/<int:id>", methods=[ "GET"])
@login_required
def requests(id) -> render_template:
    """Redirect to request section"""
    from app.features.ui.ui_core import render_ui
    return render_ui("account/request_detail.html" , request_id=id)


@home_blueprint.route("/get_requests_page", methods=['GET'])
@login_required
def get_requests_page() -> json:
    """Get all the request in a page"""
    page = request.args.get('page', 1, type=int)
    per_page = request.args.get('per_page', 20, type=int)
    if current_user.is_admin():
        requests_paginated = AccountModel.get_requests_page(page, per_page)
    else:
        requests_paginated = AccountModel.get_requests_page_user(page, per_page)
    total_requests = AccountModel.get_total_requests_to_check_admin()
    if requests_paginated.items:
        requests_list = []
        for r in requests_paginated.items:
            user = AccountModel.get_username_by_id(r.user_id)
            request_data = r.to_json()  
            
            request_data['user_name'] = user
            requests_list.append(request_data)
        return {
            "success": True,
            "pending_requests_list": requests_list,
            "pending_totalPages": requests_paginated.pages,  
        } , 200
    return {"message": "No requests found"}

@home_blueprint.route("/get_process_requests_page", methods=['GET'])
@login_required
def get_process_requests_page() -> json:
    """Get all the request in a page"""
    page = request.args.get('page', 1, type=int)
    per_page = request.args.get('per_page', 20, type=int)
    if current_user.is_admin():
        requests_paginated = AccountModel.get_process_requests_page(page, per_page)
    else:
        requests_paginated = AccountModel.get_process_requests_page_user(page, per_page)

    if requests_paginated.items:
        requests_list = []
        for r in requests_paginated.items:
            user = AccountModel.get_username_by_id(r.user_id)
            request_data = r.to_json()  
            
            request_data['user_name'] = user
            requests_list.append(request_data)
        return {
            "success": True,
            "process_requests_list": requests_list,
            "process_totalPages": requests_paginated.pages,  
        } , 200
    return {"message": "No requests found"}


@home_blueprint.route("/get_request", methods=['GET'])
@login_required
def get_request() -> json:
    """Get the request """
    request_id = request.args.get('request_id', 1, type=int)
    request_ = AccountModel.get_request_by_id(request_id)
    if request_:
        if current_user.is_admin() or request_.user_id_to_send == current_user.id or request_.user_id == current_user.id:
            return {
                "success": True,
                "current_request": request_.to_json() 
            } , 200
        else:
            return {
                "success": False,
                "current_request": None 
            } , 200
    return {"message": "No requests found"}

@home_blueprint.route("/get_concerned_rule", methods=['GET'])
@login_required
def get_concerned_rule() -> json:
    """Get all the get_concerned_rule in a page"""
    request_id = request.args.get('request_id', 1, type=int)
    page = request.args.get('page', 1, type=int)

    request_ = AccountModel.get_request_by_id(request_id)
    
    if current_user.is_admin():
        if request_.rule_source:
            concerned_rules_list = RuleModel.get_concerned_rules_admin_page(request_.rule_source, page , request_.user_id_to_send)
            nb_rules = RuleModel.get_concerned_rule_admin_count(request_.rule_source, page , request_.user_id_to_send)
        else:
            concerned_rules_list = []
            rule = RuleModel.get_rule(request_.rule_id)
            concerned_rules_list.append(rule)
            nb_rules = 1
    else:
        if request_.rule_source:
            concerned_rules_list = RuleModel.get_concerned_rules_page(request_.rule_source, page)
            nb_rules = RuleModel.get_concerned_rule_count(request_.rule_source)
        else:
            concerned_rules_list = []
            rule = RuleModel.get_rule(request_.rule_id)
            concerned_rules_list.append(rule)
            nb_rules = 1


    if concerned_rules_list:
        return {
            "success": True,
            "concerned_rules_list": [rule.to_json() for rule in concerned_rules_list],
            "Rules_totalPages": concerned_rules_list.pages if request_.rule_source else 1,
            "total_rules": nb_rules
        } , 200
    else:
        return {
            "success": False,
            "concerned_rules_list": [] 
        } , 200


@home_blueprint.route("/get_all_concerned_rules", methods=["GET"])
@login_required
def get_all_concerned_rules():
    request_id = request.args.get("request_id", type=int)

    if not request_id:
        return jsonify({"error": "Missing request_id"}), 400

    request_ = AccountModel.get_request_by_id(request_id)
    try:
        if current_user.is_admin():
            rules = RuleModel.get_concerned_rules_admin(request_.rule_source , request_.user_id_to_send)
            if len(rules) == 0:
                # not with source but only one rule
                rule_concerned = RuleModel.get_rule(request_.rule_id)
                rules.append(rule_concerned)
            result = [rule.to_json() for rule in rules]
            return jsonify({"all_concerned_rules": result})
        else:
            rules = RuleModel.get_concerned_rules(request_.rule_source)
            result = [rule.to_json() for rule in rules]
            return jsonify({"all_concerned_rules": result})
    except Exception as e:
        current_app.logger.exception(f"get_all_concerned_rules failed: {e}")
        return jsonify({"error": "Could not load the rules of this request."}), 500


@home_blueprint.route("/get_made_requests_page", methods=["GET"])
@login_required
def get_made_requests_page() -> json:
    """Get all the requests made by the user in a page"""
    page = request.args.get('page', 1, type=int)
    per_page = request.args.get('per_page', 20, type=int)
    requests_paginated = AccountModel.get_made_requests_page(page, per_page)
    if requests_paginated:
        return {
            "success": True,
            "made_requests_list": [request_.to_json() for request_ in requests_paginated],
            "made_totalPages": requests_paginated.pages,  
        } , 200
    return {"message": "No requests found"}, 200


@home_blueprint.route("/update_request_bulk", methods=["POST"])
@login_required
def update_request_bulk() -> jsonify:
    """Dispatch an ownership_transfer_bulk background job for large transfers."""
    data = request.get_json()
    if not data:
        return jsonify({"success": False, "error": "Invalid JSON"}), 400

    request_id = data.get('request_id')
    rule_ids   = data.get('rule_ids', [])

    if not request_id or not rule_ids:
        return jsonify({"success": False, "error": "Missing request_id or rule_ids"}), 400

    request_ = AccountModel.get_request_by_id(request_id)
    if not request_:
        return jsonify({"success": False, "error": "Request not found"}), 404

    is_the_owner = AccountModel.is_the_owner(request_id)
    if not (current_user.is_admin() or is_the_owner):
        return jsonify({"success": False, "error": "Forbidden"}), 403

    # Defense in depth: rule_ids comes straight from the client — never trust
    # it wholesale. Only rules that actually belong to this request's own
    # scope (its declared source, or its single target rule) may be
    # transferred, regardless of what else was submitted in the payload.
    if request_.rule_source is not None:
        allowed_ids = {r.id for r in RuleModel.get_rule_by_source(request_.rule_source)}
    else:
        allowed_ids = {request_.rule_id} if request_.rule_id else set()
    rule_ids = [rid for rid in rule_ids if rid in allowed_ids]
    if not rule_ids:
        return jsonify({"success": False, "error": "No rules in this request match its scope"}), 400

    from app.features.jobs.jobs_core import create_job
    job = create_job(
        job_type   = 'ownership_transfer_bulk',
        payload    = {'request_id': request_id, 'rule_ids': rule_ids},
        label      = f"Ownership transfer — {len(rule_ids)} rules (request #{request_id})",
        created_by = current_user.id,
        total      = len(rule_ids),
    )
    if not job:
        return jsonify({"success": False, "error": "Failed to create job"}), 500

    log_activity(
        "admin.request_approved",
        f"Approved ownership request id={request_id} — {len(rule_ids)} rules queued for transfer",
        extra={"request_id": request_id, "job_uuid": job.uuid, "rule_count": len(rule_ids)},
    )
    return jsonify({"success": True, "job_uuid": job.uuid}), 200


@home_blueprint.route("/update_request", methods=["POST" ])
@login_required
def update_request_status() -> jsonify:
    """Update the request for vue JS"""
    data = request.get_json()
    if not data:
        return jsonify({"success": False, "error": "Invalid or missing JSON"}), 400
    request_id = data.get('request_id')
    status = data.get('status')
    rule_ids = data.get('rule_list')

    rules = RuleModel.get_rules_by_ids(rule_ids)


    is_the_owner = AccountModel.is_the_owner(request_id)

    if current_user.is_admin() or is_the_owner:
        updated = AccountModel.update_request_status(request_id, status)
        if updated and status == "approved":
            log_activity("admin.request_approved",
                         f"Approved ownership request id={request_id} ({len(rules)} rules impacted)",
                         extra={"request_id": request_id, "rule_ids": rule_ids})
            ownership_request = AccountModel.get_request_by_id(request_id)
            for rule in rules:
                if rule.user_id == current_user.id or current_user.is_admin():
                    # Snapshot before/after so the rule's own history shows the
                    # ownership change (old owner -> new owner), not just the
                    # aggregate admin.request_approved log above.
                    old_snapshot = RuleModel.rule_metadata_snapshot(rule)
                    previous_owner_id = rule.user_id

                    # Update the rule ownership
                    rule.user_id = ownership_request.user_id

                    # The dispossessed owner authored/held this rule — credit them as a contributor.
                    if previous_owner_id and previous_owner_id != ownership_request.user_id:
                        RuleModel.add_contributor(previous_owner_id, rule.id)

                    new_snapshot = RuleModel.rule_metadata_snapshot(rule)
                    RuleModel.create_rule_history({
                        "id": rule.id,
                        "title": rule.title,
                        "success": True,
                        "manual_submit": False,
                        "message": f"Ownership transferred to {new_snapshot.get('owner_name') or 'user #' + str(ownership_request.user_id)}",
                        "new_content": rule.to_string,
                        "old_content": rule.to_string,
                        "old_snapshot": old_snapshot,
                        "new_snapshot": new_snapshot,
                        "change_type": "ownership",
                    })
                    log_activity("rule.ownership_transfer",
                                 f"Ownership of '{rule.title}' transferred to {new_snapshot.get('owner_name') or 'user #' + str(ownership_request.user_id)}",
                                 target_type="rule", target_id=rule.id, target_uuid=rule.uuid,
                                 icon="fa-solid fa-user-shield", category="rule")

                    requests_list_to_refused = AccountModel.get_all_requests_one_rule_with_rule_id(rule.id)
                    if requests_list_to_refused:
                        for request_ in requests_list_to_refused:
                            if request_.status == "pending":
                                request_.status = "rejected"
                                request_.user_id_to_send = ownership_request.user_id
                    
                    requests_list_to_refused_source = AccountModel.get_all_requests_with_source(ownership_request.rule_source)
                    if requests_list_to_refused_source:
                        for request__ in requests_list_to_refused_source:
                            if request__.status == "pending":
                                request__.status = "rejected"
                                request__.user_id_to_send = ownership_request.user_id


                    # #Save the rule with the new ownership
                    # requests_list_to_update = AccountModel.get_all_requests_with_rule_id(rule.id)
                    # if requests_list_to_update:
                    #     for request_ in requests_list_to_update:
                    #         request_.user_id_to_send = ownership_request.user_id
                    # requests_list_to_update_source = AccountModel.get_all_requests_with_source(ownership_request.rule_source)
                    # if requests_list_to_update_source:
                    #         for request__ in requests_list_to_update_source:
                    #             request__.user_id_to_send = ownership_request.user_id   
                

            try:
                from app.features.notification.notification_core import notify_ownership_decision
                ownership_request = AccountModel.get_request_by_id(request_id)
                rule_title = rules[0].title if rules else None
                notify_ownership_decision(ownership_request, approved=True, rule_title=rule_title)
            except Exception as _e:
                print(f"[home] notify_ownership_decision (approved) error: {_e}")
            flash(f"Request Accepted! {len(rules)} rules are impacted", "success")
        else:
            if updated:
                log_activity("admin.request_rejected",
                             f"Rejected ownership request id={request_id}",
                             extra={"request_id": request_id})
                try:
                    from app.features.notification.notification_core import notify_ownership_decision
                    ownership_request = AccountModel.get_request_by_id(request_id)
                    rule_title = rules[0].title if rules else None
                    notify_ownership_decision(ownership_request, approved=False, rule_title=rule_title)
                except Exception as _e:
                    print(f"[home] notify_ownership_decision (rejected) error: {_e}")
            flash('Request decline with success!', 'success')
        return jsonify({"success": updated}), 200 if updated else 400
    else:
        return jsonify({"success": False}), 500


# about us page
@home_blueprint.route("/about")
def about() -> render_template:
    """About Rulezet: the project, who is behind it, its ecosystem — and this instance's numbers
    (the home page's cached figures when there, else a few cheap counts)."""
    try:
        cached = cache.get('home_platform_stats_v4') or {}
    except Exception:
        cached = {}
    from app.core.db_class.user import User
    from app.core.db_class.rule import Rule
    from app.core.db_class.bundle import Bundle
    from app.core.db_class.git import GithubRepo
    stats = {
        'rules':    cached.get('total_rules')   if cached else Rule.query.filter_by(is_deleted=False).count(),
        'bundles':  cached.get('total_bundles') if cached else Bundle.query.count(),
        'repos':    cached.get('total_repos')   if cached else GithubRepo.query.filter(GithubRepo.rule_count > 0).count(),
        'formats':  len(cached.get('rule_formats') or []) if cached else len(RuleModel.get_all_rule_format()),
        'users':    User.query.count(),
    }
    # the blog post that maps every connection, when this instance has it (public)
    ecosystem_post = None
    try:
        from app.core.db_class.blog import BlogPost
        ecosystem_post = BlogPost.query.filter_by(
            slug='rulezet-and-its-ecosystem-how-detection-rules-travel-between-tools',
            is_public=True, is_draft=False).first()
    except Exception:
        ecosystem_post = None
    return render_template("about_us.html", stats=stats,
                           ecosystem_url=f"/blog/post/{ecosystem_post.uuid}" if ecosystem_post else None)

# privacy policy page
@home_blueprint.route("/privacy")
def privacy_policy() -> render_template:
    return render_template("privacy_policy.html")

@home_blueprint.route("/legal/third-party")
def third_party_software() -> render_template:
    """Every piece of third-party software Rulezet uses, with its license: the Python packages read
    from this server's environment, the rest from the setting legal.third_party."""
    from app.core.utils.third_party import python_packages, other_components
    packages = python_packages()
    groups = other_components()
    licenses = {}
    for p in packages:
        licenses[p['license']] = licenses.get(p['license'], 0) + 1
    return render_template("legal/third_party.html", packages=packages, groups=groups,
                           direct_count=sum(1 for p in packages if p['direct']),
                           other_count=sum(len(g['items']) for g in groups),
                           top_licenses=sorted(licenses.items(), key=lambda kv: -kv[1])[:8])


# legal notice page
@home_blueprint.route("/legal")
def legal_notice() -> render_template:
    # the rule feeds this instance imports, with their licences (setting feeds.sources): enabled ones only
    from .core.utils.app_settings import get_setting
    try:
        feeds_in = [f for f in (get_setting('feeds.sources') or [])
                    if isinstance(f, dict) and f.get('enabled', True) and f.get('license_ok', True)]
    except Exception:
        feeds_in = []
    return render_template("legal_notice.html", feeds_in=feeds_in)

# version
@home_blueprint.route("/version")
def version() -> jsonify:
    version = get_version()
    return jsonify({"version": version }), 200

##############
#   ADMIN   #
#############



@home_blueprint.route('/admin/backups/trigger', methods=['POST'])
@login_required
def trigger_backup():
    """Run backup/scripts/backup_rulezet.sh as a background job (live log via
    the same job-tracking UI used everywhere else) — lets an admin take a
    fresh dump right before testing a risky bulk operation."""
    if not current_user.is_admin():
        return jsonify({"success": False, "message": "Unauthorized"}), 403
    from app.features.jobs.jobs_core import create_job
    job = create_job(
        job_type='db_backup',
        label='Database backup',
        payload={},
        created_by=current_user.id,
    )
    if not job:
        return jsonify({"success": False, "message": "Failed to create job"}), 500
    log_activity('admin.db_backup', 'Triggered a database backup',
                 target_type='job', target_id=job.id, target_uuid=job.uuid)
    return jsonify({"success": True, "job": job.to_json(), "message": "Backup job queued!"})


@home_blueprint.route('/admin/similar_rules', methods=['GET'])
@login_required
def similar_rules():
    """Moved: Rule actions › Similar rules (pairs, history, scans)."""
    return redirect('/rule-actions/?module=similar')

@home_blueprint.route("/history_logo")
def history_logo() -> render_template:
    return render_template("macros/history_logo.html")


@home_blueprint.route("/history_logo/rules_growth")
@cache.cached(timeout=60 * 60 * 24)
def history_rules_growth():
    """Rules added to Rulezet per month since the first one, and the running total (the story
    page's chart). The same for every visitor and past months never change: cached 24 h.
    Trashed rules are left out."""
    import datetime
    from sqlalchemy import func
    from app.core.db_class.rule import Rule
    if db.engine.dialect.name == 'postgresql':
        month = func.to_char(func.date_trunc('month', Rule.creation_date), 'YYYY-MM')
    else:
        month = func.strftime('%Y-%m', Rule.creation_date)
    rows = (db.session.query(month.label('m'), func.count(Rule.id))
            .filter(Rule.is_deleted.is_(False), Rule.creation_date.isnot(None))
            .group_by('m').order_by('m').all())
    counts = {m: c for m, c in rows if m}

    from app.core.utils.app_settings import get_setting
    try:
        cfg = get_setting('history.rules_growth') or {}
    except Exception:
        cfg = {}

    def month_range(first, last):
        y, mo = map(int, first.split('-')); ly, lm = map(int, last.split('-'))
        out = []
        while (y, mo) <= (ly, lm):
            out.append(f'{y:04d}-{mo:02d}')
            y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
        return out

    # the total is the real one; the curve that leads to it is an illustration (setting history.rules_growth)
    total_real = sum(counts.values())
    today = datetime.date.today().strftime('%Y-%m')
    start = cfg.get('start') or (min(counts) if counts else today)
    months = month_range(start, max(today, max(counts) if counts else today))
    spikes = cfg.get('spikes') or {}
    weights = [(1 + i * .22) * float(spikes.get(m, 1)) for i, m in enumerate(months)]
    tot = sum(weights) or 1
    added = {m: int(total_real * w / tot) for m, w in zip(months, weights)}
    added[months[-1]] += total_real - sum(added.values())          # ends exactly on the real total
    est_months = months
    import calendar
    labels = [f"{calendar.month_abbr[int(m[5:])]} {m[:4]}" for m in months]
    series_added, series_total, running = [], [], 0
    for m in months:
        running += added[m]
        series_added.append(added[m])
        series_total.append(running)
    events = [{**e, 'index': months.index(e['month'])} for e in (cfg.get('events') or [])
              if isinstance(e, dict) and e.get('month') in months]
    best = max(range(len(months)), key=lambda i: series_added[i]) if months else 0
    return jsonify({
        'labels': labels, 'added': series_added, 'total': series_total,
        'illustrative': True,                     # the curve is an illustration, only the total is real
        'events': events,
        'first': labels[0] if labels else None, 'count': running,
        'best_month': labels[best] if labels else None, 'best_count': series_added[best] if labels else 0,
    })




@home_blueprint.route('/doc/<path:filename>')
def serve_doc_images(filename):
    doc_path = os.path.join(home_blueprint.root_path, '../doc')
    return send_from_directory(doc_path, filename)


######################
#   Activity Logs    #
######################

@home_blueprint.route('/admin/logs', methods=['GET'])
@login_required
def admin_logs():
    if not current_user.is_admin():
        return render_template('access_denied.html')
    return render_template('admin/logs.html')


@home_blueprint.route('/admin/logs/connections', methods=['GET'])
@login_required
def admin_connection_logs():
    """Dedicated 'who signed in/out, from where' view — same ActivityLog
    table as /admin/logs, just user.login/user.logout only, so it doesn't
    get lost in the noise of every rule/bundle/tag edit on the main page."""
    if not current_user.is_admin():
        return render_template('access_denied.html')
    return render_template('admin/connection_logs.html')


@home_blueprint.route('/admin/logs/api', methods=['GET'])
@login_required
def admin_api_logs():
    """Dedicated view for category='api' entries (every /api/* request —
    see api.py's after_request logger) — same reasoning as the Connections
    page: API traffic is high-volume and would otherwise bury everything
    else on the main Activity Logs page."""
    if not current_user.is_admin():
        return render_template('access_denied.html')
    return render_template('admin/api_logs.html')


@home_blueprint.route('/admin/logs/definitions', methods=['GET'])
@login_required
def admin_log_definitions():
    """Icon/title/visibility manager for every known activity-log action —
    was a Vue view-mode toggle inside admin/logs.html, now its own page
    alongside Activity Logs/Connections/API so the same nav row reaches it."""
    if not current_user.is_admin():
        return render_template('access_denied.html')
    return render_template('admin/log_definitions.html')


def _parse_common_log_args():
    """Shared request.args parsing for every admin logs listing endpoint
    (general / connections / API) — keeps page/per_page/search/level/
    user_id/sort/dir/date_from/date_to consistent across all three."""
    page      = request.args.get('page', 1, type=int)
    per_page  = min(100, request.args.get('per_page', 25, type=int))
    search    = request.args.get('search', '', type=str).strip()
    level     = request.args.get('level', '', type=str).strip()
    user_id_f = request.args.get('user_id', None, type=int)
    sort_key  = request.args.get('sort', 'created_at', type=str)
    sort_dir  = request.args.get('dir', 'desc', type=str)
    date_from = request.args.get('date_from', '', type=str).strip()
    date_to   = request.args.get('date_to',   '', type=str).strip()
    return page, per_page, search, level, user_id_f, sort_key, sort_dir, date_from, date_to


def _extra_log_filters():
    """GitHub-style filters of the log table (IP prefix, actor kind, visibility)."""
    return {
        'ip':         request.args.get('ip', '', type=str).strip(),
        'actor':      request.args.get('actor', '', type=str).strip(),
        'visibility': request.args.get('visibility', '', type=str).strip(),
    }


# Scope of each logs listing — the facets endpoint applies the same pinning.
_LOG_SCOPES = {
    # Activity Logs: everything except what the Connections and API Activity pages show
    'all':         {'exclude_actions': ('user.login', 'user.logout'), 'exclude_category': 'api'},
    'connections': {'fixed_actions': ('user.login', 'user.logout')},
    'api':         {'fixed_category': 'api'},
}


def _build_logs_query(search='', action='', category='', level='', user_id_f=None,
                       date_from='', date_to='', sort_key='created_at', sort_dir='desc',
                       fixed_actions=None, fixed_category=None,
                       ip='', actor='', visibility='', exclude_actions=None,
                       exclude_category=None):
    """Shared filter/sort builder behind every admin logs listing variant.
    fixed_actions/fixed_category pin a listing to an exact set of
    actions (Connections: user.login/user.logout) or a category (API:
    'api') regardless of whatever action/category param a client sends —
    the dedicated endpoints below always pass these, the general one never does."""
    from app.core.db_class.activity_log import ActivityLog
    from sqlalchemy import or_
    from datetime import datetime, timedelta

    q = ActivityLog.query
    if search:
        like = f'%{search}%'
        q = q.filter(or_(
            ActivityLog.title.ilike(like),
            ActivityLog.action.ilike(like),
            ActivityLog.description.ilike(like),
            ActivityLog.ip_address.ilike(like),
        ))
    if ip:
        q = q.filter(ActivityLog.ip_address.ilike(f'{ip}%'))
    # actor: 'system' = no user and no request, 'anonymous' = no user but a request IP
    if actor == 'system':
        q = q.filter(ActivityLog.user_id.is_(None), ActivityLog.ip_address.is_(None))
    elif actor == 'anonymous':
        q = q.filter(ActivityLog.user_id.is_(None), ActivityLog.ip_address.isnot(None))
    if visibility == 'public':
        q = q.filter(ActivityLog.is_public.is_(True))
    elif visibility == 'private':
        q = q.filter(ActivityLog.is_public.isnot(True))
    if exclude_actions:
        q = q.filter(ActivityLog.action.notin_(exclude_actions))
    if exclude_category:
        q = q.filter(or_(ActivityLog.category.is_(None), ActivityLog.category != exclude_category))
    if fixed_actions:
        q = q.filter(ActivityLog.action.in_(fixed_actions))
    elif action:
        q = q.filter(ActivityLog.action.ilike(f'%{action}%'))
    if fixed_category:
        q = q.filter(ActivityLog.category == fixed_category)
    elif category:
        q = q.filter(ActivityLog.category == category)
    if level:
        q = q.filter(ActivityLog.level == level)
    if user_id_f:
        q = q.filter(ActivityLog.user_id == user_id_f)
    if date_from:
        try:
            dt_from = datetime.strptime(date_from, '%Y-%m-%d')
            q = q.filter(ActivityLog.created_at >= dt_from)
        except ValueError:
            pass
    if date_to:
        try:
            dt_to = datetime.strptime(date_to, '%Y-%m-%d') + timedelta(days=1)  # include the full day
            q = q.filter(ActivityLog.created_at < dt_to)
        except ValueError:
            pass

    _allowed_sorts = {'id', 'created_at', 'category', 'level', 'action'}
    if sort_key not in _allowed_sorts:
        sort_key = 'created_at'
    if sort_dir not in ('asc', 'desc'):
        sort_dir = 'desc'
    sort_col = getattr(ActivityLog, sort_key)
    return q.order_by(sort_col.asc() if sort_dir == 'asc' else sort_col.desc())


def _paginate_logs_query(q, page, per_page):
    total       = q.count()
    total_pages = max(1, (total + per_page - 1) // per_page)
    page        = min(page, total_pages)
    items       = q.offset((page - 1) * per_page).limit(per_page).all()
    return items, total, total_pages, page


def _logs_page_response(items, total, total_pages, page, per_page):
    return jsonify({
        "items":       [l.to_json() for l in items],
        "logs":        [l.to_json() for l in items],  # backward compat
        "total":       total,
        "page":        page,
        "per_page":    per_page,
        "total_pages": total_pages,
    }), 200


@home_blueprint.route('/admin/get_logs_page', methods=['GET'])
@login_required
def get_logs_page():
    if not current_user.is_admin():
        return jsonify({"error": "Unauthorized"}), 401

    page, per_page, search, level, user_id_f, sort_key, sort_dir, date_from, date_to = _parse_common_log_args()
    action   = request.args.get('action', '', type=str).strip()
    category = request.args.get('category', '', type=str).strip()

    q = _build_logs_query(search=search, action=action, category=category, level=level,
                           user_id_f=user_id_f, date_from=date_from, date_to=date_to,
                           sort_key=sort_key, sort_dir=sort_dir, **_extra_log_filters(),
                           **_LOG_SCOPES['all'])
    items, total, total_pages, page = _paginate_logs_query(q, page, per_page)
    return _logs_page_response(items, total, total_pages, page, per_page)


@home_blueprint.route('/admin/get_connection_logs_page', methods=['GET'])
@login_required
def get_connection_logs_page():
    if not current_user.is_admin():
        return jsonify({"error": "Unauthorized"}), 401

    page, per_page, search, level, user_id_f, sort_key, sort_dir, date_from, date_to = _parse_common_log_args()
    q = _build_logs_query(search=search, level=level, user_id_f=user_id_f,
                           date_from=date_from, date_to=date_to,
                           sort_key=sort_key, sort_dir=sort_dir,
                           **_extra_log_filters(), **_LOG_SCOPES['connections'])
    items, total, total_pages, page = _paginate_logs_query(q, page, per_page)
    return _logs_page_response(items, total, total_pages, page, per_page)


@home_blueprint.route('/admin/get_api_logs_page', methods=['GET'])
@login_required
def get_api_logs_page():
    if not current_user.is_admin():
        return jsonify({"error": "Unauthorized"}), 401

    page, per_page, search, level, user_id_f, sort_key, sort_dir, date_from, date_to = _parse_common_log_args()
    q = _build_logs_query(search=search, level=level, user_id_f=user_id_f,
                           date_from=date_from, date_to=date_to,
                           sort_key=sort_key, sort_dir=sort_dir,
                           **_extra_log_filters(), **_LOG_SCOPES['api'])
    items, total, total_pages, page = _paginate_logs_query(q, page, per_page)
    return _logs_page_response(items, total, total_pages, page, per_page)


@home_blueprint.route('/admin/logs/facets', methods=['GET'])
@login_required
def get_logs_facets():
    """Options of a filter menu of the log table, with counts: authors, actions,
    categories or IPs. Counts follow the other active filters (like GitHub), the
    facet's own filter excluded. `q` narrows the list, `scope` = all|connections|api."""
    if not current_user.is_admin():
        return jsonify({"error": "Unauthorized"}), 401

    from app.core.db_class.activity_log import ActivityLog
    from app.core.db_class.user import User
    from sqlalchemy import func, or_

    facet = request.args.get('facet', '', type=str)
    term  = request.args.get('q', '', type=str).strip()
    scope = _LOG_SCOPES.get(request.args.get('scope', 'all', type=str), {})
    if facet not in ('user', 'action', 'category', 'ip'):
        return jsonify({"error": "Unknown facet"}), 400
    offset = max(0, request.args.get('offset', 0, type=int))
    limit  = min(100, max(1, request.args.get('limit', 50, type=int)))

    _, _, search, level, user_id_f, _, _, date_from, date_to = _parse_common_log_args()
    extra = _extra_log_filters()
    kw = dict(search=search, level=level, date_from=date_from, date_to=date_to,
              action=request.args.get('action', '', type=str).strip(),
              category=request.args.get('category', '', type=str).strip(),
              user_id_f=user_id_f, **extra, **scope)
    if facet == 'user':
        kw['user_id_f'] = None
        kw['actor'] = ''
    elif facet in ('action', 'category', 'ip'):
        kw[facet] = ''
    scoped = _build_logs_query(**kw).order_by(None)
    count = func.count(ActivityLog.id).label('n')

    items = []
    if facet == 'user':
        q = (scoped.join(User, User.id == ActivityLog.user_id)
                   .with_entities(User, count)
                   .group_by(User.id))
        if term:
            like = f'%{term}%'
            q = q.filter(or_(User.username.ilike(like), User.first_name.ilike(like),
                             User.last_name.ilike(like)))
        rows = q.order_by(count.desc(), User.id).offset(offset).limit(limit + 1).all()
        has_more = len(rows) > limit
        for user, n in rows[:limit]:
            items.append({"value": str(user.id), "label": user.get_username() or f'#{user.id}',
                          "avatar": user.get_avatar_url(), "user_id": user.id, "count": n})
    else:
        col = {'action': ActivityLog.action, 'category': ActivityLog.category,
               'ip': ActivityLog.ip_address}[facet]
        q = scoped.with_entities(col, count).filter(col.isnot(None)).group_by(col)
        if term:
            q = q.filter(col.ilike(f'%{term}%'))
        rows = q.order_by(count.desc(), col).offset(offset).limit(limit + 1).all()
        has_more = len(rows) > limit
        for val, n in rows[:limit]:
            items.append({"value": val, "label": val, "count": n})
    return jsonify({"items": items, "has_more": has_more, "offset": offset}), 200


@home_blueprint.route('/admin/logs/delete/<int:log_id>', methods=['POST'])
@login_required
def delete_log(log_id):
    if not current_user.is_admin():
        return jsonify({"error": "Unauthorized"}), 401

    from app.core.db_class.activity_log import ActivityLog
    from app import db

    entry = ActivityLog.query.get(log_id)
    if not entry:
        return jsonify({"success": False, "message": "Log not found"}), 404
    db.session.delete(entry)
    db.session.commit()
    return jsonify({"success": True, "message": "Log deleted"}), 200


@home_blueprint.route('/admin/logs/delete_bulk', methods=['POST'])
@login_required
def delete_logs_bulk():
    """Create a background job to mass-delete logs."""
    if not current_user.is_admin():
        return jsonify({"error": "Unauthorized"}), 401

    data   = request.get_json() or {}
    ids    = data.get('ids', [])
    all_   = data.get('delete_all', False)
    action = data.get('action_filter', '')

    if not ids and not all_:
        return jsonify({"success": False, "message": "No logs selected"}), 400

    from app.features.jobs.jobs_core import create_job
    payload = {"log_ids": ids, "delete_all": all_, "action_filter": action}
    job = create_job(
        job_type   = 'delete_activity_logs',
        payload    = payload,
        label      = f"Delete {len(ids) if ids else 'all'} activity log(s)",
        created_by = current_user.id,
    )
    if not job:
        return jsonify({"success": False, "message": "Failed to create job"}), 500

    log_activity("admin.logs_bulk_delete",
                 f"Scheduled bulk deletion of {len(ids) if ids else 'all'} log(s)",
                 extra=payload)
    return jsonify({"success": True, "message": "Deletion job queued", "job": job.to_json()}), 200


@home_blueprint.route('/activity_feed', methods=['GET'])
def activity_feed():
    """Public activity feed — only is_public=True entries whose target is still accessible."""
    from app.core.db_class.activity_log import ActivityLog
    from app.core.db_class.bundle import Bundle
    from app.core.db_class.rule import Rule
    from app import db

    page     = request.args.get('page', 1, type=int)
    per_page = min(request.args.get('per_page', 20, type=int), 50)

    def _is_accessible(log):
        tt = log.target_type
        if tt == 'rule':
            r = (Rule.query.filter_by(uuid=log.target_uuid).first() if log.target_uuid
                 else Rule.query.get(log.target_id) if log.target_id else None)
            return r is not None and not r.is_deleted
        if tt == 'bundle':
            b = (Bundle.query.filter_by(uuid=log.target_uuid).first() if log.target_uuid
                 else Bundle.query.get(log.target_id) if log.target_id else None)
            return b is not None and b.access
        if tt == 'comment':
            extra = log.extra or {}
            r = (Rule.query.filter_by(uuid=extra['rule_uuid']).first() if extra.get('rule_uuid')
                 else Rule.query.get(extra['rule_id']) if extra.get('rule_id') else None)
            return r is not None and not r.is_deleted
        if tt == 'bundle_comment':
            extra = log.extra or {}
            b = (Bundle.query.filter_by(uuid=extra['bundle_uuid']).first() if extra.get('bundle_uuid')
                 else Bundle.query.get(extra['bundle_id']) if extra.get('bundle_id') else None)
            return b is not None and b.access
        if tt == 'blog_post':
            from app.core.db_class.blog import BlogPost
            p = (BlogPost.query.filter_by(uuid=log.target_uuid).first() if log.target_uuid
                 else BlogPost.query.get(log.target_id) if log.target_id else None)
            return p is not None and p.is_public and not p.is_draft
        return True  # user, tag, job, github — always visible

    # Fetch a larger batch to absorb entries whose target became private/deleted
    batch_size = per_page * 4
    offset     = (page - 1) * per_page
    candidates = (ActivityLog.query
                  .filter_by(is_public=True)
                  .order_by(ActivityLog.created_at.desc())
                  .offset(offset)
                  .limit(batch_size)
                  .all())

    visible = [l for l in candidates if _is_accessible(l)][:per_page]

    return jsonify({
        "logs":        [l.to_json_public() for l in visible],
        "total":       len(visible),
        "page":        page,
        "total_pages": 1,
    }), 200


@home_blueprint.route('/admin/logs/edit/<int:log_id>', methods=['POST'])
@login_required
def edit_log(log_id):
    if not current_user.is_admin():
        return jsonify({"error": "Unauthorized"}), 401

    from app.core.db_class.activity_log import ActivityLog
    from app import db

    entry = ActivityLog.query.get(log_id)
    if not entry:
        return jsonify({"success": False, "message": "Log not found"}), 404

    data = request.get_json() or {}
    if 'description' in data:
        entry.description = data['description']
    if 'is_public' in data:
        entry.is_public = bool(data['is_public'])
    if 'icon' in data:
        entry.icon = data['icon']
    db.session.commit()
    return jsonify({"success": True, "log": entry.to_json()}), 200


@home_blueprint.route('/admin/logs/actions', methods=['GET'])
@login_required
def get_log_actions():
    """Return the distinct action types present in the log."""
    if not current_user.is_admin():
        return jsonify({"error": "Unauthorized"}), 401

    from app.core.db_class.activity_log import ActivityLog
    from app import db

    actions = [r[0] for r in db.session.query(ActivityLog.action).distinct().order_by(ActivityLog.action).all()]
    return jsonify({"actions": actions}), 200


##############################
#   Log Definitions manager  #
##############################

@home_blueprint.route('/admin/log_definitions_data', methods=['GET'])
@login_required
def get_log_definitions_data():
    if not current_user.is_admin():
        return jsonify({"error": "Unauthorized"}), 401

    from app.features.admin import log_definitions_core as LogDefModel

    page      = request.args.get('page', 1, type=int)
    per_page  = min(100, request.args.get('per_page', 20, type=int))
    search    = request.args.get('search', '', type=str).strip()
    category  = request.args.get('category', '', type=str).strip()
    sort_key  = request.args.get('sort', 'action_key', type=str)
    sort_dir  = request.args.get('dir', 'asc', type=str)

    return jsonify(LogDefModel.list_all_actions(
        search=search, category=category, sort_key=sort_key, sort_dir=sort_dir,
        page=page, per_page=per_page,
    )), 200


@home_blueprint.route('/admin/log_definitions/save', methods=['POST'])
@login_required
def save_log_definition():
    if not current_user.is_admin():
        return jsonify({"error": "Unauthorized"}), 401

    from app.features.admin import log_definitions_core as LogDefModel

    data       = request.get_json() or {}
    action_key = (data.get('action_key') or '').strip()
    if not action_key:
        return jsonify({"success": False, "message": "action_key is required"}), 400

    row = LogDefModel.save_override(
        action_key = action_key,
        icon       = data.get('icon'),
        title      = data.get('title'),
        is_public  = data.get('is_public'),
        user_id    = current_user.id,
    )
    log_activity('admin.settings_changed', f"Customized log display for action '{action_key}'",
                 extra={'action_key': action_key})
    return jsonify({"success": True, "definition": row}), 200


@home_blueprint.route('/admin/log_definitions/reset', methods=['POST'])
@login_required
def reset_log_definition():
    if not current_user.is_admin():
        return jsonify({"error": "Unauthorized"}), 401

    from app.features.admin import log_definitions_core as LogDefModel

    data       = request.get_json() or {}
    action_key = (data.get('action_key') or '').strip()
    if not action_key:
        return jsonify({"success": False, "message": "action_key is required"}), 400

    ok = LogDefModel.reset_override(action_key)
    return jsonify({"success": ok}), 200


@home_blueprint.route('/admin/log_definitions/set_visibility', methods=['POST'])
@login_required
def set_log_definition_visibility():
    if not current_user.is_admin():
        return jsonify({"error": "Unauthorized"}), 401

    from app.features.admin import log_definitions_core as LogDefModel

    data       = request.get_json() or {}
    action_key = (data.get('action_key') or '').strip()
    is_public  = data.get('is_public')
    if not action_key or not isinstance(is_public, bool):
        return jsonify({"success": False, "message": "action_key and is_public are required"}), 400

    row = LogDefModel.set_visibility(action_key, is_public, current_user.id)
    log_activity('admin.settings_changed',
                 f"Set log action '{action_key}' visibility to {'public' if is_public else 'private'}",
                 extra={'action_key': action_key, 'is_public': is_public})
    return jsonify({"success": True, "definition": row}), 200


@home_blueprint.route('/admin/log_definitions/bulk_set_visibility', methods=['POST'])
@login_required
def bulk_set_log_definition_visibility():
    if not current_user.is_admin():
        return jsonify({"error": "Unauthorized"}), 401

    from app.features.admin import log_definitions_core as LogDefModel

    data        = request.get_json() or {}
    action_keys = data.get('action_keys')
    is_public   = data.get('is_public')
    if not isinstance(action_keys, list) or not action_keys or not isinstance(is_public, bool):
        return jsonify({"success": False, "message": "action_keys and is_public are required"}), 400

    count = LogDefModel.bulk_set_visibility(action_keys, is_public, current_user.id)
    log_activity('admin.settings_changed',
                 f"Set {count} log action(s) visibility to {'public' if is_public else 'private'}",
                 extra={'action_keys': action_keys, 'is_public': is_public})
    return jsonify({"success": True, "count": count}), 200


###########################
#   Admin Settings section #
###########################

@home_blueprint.route('/admin/settings', methods=['GET'])
@login_required
def admin_settings():
    if not current_user.is_admin():
        abort(403)
    from app.features.ui.ui_core import render_ui
    return render_ui('admin/settings.html')


@home_blueprint.route('/admin/settings/system', methods=['GET'])
@login_required
def admin_settings_system():
    if not current_user.is_admin():
        return jsonify({'error': 'Unauthorized'}), 403
    from .features.admin import admin_core as AdminModel
    return jsonify(AdminModel.get_system_info())


@home_blueprint.route('/admin/update_notice/dismiss', methods=['POST'])
@login_required
def dismiss_update_notice():
    """Admin closed the "new version" banner: hidden for them until the instance restarts."""
    if not current_user.is_admin():
        return jsonify({'success': False}), 403
    from app import update_dismiss_key
    version = str((request.get_json(silent=True) or {}).get('version') or '')[:32]
    cache.set(update_dismiss_key(current_user.id, version), 1, timeout=0)
    return jsonify({'success': True})


@home_blueprint.route('/admin/settings/submodules', methods=['GET'])
@login_required
def admin_settings_submodules():
    if not current_user.is_admin():
        return jsonify({'error': 'Unauthorized'}), 403
    from .features.admin import admin_core as AdminModel
    return jsonify(AdminModel.get_git_submodules())


@home_blueprint.route('/admin/settings/submodule/update', methods=['POST'])
@login_required
def admin_settings_submodule_update():
    if not current_user.is_admin():
        return jsonify({'error': 'Unauthorized'}), 403
    from .features.admin import admin_core as AdminModel
    data = request.get_json() or {}
    paths = data.get('paths', [])
    if not paths:
        return jsonify({'success': False, 'error': 'No paths provided'}), 400
    results = {path: AdminModel.update_submodule(path) for path in paths}
    log_activity('admin.submodule_update', f"Updated {len(paths)} submodule(s): {', '.join(paths)}")
    return jsonify({'success': True, 'results': results})


@home_blueprint.route('/admin/settings/config', methods=['GET'])
@login_required
def admin_settings_config():
    if not current_user.is_admin():
        return jsonify({'error': 'Unauthorized'}), 403
    from .features.admin import admin_core as AdminModel
    return jsonify(AdminModel.get_app_config())


@home_blueprint.route('/admin/settings/update_env', methods=['POST'])
@login_required
def admin_settings_update_env():
    if not current_user.is_admin():
        return jsonify({'error': 'Unauthorized'}), 403
    from .features.admin import admin_core as AdminModel
    data = request.get_json() or {}
    key = data.get('key', '').strip()
    value = data.get('value', '').strip()
    if key not in AdminModel._ENV_ALLOWED:
        return jsonify({'success': False, 'message': 'Key not allowed.'})
    ok = AdminModel.write_env_value(key, value)
    if ok:
        # Apply immediately to running config for everything except SECRET_KEY
        _NEEDS_RESTART = {'SECRET_KEY'}
        if key not in _NEEDS_RESTART:
            if key == 'MAIL_PORT' or key == 'FLASK_PORT':
                try:
                    current_app.config[key] = int(value)
                except ValueError:
                    pass
            elif key == 'MAIL_USE_TLS' or key == 'MAIL_USE_SSL':
                current_app.config[key] = value.lower() == 'true'
            else:
                current_app.config[key] = value
            # Keys read straight from os.environ (e.g. GITHUB_TOKEN in the
            # GitHub API helpers) need the process env updated too, not just
            # current_app.config, or "applied immediately" would be a lie.
            os.environ[key] = value
        log_activity(
            'admin.settings_changed',
            f"Updated {key} via admin settings",
            extra={'key': key, 'requires_restart': key in _NEEDS_RESTART},
        )
    needs_restart = key == 'SECRET_KEY'
    msg = ('Saved. Restart the server to apply the new SECRET_KEY.' if needs_restart and ok
           else 'Saved and applied.' if ok
           else 'Key not allowed or write failed.')
    return jsonify({'success': ok, 'message': msg})


@home_blueprint.route('/admin/settings/sso', methods=['POST'])
@login_required
def admin_settings_sso():
    """Save the Single Sign-On (OIDC) settings + local sign-up switch from
    Admin → Settings → Security. Each value is validated and typed here (the
    generic update_env route stores raw strings), written to .env, applied to
    the running config, and the OIDC client is re-registered — no restart.
    The client secret is write-only: empty = keep the current one."""
    if not current_user.is_admin():
        return jsonify({'error': 'Unauthorized'}), 403
    import re
    from urllib.parse import urlparse
    from .features.admin import admin_core as AdminModel
    from .features.account.oidc_core import register_oidc_client
    from .features.ai.ai_core import is_local_ollama_url

    data = request.get_json() or {}
    enabled = bool(data.get('oidc_enabled'))
    values = {
        'OIDC_DISCOVERY_ENDPOINT': (data.get('oidc_discovery_endpoint') or '').strip(),
        'OIDC_CLIENT_ID':          (data.get('oidc_client_id') or '').strip(),
        'OIDC_SCOPE':              (data.get('oidc_scope') or '').strip() or 'openid email profile',
        'OIDC_GROUP_ADMIN':        (data.get('oidc_group_admin') or '').strip() or 'RulezetAdmin',
        'OIDC_GROUP_EDITOR':       (data.get('oidc_group_editor') or '').strip() or 'RulezetEditor',
    }
    secret = (data.get('oidc_client_secret') or '').strip()

    for key, val in list(values.items()) + [('OIDC_CLIENT_SECRET', secret)]:
        if any(c in val for c in "'\"\r\n") or len(val) > 512:
            return jsonify({'success': False, 'message': f'Invalid value for {key}.'}), 400
    url = values['OIDC_DISCOVERY_ENDPOINT']
    if url:
        parsed = urlparse(url)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname:
            return jsonify({'success': False, 'message': 'The discovery URL must look like '
                            'https://sso.example.org/realms/<realm>/.well-known/openid-configuration'}), 400
        if parsed.scheme == 'http' and not is_local_ollama_url(url):
            return jsonify({'success': False, 'message': 'The discovery URL must use https:// '
                            '(plain http only for a server on this network).'}), 400
    if not re.fullmatch(r'[\w .:/-]+', values['OIDC_SCOPE']) or 'openid' not in values['OIDC_SCOPE'].split():
        return jsonify({'success': False, 'message': "The scope must contain 'openid'."}), 400
    if enabled:
        if not url or not values['OIDC_CLIENT_ID']:
            return jsonify({'success': False, 'message': 'Set the discovery URL and the client ID before '
                            'enabling single sign-on.'}), 400
        if not (secret or current_app.config.get('OIDC_CLIENT_SECRET')):
            return jsonify({'success': False, 'message': 'Set the client secret before enabling single sign-on.'}), 400

    values['OIDC_ENABLED'] = 'true' if enabled else 'false'
    # the classic page sends the sign-up switch with the SSO form; the v2 page does not (it is in Configuration):
    # without it, sign-up stays as it is
    if 'sign_up_enabled' in data:
        values['SIGN_UP_ENABLED'] = 'true' if data.get('sign_up_enabled') else 'false'
    if secret:
        values['OIDC_CLIENT_SECRET'] = secret

    for key, val in values.items():
        if not AdminModel.write_env_value(key, val):
            return jsonify({'success': False, 'message': f'Could not write {key} to .env.'}), 500
        os.environ[key] = val
        current_app.config[key] = (val == 'true') if key in ('OIDC_ENABLED', 'SIGN_UP_ENABLED') else val
    register_oidc_client(current_app)
    if 'SIGN_UP_ENABLED' in values:
        from app.core.utils.moved_settings import SIGN_UP_KEY, save as save_moved
        save_moved(SIGN_UP_KEY, values['SIGN_UP_ENABLED'] == 'true', user_id=current_user.id)   # Configuration too

    log_activity('admin.settings_changed',
                 f"Single sign-on {'enabled' if enabled else 'disabled'}"
                 f"{' (client secret replaced)' if secret else ''}"
                 + (f"; sign-up {'open' if values['SIGN_UP_ENABLED'] == 'true' else 'closed'}" if 'SIGN_UP_ENABLED' in values else ''),
                 extra={'keys': sorted(values)})
    return jsonify({'success': True, 'message': 'Saved and applied.'})


@home_blueprint.route('/admin/settings/sso/test', methods=['POST'])
@login_required
def admin_settings_sso_test():
    """Fetch the OIDC discovery document to check the URL before saving."""
    if not current_user.is_admin():
        return jsonify({'error': 'Unauthorized'}), 403
    import requests as http_requests
    from urllib.parse import urlparse
    url = ((request.get_json() or {}).get('oidc_discovery_endpoint') or '').strip()
    if urlparse(url).scheme not in ('http', 'https') or not urlparse(url).hostname:
        return jsonify({'success': False, 'message': 'Enter a valid discovery URL first.'}), 400
    try:
        resp = http_requests.get(url, timeout=8, headers={'Accept': 'application/json'})
        resp.raise_for_status()
        doc = resp.json()
    except Exception as e:
        return jsonify({'success': False, 'message': f'Could not read the discovery document ({type(e).__name__}).'}), 502
    if not isinstance(doc, dict) or not doc.get('issuer') or not doc.get('authorization_endpoint'):
        return jsonify({'success': False, 'message': 'This URL does not return an OpenID Connect discovery document.'}), 502
    return jsonify({'success': True, 'issuer': str(doc.get('issuer'))[:300],
                    'message': f"Reachable — issuer {str(doc.get('issuer'))[:200]}"})


@home_blueprint.route('/admin/settings/test_email', methods=['POST'])
@login_required
def admin_settings_test_email():
    if not current_user.is_admin():
        return jsonify({'error': 'Unauthorized'}), 403
    from .features.admin import admin_core as AdminModel
    data = request.get_json() or {}
    recipient = data.get('recipient', '').strip()
    if not recipient:
        return jsonify({'success': False, 'error': 'No recipient provided'}), 400
    result = AdminModel.send_test_email(recipient)
    if result.get('success'):
        log_activity('admin.test_email_sent', f"Test email sent to {recipient}")
    return jsonify(result)


@home_blueprint.route('/admin/settings/test_matrix', methods=['POST'])
@login_required
def admin_settings_test_matrix():
    """Post a test message in the Matrix room set in the configuration (core/utils/matrix.py)."""
    if not current_user.is_admin():
        return jsonify({'error': 'Unauthorized'}), 403
    from .core.utils import matrix
    ok, err = matrix.send('✅ Test from Rulezet — this room gets the update messages of manage.py start-prod.',
                          '✅ <b>Test from Rulezet</b> — this room gets the update messages of <code>manage.py start-prod</code>.')
    if ok:
        log_activity('admin.test_matrix_sent', 'Test message sent to the Matrix room', is_public=False)
    return jsonify({'success': ok, 'error': err})


@home_blueprint.route('/admin/settings/generate_key', methods=['POST'])
@login_required
def admin_settings_generate_key():
    if not current_user.is_admin():
        return jsonify({'error': 'Unauthorized'}), 403
    from .features.admin import admin_core as AdminModel
    key = AdminModel.generate_secret_key()
    return jsonify({'success': True, 'key': key})


@home_blueprint.route('/admin/settings/instance', methods=['GET'])
@login_required
def admin_settings_instance():
    if not current_user.is_admin():
        return jsonify({'error': 'Unauthorized'}), 403
    from app.core.db_class.ai import AIAgentConfig
    from app.core.db_class.connector import InstanceConfig
    from app.core.utils.moved_settings import telemetry_on
    cfg = InstanceConfig.query.first()
    if not cfg:
        return jsonify({'exists': False})
    reported_url = cfg.public_url or (
        f"http://{current_app.config.get('FLASK_URL', '127.0.0.1')}"
        f":{current_app.config.get('FLASK_PORT', 7009)}"
    )
    chatbot_agent_cfg = AIAgentConfig.query.filter_by(agent_key='chatbot').first()
    return jsonify({
        'exists':            True,
        'endpoint_uuid':     cfg.uuid,
        'telemetry_enabled': telemetry_on(cfg.telemetry_enabled),   # Configuration → Instance, else the column
        'chatbot_enabled':   chatbot_agent_cfg.enabled if chatbot_agent_cfg else True,
        'public_url':        cfg.public_url,
        'reported_url':      reported_url,
        'version':           cfg.version,
        'last_started_at':   cfg.last_started_at.strftime('%Y-%m-%d %H:%M:%S') if cfg.last_started_at else None,
        'created_at':        cfg.created_at.strftime('%Y-%m-%d %H:%M:%S') if cfg.created_at else None,
        'is_official':       is_official_instance(),
        'telemetry_url':     'https://rulezet.org/api/instance/register',
    })


@home_blueprint.route('/admin/settings/instance/init', methods=['POST'])
@login_required
def admin_settings_instance_init():
    """Generate / refresh endpoint_uuid, version, last_started_at in InstanceConfig."""
    if not current_user.is_admin():
        return jsonify({'error': 'Unauthorized'}), 403
    import uuid as _uuid_mod
    import datetime as _dt
    from app import db
    from app.core.db_class.connector import InstanceConfig
    from .core.utils.activity_log import log_activity

    cfg = InstanceConfig.query.first()
    if not cfg:
        cfg = InstanceConfig(
            uuid=str(_uuid_mod.uuid4()),
            telemetry_enabled=True,
            public_url=current_app.config.get('INSTANCE_PUBLIC_URL'),
        )
        db.session.add(cfg)
        db.session.flush()

    reported_url = cfg.public_url or (
        f"http://{current_app.config.get('FLASK_URL', '127.0.0.1')}"
        f":{current_app.config.get('FLASK_PORT', 7009)}"
    )
    cfg.uuid            = str(_uuid_mod.uuid5(_uuid_mod.NAMESPACE_URL, reported_url))
    cfg.version         = current_app.config.get('APP_VERSION', 'unknown')
    cfg.last_started_at = _dt.datetime.utcnow()
    db.session.commit()
    log_activity('admin.instance_init', 'Instance config initialized/refreshed from admin settings')
    return jsonify({
        'success':         True,
        'endpoint_uuid':   cfg.uuid,
        'version':         cfg.version,
        'last_started_at': cfg.last_started_at.strftime('%Y-%m-%d %H:%M:%S'),
    })


@home_blueprint.route('/admin/settings/email_toggle', methods=['POST'])
@login_required
def admin_settings_email_toggle():
    """Enable/disable every user-facing email feature (alert emails and
    digests) instance-wide. Their UI disappears and their routes refuse
    server-side while off — see app/core/utils/mail_status.py."""
    if not current_user.is_admin():
        return jsonify({'error': 'Unauthorized'}), 403
    from app import db
    from app.core.db_class.connector import InstanceConfig
    from .core.utils.activity_log import log_activity
    from .core.utils.mail_status import email_status

    data = request.get_json(silent=True) or {}
    cfg = InstanceConfig.query.first()
    if not cfg:
        return jsonify({'error': 'Instance not configured yet'}), 400

    cfg.email_enabled = bool(data.get('enabled', True))
    db.session.commit()
    from app.core.utils.moved_settings import EMAIL_KEY, save as save_moved
    save_moved(EMAIL_KEY, cfg.email_enabled, user_id=current_user.id)   # Configuration → Accounts too
    log_activity('admin.email_toggle',
                 f"{'Enabled' if cfg.email_enabled else 'Disabled'} email features instance-wide",
                 target_type='instance_config', target_id=cfg.id, is_public=False)
    return jsonify({'success': True, **email_status()})


@home_blueprint.route('/admin/settings/rule_tests_access', methods=['POST'])
@login_required
def admin_settings_rule_tests_access():
    """Who may use the tests on samples: off | admins | everyone (setting editor.test_access) —
    the editor's Test button, the test step of Create, the Samples tab and badge of rule pages."""
    if not current_user.is_admin():
        return jsonify({'error': 'Unauthorized'}), 403
    from .core.utils.activity_log import log_activity
    from .features.rule_tester import sample_test_core as SampleTests
    mode = (request.get_json(silent=True) or {}).get('mode')
    if mode not in SampleTests.TEST_ACCESS_MODES:
        return jsonify({'success': False, 'error': 'Unknown mode.'}), 400
    SampleTests.set_test_access(mode, user_id=current_user.id)
    log_activity('admin.rule_tests_access', f"Rule tests on samples: {mode}", is_public=False)
    return jsonify({'success': True, 'mode': mode})


@home_blueprint.route('/admin/settings/editor_access', methods=['POST'])
@login_required
def admin_settings_editor_access():
    """Who may use the YARA editor: off | admins | everyone (setting editor.access) —
    the YARA editor tab of the create page and of the edit page."""
    if not current_user.is_admin():
        return jsonify({'error': 'Unauthorized'}), 403
    from .core.utils.activity_log import log_activity
    from .features.rule_tester import sample_test_core as SampleTests
    payload = request.get_json(silent=True) or {}
    mode = payload.get('mode')
    fmt = payload.get('format') or 'yara'
    if mode not in SampleTests.TEST_ACCESS_MODES or fmt not in SampleTests.EDITOR_ACCESS_SETTINGS:
        return jsonify({'success': False, 'error': 'Unknown mode.'}), 400
    SampleTests.set_editor_access(mode, user_id=current_user.id, fmt=fmt)
    log_activity('admin.editor_access', f"{fmt.upper() if fmt == 'yara' else fmt.capitalize()} editor: {mode}", is_public=False)
    return jsonify({'success': True, 'mode': mode, 'format': fmt})


@home_blueprint.route('/admin/settings/chatbot_toggle', methods=['POST'])
@login_required
def admin_settings_chatbot_toggle():
    """Enable/disable the chatbot instance-wide — hides the floating widget
    and rejects new /chatbot/message calls server-side (not just a UI hint).
    Writes the same AIAgentConfig row the AI admin section's "Feature status"
    switch does (/ai/admin/chatbot) — one flag, toggleable from either page."""
    if not current_user.is_admin():
        return jsonify({'error': 'Unauthorized'}), 403
    from app import db
    from app.core.db_class.ai import AIAgentConfig
    from .core.utils.activity_log import log_activity

    data = request.get_json(silent=True) or {}
    enabled = bool(data.get('enabled', True))

    cfg = AIAgentConfig.query.filter_by(agent_key='chatbot').first()
    if not cfg:
        return jsonify({'error': 'Chatbot agent not configured yet'}), 400

    cfg.enabled = enabled
    db.session.commit()
    log_activity('admin.chatbot_toggle',
                 f"{'Enabled' if enabled else 'Disabled'} the chatbot instance-wide")
    return jsonify({'success': True, 'chatbot_enabled': cfg.enabled})


@home_blueprint.route('/platform/insights')
def platform_insights():
    # Not cached: the page renders the logged-in user (navbar) — only its
    # data endpoint below is, being the same for every visitor.
    from app.core.utils.page_cache import seconds
    from app.features.ui.ui_core import render_ui
    return render_ui('platform/stats.html', cache_seconds=seconds('cache.insights_seconds', 21600))


@home_blueprint.route('/platform/insights_summary')
def platform_insights_summary():
    """The v2 Insights page's figures (insights_core.py): public content only, the same for every
    visitor, kept in the shared cache (setting cache.insights_seconds)."""
    from app.features.insights.insights_core import insights
    return jsonify(insights())


@home_blueprint.route('/platform/insights_summary/refresh', methods=['POST'])
@login_required
def platform_insights_refresh():
    """Admins: compute the Insights figures again now instead of waiting for the cache to expire."""
    if not current_user.is_admin():
        return jsonify({'error': 'Unauthorized'}), 403
    from app.features.insights.insights_core import refresh
    data = refresh()
    log_activity('cache.insights_refresh', 'Refreshed the Insights page figures')
    return jsonify(data)


@home_blueprint.route('/platform/insights_data')
@cache.cached(timeout=60 * 60 * 6)
def platform_insights_data():
    # Instance-wide stats, identical for every visitor (no request.args, no
    # current_user use below) and cheap to get stale — every query here
    # scans/aggregates across the whole Rule/User/Bundle/... tables, and at
    # Rulezet's scale a few hours of drift is invisible against the totals.
    # 6h so it still catches up same-day instead of only once every 24h.
    import datetime
    from collections import defaultdict
    from sqlalchemy import func
    from app.core.db_class.activity_log import ActivityLog
    from app.core.db_class.attack import RuleAttackAssociation
    from app.core.db_class.bundle import Bundle
    from app.core.db_class.comment import Comment
    from app.core.db_class.rule import Rule, RuleVote
    from app.core.db_class.rule_proposal import RuleEditProposal
    from app.core.db_class.tag import RuleTagAssociation, Tag
    from app.core.db_class.user import User
    from app import db

    now = datetime.datetime.utcnow()

    # ── KPIs ──────────────────────────────────────────────────────────
    total_rules     = Rule.query.filter_by(is_deleted=False).count()
    total_deleted   = Rule.query.filter_by(is_deleted=True).count()
    total_bundles   = Bundle.query.count()
    total_users     = User.query.count()
    online_users    = User.query.filter_by(is_connected=True).count()
    admin_users     = User.query.filter_by(admin=True).count()
    total_tags      = Tag.query.count()
    total_comments  = Comment.query.count()
    total_votes     = RuleVote.query.count()
    total_proposals = RuleEditProposal.query.count()
    total_activity  = ActivityLog.query.count()
    total_attacks   = RuleAttackAssociation.query.count()

    # Distinct CVE ids referenced across all active rules (cve_id is a JSON-
    # encoded list column) — same parsing convention as /home_charts/top_cve.
    _cve_set = set()
    for (_raw,) in db.session.query(Rule.cve_id).filter(
        Rule.is_deleted == False, Rule.cve_id.isnot(None),
        Rule.cve_id != '[]', Rule.cve_id != '',
    ).all():
        try:
            _cve_set.update(json.loads(_raw) or [])
        except Exception:
            pass
    total_cves = len(_cve_set)

    # ── Monthly helper (Python-side grouping, DB-agnostic) ─────────────
    def monthly(date_col, months=12, extra_filter=None):
        cutoff = now - datetime.timedelta(days=months * 31)
        q = db.session.query(date_col)
        if extra_filter is not None:
            q = q.filter(extra_filter)
        q = q.filter(date_col >= cutoff)
        rows = [r[0] for r in q.all()]

        bucket = defaultdict(int)
        for dt in rows:
            if dt:
                if isinstance(dt, str):
                    try: dt = datetime.datetime.fromisoformat(dt)
                    except: continue
                bucket[dt.strftime('%Y-%m')] += 1

        labels = []
        d = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        for _ in range(months):
            labels.append(d.strftime('%Y-%m'))
            d = (d - datetime.timedelta(days=1)).replace(day=1)
        labels.reverse()

        nice = []
        for l in labels:
            try: nice.append(datetime.datetime.strptime(l, '%Y-%m').strftime('%b %Y'))
            except: nice.append(l)
        return nice, [bucket.get(l, 0) for l in labels]

    rule_cats,     rule_vals     = monthly(Rule.creation_date,    extra_filter=Rule.is_deleted == False)
    user_cats,     user_vals     = monthly(User.created_at)
    bundle_cats,   bundle_vals   = monthly(Bundle.created_at)
    activity_cats, activity_vals = monthly(ActivityLog.created_at)

    # ── Rules by format ────────────────────────────────────────────────
    fmt_rows = (db.session.query(Rule.format, func.count(Rule.id))
                .filter(Rule.is_deleted == False)
                .group_by(Rule.format)
                .order_by(func.count(Rule.id).desc())
                .limit(15).all())
    fmt_cats = [r[0] or 'Unknown' for r in fmt_rows]
    fmt_vals = [r[1] for r in fmt_rows]

    # ── Top tags ───────────────────────────────────────────────────────
    tag_rows = (db.session.query(Tag.name, func.count(RuleTagAssociation.id))
                .join(RuleTagAssociation, RuleTagAssociation.tag_id == Tag.id)
                .group_by(Tag.id, Tag.name)
                .order_by(func.count(RuleTagAssociation.id).desc())
                .limit(15).all())
    tag_cats = [r[0] for r in tag_rows]
    tag_vals = [r[1] for r in tag_rows]

    # ── Top contributors ───────────────────────────────────────────────
    contrib_rows = (db.session.query(User.first_name, func.count(Rule.id))
                    .join(Rule, Rule.user_id == User.id)
                    .filter(Rule.is_deleted == False)
                    .group_by(User.id, User.first_name)
                    .order_by(func.count(Rule.id).desc())
                    .limit(10).all())
    contrib_cats = [r[0] or 'Unknown' for r in contrib_rows]
    contrib_vals = [r[1] for r in contrib_rows]

    # ── Proposal status ────────────────────────────────────────────────
    prop_rows = (db.session.query(RuleEditProposal.status, func.count(RuleEditProposal.id))
                 .group_by(RuleEditProposal.status).all())
    prop_cats = [r[0] or 'unknown' for r in prop_rows]
    prop_vals = [r[1] for r in prop_rows]

    # ── Activity heatmap (last 90 days — day-of-week × hour) ──────────
    cutoff_90 = now - datetime.timedelta(days=90)
    act_rows  = (db.session.query(ActivityLog.created_at)
                 .filter(ActivityLog.created_at >= cutoff_90).all())
    hm = defaultdict(lambda: defaultdict(int))
    for (dt,) in act_rows:
        if dt:
            if isinstance(dt, str):
                try: dt = datetime.datetime.fromisoformat(dt)
                except: continue
            hm[dt.weekday()][dt.hour] += 1

    days = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
    heatmap_series = [
        {'name': days[d], 'values': [hm[d][h] for h in range(24)]}
        for d in range(7)
    ]
    heatmap_cats = [f'{h:02d}h' for h in range(24)]

    # ── Format popularity race (cumulative rule count per format, by
    #    month — full history accumulated, last 36 months animated) ──
    fmt_hist_rows = (db.session.query(Rule.format, Rule.creation_date)
                     .filter(Rule.is_deleted == False, Rule.creation_date.isnot(None))
                     .all())
    fmt_month_counts = defaultdict(lambda: defaultdict(int))
    for fmt, dt in fmt_hist_rows:
        if not dt: continue
        if isinstance(dt, str):
            try: dt = datetime.datetime.fromisoformat(dt)
            except: continue
        fmt_month_counts[dt.strftime('%Y-%m')][fmt or 'unknown'] += 1

    all_months_full = sorted(fmt_month_counts.keys())
    frame_months    = all_months_full[-36:]
    fmt_cumulative  = defaultdict(int)
    race_frames     = []
    for m in all_months_full:
        for f, c in fmt_month_counts[m].items():
            fmt_cumulative[f] += c
        if m in frame_months:
            frame_data = sorted(
                ({'name': f, 'value': v} for f, v in fmt_cumulative.items() if v > 0),
                key=lambda d: d['value'], reverse=True,
            )[:10]
            try:
                label = datetime.datetime.strptime(m, '%Y-%m').strftime('%b %Y')
            except Exception:
                label = m
            race_frames.append({'month': label, 'data': frame_data})

    # ── MITRE ATT&CK coverage ──────────────────────────────────────────
    attack_kpi = {'techniques': 0, 'rules_covered': 0, 'coverage_pct': 0, 'total_assocs': 0}
    attack_charts = {}
    try:
        from app.features.attack.attack_core import get_analytics_data as _atk_analytics
        atk = _atk_analytics()
        tc  = atk.get('tactic_coverage', [])
        tot = sum(x['total'] for x in tc)
        cov = sum(x['covered'] for x in tc)
        attack_kpi = {
            'techniques':   tot,
            'rules_covered': sum(x['rule_count'] for x in tc),
            'coverage_pct': round(cov / tot * 100, 1) if tot else 0,
            'total_assocs': sum(x['rule_count'] for x in tc),
        }
        top = atk.get('top_techniques', [])
        attack_charts = {
            'top_techniques': {
                'title': 'Top Techniques',
                'subtitle': 'by rule count',
                'categories': [x['id'] + ' — ' + x['name'][:28] for x in top[:15]],
                'series': [{'name': 'Rules', 'values': [x['count'] for x in top[:15]]}],
            },
            'tactic_coverage': {
                'title': 'Coverage % per Tactic',
                'categories': [x['label'] for x in tc],
                'series': [{'name': 'Coverage %', 'values': [x['pct'] for x in tc]}],
            },
            'tactic_rules': {
                'title': 'Rule Associations by Tactic',
                'categories': [x['label'] for x in tc if x['rule_count'] > 0],
                'series': [{'values': [x['rule_count'] for x in tc if x['rule_count'] > 0]}],
            },
            'covered_donut': {
                'title': 'Techniques Covered',
                'categories': ['Covered', 'Uncovered'],
                'series': [{'values': [cov, tot - cov]}],
            },
        }
    except Exception:
        pass

    def chart(title, cats, vals, subtitle=None):
        c = {'title': title, 'categories': cats, 'series': [{'name': title, 'values': vals}]}
        if subtitle: c['subtitle'] = subtitle
        return c

    return jsonify({
        'kpi': {
            'total_rules':     total_rules,
            'total_deleted':   total_deleted,
            'total_bundles':   total_bundles,
            'total_users':     total_users,
            'online_users':    online_users,
            'admin_users':     admin_users,
            'total_tags':      total_tags,
            'total_attacks':   total_attacks,
            'total_cves':      total_cves,
            'total_comments':  total_comments,
            'total_votes':     total_votes,
            'total_proposals': total_proposals,
            'total_activity':  total_activity,
        },
        'charts': {
            'rules_over_time':    {'title': 'Rules Added', 'subtitle': 'Last 12 months', 'categories': rule_cats,     'series': [{'name': 'Rules',    'values': rule_vals}]},
            'users_over_time':    {'title': 'New Users',   'subtitle': 'Last 12 months', 'categories': user_cats,     'series': [{'name': 'Users',    'values': user_vals}]},
            'bundles_over_time':  {'title': 'Bundles Created', 'subtitle': 'Last 12 months', 'categories': bundle_cats,   'series': [{'name': 'Bundles',  'values': bundle_vals}]},
            'activity_over_time': {'title': 'Platform Events', 'subtitle': 'Last 12 months', 'categories': activity_cats, 'series': [{'name': 'Events',   'values': activity_vals}]},
            'formats':    chart('Rules by Format',    fmt_cats,     fmt_vals),
            'top_tags':   chart('Top Tags',           tag_cats,     tag_vals,     'by rule count'),
            'top_contribs': chart('Top Contributors', contrib_cats, contrib_vals, 'by active rules'),
            'proposals':  {'title': 'Edit Proposals', 'categories': prop_cats, 'series': [{'name': 'Proposals', 'values': prop_vals}]},
            'rule_health':  {'title': 'Rule Health',  'categories': ['Active', 'Deleted'], 'series': [{'name': 'Rules', 'values': [total_rules, total_deleted]}]},
            'user_roles':   {'title': 'User Roles',   'categories': ['Regular', 'Admins'],  'series': [{'name': 'Users', 'values': [total_users - admin_users, admin_users]}]},
            'heatmap': {'title': 'Activity Heatmap', 'subtitle': 'Last 90 days — hour × day', 'categories': heatmap_cats, 'series': heatmap_series},
            'format_race': {
                'title': 'Format Popularity Race', 'subtitle': 'Cumulative rules by format, over time',
                'frames': race_frames,
            },
            'attack_top_techniques': attack_charts.get('top_techniques', {}),
            'attack_tactic_coverage': attack_charts.get('tactic_coverage', {}),
            'attack_tactic_rules': attack_charts.get('tactic_rules', {}),
            'attack_covered_donut': attack_charts.get('covered_donut', {}),
        },
        'attack_kpi': attack_kpi,
    })