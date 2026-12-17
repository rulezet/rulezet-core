import base64
import io
import json
import zipfile
import os
import shutil
import tempfile
from threading import Thread
from flask import  request, send_file, current_app, abort
from math import ceil
from urllib.parse import urlparse
from datetime import datetime,  timezone

from app.features.misp.rule.misp_object import content_convert_to_misp_object, get_rule_misp_event, get_rule_misp_event, get_rule_misp_object
from .rule_form import AddNewRuleForm, CreateFormatRuleForm, EditRuleForm
from app.core.utils.utils import  DB_ID_MAX, as_db_id, bump_version, form_to_dict, generate_side_by_side_diff_html, json_object, safe_referrer, internal_error

from app.features.account.account_core import add_favorite, remove_favorite, is_rule_favorited_by_user
from app.features.misp.misp_core import  convert_misp_to_stix
from app.features.rule_tester import sample_test_core as SampleTests
from app.features.rule.resources import resources_core as RuleResources
from app.features.rule.rule_metadata_core import display_metadata
from app.features.rule.rule_format.main_format import  parse_rule_by_format, process_and_import_fixed_rule, verify_syntax_rule_by_format, import_bad_rule_with_dependency
from app.features.rule.rule_format.utils_format.utils_import_update import clone_or_access_repo, fill_all_void_field, generic_repo_metadata, get_github_branches, get_github_host, get_github_rate_limit_status, get_github_repo_live_info, get_licst_license, git_pull_repo, github_repo_metadata, valider_repo_github

from app import db, cache, memory_cache
from app.core.utils.cache_versions import rule_key, rules_key
from app.core.utils.page_cache import anonymous_page, cached_value, seconds
from . import rule_core as RuleModel
from ..bundle import bundle_core as BundleModel
from .rule_from_github.import_rule import session_class as SessionModel
from app.core.utils.activity_log import log_activity
from app.features.ui.ui_core import current_ui, render_ui
from .rule_from_github.update_rule import update_class as UpdateModel
from .utils.similar_rules import similarity_class as SimilarityModel
from ..account import account_core as AccountModel
from .exporters.velociraptor_exporter import generate_velociraptor_artifact, SUPPORTED_FORMATS as VELOCIRAPTOR_SUPPORTED_FORMATS
from .exporters.sigma_convert_exporter import convert_sigma_rule, SIGMA_CONVERT_TARGETS


################################################################################################### 
# Rules_core

from .rules_core import bad_rule_core as BadRuleModel
from .rules_core import rule_generator_core as RuleGeneratorModel

################################################################################################### 

from app.features.rule.rule_portable import rule_to_portable, normalize_rule_json, preview_rule, create_rule_from_portable
from flask import Blueprint, Response, jsonify, redirect, request, render_template, flash, url_for, stream_with_context
from flask_login import current_user, login_required

rule_blueprint = Blueprint(
    'rule',
    __name__,
    template_folder='templates',    
    static_folder='static'
)

#####################
#   Rule List       #
#####################

def _ai_generate_available() -> bool:
    """Gate for the "Generate with AI (Beta)" tab — off when the rule_generator
    agent is disabled instance-wide. YARA-only for now: the prompt/skeleton
    (rule_generator_agent.py) has only been designed and tested against YARA."""
    from app.core.db_class.ai import AIAgentConfig

    cfg = AIAgentConfig.query.filter_by(agent_key='rule_generator').first()
    return cfg.enabled if cfg else True


def can_draft_with_ai() -> bool:
    """May the current user use the AI rule generator? Logged in, admin or
    holder of the 'ai.use' permission (same check as /ai_generate_rule), and
    the generator enabled instance-wide. Gates every "Draft with AI" button."""
    return (current_user.is_authenticated
            and (current_user.is_admin() or current_user.has_permission('ai.use'))
            and _ai_generate_available())


def _is_github_manager() -> bool:
    """Admin, or holder of the 'github.manage' permission (GitHub Manager
    role) — full control over GitHub import/update/sync/proposals and every
    bad rule regardless of who owns it."""
    return current_user.is_admin() or current_user.has_permission('github.manage')


def _can_manage_update_session(updater) -> bool:
    """GitHub Manager, or the user who started a 'by_rule' update-check
    session — check_updates_by_rule() already restricts a non-manager's
    session to rules they own, so acting on that same session (bulk
    accept/reject) is safe without the role too."""
    if _is_github_manager():
        return True
    return updater.mode == 'by_rule' and str(updater.user_id) == str(current_user.id)


def _hidden_repo(url) -> bool:
    """A private git source (the host does not show it, or an admin said so) asked by someone who is neither
    admin nor git manager: answer as if it did not exist."""
    from sqlalchemy import func
    from app.core.db_class.git import GithubRepo
    url = (url or '').strip().rstrip('/')
    url = url[:-4] if url.endswith('.git') else url
    if not url or (current_user.is_authenticated and _is_github_manager()):
        return False
    return db.session.query(GithubRepo.id).filter(func.lower(GithubRepo.url) == url.lower(), GithubRepo.is_private.is_(True)).first() is not None


def _rule_card(rule):
    """Link preview of a rule page (app/core/utils/share_card.py)."""
    from app.core.utils.share_card import share_card
    return share_card(f"{rule.title} ({(rule.format or '').upper()} rule)",
                      rule.description or f"{(rule.format or '').upper()} detection rule on Rulezet.",
                      path=f"/rule/detail_rule/{rule.id}", author=rule.author)


@rule_blueprint.route("/create_rule", methods=['GET', 'POST'])
@login_required
def rule() -> render_template:
    """Create a new rule"""
    # init form

    form = AddNewRuleForm()
    licenses = get_licst_license()
    form.license.choices = [(lic, lic) for lic in licenses]
    ai_generate_available = _ai_generate_available() and (
        current_user.is_admin() or current_user.has_permission('ai.use')
    )
    from app.features.rule.rule_format.deep_validate import is_deep_validation_configured
    deep_validation_available = is_deep_validation_configured()

    # form send to treatment

    if form.validate_on_submit():
        form_dict = form_to_dict(form)
        form_dict.update(_posted_hand_states())
        rule_dict = fill_all_void_field(form_dict)

        # try to compile or verify the syntax of the rule (in the format choose)
        valide , error = verify_syntax_rule_by_format(rule_dict)

        if valide == False:
                return render_ui("rule/rule.html", error=error, form=form, ai_generate_available=ai_generate_available,
                                       deep_validation_available=deep_validation_available)

        v_data = request.form.get('vulnerabilities')
        form_dict['vulnerabilities'] = v_data

        t_data = request.form.get('tags')
        try:
            rule_dict['tags'] = json.loads(t_data) if t_data else []
        except json.JSONDecodeError:
            rule_dict['tags'] = []

        new_rule, message = RuleModel.add_rule_core(rule_dict, current_user)
        if new_rule:
            profil_game_user = AccountModel.get_or_create_gamification_profile(current_user.id)
            if profil_game_user:
                AccountModel.update_rules_owned_gamification(profil_game_user.id, current_user.id)

            a_data = request.form.get('attacks')
            if a_data:
                try:
                    from app.features.attack.attack_core import add_technique_to_rule as _add_atk
                    for atk in json.loads(a_data):
                        tid = atk.get('technique_id') or atk.get('id')
                        if tid:
                            _add_atk(new_rule.id, tid, current_user.id, source='manual')
                except Exception:
                    pass

            r_data = request.form.get('related_rules')
            if r_data:
                try:
                    from app.features.rule_relation.rule_relation_core import add_relation as _add_rel
                    for entry in json.loads(r_data):
                        target_id = entry.get('id')
                        if target_id:
                            _add_rel(new_rule.id, target_id, entry.get('relation_type') or 'references',
                                      user_id=current_user.id, source='manual')
                except Exception:
                    pass

            flash('Rule added !', 'success')
            return redirect(url_for('rule.detail_rule', rule_id=new_rule.id))
        elif isinstance(message, str) and message.startswith("TRASH_CONFLICT:"):
            # Rule exists in the trash — offer to restore it
            parts   = message.split(":", 3)
            t_uuid  = parts[1] if len(parts) > 1 else ''
            t_id    = parts[2] if len(parts) > 2 else ''
            t_title = parts[3] if len(parts) > 3 else 'deleted rule'
            flash(f'TRASH_CONFLICT:{t_uuid}:{t_id}:{t_title}', 'warning')
            return render_ui("rule/rule.html", form=form, ai_generate_available=ai_generate_available,
                                   deep_validation_available=deep_validation_available)
        elif isinstance(message, str) and (message.startswith("DUPLICATE:") or message.startswith("UUID_DUPLICATE:")):
            # An active rule with this exact content (or the same uuid) already
            # exists — go straight to it instead of leaving the user with a
            # dead-end error.
            is_uuid_dup = message.startswith("UUID_DUPLICATE:")
            parts    = message.split(":", 3)
            dup_id   = parts[2] if len(parts) > 2 else ''
            dup_title = parts[3] if len(parts) > 3 else 'this rule'
            reason = 'this UUID' if is_uuid_dup else 'this exact content'
            if dup_id.isdigit():
                flash(f'A rule with {reason} already exists: "{dup_title}".', 'info')
                return redirect(url_for('rule.detail_rule', rule_id=int(dup_id)))
            flash(f'A rule with {reason} already exists: "{dup_title}".', 'danger')
            return render_ui("rule/rule.html", form=form, ai_generate_available=ai_generate_available,
                                   deep_validation_available=deep_validation_available)
        else:
            flash(message, 'danger')
            return render_ui("rule/rule.html", form=form, ai_generate_available=ai_generate_available,
                                   deep_validation_available=deep_validation_available)
    return render_ui("rule/rule.html", form=form, ai_generate_available=ai_generate_available,
                                   deep_validation_available=deep_validation_available)


def _tag_suggest_input():
    data = request.get_json(silent=True) or {}
    exclude = []
    for v in data.get('exclude_ids') or []:
        try:
            exclude.append(int(v))
        except (TypeError, ValueError):
            pass
    return {
        'title': str(data.get('title') or '')[:500],
        'description': str(data.get('description') or '')[:5000],
        'content': str(data.get('content') or '')[:100000],
        'format': str(data.get('format') or '')[:50],
    }, exclude, as_db_id(data.get('rule_id'))


@rule_blueprint.route("/suggest_tags", methods=['POST'])
@login_required
def suggest_tags():
    """Instant tag candidates for the rule being edited (trie over the
    taxonomy / galaxy families of setting ai.tag_suggest, no AI).
    Admins, AI Operators and AI Managers (tag_suggest_core.can_use)."""
    from app.features.ai import tag_suggest_core as TagSuggest
    if not TagSuggest.can_use(current_user):
        return jsonify({"ok": False, "error": "Tag suggestions aren't available."}), 403
    text, exclude, _ = _tag_suggest_input()
    if not (text['title'] or text['content']):
        return jsonify({"ok": False, "error": "Write a title or the rule content first."}), 400
    return jsonify({"ok": True, "candidates": TagSuggest.candidates(exclude_ids=exclude, **text),
                    "ai_available": TagSuggest.ai_available(current_user)})


@rule_blueprint.route("/ai_suggest_tags", methods=['POST'])
@login_required
def ai_suggest_tags():
    """The AI keeps the relevant tags among the trie's candidates and says
    why. Never applies anything — the user clicks the ones they want."""
    from app.features.ai import tag_suggest_core as TagSuggest
    if not TagSuggest.can_use(current_user):
        return jsonify({"ok": False, "error": "Tag suggestions aren't available."}), 403
    text, exclude, rule_id = _tag_suggest_input()
    if rule_id and not RuleModel.get_rule(rule_id):
        rule_id = None
    body, status = TagSuggest.ai_pick(current_user, text, exclude, 'rule', rule_id)
    return jsonify(body), status


@rule_blueprint.route("/ai_generate_rule", methods=['POST'])
@login_required
def ai_generate_rule():
    """Runs the Rule Generator agent (Beta, YARA only) against a plain-language
    description, staging a draft — never applying it. The human still has to
    review it and submit through the normal "Add a Detection Rule" form,
    exactly like a manually-typed rule.

    Streams the shared "thinking steps" protocol (AI_00_FOUNDATION.md §10),
    one {"type": "step", ...} line per stage, then a final {"type": "result",
    ...} line — same shape as the Rule Fixer's streaming route."""
    if not (current_user.is_admin() or current_user.has_permission('ai.use')):
        return jsonify({"ok": False, "error": "Forbidden."}), 403
    if not _ai_generate_available():
        return jsonify({"ok": False, "error": "AI rule generation isn't available."}), 400

    data = request.get_json(silent=True) or {}
    description = (data.get('description') or '').strip()
    sample = (data.get('sample') or '').strip() or None
    if not description:
        return jsonify({"ok": False, "error": "Please describe what you want to detect."}), 400

    user_id = current_user.id

    def generate():
        from app.core.db_class.user import User
        fresh_user = User.query.get(user_id)
        for event in RuleGeneratorModel.run_ai_generate_streaming(fresh_user, description, sample=sample):
            yield json.dumps(event) + "\n"

    # X-Accel-Buffering: no — behind nginx the step events must reach the
    # browser as they are produced, not all at once when the stream ends.
    return Response(stream_with_context(generate()), mimetype='application/x-ndjson',
                    headers={'X-Accel-Buffering': 'no', 'Cache-Control': 'no-cache'})


@rule_blueprint.route("/rules_list", methods=['GET'])
def rules_list() -> render_template:   
    """Redirect to rules list"""     

    # filter by search in the url
    url_filters = request.args.to_dict()


    return render_ui("rule/rules_list.html", url_filters=url_filters)


@rule_blueprint.route("/formats", methods=['GET'])
def rule_formats() -> render_template:
    """Public page describing every rule format, with a link to its official site."""
    import os
    graph_available = os.path.exists(os.path.join(current_app.static_folder, 'pivograph', 'index.html'))
    from app.features.ui.ui_core import render_ui
    return render_ui("rule/formats.html", formats=RuleModel.get_formats_overview(),
                     graph_available=graph_available)


@rule_blueprint.route("/formats/graph.json", methods=['GET'])
def rule_formats_graph():
    """Pivograph document for the graph view of /rule/formats (see format_graph.py)."""
    from app.features.rule.rule_format.format_graph import build_formats_graph
    return jsonify(build_formats_graph(RuleModel.get_formats_overview(), request.host_url))


@rule_blueprint.route("/feed/suricata.rules", methods=['GET'])
@cache.cached(timeout=60 * 60)
def suricata_feed():
    """
    Plain-text feed of every active Suricata rule — the URL to hand
    suricata-update as a custom source (`url:` in its sources index),
    since /rule/rules_list is an HTML page it can't consume. No auth,
    public, same as any other rule source suricata-update polls —
    meaning it can be hit often and unattended, so cached for an hour
    (suricata-update itself is typically run at most a few times a day;
    an hour of staleness is nothing next to that, and it saves
    re-querying/re-concatenating every active Suricata rule on every poll).
    """
    return RuleModel.get_suricata_feed_text()


# without search
@rule_blueprint.route("/get_rules_page", methods=['GET'])
def get_rules_page() -> jsonify:
    """Get all the rules on a page"""
    page = request.args.get('page', 1, type=int)
    rules = RuleModel.get_rules_page(page)
    total_rules = RuleModel.get_total_rules_count()  

    if rules:
        rules_list = list()
        for rule in rules:
            u = rule.to_json()
            rules_list.append(u)

        return {"rule": rules_list, "total_pages": rules.pages, "total_rules": total_rules}
    
    return {"message": "No Rule"}


# @rule_blueprint.route("/get_similar_rule", methods=["GET"])
# def get_similar_rules() -> jsonify:
#     """
#     Return similar rules with similarity index
#     """

#     rule_id = request.args.get("rule_id", type=int)

#     if not rule_id:
#         return jsonify({
#             "message": "Missing rule_id",
#             "similar_rules": []
#         }), 400

#     similar_rules = RuleModel.get_similar_rule(rule_id)

#     if not similar_rules:
#         return jsonify({
#             "message": "No similar rules found",
#             "similar_rules": []
#         }), 200

#     return jsonify({
#         "message": "Success",
#         "similar_rules": similar_rules
#     }), 200


@rule_blueprint.route("/get_rules_page_filter_with_id", methods=['GET'])
def get_rules_page_with_user_id() -> jsonify:
    """Get all the rules on a page"""
    page = request.args.get('page', 1, type=int)
    user_id = request.args.get('userId', 1, type=int)

    sort_by = request.args.get("sort_by", "newest")
    search = request.args.get("search", None)
    rule_type = request.args.get("rule_type", None)
    

    rules = RuleModel.get_rules_of_user_with_id_page(user_id, page, search, sort_by, rule_type)

    if rules and rules.items:  
        rules_list = [rule.to_json() for rule in rules.items]

        return {
            "success": True,
            "rule": rules_list,
            "total_pages": rules.pages,
            "total_rules": rules.total
        }, 200

    return {"message": "No Rule"}, 200

# get page with filter
@rule_blueprint.route("/get_rules_page_filter", methods=['GET'])
@memory_cache.cached(timeout=60, query_string=True, unless=lambda: current_user.is_authenticated)
def get_rules_page_filter() -> jsonify:
    """Get all the rules with filter"""
    page = int(request.args.get("page", 1))
    per_page = 10
    
    search = request.args.get("search", None)
    search_field = request.args.get("search_field", "all") # 'all', 'title', 'content'
    exact_match = request.args.get("exact_match", False)
    if exact_match == "true":
        exact_match = True
    
    sort_by = request.args.get("sort_by", "newest")
    rule_type = request.args.get("rule_type", None)
    source = request.args.get("sources", None)
    user_id = request.args.get("user_id", None)
    license = request.args.get("licenses", None)

    vuln_raw = request.args.get("vulnerabilities", type=str)
    vuln_list = [v.strip() for v in vuln_raw.split(',') if v.strip()] if vuln_raw else []

    tag_raw = request.args.get("tags", type=str)
    tag_list = [t.strip() for t in tag_raw.split(',') if t.strip()] if tag_raw else []

    authors_raw = request.args.get("authors", type=str)
    authors_list = [v.strip() for v in authors_raw.split(',') if v.strip()] if authors_raw else None
    single_author = request.args.get("author", None)
    author_filter = authors_list or ([single_author] if single_author else None)

    editors_raw = request.args.get("editors", type=str)
    editor_names = [v.strip() for v in editors_raw.split(',') if v.strip()] if editors_raw else None

    query = RuleModel.filter_rules(
        search=search,
        search_field=search_field,
        author=author_filter,
        sort_by=sort_by,
        rule_type=rule_type,
        vulnerabilities=vuln_list,
        source=source,
        user_id=user_id,
        license=license,
        tags=tag_list,
        exact_match=exact_match,
        editor_names=editor_names,
    )
    
    total_rules = query.count()
    rules = query.offset((page - 1) * per_page).limit(per_page).all()

    # Batch-fetch submitters and (for a logged-in viewer) favorite status for
    # this page's rules — one query each instead of Rule.to_json() issuing
    # one per rule. See its docstring.
    from app.core.db_class.rule import RuleFavoriteUser
    from app.core.db_class.user import User
    user_ids = {r.user_id for r in rules if r.user_id}
    submitters_by_id = {u.id: u for u in User.query.filter(User.id.in_(user_ids)).all()} if user_ids else {}

    favorited_ids = set()
    if current_user.is_authenticated and rules:
        favorited_ids = {
            f.rule_id for f in RuleFavoriteUser.query.filter(
                RuleFavoriteUser.user_id == current_user.id,
                RuleFavoriteUser.rule_id.in_([r.id for r in rules]),
            ).all()
        }

    return jsonify({
        "rule": [
            r.to_json(submitter=submitters_by_id.get(r.user_id), is_favorited=r.id in favorited_ids)
            for r in rules
        ],
        "total_rules": total_rules,
        "total_pages": ceil(total_rules / per_page)
    }), 200


#####################
#   Action on Rule  # 
#####################

@rule_blueprint.route("/delete_rule", methods=['POST'])
@login_required
def delete_rule() -> jsonify:
    """Delete a rule"""
    rule_id = as_db_id(json_object().get("id"))
    if not rule_id:
        return jsonify({"success": False, "message": "A valid rule id is required.", "toast_class": "danger"}), 400
    user_id = RuleModel.get_rule_user_id(rule_id)

    if current_user.id == user_id or current_user.is_admin():
        rule_obj = RuleModel.get_rule(rule_id)
        rule_title = rule_obj.title if rule_obj else str(rule_id)
        success = RuleModel.soft_delete_rule(rule_id, current_user.id)
        if not success:
            return jsonify({"success": False, "message": "Failed to delete the rule!",
                            "toast_class" : "danger"}), 400

        profil_game_user = AccountModel.get_or_create_gamification_profile(user_id)
        if profil_game_user:
            _ = AccountModel.update_rules_owned_gamification(profil_game_user.id, user_id)
        log_activity("rule.delete", f"Deleted rule '{rule_title}' (id={rule_id})",
                     extra={"rule_id": rule_id})
        return {"success": True, "message": "Rule moved to trash!" , "toast_class" : "success"}, 200
    
    return jsonify({"success": False, "message": "Access denied.", "toast_class": "danger"}), 403

@rule_blueprint.route("/get_current_user", methods=['GET'])
def get_current_user() -> jsonify:
    """Is the current user admin or not for vue js"""
    return jsonify({'user': current_user.is_admin()})

@rule_blueprint.route('/vote_rule', methods=['POST'])
@login_required
def vote_rule() -> jsonify:
    """Update the vote up or down"""
    data = json_object()
    rule_id   = as_db_id(data.get('id'))
    vote_type = data.get('vote_type')

    if vote_type not in ('up', 'down'):
        return jsonify({"message": "Invalid vote type"}), 400
    if not rule_id:
        return jsonify({"message": "Rule not found"}), 404

    result = RuleModel.process_vote(rule_id, current_user.id, vote_type)
    if result is None:
        return jsonify({"message": "Rule not found"}), 404

    vote_up, vote_down, like_delta, dislike_delta = result

    voter_gamif = AccountModel.get_or_create_gamification_profile(current_user.id)
    rule = RuleModel.get_rule(rule_id)
    if voter_gamif and rule:
        AccountModel.apply_vote_gamification(voter_gamif.id, rule.user_id, like_delta, dislike_delta)

    log_activity(f"rule.vote_{vote_type}", f"Voted {vote_type} on rule id={rule_id}",
                 target_type="rule", target_id=rule_id,
                 target_uuid=rule.uuid if rule else None)

    from app.core.db_class.rule import RuleVote as _RuleVote
    new_vote = _RuleVote.query.filter_by(rule_id=rule_id, user_id=current_user.id).first()
    user_vote = new_vote.vote_type if new_vote else None

    return jsonify({
        'vote_up': vote_up,
        'vote_down': vote_down,
        'user_vote': user_vote,
        'message': 'Vote updated successfully',
        'toast_class': 'success-subtle'
    }), 200


VOTERS_PREVIEW_CAP = 50

@rule_blueprint.route('/voters/<int:rule_id>', methods=['GET'])
def rule_voters(rule_id):
    """List the users who voted up/down on a rule (hover popover)."""
    vote_type = request.args.get('type', 'up')
    if vote_type not in ('up', 'down'):
        return jsonify({"message": "Invalid vote type"}), 400

    rule = RuleModel.get_rule(rule_id)
    if not rule:
        return jsonify({"message": "Rule not found"}), 404

    from app.core.db_class.rule import RuleVote as _RuleVote
    q = (_RuleVote.query.filter_by(rule_id=rule_id, vote_type=vote_type)
         .order_by(_RuleVote.created_at.desc()))
    total = q.count()
    users = [{
        'id':       v.user.id,
        'username': v.user.get_username(),
        'avatar':   v.user.get_avatar_url(),
    } for v in q.limit(VOTERS_PREVIEW_CAP).all() if v.user]

    return jsonify({'users': users, 'total': total}), 200



def _hand_states(rule):
    """Platforms / malware as the edit form starts from them (macros/classification_fields.html)."""
    from app.features.rule.rule_metadata_core import hand_state
    return {f: json.dumps(hand_state(rule, f)) for f in ('platforms', 'malware')}


def _posted_hand_states():
    """<field>_state posted by the classification pickers (rule_metadata_core.apply_hand_fields)."""
    return {f'{f}_state': request.form.get(f'{f}_state') for f in ('platforms', 'malware') if request.form.get(f'{f}_state')}


@rule_blueprint.route("/edit_rule/<int:rule_id>", methods=['GET' , 'POST'])
@login_required
def edit_rule(rule_id) -> render_template:
    """Edit a rule"""
    rule = RuleModel.get_rule(rule_id)
    if not rule:   # missing or in the trash
        return render_template("404.html"), 404
    user_id = rule.user_id

    is_owner_or_admin = current_user.id == user_id or current_user.is_admin()
    # A non-owner holding rule.tag_any may still reach this page, but only to
    # touch tags/CVEs/ATT&CK — every other field is rendered disabled and,
    # more importantly, this branch below never reads title/format/license/
    # description/source/version/to_string from the request at all, so a
    # crafted POST bypassing the disabled fields client-side still can't
    # touch anything outside that scope.
    restricted_edit = not is_owner_or_admin and current_user.has_permission('rule.tag_any')

    if restricted_edit:
        if request.method == 'POST':
            old_snapshot = RuleModel.rule_metadata_snapshot(rule)

            RuleModel.apply_restricted_metadata_edit(
                rule_id, current_user.id,
                request.form.get('tags'),
                request.form.get('vulnerabilities'),
                request.form.get('related_rules'),
            )
            RuleModel.add_contributor(current_user.id, rule_id)

            new_snapshot = RuleModel.rule_metadata_snapshot(rule)
            if new_snapshot != old_snapshot:
                log_activity("rule.quick_meta", f"Updated tags/vulnerabilities on rule '{rule.title}' (id={rule_id})",
                             target_type="rule", target_id=rule_id, target_uuid=rule.uuid)
                RuleModel.create_rule_history({
                    "id": rule_id,
                    "title": rule.title,
                    "success": True,
                    "manual_submit": False,
                    "message": "Tags/vulnerabilities updated",
                    "new_content": rule.to_string,
                    "old_content": rule.to_string,
                    "old_snapshot": old_snapshot,
                    "new_snapshot": new_snapshot,
                    "change_type": "metadata",
                })

            flash("Tags and vulnerabilities updated!", "success")
            return redirect(url_for('rule.detail_rule', rule_id=rule.id))

        form = EditRuleForm()
        licenses = get_licst_license()
        form.license.choices = [(lic, lic) for lic in licenses]
        form.format.data = rule.format
        form.source.data = rule.source
        form.title.data = rule.title
        form.description.data = rule.description
        form.license.data = rule.license
        form.cve_id.data = rule.cve_id
        form.version.data = rule.version
        form.to_string.data = rule.to_string
        form.original_uuid.data = rule.original_uuid
        form.references.data = "\n".join(rule.manual_references or [])
        from app.features.rule.rule_format.deep_validate import is_deep_validation_configured
        return render_template("rule/edit_rule.html", form=form, rule=rule, hand_states=_hand_states(rule), restricted_edit=True,
                               deep_validation_available=is_deep_validation_configured())

    if is_owner_or_admin:
        form = EditRuleForm(rule_id=rule.id)
        licenses = get_licst_license()
        # Rules imported from GitHub (see rule_from_github/proposal_core.py)
        # can carry a free-text license that isn't in licenses.txt — without
        # it in the choices, WTForms rejects the whole submission with "Not
        # a valid choice" even when the user never touched the license.
        if rule.license and rule.license not in licenses:
            licenses = licenses + [rule.license]
        form.license.choices = [(lic, lic) for lic in licenses]

        if form.validate_on_submit():
            
            form_dict = form_to_dict(form)
            form_dict.update(_posted_hand_states())

            form_dict['to_string'] = form_dict['to_string'].replace('\r\n', '\n').replace('\r', '\n')
            # EditRuleForm has no author field — preserve the rule's existing
            # author instead of letting fill_all_void_field default it to
            # whoever is currently editing.
            form_dict['author'] = rule.author
            rule_dict = fill_all_void_field(form_dict)
           
            
            valide , error = verify_syntax_rule_by_format(rule_dict, rule=rule)
            if not valide:
                form.to_string.errors.append(f"Syntax Error: {error}")
                from app.features.rule.rule_format.deep_validate import is_deep_validation_configured
                return render_template("rule/edit_rule.html",error=error, form=form, rule=rule,
                                       hand_states={**_hand_states(rule), **{k[:-6]: v for k, v in _posted_hand_states().items()}},
                                       deep_validation_available=is_deep_validation_configured())
            
            

            
            v_data = request.form.get('vulnerabilities')
            form_dict['vulnerabilities'] = v_data

            t_data = request.form.get('tags')
            try:
                rule_dict['tags'] = json.loads(t_data) if t_data else []
            except json.JSONDecodeError:
                rule_dict['tags'] = []

            rule_dict['related_rules'] = request.form.get('related_rules')

            current_rule = RuleModel.save_rule_edit(rule, rule_dict, current_user.id)

            # tested with the editor's Test button right before saving: that result is this version's
            try:
                SampleTests.record_saved_rule(current_rule, current_user)
            except Exception:
                db.session.rollback()

            flash("Rule modified with success!", "success")

            return redirect(url_for('rule.detail_rule', rule_id=current_rule.id))

        if request.method == 'POST':
            # A real submission failed validation — surface it (silently
            # re-rendering left the user with no idea their edit wasn't
            # saved). form.*.data already holds what they submitted, so
            # leave it alone instead of overwriting it with the old rule
            # values — otherwise the failure also wipes their edit.
            error_summary = "; ".join(
                f"{getattr(form, field).label.text}: {', '.join(errs)}"
                for field, errs in form.errors.items()
            )
            flash(f"Could not save changes — {error_summary}", "danger")
        else:
            # Plain GET (initial page load) — validate_on_submit() is False
            # here too (nothing was submitted), but for an unrelated reason:
            # Flask-WTF only binds request.form into the form on POST, so
            # every field needs to be populated by hand from the rule.
            form.format.data = rule.format
            form.source.data = rule.source
            form.title.data = rule.title
            form.description.data = rule.description
            form.license.data = rule.license
            form.cve_id.data = rule.cve_id
            form.version.data = rule.version
            form.to_string.data = rule.to_string
            form.original_uuid.data = rule.original_uuid
            form.references.data = "\n".join(rule.manual_references or [])

        from app.features.rule.rule_format.deep_validate import is_deep_validation_configured
        return render_template("rule/edit_rule.html", form=form, rule=rule, hand_states=_hand_states(rule),
                               deep_validation_available=is_deep_validation_configured())
    else:
        return render_template("access_denied.html"), 403
    

@rule_blueprint.route("/is_lock_for_update", methods=['GET'])
def is_lock_for_update()-> render_template:
    """If the rule has a history with manual submit as last update, return true to explain that the rule is locked for update"""
    rule_id = request.args.get('rule_id', type=int)
    if not rule_id:
        return jsonify({"message": "Missing rule_id", "is_locked": False}), 400
    is_locked = RuleModel.was_last_history_manuel(rule_id)
    return jsonify({"is_locked": is_locked}), 200

@rule_blueprint.route("/update_lock/<int:rule_id>", methods=['GET'])
@login_required
def update_lock(rule_id):
    """Update the lock status of the rule's last history entry (owner or admin)."""
    rule = RuleModel.get_rule(rule_id)
    if not rule:
        return jsonify({"message": "Rule not found", "toast_class": "danger"}), 404
    if current_user.id != rule.user_id and not current_user.is_admin():
        return jsonify({"message": "Access denied.", "toast_class": "danger"}), 403
    manuel_submit = request.args.get('manuel_submit', 'false').lower() == 'true'  # string → bool
    is_locked = RuleModel.manage_history_rule(rule_id, manuel_submit)
    return jsonify({"is_locked": is_locked, "message": "Rule lock status updated successfully", "toast_class": "success-subtle"})


#################
#   Rule info   #
#################

@rule_blueprint.route("/history/<int:rule_id>", methods=['GET'])
def rules_history(rule_id):
    return redirect(url_for('rule.detail_rule_history', rule_id=rule_id))

@rule_blueprint.route("/get_rules_page_history", methods=['GET'])
def get_rules_page_history()-> render_template:
    """Get the history of the rule"""
    page = request.args.get('page', type=int)
    rule_id = request.args.get('rule_id', type=int)
    rules = RuleModel.get_history_rule(page, rule_id)
    if rules:
        return {"success": True,
                "rule": [rule.to_json() for rule in rules],
                "total_pages": rules.pages
            }, 200
    return {"message": "No Rule"}, 404

#################
#   Rule owner  #
#################

@rule_blueprint.route("/get_rules_page_owner", methods=['GET'])
@login_required
def get_rules_page_owner() -> jsonify:
    """Get all the rule of the user"""
    page = request.args.get('page', 1, type=int)
    rules = RuleModel.get_rules_page_owner(page)    
    total_rules = RuleModel.get_total_rules_count_owner()  

    if rules:
        rules_list = list()
        for rule in rules:
            u = rule.to_json()
            rules_list.append(u)
        return {"owner_rules": rules_list, "owner_total_page": rules.pages, "total_rules": total_rules} , 200
    
    return {"message": "No Rule"}, 400

@rule_blueprint.route("/get_my_rules_page_filter", methods=['GET'])
@login_required
def get_rules_page_filter_owner() -> jsonify:
    """Get all the rules of the current user with filter"""
    page = int(request.args.get("page", 1))
    per_page = 10
    search = request.args.get("search", None)
    author = request.args.get("author", None)
    sort_by = request.args.get("sort_by", "newest")
    rule_type = request.args.get("rule_type", None) 
    sourceFilter = request.args.get("source", None) 
    
   



    query = RuleModel.filter_rules_owner( search=search, author=author, sort_by=sort_by, rule_type=rule_type , source=sourceFilter)
    total_rules = query.count()
    rules = query.offset((page - 1) * per_page).limit(per_page).all()

    #all_rules = query.all()

    return jsonify({
        "rule": [r.to_json() for r in rules],
        "total_rules": total_rules,
        "total_pages": ceil(total_rules / per_page),
       # "list": [r.to_json() for r in all_rules]
    }), 200

@rule_blueprint.route("/get_my_rules_page_filter_github", methods=['GET'])
@login_required
def get_my_rules_page_filter_github() -> jsonify:
    """Get all the rules of the current user with filter"""
    page = int(request.args.get("page", 1))
    per_page = 40
    search = request.args.get("search", None)
    author = request.args.get("author", None)
    sort_by = request.args.get("sort_by", "newest")
    rule_type = request.args.get("rule_type", None) 
    sourceFilter = request.args.get("source", None) 

    query = RuleModel.filter_rules_owner_github( search=search, author=author, sort_by=sort_by, rule_type=rule_type , source=sourceFilter)
    total_rules = query.count()
    rules = query.offset((page - 1) * per_page).limit(per_page).all()


    return jsonify({
        "rule": [r.to_json() for r in rules],
        "total_rules": total_rules,
        "total_pages": ceil(total_rules / per_page),
        # "list": [r.to_json() for r in all_rules]
    })

@rule_blueprint.route("/delete_rule_list", methods=['POST'])
@login_required
def delete_selected_rules() -> jsonify:
    """Delete all the selected rule"""
    raw_ids = json_object().get('ids')
    rule_ids = [as_db_id(i) for i in raw_ids] if isinstance(raw_ids, list) else []
    if not rule_ids or None in rule_ids:
        return jsonify({"success": False, "message": "No valid rules selected.", "toast_class": "danger"}), 400

    # Permission check — and note each owner now: once trashed, a rule no
    # longer resolves through the active-rule lookups below.
    owner_ids = set()
    for rule_id in rule_ids:
        user_id = RuleModel.get_rule_user_id(rule_id)
        if current_user.id != user_id and not current_user.is_admin():
            return jsonify({"success": False, "message": "Access denied.", "toast_class": "danger"}), 403
        if user_id:
            owner_ids.add(user_id)

    import uuid as _uuid
    batch_uuid = str(_uuid.uuid4())
    count = RuleModel.soft_delete_rule_list(rule_ids, current_user.id, batch_uuid=batch_uuid)

    for user_id in owner_ids:
        profil = AccountModel.get_or_create_gamification_profile(user_id)
        if profil:
            AccountModel.update_rules_owned_gamification(profil.id, user_id)

    log_activity("rule.bulk_delete", f"Moved {count} rule(s) to trash",
                 extra={"rule_ids": rule_ids, "batch_uuid": batch_uuid})
    return jsonify({"success": True,
                    "message": f"{count} rule(s) moved to trash!",
                    "toast_class": "success"}), 200


@rule_blueprint.route("/owner_rules", methods=['GET'])
@login_required
def owner_rules() -> render_template:
    """Redirect to the rules_owner"""
    return render_ui("rule/rules_owner.html")

###########################
#   Detail rule section   #
###########################

@rule_blueprint.route("/get_current_rule", methods=['GET'])
def get_current_rule() -> jsonify:
    """Get the current rule for detail"""
    rule_id = request.args.get('rule_id', 1, type=int)
    rule = RuleModel.get_rule(rule_id)
    if rule:
        # Score kept as is unless something it reads changed since (or never scored): then it is
        # recomputed here, so rules refresh themselves as people open them.
        from app.features.rule.rule_quality.quality_score_core import ensure_fresh_quality
        from app.features.rule.ai_writers import detect as detect_ai_writers
        ensure_fresh_quality(rule)
        data = rule.to_json()
        data["ai_writers"] = detect_ai_writers(rule)      # badge: which AI helped write it
        return {"rule": data}
    return {"message": "No Rule"}, 404

@rule_blueprint.route("/get_related_rules", methods=['GET'])
def get_related_rules() -> jsonify:
    """Check whether this rule has other rules sharing its source (or author), for
    the detail page's Related Rules widget — the widget itself fetches the actual
    paginated rule data via /rule/data_table?sources=... / ?authors=..."""
    rule_id = request.args.get('rule_id', type=int)
    if not rule_id:
        return {"message": "No rule id provided"}, 400
    rule = RuleModel.get_rule(rule_id)
    if not rule:
        return {"message": "No Rule"}, 404
    matched_field, matched_value, total_count = RuleModel.get_related_rules_meta(rule)
    return {
        "matched_field": matched_field,
        "matched_value": matched_value,
        "total_count": total_count,
    }, 200

@rule_blueprint.route("/detail_rule/<string:rule_uuid>", methods=['GET'])
def detail_rule_by_uuid(rule_uuid):
    """Get the detail of a rule by its UUID"""
    # remove invalide space
    rule_uuid = rule_uuid.replace(" ", "")

    rule = RuleModel.get_rule_by_uuid(rule_uuid)
    if not rule:
        return render_template("404.html")
    if rule.is_deleted:
        return render_template("rule/rule_in_trash.html", rule=rule)


    rule_misp_object = get_rule_misp_object(rule.id)

    if not rule_misp_object:
        rule_misp_object = None

    rule_misp_event = get_rule_misp_event(rule.id)
    if not rule_misp_event:
        rule_misp_event = None

    rule_velociraptor_artifact = None
    if (rule.format or '').lower() in VELOCIRAPTOR_SUPPORTED_FORMATS:
        try:
            rule_velociraptor_artifact = generate_velociraptor_artifact(rule, base_url=request.host_url)
        except Exception as e:
            # Format was already confirmed supported above, so any exception here
            # is a real generator bug, not an expected "unsupported format" case —
            # don't let it disappear silently.
            print(f"[rule] Velociraptor artifact generation failed for rule {rule.id}: {e}")
            rule_velociraptor_artifact = None

    rule_to_json = json.dumps(rule.to_json_detail(), indent=4)

    if not rule_to_json:
        rule_to_json = "No json format for this rule"
    active_tab = request.args.get('tab', 'detail')
    current_user_vote = None
    if current_user.is_authenticated:
        from app.core.db_class.rule import RuleVote as _RV
        _rv = _RV.query.filter_by(rule_id=rule.id, user_id=current_user.id).first()
        current_user_vote = _rv.vote_type if _rv else None
    if rule:
        rule_risk = RuleModel.get_rule_risk_flags(rule)
        from app.features.admin.rule_mirror.rule_mirror_core import get_mirror_github_urls
        from app.features.rule.malware_core import malware_badges
        from app.features.rule.rule_metadata_core import platform_badges
        return render_ui("rule/detail_rule/detail_rule.html", rule=rule, rule_content=rule.to_string,
                               card=_rule_card(rule),
                               rule_malware=malware_badges(rule.malware), rule_platforms=platform_badges(rule.platforms), **_v2_notes_context(rule),
                               rule_misp_object=rule_misp_object, rule_misp_event=rule_misp_event,
                               rule_velociraptor_artifact=rule_velociraptor_artifact,
                               rule_to_json=rule_to_json, active_tab=active_tab,
                               current_user_vote=current_user_vote, rule_risk=rule_risk,
                               mirror_github_urls=get_mirror_github_urls(rule),
                               sample_result=SampleTests.latest_result(rule) if SampleTests.can_use_tests(current_user) else None,
                               can_use_tests=SampleTests.can_use_tests(current_user),
                               rule_metadata=display_metadata(rule.extra_metadata),
                               **_nav_counts(rule.id))
    return render_template("404.html")

    # rule_misp = content_convert_to_misp_object(rule.id)
    # if not rule_misp:
    #     return 

    # rule_to_json = json.dumps(rule.to_json_detail(), indent=4)

    # if not rule_to_json:
    #     rule_to_json = "No json format for this rule"

    # current_user_vote = None
    # if current_user.is_authenticated:
    #     from app.core.db_class.db import RuleVote as _RV
    #     _rv = _RV.query.filter_by(rule_id=rule.id, user_id=current_user.id).first()
    #     current_user_vote = _rv.vote_type if _rv else None

    # if rule:
    #     return render_template("rule/detail_rule/detail_rule.html", rule=rule, rule_content=rule.to_string, rule_misp=rule_misp, rule_to_json=rule_to_json, current_user_vote=current_user_vote, **_nav_counts(rule.id))
    # return render_template("404.html")



def _rule_similarity_count(rule_id):
    from app.core.db_class.similarity import RuleSimilarity
    return RuleSimilarity.query.filter_by(rule_id=rule_id).count()


def _rule_history_count(rule_id):
    from app.core.db_class.rule import RuleUpdateHistory
    return RuleUpdateHistory.query.filter_by(rule_id=rule_id).count()


def _rule_proposal_count(rule_id, pending=False):
    from app.core.db_class.rule_proposal import RuleEditProposal
    q = RuleEditProposal.query.filter_by(rule_id=rule_id)
    return (q.filter_by(status='pending') if pending else q).count()


def _rule_scope_count(rule_id):
    from app.core.db_class.rule import RuleScope
    return RuleScope.query.filter_by(rule_id=rule_id).count()


def _rule_test_count(rule_id):
    from flask_login import current_user
    from app.features.rule_tester import rule_tester_core as TesterModel
    return TesterModel.count_visible_tests_for_rule(rule_id, current_user)


def _rule_ai_analysis_count(rule_id):
    from app.core.db_class.ai import AIGeneration
    q = AIGeneration.query.filter_by(agent_key='rule_analysis', rule_id=rule_id)
    if not (current_user.is_authenticated and (current_user.is_admin() or current_user.has_permission('ai.manage'))):
        q = q.filter_by(is_public=True)
    return q.count()


def _rule_linked_rules_count(rule_id):
    from app.features.rule_relation.rule_relation_core import count_relations_for_rule
    return count_relations_for_rule(rule_id)


def _rule_bundle_count(rule_id):
    from app.features.bundle import bundle_core as _BundleModel
    return len(_BundleModel.get_bundles_by_rule(rule_id))


def _public_nav_counts(rule_id):
    """Tab counts that are the same for every viewer (cached with the rule's other parts)."""
    return {
        'similarity_count':    _rule_similarity_count(rule_id),
        'history_count':       _rule_history_count(rule_id),
        'proposal_count':      _rule_proposal_count(rule_id),
        'proposal_pending_count': _rule_proposal_count(rule_id, pending=True),
        'scope_count':         _rule_scope_count(rule_id),
        'linked_rules_count':  _rule_linked_rules_count(rule_id),
        'resource_count':      RuleResources.count_resources(rule_id),
    }


def _nav_counts(rule_id, public=None):
    """All tab counts: the public ones (given, or computed) + those that depend on the viewer."""
    return {
        **(public if public is not None else _public_nav_counts(rule_id)),
        'bundle_count':        _rule_bundle_count(rule_id),           # private bundles: viewer
        'test_count':          _rule_test_count(rule_id),             # visible tests: viewer
        'ai_analysis_count':   _rule_ai_analysis_count(rule_id),      # private analyses: viewer
        # -1: the Samples tab is hidden (tests not enabled for this viewer, setting editor.test_access)
        'sample_tests_count':  SampleTests.rule_sample_count(rule_id) if SampleTests.can_use_tests(current_user) else -1,
    }


def _rule_detail_parts(rule):
    """Everything on the rule page that is the same for every viewer — computed once per rule version
    (cache_versions: any change to the rule or a row about it gives a new key), 10 min at most
    (risk flags also look at other rules, mirror links at the settings)."""
    def compute():
        misp_object = get_rule_misp_object(rule.id) or None
        misp_event = get_rule_misp_event(rule.id) or None
        velociraptor = None
        if (rule.format or '').lower() in VELOCIRAPTOR_SUPPORTED_FORMATS:
            try:
                velociraptor = generate_velociraptor_artifact(rule, base_url=request.host_url)
            except Exception as e:
                # Format was already confirmed supported above, so any exception here
                # is a real generator bug, not an expected "unsupported format" case —
                # don't let it disappear silently.
                print(f"[rule] Velociraptor artifact generation failed for rule {rule.id}: {e}")
        from app.features.admin.rule_mirror.rule_mirror_core import get_mirror_github_urls
        return {
            'rule_misp_object': misp_object, 'rule_misp_event': misp_event,
            'rule_velociraptor_artifact': velociraptor,
            'rule_risk': RuleModel.get_rule_risk_flags(rule),
            'mirror_github_urls': get_mirror_github_urls(rule),
            'rule_metadata': display_metadata(rule.extra_metadata),
            'counts': _public_nav_counts(rule.id),
        }
    return cached_value(rule_key('detail_parts', rule.id, request.host_url), compute, timeout=seconds('cache.rule_parts_seconds', 600))


@rule_blueprint.route("/detail_rule/<int:rule_id>", methods=['GET'])
def detail_rule(rule_id)-> render_template:
    """Get the detail of the current rule"""
    rule = RuleModel.get_rule(rule_id)
    if not rule:
        return render_template("404.html")
    if rule.is_deleted:
        return render_template("rule/rule_in_trash.html", rule=rule)
    # Anonymous visitors: the whole page from the cache (same for all of them, new key on any change)
    return anonymous_page(rule_key('page', rule.id, request.host_url, request.full_path, current_ui()),   # a copy per interface
                          lambda: _render_detail_rule(rule),
                          timeout=seconds('cache.rule_page_seconds', 1800))


def _v2_notes_context(rule):
    """What the v2 rule page needs for its Analysis & notes tab (nothing for the classic page)."""
    if current_ui() != 'v2':
        return {}
    from app.features.ai.ai_core import get_active_provider
    return {'can_manage_resources': RuleResources.can_manage(current_user, rule), 'ai_runs_locally': get_active_provider().is_local}


def _render_detail_rule(rule):
    parts = _rule_detail_parts(rule)
    rule_to_json = json.dumps(rule.to_json_detail(), indent=4)      # has the viewer's own "favorited"
    if not rule_to_json:
        rule_to_json = "No json format for this rule"
    active_tab = request.args.get('tab', 'detail')
    current_user_vote = None
    if current_user.is_authenticated:
        from app.core.db_class.rule import RuleVote as _RV
        _rv = _RV.query.filter_by(rule_id=rule.id, user_id=current_user.id).first()
        current_user_vote = _rv.vote_type if _rv else None
    from app.features.rule.malware_core import malware_badges
    from app.features.rule.rule_metadata_core import platform_badges
    return render_ui("rule/detail_rule/detail_rule.html", rule=rule, rule_content=rule.to_string,
                           card=_rule_card(rule), rule_malware=malware_badges(rule.malware),
                           rule_platforms=platform_badges(rule.platforms), **_v2_notes_context(rule),
                           rule_misp_object=parts['rule_misp_object'], rule_misp_event=parts['rule_misp_event'],
                           rule_velociraptor_artifact=parts['rule_velociraptor_artifact'],
                           rule_to_json=rule_to_json, active_tab=active_tab,
                           current_user_vote=current_user_vote, rule_risk=parts['rule_risk'],
                           mirror_github_urls=parts['mirror_github_urls'],
                           sample_result=SampleTests.latest_result(rule) if SampleTests.can_use_tests(current_user) else None,
                           can_use_tests=SampleTests.can_use_tests(current_user),
                           rule_metadata=parts['rule_metadata'],
                           **_nav_counts(rule.id, public=parts['counts']))
    if rule.is_deleted:
        return render_template("rule/rule_in_trash.html", rule=rule)
    
    rule_misp_object = get_rule_misp_object(rule_id)

    if not rule_misp_object:
        rule_misp_object = None

    rule_misp_event = get_rule_misp_event(rule_id)
    if not rule_misp_event:
        rule_misp_event = None

    rule_velociraptor_artifact = None
    if (rule.format or '').lower() in VELOCIRAPTOR_SUPPORTED_FORMATS:
        try:
            rule_velociraptor_artifact = generate_velociraptor_artifact(rule, base_url=request.host_url)
        except Exception as e:
            # Format was already confirmed supported above, so any exception here
            # is a real generator bug, not an expected "unsupported format" case —
            # don't let it disappear silently.
            print(f"[rule] Velociraptor artifact generation failed for rule {rule.id}: {e}")
            rule_velociraptor_artifact = None

    rule_to_json = json.dumps(rule.to_json_detail(), indent=4)

    if not rule_to_json:
        rule_to_json = "No json format for this rule"
    active_tab = request.args.get('tab', 'detail')
    current_user_vote = None
    if current_user.is_authenticated:
        from app.core.db_class.rule import RuleVote as _RV
        _rv = _RV.query.filter_by(rule_id=rule.id, user_id=current_user.id).first()
        current_user_vote = _rv.vote_type if _rv else None
    if rule:
        rule_risk = RuleModel.get_rule_risk_flags(rule)
        from app.features.admin.rule_mirror.rule_mirror_core import get_mirror_github_urls
        return render_template("rule/detail_rule/detail_rule.html", rule=rule, rule_content=rule.to_string,
                               card=_rule_card(rule),
                               rule_misp_object=rule_misp_object, rule_misp_event=rule_misp_event,
                               rule_velociraptor_artifact=rule_velociraptor_artifact,
                               rule_to_json=rule_to_json, active_tab=active_tab,
                               current_user_vote=current_user_vote, rule_risk=rule_risk,
                               mirror_github_urls=get_mirror_github_urls(rule),
                               sample_result=SampleTests.latest_result(rule) if SampleTests.can_use_tests(current_user) else None,
                               can_use_tests=SampleTests.can_use_tests(current_user),
                               rule_metadata=display_metadata(rule.extra_metadata),
                               **_nav_counts(rule.id))
    return render_template("404.html")


@rule_blueprint.route("/deep_validate_content", methods=['POST'])
@login_required
def deep_validate_content():
    """On-demand real-engine validation for Suricata rule content (issue #61
    suggestion #1) — see docs/design/suricata_language_server_integration.md.
    Never run automatically (a real Suricata engine run is ~0.5-5s per
    call); only from an explicit button click on the create/edit-rule
    forms. Suricata-only: a genuine Sagan rule is by definition something
    a real Suricata engine rejects, so deep-validating one against
    Suricata semantics is meaningless. Takes {content, format} in the
    JSON body — works for content that isn't a saved Rule yet (create
    form) as well as an in-progress edit that may differ from what's
    actually saved."""
    data    = request.get_json(silent=True) or {}
    content = data.get('content') or ''
    fmt     = (data.get('format') or '').lower()
    if fmt != 'suricata':
        return jsonify({"success": False, "message": "Deep validation is only available for Suricata rules."}), 400
    if not content.strip():
        return jsonify({"success": False, "message": "No content to validate."}), 400

    from app.features.rule.rule_format.deep_validate import deep_validate_suricata_rule
    result = deep_validate_suricata_rule(content)
    return jsonify({"success": True, **result})


@rule_blueprint.route("/detail_rule/<int:rule_id>/history", methods=['GET'])
def detail_rule_history(rule_id):
    """History sub-page for a rule."""
    rule = RuleModel.get_rule(rule_id)
    if not rule:
        return render_template("404.html")
    if rule.is_deleted:
        return render_template("rule/rule_in_trash.html", rule=rule)
    if current_ui() == 'v2':
        return _v2_rule_tab(rule, 'versions')
    return render_template("rule/detail_rule/detail_rule_history.html", rule=rule,
                           **_nav_counts(rule.id))


@rule_blueprint.route("/detail_rule/<int:rule_id>/propose_edit", methods=['GET'])
def detail_rule_propose_edit(rule_id):
    """Suggest an Edit sub-page for a rule."""
    rule = RuleModel.get_rule(rule_id)
    if not rule:
        return render_template("404.html")
    if rule.is_deleted:
        return render_template("rule/rule_in_trash.html", rule=rule)
    if current_ui() == 'v2':
        return _v2_rule_tab(rule, 'suggest')
    return render_template("rule/detail_rule/detail_rule_propose_edit.html", rule=rule,
                           **_nav_counts(rule.id))


@rule_blueprint.route("/detail_rule/<int:rule_id>/pull_request", methods=['GET'])
def detail_rule_pull_request(rule_id):
    """Edit Proposals sub-page for a rule."""
    rule = RuleModel.get_rule(rule_id)
    if not rule:
        return render_template("404.html")
    if rule.is_deleted:
        return render_template("rule/rule_in_trash.html", rule=rule)
    if current_ui() == 'v2':
        return _v2_rule_tab(rule, 'proposals')
    return render_template("rule/detail_rule/detail_rule_pull_request.html", rule=rule,
                           **_nav_counts(rule.id))


def _v2_rule_tab(rule, tab, part=None):
    """Rulezet v2: these sub-pages are tabs of the rule page — their old addresses open it there."""
    args = {k: v for k, v in request.args.items() if k not in ('tab', 'part', 'rule_id')}
    return redirect(url_for('rule.detail_rule', rule_id=rule.id, tab=tab, part=part, **args))


@rule_blueprint.route("/detail_rule/<int:rule_id>/scope", methods=['GET'])
def detail_rule_scope(rule_id):
    """Scope declarations sub-page for a rule."""
    rule = RuleModel.get_rule(rule_id)
    if not rule:
        return render_template("404.html")
    if rule.is_deleted:
        return render_template("rule/rule_in_trash.html", rule=rule)
    if current_ui() == 'v2':
        return _v2_rule_tab(rule, 'notes', 'scope')
    return render_template("rule/detail_rule/detail_rule_scope.html", rule=rule,
                           **_nav_counts(rule.id))


@rule_blueprint.route("/detail_rule/<int:rule_id>/linked_rules", methods=['GET'])
def detail_rule_linked_rules(rule_id):
    """Linked Rules sub-page for a rule — the curated/auto-detected
    RuleRelation system (app/features/rule_relation/), NOT the same-
    source/author 'Related Rules' panel that lives on the Overview tab."""
    rule = RuleModel.get_rule(rule_id)
    if not rule:
        return render_template("404.html")
    if rule.is_deleted:
        return render_template("rule/rule_in_trash.html", rule=rule)
    if current_ui() == 'v2':
        return _v2_rule_tab(rule, 'dependencies')
    return render_template("rule/detail_rule/detail_rule_linked_rules.html", rule=rule,
                           **_nav_counts(rule.id))


@rule_blueprint.route("/detail_rule/<int:rule_id>/samples", methods=['GET'])
def detail_rule_samples(rule_id):
    """Samples sub-page: the rule's tests on sample sets (YARA editor), per version — what was
    detected, missed, the false positives, and where each string hit."""
    rule = RuleModel.get_rule(rule_id)
    if not rule:
        return render_template("404.html")
    if rule.is_deleted:
        return render_template("rule/rule_in_trash.html", rule=rule)
    if not SampleTests.can_use_tests(current_user):
        return render_template("404.html"), 404
    if current_ui() == 'v2':
        return _v2_rule_tab(rule, 'samples')
    return render_template("rule/detail_rule/detail_rule_samples.html", rule=rule,
                           samples=SampleTests.rule_sample_details(rule, request.args.get('result', type=int)),
                           **_nav_counts(rule.id))


@rule_blueprint.route("/detail_rule/<int:rule_id>/samples_data", methods=['GET'])
def detail_rule_samples_data(rule_id):
    """The Samples page's data as JSON (v2 rule page): same content, same access as detail_rule_samples."""
    rule = RuleModel.get_rule(rule_id)
    if not rule or rule.is_deleted or not SampleTests.can_use_tests(current_user):
        return jsonify({"message": "Not found"}), 404
    return jsonify(SampleTests.rule_sample_details(rule, request.args.get('result', type=int)))


@rule_blueprint.route("/detail_rule/<int:rule_id>/resources", methods=['GET'])
def detail_rule_resources(rule_id):
    """Resources sub-page (issue #77): Markdown notes and external links attached to the rule by
    its owner or an admin."""
    rule = RuleModel.get_rule(rule_id)
    if not rule:
        return render_template("404.html")
    if rule.is_deleted:
        return render_template("rule/rule_in_trash.html", rule=rule)
    if current_ui() == 'v2':
        return _v2_rule_tab(rule, 'notes', 'resources')
    return render_template("rule/detail_rule/detail_rule_resources.html", rule=rule,
                           can_manage=RuleResources.can_manage(current_user, rule),
                           **_nav_counts(rule.id))


# biggest request body a resource can send: a 10 MB PDF in base64 (+ JSON) — anything larger is
# refused before Flask reads it into memory
_RESOURCE_MAX_BODY = 16 * 1024 * 1024


def _resource_body_too_large():
    length = request.content_length
    return length is not None and length > _RESOURCE_MAX_BODY


def _resource_rule(rule_id):
    rule = RuleModel.get_rule(rule_id)
    return rule if rule and not rule.is_deleted else None


@rule_blueprint.route("/<int:rule_id>/resources", methods=['GET'])
def list_rule_resources(rule_id):
    rule = _resource_rule(rule_id)
    if not rule:
        return jsonify({"success": False, "message": "Rule not found"}), 404
    return jsonify({"success": True,
                    "can_manage": RuleResources.can_manage(current_user, rule),
                    "config": RuleResources.public_config(),
                    "resources": [r.to_json() for r in RuleResources.list_resources(rule.id)]})


def _resource_file(rule_id, resource_id):
    rule = _resource_rule(rule_id)
    res = RuleResources.get_resource(rule_id, resource_id) if rule else None
    return res if res and res.kind == 'file' else None


@rule_blueprint.route("/<int:rule_id>/resources/<int:resource_id>/text", methods=['GET'])
def view_rule_resource_file(rule_id, resource_id):
    """A file's text, as JSON (shown in the page by the code viewer, never as HTML)."""
    res = _resource_file(rule_id, resource_id)
    if not res:
        return jsonify({"success": False, "message": "File not found"}), 404
    if res.data is not None:
        return jsonify({"success": False, "message": "Not a text file"}), 400
    return jsonify({"success": True, "filename": res.filename, "content": res.content or ''})


@rule_blueprint.route("/<int:rule_id>/resources/<int:resource_id>/pdf", methods=['GET'])
def view_rule_resource_pdf(rule_id, resource_id):
    """A PDF, inline, for the browser's own PDF viewer — sandboxed (no script, no form, no
    same-origin access), never sniffed as anything else."""
    res = _resource_file(rule_id, resource_id)
    if not res or res.data is None or not res.data.startswith(b'%PDF-'):
        return render_template("404.html"), 404
    from urllib.parse import quote
    ascii_name = ''.join(c if c.isalnum() or c in '._-' else '_' for c in res.filename) or 'file.pdf'
    return Response(res.data, mimetype='application/pdf', headers={
        'Content-Disposition': f"inline; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(res.filename)}",
        'X-Content-Type-Options': 'nosniff',
        'Content-Security-Policy': "sandbox; default-src 'none'; object-src 'self'; plugin-types application/pdf",
        'Cache-Control': 'private, no-store',
    })


@rule_blueprint.route("/<int:rule_id>/resources/<int:resource_id>/download", methods=['GET'])
def download_rule_resource_file(rule_id, resource_id):
    """The file, always as an attachment in plain text: never rendered or run by the browser."""
    res = _resource_file(rule_id, resource_id)
    if not res:
        return render_template("404.html"), 404
    from urllib.parse import quote
    ascii_name = ''.join(c if c.isalnum() or c in '._-' else '_' for c in res.filename) or 'file.txt'
    if res.data is not None:
        return Response(res.data, mimetype='application/pdf', headers={
            'Content-Disposition': f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(res.filename)}",
            'X-Content-Type-Options': 'nosniff',
            'Content-Security-Policy': "default-src 'none'; sandbox",
        })
    return Response((res.content or '').encode('utf-8'), mimetype='text/plain', headers={
        'Content-Type': 'text/plain; charset=utf-8',
        'Content-Disposition': f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(res.filename)}",
        'X-Content-Type-Options': 'nosniff',
        'Content-Security-Policy': "default-src 'none'; sandbox",
    })


@rule_blueprint.route("/<int:rule_id>/resources/<int:resource_id>/refresh_preview", methods=['POST'])
@login_required
def refresh_rule_resource_preview(rule_id, resource_id):
    rule = _resource_rule(rule_id)
    res = RuleResources.get_resource(rule_id, resource_id) if rule else None
    if not res or res.kind != 'link':
        return jsonify({"success": False, "message": "Link not found", "toast_class": "danger-subtle"}), 404
    if not RuleResources.can_manage(current_user, rule):
        return jsonify({"success": False, "message": "Access denied", "toast_class": "danger-subtle"}), 403
    RuleResources.refresh_preview(res)
    ok = bool(res.preview)
    return jsonify({"success": True, "resource": res.to_json(),
                    "message": "Preview updated." if ok else "This page could not be read (the link still works).",
                    "toast_class": "success-subtle" if ok else "warning-subtle"})


@rule_blueprint.route("/<int:rule_id>/resources", methods=['POST'])
@login_required
def create_rule_resource(rule_id):
    if _resource_body_too_large():
        return jsonify({"success": False, "message": "This file is too large.", "toast_class": "danger-subtle"}), 413
    rule = _resource_rule(rule_id)
    if not rule:
        return jsonify({"success": False, "message": "Rule not found", "toast_class": "danger-subtle"}), 404
    if not RuleResources.can_manage(current_user, rule):
        return jsonify({"success": False, "message": "Only the rule's owner or an admin can add resources.", "toast_class": "danger-subtle"}), 403
    res, error = RuleResources.create_resource(rule, current_user, request.get_json(silent=True) or {})
    if error:
        return jsonify({"success": False, "message": error, "toast_class": "danger-subtle"}), 400
    log_activity('rule.resource.create', f"Added {res.kind} '{res.title}' to rule '{rule.title}'",
                 target_type='rule', target_id=rule.id, target_uuid=rule.uuid,
                 extra={'resource_uuid': res.uuid, 'kind': res.kind, 'url': res.url})
    return jsonify({"success": True, "resource": res.to_json(), "message": "Resource added.", "toast_class": "success-subtle"}), 201


@rule_blueprint.route("/<int:rule_id>/resources/<int:resource_id>", methods=['PUT'])
@login_required
def update_rule_resource(rule_id, resource_id):
    if _resource_body_too_large():
        return jsonify({"success": False, "message": "This file is too large.", "toast_class": "danger-subtle"}), 413
    rule = _resource_rule(rule_id)
    res = RuleResources.get_resource(rule_id, resource_id) if rule else None
    if not res:
        return jsonify({"success": False, "message": "Resource not found", "toast_class": "danger-subtle"}), 404
    if not RuleResources.can_manage(current_user, rule):
        return jsonify({"success": False, "message": "Access denied", "toast_class": "danger-subtle"}), 403
    res, error = RuleResources.update_resource(res, request.get_json(silent=True) or {})
    if error:
        return jsonify({"success": False, "message": error, "toast_class": "danger-subtle"}), 400
    log_activity('rule.resource.update', f"Edited {res.kind} '{res.title}' on rule '{rule.title}'",
                 target_type='rule', target_id=rule.id, target_uuid=rule.uuid,
                 extra={'resource_uuid': res.uuid, 'kind': res.kind, 'url': res.url})
    return jsonify({"success": True, "resource": res.to_json(), "message": "Resource saved.", "toast_class": "success-subtle"})


@rule_blueprint.route("/<int:rule_id>/resources/<int:resource_id>", methods=['DELETE'])
@login_required
def delete_rule_resource(rule_id, resource_id):
    rule = _resource_rule(rule_id)
    res = RuleResources.get_resource(rule_id, resource_id) if rule else None
    if not res:
        return jsonify({"success": False, "message": "Resource not found", "toast_class": "danger-subtle"}), 404
    if not RuleResources.can_manage(current_user, rule):
        return jsonify({"success": False, "message": "Access denied", "toast_class": "danger-subtle"}), 403
    kind, title, res_uuid = res.kind, res.title, res.uuid
    RuleResources.delete_resource(res)
    log_activity('rule.resource.delete', f"Deleted {kind} '{title}' from rule '{rule.title}'",
                 target_type='rule', target_id=rule.id, target_uuid=rule.uuid,
                 extra={'resource_uuid': res_uuid, 'kind': kind})
    return jsonify({"success": True, "message": "Resource deleted.", "toast_class": "success-subtle"})


@rule_blueprint.route("/detail_rule/<int:rule_id>/bundles", methods=['GET'])
def detail_rule_bundles(rule_id):
    """Bundles sub-page for a rule — every bundle (the viewer can see) that
    ships this rule, and where it sits in each bundle's structure."""
    rule = RuleModel.get_rule(rule_id)
    if not rule:
        return render_template("404.html")
    if rule.is_deleted:
        return render_template("rule/rule_in_trash.html", rule=rule)
    if current_ui() == 'v2':
        return _v2_rule_tab(rule, 'bundles')
    return render_template("rule/detail_rule/detail_rule_bundles.html", rule=rule,
                           **_nav_counts(rule.id))


@rule_blueprint.route("/detail_rule/<int:rule_id>/similarity", methods=['GET'])
def detail_rule_similarity(rule_id):
    """Similarity sub-page for a rule."""
    rule = RuleModel.get_rule(rule_id)
    if not rule:
        return render_template("404.html")
    if rule.is_deleted:
        return render_template("rule/rule_in_trash.html", rule=rule)
    if current_ui() == 'v2':
        return _v2_rule_tab(rule, 'similar')
    return render_template("rule/detail_rule/detail_rule_similarity.html", rule=rule,
                           **_nav_counts(rule.id))


@rule_blueprint.route("/detail_rule/<int:rule_id>/ai_analysis", methods=['GET'])
def detail_rule_ai_analysis(rule_id):
    """AI Analysis sub-page for a rule — see AI_02_RULE_ANALYSIS.md."""
    rule = RuleModel.get_rule(rule_id)
    if not rule:
        return render_template("404.html"), 404
    if rule.is_deleted:
        return render_template("rule/rule_in_trash.html", rule=rule)
    if current_ui() == 'v2':
        return _v2_rule_tab(rule, 'notes', 'ai')
    from app.features.ai.ai_core import get_active_provider
    return render_template("rule/detail_rule/detail_rule_ai_analysis.html", rule=rule,
                           ai_runs_locally=get_active_provider().is_local,
                           **_nav_counts(rule.id))


@rule_blueprint.route("/detail_rule/<int:rule_id>/ai_analysis/list", methods=['GET'])
def detail_rule_ai_analysis_list(rule_id):
    """History of AI analyses for one rule, newest first. Regular users only
    ever see is_public=True entries; admins see everything (including
    private ones, so they can review/toggle/delete them)."""
    from app.core.db_class.ai import AIGeneration
    q = AIGeneration.query.filter_by(agent_key='rule_analysis', rule_id=rule_id)
    if not (current_user.is_authenticated and (current_user.is_admin() or current_user.has_permission('ai.manage'))):
        q = q.filter_by(is_public=True)
    items = q.order_by(AIGeneration.created_at.desc()).limit(50).all()
    from app.features.ai.ai_provenance import provenance
    rule = RuleModel.get_rule(rule_id)
    out = []
    for a in items:
        row = a.to_json()
        row['provenance'] = provenance(a, rule)        # who / what / which revision / outdated (#88)
        if not a.is_public:
            # to_json() blanks private entries — only AI managers get here
            # with private rows (filtered above), and they need the text.
            row['content'], row['meta'] = a.content, a.meta
        row['username'] = (f"{a.user.first_name} {a.user.last_name}".strip() or a.user.email) if a.user else None
        out.append(row)
    return jsonify({'items': out})


@rule_blueprint.route("/detail_rule/<int:rule_id>/ai_analysis/request", methods=['GET', 'POST'])
def detail_rule_ai_analysis_request(rule_id):
    """GET: can the viewer launch / request an analysis, and the requests
    already waiting. POST {script, message}: ask the AI managers for an
    analysis (logged-in users who can't launch one themselves)."""
    from app.features.ai import ai_request_core as AIRequest
    rule = RuleModel.get_rule(rule_id)
    if not rule or rule.is_deleted:
        return jsonify({"message": "Rule not found."}), 404
    can_launch = AIRequest.can_launch(current_user, 'rule')
    allowed, why_not = AIRequest.can_request(current_user, 'rule', rule)
    if request.method == 'GET':
        from app.features.ai.ai_provenance import content_hash, effective_execution
        uid = current_user.id if current_user.is_authenticated else None
        current = content_hash(rule.to_string)

        def row(r):
            j = r.to_json()
            return {"uuid": r.uuid, "script": r.script, "created_at": j["created_at"], "mine": r.user_id == uid,
                    "user_name": j["user_name"], "approval": {"pending": "pending", "accepted": "approved",
                                                              "rejected": "declined"}.get(r.status, r.status),
                    "decided_by_name": j["decided_by_name"], "decided_at": j["decided_at"],
                    "execution": effective_execution(r), "job_uuid": r.job_uuid,
                    "revision": (r.content_hash or '')[:12] or None,
                    "current_revision": r.content_hash == current if r.content_hash else None,
                    "generation_id": r.generation_id}
        return jsonify({
            "can_launch": can_launch,
            "can_request": allowed and not can_launch,
            "why_not": None if allowed else why_not,
            "launch_needs": "the ai.use permission (or an admin)",
            "revision": current[:12],
            "pending": [row(r) for r in AIRequest.active_for('rule', rule.id)],
            "recent": [row(r) for r in AIRequest.recent_for('rule', rule.id, 8)] if current_user.is_authenticated else [],
        })
    if not current_user.is_authenticated:
        return jsonify({"message": "Log in to request an analysis."}), 401
    if can_launch:
        return jsonify({"message": "You can launch the analysis yourself."}), 400
    if not allowed:
        return jsonify({"message": why_not, "toast_class": "danger"}), 403
    data = json_object()
    ok, result, created = AIRequest.create_request('rule', rule.id, current_user,
                                                   script=data.get('script'), message=data.get('message'))
    if not ok:
        return jsonify({"message": result, "toast_class": "danger"}), 400
    if created:
        log_activity("rule.ai_analysis_request", f"Requested an AI analysis ({result.script}) of rule '{rule.title}'",
                     target_type="rule", target_id=rule.id, target_uuid=rule.uuid, is_public=False)
    return jsonify({"success": True, "created": created, "request": result.to_json(),
                    "message": "Request sent — the AI managers have been notified." if created
                               else "This analysis of this version of the rule was already requested — it is waiting or running.",
                    "toast_class": "success"}), 201 if created else 200


@rule_blueprint.route("/ai_analysis/models", methods=['GET'])
@login_required
def ai_analysis_models():
    """Model allowlist for the launch card — queries Ollama directly rather
    than a separate admin-curated table, since none exists yet. Defense in
    depth: the launch card itself is only shown to admins/ai.use holders in
    the template."""
    from app.core.db_class.ai import AIAgentConfig
    from app.features.ai.ai_core import AgentConnectionError, list_active_models

    if not (current_user.is_admin() or current_user.has_permission('ai.use')):
        return jsonify({"error": "Forbidden."}), 403

    cfg = AIAgentConfig.query.filter_by(agent_key='rule_analysis').first()
    enabled = cfg.enabled if cfg else True
    default_model = cfg.default_model if cfg else None

    models, provider = [], None
    try:
        provider, models = list_active_models()
    except AgentConnectionError:
        pass
    if provider and provider.kind != 'ollama' and default_model not in models:
        default_model = provider.default_model

    return jsonify({'enabled': enabled, 'models': models, 'default_model': default_model,
                    'provider': {'name': provider.name, 'kind': provider.kind} if provider else None})


def _get_visible_ai_generation_or_none(rule_id, analysis_id):
    """A private analysis is only visible to an admin or AI Manager — same
    rule as detail_rule_ai_analysis_list above."""
    from app.core.db_class.ai import AIGeneration
    analysis = AIGeneration.query.filter_by(
        id=analysis_id, rule_id=rule_id, agent_key='rule_analysis',
    ).first()
    if not analysis:
        return None
    is_ai_manager = current_user.is_authenticated and (
        current_user.is_admin() or current_user.has_permission('ai.manage')
    )
    if not analysis.is_public and not is_ai_manager:
        return None
    return analysis


def _ai_analysis_download_filename(rule, ext):
    import re as _re
    slug = _re.sub(r'[^a-z0-9]+', '-', (rule.title or 'rule').lower()).strip('-')[:40]
    return f'ai-analysis-{slug}-{rule.id}.{ext}'


@rule_blueprint.route("/detail_rule/<int:rule_id>/ai_analysis/<int:analysis_id>/download/markdown", methods=['GET'])
def detail_rule_ai_analysis_download_markdown(rule_id, analysis_id):
    """Download a single AI analysis as a Markdown file with YAML front-matter
    — same front-matter convention as blog post Markdown downloads."""
    rule = RuleModel.get_rule(rule_id)
    if not rule or rule.is_deleted:
        return render_template("404.html"), 404

    analysis = _get_visible_ai_generation_or_none(rule_id, analysis_id)
    if not analysis:
        return render_template("404.html"), 404

    requester = (f"{analysis.user.first_name} {analysis.user.last_name}".strip()) if analysis.user else 'unknown'
    source_url = f'{request.url_root.rstrip("/")}/rule/detail_rule/{rule.id}/ai_analysis'

    lines = [
        '---',
        f'title: "AI Analysis — {rule.title}"',
        f'rule_title: "{rule.title}"',
        f'rule_format: "{rule.format}"',
        f'model: "{analysis.model or "unknown"}"',
        f'requested_by: "{requester}"',
        f'generated_at: {analysis.created_at.strftime("%Y-%m-%dT%H:%M:%SZ")}',
        f'source: "{source_url}"',
        f'exported_at: {datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}',
        '---',
        '',
        analysis.content or '',
    ]

    response = current_app.response_class('\n'.join(lines), mimetype='text/markdown')
    response.headers['Content-Disposition'] = (
        f'attachment; filename="{_ai_analysis_download_filename(rule, "md")}"'
    )
    log_activity('rule.ai_analysis_download', f'Downloaded AI analysis (Markdown) for "{rule.title[:80]}"',
                 target_type='rule', target_id=rule.id, is_public=False)
    return response


@rule_blueprint.route("/detail_rule/<int:rule_id>/ai_analysis/<int:analysis_id>/download/pdf", methods=['GET'])
def detail_rule_ai_analysis_download_pdf(rule_id, analysis_id):
    """Generate a PDF of a single AI analysis — same WeasyPrint pipeline as
    blog post PDF downloads (see blog.download_post_pdf)."""
    import markdown as _md

    rule = RuleModel.get_rule(rule_id)
    if not rule or rule.is_deleted:
        return render_template("404.html"), 404

    analysis = _get_visible_ai_generation_or_none(rule_id, analysis_id)
    if not analysis:
        return render_template("404.html"), 404

    requester = (f"{analysis.user.first_name} {analysis.user.last_name}".strip()) if analysis.user else None
    base_url = request.url_root.rstrip('/')

    # WeasyPrint depends on system libraries (Pango/Cairo) that can be missing
    # or mismatched on a server even when the Python package installs fine —
    # log the real cause and say it, instead of a bare "Internal error".
    try:
        from weasyprint import HTML as WeasyprintHTML

        content_html = _md.markdown(analysis.content or '', extensions=['extra', 'codehilite', 'toc', 'nl2br'])
        html_str = render_template(
            'rule/detail_rule/ai_analysis_print.html',
            rule=rule, analysis=analysis, requester=requester, content_html=content_html,
            source_url=f'{base_url}/rule/detail_rule/{rule.id}/ai_analysis',
            generated_at=datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC'),
        )
        from app.core.utils.pdf_fetcher import safe_url_fetcher
        # LLM output rendered as HTML: no local file, no internal address — fonts only
        pdf_bytes = WeasyprintHTML(string=html_str, base_url=base_url, url_fetcher=safe_url_fetcher()).write_pdf()
    except Exception as e:
        current_app.logger.exception(f'AI analysis PDF export failed (rule {rule_id}, analysis {analysis_id})')
        return current_app.response_class(
            'PDF export failed.\n'
            'The Markdown download still works. Server log has the full traceback.',
            status=500, mimetype='text/plain',
        )

    response = current_app.response_class(pdf_bytes, mimetype='application/pdf')
    response.headers['Content-Disposition'] = (
        f'attachment; filename="{_ai_analysis_download_filename(rule, "pdf")}"'
    )
    log_activity('rule.ai_analysis_download', f'Downloaded AI analysis (PDF) for "{rule.title[:80]}"',
                 target_type='rule', target_id=rule.id, is_public=False)
    return response


@rule_blueprint.route("/detail_rule/<int:rule_id>/ai_analysis/<int:analysis_id>/visibility", methods=['POST'])
@login_required
def detail_rule_ai_analysis_visibility(rule_id, analysis_id):
    """Moderation lever (admin or AI Manager): an AI-generated report can be
    wrong on a given rule — hide it without losing it."""
    from app.core.db_class.ai import AIGeneration

    if not (current_user.is_admin() or current_user.has_permission('ai.manage')):
        return jsonify({"success": False, "message": "Forbidden."}), 403

    analysis = AIGeneration.query.filter_by(
        id=analysis_id, rule_id=rule_id, agent_key='rule_analysis',
    ).first()
    if not analysis:
        return jsonify({"success": False, "message": "Not found."}), 404

    data = request.get_json(force=True) or {}
    analysis.is_public = bool(data.get('is_public'))
    db.session.commit()
    log_activity('rule.ai_analysis_visibility',
                 f'Set AI analysis visibility to {"public" if analysis.is_public else "private"} '
                 f'on rule #{rule_id}', target_type='rule', target_id=rule_id, is_public=False)
    return jsonify({"success": True, "analysis": analysis.to_json()})


@rule_blueprint.route("/detail_rule/<int:rule_id>/ai_analysis/<int:analysis_id>", methods=['DELETE'])
@login_required
def detail_rule_ai_analysis_delete(rule_id, analysis_id):
    """Delete a single AI analysis entry (admin or AI Manager)."""
    from app.core.db_class.ai import AIGeneration

    if not (current_user.is_admin() or current_user.has_permission('ai.manage')):
        return jsonify({"success": False, "message": "Forbidden."}), 403

    analysis = AIGeneration.query.filter_by(
        id=analysis_id, rule_id=rule_id, agent_key='rule_analysis',
    ).first()
    if not analysis:
        return jsonify({"success": False, "message": "Not found."}), 404

    db.session.delete(analysis)
    db.session.commit()
    log_activity('rule.ai_analysis_delete', f'Deleted an AI analysis on rule #{rule_id}',
                 target_type='rule', target_id=rule_id, is_public=False)
    return jsonify({"success": True})


@rule_blueprint.route("/history_activity_delete/<string:log_uuid>", methods=['DELETE'])
@login_required
def history_activity_delete(log_uuid):
    """Delete a single ActivityLog entry — rule creator or admin only."""
    from app.core.db_class.activity_log import ActivityLog
    # target_id is a plain integer PK reused across unrelated tables
    # (bundle, user, tag, job, ...) — without the target_type filter, a
    # rule owner could delete any log row whose target_id happened to equal
    # one of their own rule ids, regardless of what it actually logs.
    log = ActivityLog.query.filter_by(uuid=log_uuid, target_type="rule").first()
    if not log:
        return jsonify({"success": False, "message": "Entry not found."}), 404

    rule = RuleModel.get_rule(log.target_id) if log.target_id else None
    is_owner = rule and rule.user_id == current_user.id
    if not (current_user.is_admin() or is_owner):
        return jsonify({"success": False, "message": "Permission denied."}), 403

    db.session.delete(log)
    db.session.commit()
    return jsonify({"success": True, "message": "Activity deleted."}), 200


@rule_blueprint.route("/history_update_delete/<int:update_id>", methods=['DELETE'])
@login_required
def history_update_delete(update_id):
    """Delete a RuleUpdateHistory entry — rule creator or admin only."""
    from app.core.db_class.rule import RuleUpdateHistory
    entry = RuleUpdateHistory.query.get(update_id)
    if not entry:
        return jsonify({"success": False, "message": "Entry not found."}), 404

    rule = RuleModel.get_rule(entry.rule_id)
    is_owner = rule and rule.user_id == current_user.id
    if not (current_user.is_admin() or is_owner):
        return jsonify({"success": False, "message": "Permission denied."}), 403

    db.session.delete(entry)
    db.session.commit()
    return jsonify({"success": True, "message": "Version entry deleted."}), 200


def _history_actor(user):
    """Who did it, for a user chip (None = the system)."""
    if not user:
        return None
    return {'id': user.id, 'name': f"{user.first_name} {user.last_name}".strip(), 'avatar': user.get_avatar_url()}


@rule_blueprint.route("/history_data/<int:rule_id>", methods=['GET'])
@login_required
def rule_history_data(rule_id):
    """Combined timeline: ActivityLog entries + RuleUpdateHistory for a rule."""
    rule = RuleModel.get_rule(rule_id)
    if not rule:
        return jsonify({"items": []})

    from app.core.db_class.activity_log import ActivityLog
    from app.core.db_class.rule import RuleUpdateHistory
    from app.core.db_class.user import User
    events = []

    # ── Activity logs targeting this rule ────────────────────────────────────
    logs = ActivityLog.query.filter(
        ActivityLog.target_type == 'rule',
        ActivityLog.target_id == rule_id,
    ).order_by(ActivityLog.created_at.desc()).limit(200).all()

    # 'rule.create'/'rule.edit'/'rule.quick_meta'/'rule.ownership_transfer' are
    # logged as ActivityLog entries too (for the global admin logs / notifications),
    # but each one has a matching, richer RuleUpdateHistory entry (with the
    # content/metadata diff) — showing both here would duplicate every event.
    EXCLUDED_ACTIONS = {
        'rule.vote_up', 'rule.vote_down', 'rule.favorite', 'rule.unfavorite',
        'rule.create', 'rule.edit', 'rule.quick_meta', 'rule.ownership_transfer',
    }

    action_labels = {
        'rule.create':            ('Rule created',       'success', 'fa-solid fa-file-shield'),
        'rule.edit':              ('Rule edited',        'info',    'fa-solid fa-pen-to-square'),
        'rule.delete':            ('Rule deleted',       'error',   'fa-solid fa-trash'),
        'rule.restore':           ('Rule restored',      'success', 'fa-solid fa-rotate-left'),
        'rule.scope_add':         ('Scope declared',     'info',    'fa-solid fa-globe'),
        'rule.scope_update':      ('Scope updated',      'info',    'fa-solid fa-globe'),
        'rule.scope_delete':      ('Scope removed',      'warning', 'fa-solid fa-globe'),
        'comment.add':            ('Comment added',      'info',    'fa-solid fa-comment'),
        'rule.propose_edit':      ('Proposal submitted', 'info',    'fa-solid fa-code-pull-request'),
        'rule.proposal_approved': ('Proposal approved',  'success', 'fa-solid fa-circle-check'),
        'rule.proposal_rejected': ('Proposal rejected',  'warning', 'fa-solid fa-circle-xmark'),
        'rule.version_bump':      ('Content updated',    'success', 'fa-solid fa-tag'),
        'rule.quick_meta':        ('Tags/vulnerabilities updated', 'info', 'fa-solid fa-tags'),
        'rule.ownership_transfer': ('Ownership changed', 'warning', 'fa-solid fa-user-shield'),
        'rule.review':            ('Reviewed',           'success', 'fa-solid fa-user-check'),
        'rule.review_removed':    ('Review removed',     'warning', 'fa-solid fa-user-xmark'),
        'rule.written_with':      ('How it was written', 'info',    'fa-solid fa-robot'),
    }

    for log in logs:
        if log.action in EXCLUDED_ACTIONS:
            continue
        label, level, icon = action_labels.get(log.action, (log.action, 'info', log.icon or 'fa-solid fa-circle'))
        actor = log.user.first_name if log.user else 'System'
        extra = log.extra or {}
        proposal_id = extra.get('proposal_id')
        # For version_bump, enrich the title with version numbers
        if log.action == 'rule.version_bump' and extra.get('to_version'):
            label = f"Content updated — v{extra.get('from_version', '?')} → v{extra['to_version']}"
        events.append({
            'uuid':        log.uuid,
            'type':        'activity',
            'action':      log.action,
            'title':       label,
            'description': log.description or '',
            'level':       level,
            'category':    'rule',
            'icon':        icon,
            'actor_name':  actor,
            'actor_id':    log.user_id,
            'actor':       _history_actor(log.user),
            'created_at':  log.created_at.isoformat(),
            'proposal_id': proposal_id,
        })

    # ── RuleUpdateHistory ─────────────────────────────────────────────────────
    updates = RuleUpdateHistory.query.filter_by(rule_id=rule_id) \
        .order_by(RuleUpdateHistory.analyzed_at.desc()).all()

    for upd in updates:
        has_diff = bool(upd.new_content and upd.old_content and upd.new_content != upd.old_content)
        metadata_changes = RuleModel.diff_rule_snapshots(upd.old_snapshot, upd.new_snapshot)

        if upd.change_type == 'created':
            title, icon, level = 'Rule created', 'fa-solid fa-sparkles', 'success'
        elif upd.change_type == 'ownership':
            title, icon, level = 'Ownership changed', 'fa-solid fa-user-shield', 'warning'
        elif has_diff and metadata_changes:
            title, icon, level = 'Content & metadata updated', 'fa-solid fa-code-compare', ('success' if upd.success else 'error')
        elif has_diff:
            title, icon, level = 'Content updated', 'fa-solid fa-code-compare', ('success' if upd.success else 'error')
        elif metadata_changes:
            title, icon, level = 'Metadata updated', 'fa-solid fa-pen-to-square', 'info'
        else:
            title  = 'Checked — no change' if upd.success else 'Update failed'
            icon   = 'fa-solid fa-check' if upd.success else 'fa-solid fa-xmark'
            level  = 'info' if upd.success else 'error'

        events.append({
            'uuid':             f'upd-{upd.id}',
            'type':             'update',
            'action':           'rule.update',
            'title':            title,
            'description':      RuleModel.humanize_history_message(upd.message) or '',
            'level':            level,
            'category':         'system',
            'icon':             icon,
            'actor_name':       upd.analyzed_by.first_name if upd.analyzed_by else 'System',
            'actor_id':         upd.analyzed_by_user_id,
            'actor':            _history_actor(upd.analyzed_by),
            'created_at':       upd.analyzed_at.isoformat() if upd.analyzed_at else None,
            'old_content':      upd.old_content if has_diff else None,
            'new_content':      upd.new_content if has_diff else None,
            'rule_format':      upd.get_rule_format(),
            'manual':           bool(upd.manuel_submit),
            'change_type':      upd.change_type,
            'metadata_changes': metadata_changes,
        })

    # Sort all events by date desc
    events.sort(key=lambda e: e['created_at'] or '', reverse=True)
    return jsonify({"items": events})


@rule_blueprint.route("/get_stix/<int:rule_id>")
def get_stix(rule_id):
    rule_id = as_db_id(rule_id)   # the <int:> converter lets out-of-range ids through
    rule_misp = get_rule_misp_event(rule_id) if rule_id else None
    if not rule_misp:
        return jsonify({"stix": None})
    
    # rule_misp_json = json.loads(rule_misp) 
    rule_stix = convert_misp_to_stix(rule_misp)
    return jsonify({"stix": json.dumps(rule_stix, indent=4) if rule_stix else None})

@rule_blueprint.route("/get_sigma_convert/<int:rule_id>")
def get_sigma_convert(rule_id):
    target = request.args.get('target', '')
    rule = RuleModel.get_rule(rule_id)
    if not rule or (rule.format or '').lower() != 'sigma' or target not in SIGMA_CONVERT_TARGETS:
        return jsonify({"success": False, "content": None})
    from app.features.rule.exporters.sigma_convert_exporter import SigmaConversionUnavailable
    try:
        content = convert_sigma_rule(rule, target)
        return jsonify({"success": True, "content": content})
    except SigmaConversionUnavailable as e:
        # The rule can't be expressed for this target — expected, not an app error.
        return jsonify({"success": False, "content": None, "error": str(e)})
    except Exception as e:
        return jsonify({"success": False, "content": None, "error": internal_error(e, "Conversion failed for this rule.")})

@rule_blueprint.route("/download_rule", methods=['GET'])
def download_rule_unified() -> Response:
    rule_id = as_db_id(request.args.get('rule_id'))
    fmt = request.args.get('format', default='txt')
    rule = RuleModel.get_rule(rule_id) if rule_id else None
    if not rule:
        return jsonify({
            "message": f"No rule found with id={rule_id}",
            "success": False,
            "toast_class": "danger-subtle",
        })
    error_mesg = ""
    try:
        if fmt == 'txt':
            content = rule.to_string
            extention = rule.get_extension()
            filename = f"{rule.title}.{extention}"

        elif fmt == 'json':
            # Flat shape (to_json(), not to_json_detail()) so a downloaded
            # rule can be re-imported as-is via /rule/import_from_json —
            # matches the bulk zip exporter and the REST API's shape.
            content = json.dumps(rule_to_portable(rule), indent=2)
            filename = f"{rule.title}.json"

        elif fmt == 'misp':
            object_json = get_rule_misp_object(rule_id)
            if not object_json:
                error_mesg = f"Format {rule.format} not found on MISP"
            else:
                content = json.dumps(object_json, indent=2)
                filename = f"{rule.title}_misp_object.json"

        elif fmt == 'misp_event':
            object_json = get_rule_misp_event(rule_id)
            if not object_json:
                error_mesg = f"Format {rule.format} not found on MISP"
            else:
                content = json.dumps(object_json, indent=2)
                filename = f"{rule.title}_misp_event.json"

        elif fmt == 'stix':
            misp_raw = get_rule_misp_object(rule_id)
            object_json = convert_misp_to_stix(misp_raw)
            if not object_json:
                error_mesg = f"Format {rule.format} not found on STIX"
            else:
                stix_data = json.loads(object_json) if isinstance(object_json, str) else object_json
                content = json.dumps(stix_data, indent=2)
                filename = f"{rule.title}_stix_object.json"

        elif fmt == 'velociraptor':
            if (rule.format or '').lower() not in VELOCIRAPTOR_SUPPORTED_FORMATS:
                error_mesg = f"Velociraptor export is not supported for format {rule.format}"
            else:
                content = generate_velociraptor_artifact(rule, base_url=request.host_url)
                filename = f"{rule.title}_velociraptor_artifact.yaml"

        elif fmt in SIGMA_CONVERT_TARGETS:
            target_meta = SIGMA_CONVERT_TARGETS[fmt]
            if (rule.format or '').lower() != 'sigma':
                error_mesg = f"{target_meta['label']} export is only supported for Sigma rules"
            else:
                from app.features.rule.exporters.sigma_convert_exporter import SigmaConversionUnavailable
                try:
                    content = convert_sigma_rule(rule, fmt)
                    filename = f"{rule.title}_{fmt}.{target_meta['extension']}"
                except SigmaConversionUnavailable as e:
                    error_mesg = str(e)     # expected for some rules, not an application error

        elif fmt == 'all':
            zip_buffer = io.BytesIO()
            with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zip_file:
                try:
                    zip_file.writestr(f"{rule.title}.txt", rule.to_string)
                except Exception as e:
                    zip_file.writestr("errors.txt", f"TXT error: {str(e)}\n")

                try:
                    # Flat shape so this file can be re-imported via
                    # /rule/import_from_json — same reasoning as fmt == 'json' above.
                    zip_file.writestr(f"{rule.title}.json", json.dumps(rule_to_portable(rule), indent=2))
                except Exception as e:
                    zip_file.writestr("errors.txt", f"JSON error: {str(e)}\n")

                try:
                    misp_object_raw = get_rule_misp_object(rule_id)
                    if misp_object_raw:
                        zip_file.writestr(f"{rule.title}_misp_object.json", json.dumps(misp_object_raw, indent=2))
                except Exception:
                    pass

                try:
                    misp_event_raw = get_rule_misp_event(rule_id)
                    if misp_event_raw:
                        zip_file.writestr(f"{rule.title}_misp_event.json", json.dumps(misp_event_raw, indent=2))
                except Exception:
                    pass

                try:
                    misp_raw = get_rule_misp_object(rule_id)
                    if misp_raw:
                        stix_raw = convert_misp_to_stix(misp_raw)
                        if stix_raw:
                            stix_data = json.loads(stix_raw) if isinstance(stix_raw, str) else stix_raw
                            zip_file.writestr(f"{rule.title}_stix_object.json", json.dumps(stix_data, indent=2))
                except Exception:
                    pass

                try:
                    if (rule.format or '').lower() in VELOCIRAPTOR_SUPPORTED_FORMATS:
                        artifact_yaml = generate_velociraptor_artifact(rule, base_url=request.host_url)
                        zip_file.writestr(f"{rule.title}_velociraptor_artifact.yaml", artifact_yaml)
                except Exception:
                    pass

                if (rule.format or '').lower() == 'sigma':
                    for sigma_target, sigma_meta in SIGMA_CONVERT_TARGETS.items():
                        try:
                            converted = convert_sigma_rule(rule, sigma_target)
                            zip_file.writestr(f"{rule.title}_{sigma_target}.{sigma_meta['extension']}", converted)
                        except Exception:
                            pass

            zip_buffer.seek(0)
            content = base64.b64encode(zip_buffer.read()).decode('utf-8')
            filename = f"{rule.title}_all_formats.zip"

        else:
            error_mesg = f"Unknown format: {fmt}"

    except Exception as e:
        error_mesg = internal_error(e, "Failed to prepare the download.")

    if error_mesg:
        return jsonify({
            "message": error_mesg,
            "success": False,
            "toast_class": "danger-subtle",
        })

    log_activity("rule.download", f"Downloaded rule '{rule.title}' (format={fmt})",
                 target_type="rule", target_id=rule.id, target_uuid=rule.uuid,
                 extra={"format": fmt})
    return jsonify({
        "message": f"Rule {rule.title} ready for download",
        "success": True,
        "toast_class": "success-subtle",
        "filename": filename,
        "content": content,
        "encoding": "base64" if fmt == 'all' else "plain",
    })


#########################
#   Favorite section    #
#########################

@rule_blueprint.route('/favorite/<int:rule_id>', methods=['POST'])
@login_required
def add_favorite_rule(rule_id) -> redirect:
    """Add a rule to user's favorites via link."""
    existing = AccountModel.is_rule_favorited_by_user(user_id=current_user.id, rule_id=rule_id)
    if existing:
        remove_favorite(user_id=current_user.id, rule_id=rule_id)
        log_activity("rule.unfavorite", f"Removed rule id={rule_id} from favorites",
                     target_type="rule", target_id=rule_id)
        return jsonify({
            "is_favorited": False,
            "toast_class": 'success-subtle',
            "message": "rule remove from favorite"
        }), 200
    else:
        # Removing always works (a trashed rule can still be un-favorited);
        # adding only for an existing, active rule.
        if not RuleModel.get_rule(rule_id):
            return jsonify({"is_favorited": False, "toast_class": "danger",
                            "message": "Rule not found"}), 404
        add_favorite(user_id=current_user.id, rule_id=rule_id)
        log_activity("rule.favorite", f"Added rule id={rule_id} to favorites",
                     target_type="rule", target_id=rule_id)
        return jsonify({
            "is_favorited": True,
            "toast_class": 'success-subtle',
            "message": "rule add to favorite"
        }), 200
    
    # return redirect(request.referrer or url_for('rule.rules_list'))

#########################
#   Comment section     #
#########################

_COMMENT_MAX_LENGTH = 10000   # same limit as the unified comment API
_REACTION_MAX_LENGTH = 50     # RuleCommentReaction.reaction_type
PROPOSAL_REASON_MAX = 2000      # a reviewer's accept / reject reason


def _comment_on_active_rule(comment_id):
    """The legacy rule comment `comment_id` (untrusted), or None when it isn't
    a valid id, doesn't exist or its rule is trashed (a trashed rule's thread
    is gone for everyone)."""
    comment_id = as_db_id(comment_id)
    comment = RuleModel.get_comment_by_id(comment_id) if comment_id else None
    if comment and RuleModel.get_rule(comment.rule_id):
        return comment
    return None


def _comment_text(*names):
    """The first non-empty of the query parameters `names`, stripped and
    without NUL characters (PostgreSQL refuses them)."""
    for name in names:
        value = (request.args.get(name) or '').replace('\x00', '').strip()
        if value:
            return value
    return ''


@rule_blueprint.route("/detail_rule/get_comments_page", methods=['GET'])
def comment_rule() -> jsonify:
    """Get all the comment of the rule"""
    page = min(request.args.get('page', 1, type=int), DB_ID_MAX)
    rule_id = as_db_id(request.args.get('rule_id'))
    if not rule_id or not RuleModel.get_rule(rule_id):
        return {"message": "Rule not found"}, 404
    comments = RuleModel.get_comment_page(page , rule_id)
    total_comments = RuleModel.get_total_comments_count()
    if comments:
        comments_list = [c.to_json() for c in comments]
        return {"comments_list": comments_list, "total_comments": total_comments}
    return {"message": "No Comments"}, 404

@rule_blueprint.route("/get_comments", methods=["GET"])
def get_comments():
    rule_id = as_db_id(request.args.get('rule_id'))
    page    = min(request.args.get('page', 1, type=int), DB_ID_MAX)
    if not rule_id:
        return jsonify({"message": "Missing rule_id"}), 400
    if not RuleModel.get_rule(rule_id):
        return jsonify({"message": "Rule not found"}), 404
    uid = current_user.id if current_user.is_authenticated else None
    pagination, comments = RuleModel.get_comments_for_rule(rule_id, page, user_id=uid)
    return jsonify({
        "comments":       comments,
        "total_pages":    pagination.pages,
        "total_comments": pagination.total,
    }), 200


@rule_blueprint.route("/comment_add", methods=["GET"])
@login_required
def add_comment():
    content           = _comment_text('content', 'new_content')
    rule_id           = as_db_id(request.args.get('rule_id'))
    parent_arg        = request.args.get('parent_comment_id')
    parent_comment_id = as_db_id(parent_arg) if parent_arg else None
    if not rule_id or not content:
        return jsonify({"message": "Missing rule_id or content", "toast_class": "danger-subtle"}), 400
    if len(content) > _COMMENT_MAX_LENGTH:
        return jsonify({"message": "Comment too long (max 10 000 chars)", "toast_class": "danger-subtle"}), 400
    if not RuleModel.get_rule(rule_id):
        return jsonify({"message": "Rule not found", "toast_class": "danger-subtle"}), 404
    if parent_arg:
        parent = _comment_on_active_rule(parent_comment_id)
        if not parent or parent.rule_id != rule_id:
            return jsonify({"message": "Parent comment not found on this rule", "toast_class": "danger-subtle"}), 400
    success, message = RuleModel.add_comment_core(rule_id, content, current_user, parent_comment_id)
    if not success:
        return jsonify({"message": message, "toast_class": "danger-subtle"}), 500
    new_comment = RuleModel.get_latest_comment_for_user_and_rule(current_user.id, rule_id)
    rule_obj = RuleModel.get_rule(rule_id)
    log_activity("comment.add",
                 f"Added comment on rule '{rule_obj.title if rule_obj else rule_id}'",
                 target_type="comment", target_id=new_comment.id,
                 extra={"rule_id": rule_id, "rule_uuid": rule_obj.uuid if rule_obj else None})
    return jsonify({"message": message, "toast_class": "success-subtle"}), 200


@rule_blueprint.route("/edit_comment", methods=["GET"])
@login_required
def edit_comment():
    comment     = _comment_on_active_rule(request.args.get('comment_id') or request.args.get('commentID'))
    new_content = _comment_text('content', 'newContent')
    if not comment:
        return jsonify({"message": "Comment not found", "toast_class": "danger-subtle"}), 404
    if comment.user_id != current_user.id and not current_user.is_admin():
        return jsonify({"message": "Not authorized", "toast_class": "danger-subtle"}), 403
    if not new_content or len(new_content) > _COMMENT_MAX_LENGTH:
        return jsonify({"message": "A comment needs 1 to 10 000 characters", "toast_class": "danger-subtle"}), 400
    RuleModel.update_comment(comment.id, new_content)
    return jsonify({"message": "Comment edited.", "toast_class": "success-subtle"}), 200


@rule_blueprint.route("/delete_comment", methods=["GET"])
@login_required
def delete_comment_route():
    comment = _comment_on_active_rule(request.args.get('comment_id'))
    if not comment:
        return jsonify({"message": "Comment not found", "toast_class": "danger-subtle"}), 404
    if comment.user_id != current_user.id and not current_user.is_admin():
        return jsonify({"message": "Not authorized", "toast_class": "danger-subtle"}), 403
    comment_id = comment.id
    rule_obj = RuleModel.get_rule(comment.rule_id)
    success = RuleModel.delete_comment(comment_id)
    if success:
        log_activity("comment.delete",
                     f"Deleted comment id={comment_id} on rule '{rule_obj.title if rule_obj else '?'}'",
                     target_type="comment", target_id=comment_id,
                     extra={"rule_id": comment.rule_id, "rule_uuid": rule_obj.uuid if rule_obj else None})
        return jsonify({"message": "Comment deleted.", "toast_class": "success-subtle"}), 200
    return jsonify({"message": "Failed to delete", "toast_class": "danger-subtle"}), 500


@rule_blueprint.route("/add_reaction", methods=["GET"])
@login_required
def add_reaction():
    comment_id    = as_db_id(request.args.get('comment_id'))
    reaction_type = _comment_text('reaction_type')
    if not comment_id or not reaction_type or len(reaction_type) > _REACTION_MAX_LENGTH:
        return jsonify({"message": "Missing or invalid params", "toast_class": "danger-subtle"}), 400
    if not _comment_on_active_rule(comment_id):
        return jsonify({"message": "Comment not found", "toast_class": "danger-subtle"}), 404
    success, message = RuleModel.add_reaction_to_rule_comment(comment_id, current_user.id, reaction_type)
    cls = "success-subtle" if success else "danger-subtle"
    return jsonify({"message": message, "toast_class": cls}), (200 if success else 500)

#############################
#   Propose edit for rule   #
#############################

@rule_blueprint.route("/change_to_check")
def change_to_check() -> jsonify:
    """Get the number of changeto check"""
    try:
        if current_user.is_admin():
            count = RuleModel.get_total_change_to_check_admin()
        else:
            count = RuleModel.get_total_change_to_check()
    except:
        count = 0
    return jsonify({"count": count})

@rule_blueprint.route("/rule_propose_edit", methods=["GET"])
@login_required
def rule_propose_edit() -> render_template:
    """Redirect to propose an edit"""
    return render_ui("rule/rule_propose_edit.html")

@rule_blueprint.route('/get_rules_propose_edit_page', methods=['GET'])
@login_required
def get_rules_propose_edit_page() -> jsonify:
    page = request.args.get('page', 1, type=int)
    result = RuleModel.get_rules_propose_edit_page(page, current_user.id, current_user.is_admin())
    return jsonify({
        "rules_pendings_list": [r.to_json() for r in result],
        "total_pages_pending": result.pages,
        "total_count": result.total,
    })

def _proposal_list_args():
    """Filters of the Proposals page tables, from the query string."""
    return dict(
        search=(request.args.get('search') or '').strip()[:200],
        status=request.args.get('status', '', type=str),
        edit_type=(request.args.get('edit_type') or '').strip()[:50],
        sort=request.args.get('sort', 'recent', type=str),
        per_page=request.args.get('per_page', 10, type=int),
        author_id=request.args.get('author_id', None, type=int),
        reviewer_id=request.args.get('reviewer_id', None, type=int),
        rule_id=request.args.get('rule_id', None, type=int),
    )

def _proposal_threads_response(page, **scope):
    """The Proposals page grouped by thread (?group=thread)."""
    rows, total_pages, total_threads, pending = RuleModel.get_proposal_list_threads(
        page, **scope, **_proposal_list_args())
    return jsonify({
        "rules_list": rows,
        "total_pages_old": total_pages,
        "total_items": total_threads,
        "total_count": pending,
        "grouped": True,
    })

@rule_blueprint.route('/get_my_proposals', methods=['GET'])
@login_required
def get_my_proposals() -> jsonify:
    """Get proposals submitted by current user"""
    page = request.args.get('page', 1, type=int)
    if request.args.get('group') == 'thread':
        return _proposal_threads_response(page, user_id=current_user.id)
    result = RuleModel.get_my_proposals_page(page, current_user.id, **_proposal_list_args())
    return jsonify({
        "rules_list": RuleModel.with_thread_positions([r.to_json() for r in result]),
        "total_pages_old": result.pages,
        "total_items": result.total,
    })

@rule_blueprint.route('/get_rules_propose_edit_history_page', methods=['GET'])
@login_required
def get_rules_propose_edit_history_page() -> jsonify:
    page = request.args.get('page', 1, type=int)
    if request.args.get('group') == 'thread':
        return _proposal_threads_response(
            page, owned_by=None if current_user.is_admin() else current_user.id)
    result, total_pending = RuleModel.get_rules_propose_edit_history_page(
        page, user_id=current_user.id, is_admin=current_user.is_admin(), **_proposal_list_args())
    return jsonify({
        "rules_list": RuleModel.with_thread_positions([r.to_json() for r in result]),
        "total_pages_old": result.pages,
        "total_items": result.total,
        "total_count": total_pending
    })

@rule_blueprint.route('/get_proposal_facets', methods=['GET'])
@login_required
def get_proposal_facets() -> jsonify:
    """Options + counts of a column filter menu of the Proposals page
    (?facet=author|reviewer|rule|type|status, ?scope=review|mine, the list's
    other filters, ?q= &offset= &limit=). Same scope as the two lists."""
    facet = request.args.get('facet', '')
    if facet not in RuleModel.PROPOSAL_FACETS:
        return jsonify({"message": "Unknown facet"}), 400
    if request.args.get('scope') == 'mine':
        scope = dict(user_id=current_user.id)
    else:
        scope = dict(owned_by=None if current_user.is_admin() else current_user.id)
    filters = _proposal_list_args()
    filters.pop('per_page', None)
    items, has_more = RuleModel.get_proposal_facet(
        facet, q=(request.args.get('q') or '')[:100],
        offset=max(request.args.get('offset', 0, type=int), 0),
        limit=min(max(request.args.get('limit', 50, type=int), 1), 100), **scope, **filters)
    return jsonify({"items": items, "has_more": has_more})

@rule_blueprint.route('/get_proposal_stats', methods=['GET'])
@login_required
def get_proposal_stats() -> jsonify:
    """Proposals per status, in the review queue and among the user's own."""
    return jsonify(RuleModel.get_proposal_stats(current_user.id, current_user.is_admin()))

@rule_blueprint.route("/get_rules_propose_page", methods=['GET'])
def get_rules_propose_page() -> jsonify:
    """Get all the changes propose"""
    page = request.args.get('page', 1, type=int)
    rule_id = request.args.get('rule_id', 1, type=int)
    all_rules_propose = RuleModel.get_all_rules_edit_propose_page(page , rule_id)

    if all_rules_propose:
        rules_list = [rule.to_json() for rule in all_rules_propose]
        return jsonify({
            "rules_list": rules_list,
            "total_pages_pending": all_rules_propose.pages,
        })
    return jsonify({"message": "No Rule"})

@rule_blueprint.route("/get_proposal_threads", methods=['GET'])
def get_proposal_threads() -> jsonify:
    """The edit proposals of a rule, grouped into threads (a proposal and its
    revisions, in order) — see RuleModel.get_proposal_threads."""
    from app.core.utils.utils import as_db_id
    rule_id = as_db_id(request.args.get('rule_id'))
    page = as_db_id(request.args.get('page')) or 1
    if not rule_id:
        return jsonify({"message": "A valid rule_id is required"}), 400
    if not RuleModel.get_rule(rule_id):
        return jsonify({"message": "Rule not found"}), 404

    status = request.args.get('status') or None
    sort = request.args.get('sort') or "recent"
    edit_type = (request.args.get('edit_type') or '').strip()[:50] or None
    q = (request.args.get('q') or '').strip()[:200] or None
    if status is not None and status not in RuleModel.PROPOSAL_THREAD_STATUSES:
        return jsonify({"message": f"status must be one of {', '.join(RuleModel.PROPOSAL_THREAD_STATUSES)}"}), 400
    if sort not in RuleModel.PROPOSAL_THREAD_SORTS:
        return jsonify({"message": f"sort must be one of {', '.join(RuleModel.PROPOSAL_THREAD_SORTS)}"}), 400

    threads, total_pages, total_threads, status_counts = RuleModel.get_proposal_threads(
        rule_id, page, status=status, edit_type=edit_type, q=q, sort=sort)
    return jsonify({
        "threads": [{
            "id": t["root"].id,
            "status": t["status"],
            "last_activity": t["last_activity"].isoformat(),
            "proposals": [{**p.to_json(), "depth": depth, "version": version}
                          for p, depth, version in t["proposals"]],
        } for t in threads],
        "page": min(page, total_pages),
        "total_pages": total_pages,
        "total_proposals": _rule_proposal_count(rule_id),
        "total_threads": total_threads,
        "status_counts": status_counts,
    })


@rule_blueprint.route('/propose_edit/<int:rule_id>', methods=['POST'])
@login_required
def propose_edit(rule_id) -> redirect:
    """Create a new edit (like a change request). Returns JSON when Accept: application/json."""
    is_ajax = request.headers.get('Accept', '').startswith('application/json')

    def _err(msg, code=400):
        if is_ajax:
            return jsonify({"success": False, "message": msg, "toast_class": "danger"}), code
        flash(msg, "error")
        return redirect(url_for('rule.detail_rule_propose_edit', rule_id=rule_id))

    data = request.form
    proposed_content = data.get('rule_content')
    message = data.get('message')

    if not proposed_content:
        return _err("Proposed content cannot be empty.")

    rule = RuleModel.get_rule(rule_id)
    if not rule:
        return _err("Rule not found.", 404)

    proposal_id, error, code = RuleModel.submit_edit_proposal(
        rule, current_user.id, proposed_content, message, data.get('edit_type', 'content_update'))
    if error:
        return _err(error, code)

    discuss_url = f"/rule/proposal_content_discuss?id={proposal_id}"
    if is_ajax:
        return jsonify({
            "success": True,
            "message": "Proposal submitted successfully!",
            "toast_class": "success",
            "redirect_url": discuss_url,
        })
    flash(f"Request sended.||{discuss_url}", "success")   # "||link": shown as a link
    return redirect(url_for('rule.detail_rule', rule_id=rule_id))

@rule_blueprint.route('/propose_revision/<int:proposal_id>', methods=['POST'])
@login_required
def propose_revision(proposal_id) -> redirect:
    """Submit a follow-up proposal that continues a prior one (discussion-driven revision).

    Returns JSON when Accept: application/json.
    """
    from app.core.db_class.rule_proposal import RuleEditProposal

    is_ajax = request.headers.get('Accept', '').startswith('application/json')

    def _err(msg, code=400):
        if is_ajax:
            return jsonify({"success": False, "message": msg, "toast_class": "danger"}), code
        flash(msg, "error")
        return redirect(url_for('rule.proposal_content_discuss', id=proposal_id))

    previous = RuleEditProposal.query.get(proposal_id)
    if not previous or not RuleModel.get_rule(previous.rule_id):
        return _err("Proposal not found.", 404)
    if previous.status not in RuleModel.PROPOSAL_REVISABLE_STATUSES:
        return _err("Cannot revise a decided proposal.")
    if not RuleModel.can_revise_proposal(current_user, previous):
        return _err("Forbidden", 403)

    data = request.form
    proposed_content = data.get('rule_content')
    message = data.get('message')

    if not proposed_content:
        return _err("Proposed content cannot be empty.")

    rule = RuleModel.get_rule(previous.rule_id)
    if not rule:
        return _err("Rule not found.", 404)

    # Never twice the same content in a thread: compared (ignoring
    # formatting) with every version on every branch, the rule when the
    # thread started, and the rule as it is now.
    duplicate = RuleModel.find_thread_duplicate(previous, proposed_content)
    if duplicate:
        return _err(f"This revision changes nothing new. {duplicate}")
    if "".join((rule.to_string or "").split()) == "".join(proposed_content.split()):
        return _err("This revision changes nothing new. It is identical to the current rule.")

    rule_dict = rule.to_json()
    rule_dict['to_string'] = proposed_content
    valide, error = verify_syntax_rule_by_format(rule_dict, rule=rule)
    if not valide:
        return _err(f"Syntax error in proposed content: {error}")

    edit_type = data.get('edit_type', 'content_update')
    success, new_proposal_id, error = RuleModel.create_proposal_revision(
        proposal_id, proposed_content, message, edit_type, current_user.id
    )
    if not success:
        return _err(error or "Failed to save revision.", 400 if error else 500)

    gamification = AccountModel.get_or_create_gamification_profile(current_user.id)
    if gamification:
        AccountModel.update_propose_edit_gamification(gamification.id, "add_one_to_suggested")

    try:
        from app.features.notification.notification_core import notify_proposal_submitted, notify_proposal_participants
        new_proposal_obj = RuleEditProposal.query.get(new_proposal_id)
        if new_proposal_obj:
            notify_proposal_submitted(new_proposal_obj, rule)
            notify_proposal_participants(
                new_proposal_obj, actor_id=current_user.id, exclude={rule.user_id},
                title=f'{current_user.get_username()} revised a proposal you follow', body=rule.title)
    except Exception as _e:
        print(f"[rule] notify_proposal_submitted error: {_e}")

    log_activity(
        "proposal.revised",
        f"Submitted a revision (proposal id={new_proposal_id}) of proposal id={proposal_id} for rule '{rule.title}'",
        target_type="proposal", target_id=proposal_id,
        extra={"new_proposal_id": new_proposal_id, "rule_id": rule.id},
        is_public=False,
    )

    discuss_url = f"/rule/proposal_content_discuss?id={new_proposal_id}"
    if is_ajax:
        return jsonify({
            "success": True,
            "message": "Revision submitted successfully!",
            "toast_class": "success",
            "redirect_url": discuss_url,
        })
    flash(f"Revision submitted.||{discuss_url}", "success")   # "||link": shown as a link
    return redirect(discuss_url)

@rule_blueprint.route("/validate_proposal", methods=['GET', 'POST'])
@login_required
def validate_proposal() -> jsonify:
    """Accept or reject a pending proposal (the rule's owner or an admin),
    with an optional reason. Parameters in the JSON body (POST) or the
    query string (GET, kept for older clients)."""
    params = json_object() if request.method == 'POST' else request.args
    rule_id = as_db_id(params.get('ruleId'))
    decision = params.get('decision')
    rule_proposal_id = as_db_id(params.get('ruleproposalId'))
    reason = params.get('reason')
    if not (rule_id and rule_proposal_id) or decision not in ('accepted', 'rejected'):
        return jsonify({"message": "ruleId, ruleproposalId and decision (accepted / rejected) are required.",
                        "success": False, "toast_class": "danger"}), 400
    if reason is not None and not isinstance(reason, str):
        return jsonify({"message": "The reason must be a text.", "success": False, "toast_class": "danger"}), 400
    reason = (reason or "").strip()
    if len(reason) > PROPOSAL_REASON_MAX:
        return jsonify({"message": f"The reason is limited to {PROPOSAL_REASON_MAX} characters.",
                        "success": False, "toast_class": "danger"}), 400

    rule = RuleModel.get_rule(rule_id)
    if not rule:
        return jsonify({"message": "Rule not found.", "success": False, "toast_class": "danger"}), 404
    if rule.user_id != current_user.id and not current_user.is_admin():
        return jsonify({"success": False, "message": "Access denied.", "toast_class": "danger"}), 403

    # rule_proposal_id is caller-supplied and independent from rule_id —
    # without this check, an owner/admin of rule_id could decide (and, on
    # accept, overwrite rule_id's content with) a pending proposal that
    # actually belongs to a completely different rule.
    rule_proposal = RuleModel.get_rule_proposal(rule_proposal_id)
    if not rule_proposal or rule_proposal.rule_id != rule_id:
        return jsonify({"message": "Proposal not found for this rule.",
                        "success": False, "toast_class": "danger"}), 404

    previous_version = rule.version
    ok, result = RuleModel.decide_proposal(rule_proposal, decision, current_user.id, reason=reason)
    if not ok:
        return jsonify({"message": result, "success": False, "toast_class": "danger"}), 409

    superseded_ids = [p.id for p in result["superseded"]]
    log_activity(
        "rule.proposal_approved" if decision == "accepted" else "rule.proposal_rejected",
        f"{'Approved' if decision == 'accepted' else 'Rejected'} edit proposal id={rule_proposal_id} for rule id={rule_id}",
        target_type="rule", target_id=rule_id,
        extra={"proposal_id": rule_proposal_id, "proposer_id": rule_proposal.user_id,
               "reason": reason or None, "superseded_ids": superseded_ids},
        is_public=False,
    )
    if decision == "rejected":
        return jsonify({"message": "Proposal rejected.", "success": True, "toast_class": "success"}), 200

    log_activity(
        "rule.version_bump",
        f"Content updated — rule bumped from v{previous_version} to v{result['new_version']} (proposal #{rule_proposal_id})",
        target_type="rule", target_id=rule_id, target_uuid=rule.uuid,
        extra={"from_version": previous_version, "to_version": result["new_version"], "proposal_id": rule_proposal_id},
        is_public=False,
    )
    return jsonify({"message": "accepted", "success": True, "toast_class": "success",
                    "new_version": result["new_version"], "superseded_ids": superseded_ids}), 200

# manage_proposals
@rule_blueprint.route("/manage_proposals", methods=['POST'])
@login_required
def manage_proposals() -> jsonify:
    """Bulk accept or reject proposals"""
    data = request.get_json()
    if not data:
        return jsonify({"message": "Invalid request.", "success": False, "toast_class": "danger-subtle"}), 400

    action = data.get("action")  # "accept" or "reject"
    mode = data.get("mode")      # "all" or "partial"
    selected_ids = data.get("selected_ids", [])
    excluded_ids = data.get("excluded_ids", [])

    if action not in ("accept", "reject"):
        return jsonify({"message": "Invalid action.", "success": False, "toast_class": "danger-subtle"}), 400

    result = RuleModel.bulk_manage_proposals(
        action=action,
        mode=mode,
        selected_ids=selected_ids,
        excluded_ids=excluded_ids,
        reviewed_by_id=current_user.id,
        is_admin=current_user.is_admin(),
        search=str(data.get("search") or "").strip()[:200],
        edit_type=str(data.get("edit_type") or "").strip()[:50],
        **{k: int(data[k]) for k in ("author_id", "reviewer_id", "rule_id")
           if str(data.get(k) or "").isdigit()},
    )

    if result["success"]:
        log_activity(
            "rule.proposal_approved" if action == "accept" else "rule.proposal_rejected",
            f"Bulk {action}ed proposals (mode={mode}, count={result.get('count', '?')})",
            extra={"action": action, "mode": mode, "selected_ids": selected_ids,
                   "excluded_ids": excluded_ids},
            is_public=False,
        )
        return jsonify({
            "message": result["message"],
            "success": True,
            "toast_class": "success-subtle"
        }), 200
    return jsonify({
        "message": result["message"],
        "success": False,
        "toast_class": "danger-subtle"
    }), 500

@rule_blueprint.route('/proposal_content_discuss', methods=['GET'])
@login_required
def proposal_content_discuss() -> render_template:
    """Redirect to porposal content discuss"""
    rule_edit_id = request.args.get('id', type=int)
    proposal = RuleModel.get_rule_proposal(rule_edit_id)
    if not proposal:
        return render_template("404.html")
    rule = RuleModel.get_rule(proposal.rule_id)
    if not rule:
        return render_template("404.html")
    can_decide = current_user.id == rule.user_id or current_user.is_admin()
    return render_template("rule/proposal_content_discuss.html",
                           rule_edit_id=rule_edit_id,
                           rule=rule,
                           can_decide=can_decide,
                           **_nav_counts(rule.id))

@rule_blueprint.route('/get_contributor', methods=['GET'])
def get_contributor() -> render_template:
    """Get all the contributor"""
    rule_id = request.args.get('rule_id', type=int)

    contributor = RuleModel.get_all_contributions_with_rule_id(rule_id)
   
    contributor = [contributors.to_json() for contributors in contributor]
    return jsonify({
            "contributors": contributor,
            "message": "success",
        })
    

@rule_blueprint.route('/discuss', methods=['GET'])
@login_required
def get_rule_edit_comments() -> jsonify:
    """Get all the discuss"""
    proposal_id = request.args.get('id', type=int)
    comments = RuleModel.get_comments_by_proposal_id(proposal_id)
    return jsonify([comment.to_json() for comment in comments])

@rule_blueprint.route('/add_comment_discuss', methods=['GET'])
@login_required
def post_rule_edit_comment() -> jsonify:
    """Create a comment in the discuss section"""
    proposal_id = request.args.get('id', type=int)
    content = request.args.get('content')

    if not content:
        return jsonify({'error': 'Content is required'}), 400

    try:
        new_comment = RuleModel.create_comment_discuss(proposal_id, current_user.id, content)
        try:
            from app.features.notification.notification_core import notify_proposal_comment
            from app.core.db_class.rule_proposal import RuleEditProposal as ProposalModel
            proposal_obj = ProposalModel.query.get(proposal_id)
            if proposal_obj:
                rule_for_notif = RuleModel.get_rule(proposal_obj.rule_id)
                notify_proposal_comment(
                    proposal_id,
                    proposal_obj.user_id,
                    current_user.id,
                    rule_for_notif.title if rule_for_notif else '',
                )
        except Exception as _e:
            print(f"[rule] notify_proposal_comment error: {_e}")
        return jsonify(new_comment.to_json()), 201
    except Exception as e:
        return jsonify({'error': internal_error(e)}), 500

@rule_blueprint.route('/delete_comment', methods=['GET'])
@login_required
def delete_comment_discuss() -> jsonify:
    """Delete a comment in the discuss section"""
    comment_id = request.args.get('id', type=int)
    success = RuleModel.delete_comment_discuss(comment_id, current_user.id)
    if success:
        return jsonify({"message": "Comment deleted."}), 200
    else:
        return jsonify({"error": "Not authorized or comment not found."}), 403



@rule_blueprint.route('/get_discuss_part_from', methods=['GET'])
@login_required
def get_discuss_part_from() -> jsonify:
    """Get all the discuss where the current user speak"""
    page = request.args.get('page', 1, type=int)
    search = request.args.get('search', '', type=str)
    status = request.args.get('status', '', type=str)

    all_discuss_proposal = RuleModel.get_all_rules_edit_propose_user_part_from_page(
        page, current_user.id, search=search, status=status
    )
    if all_discuss_proposal:
        return jsonify({
            "rules_list": [rule.to_json() for rule in all_discuss_proposal],
            "total_pages_old": all_discuss_proposal.pages,
        })
    return jsonify({"rules_list": [], "total_pages_old": 1})

#########################
#   Import from Github  #
#########################

@rule_blueprint.route("/update/get_auto_component", methods=["GET"])
@login_required
def get_auto_component():
    page = request.args.get("page", default=1, type=int)
    search = request.args.get("search", default="", type=str).strip()

    data = RuleModel.get_auto_update_page( page=page, search=search)

    if data:
        return jsonify({
            "auto_component":  [item.to_json() for item in data],
            "auto_component_total_page": data.pages,
            "success": True
        }), 200
    return jsonify({
            "auto_component":  [],
            "auto_component_total_page": 0,
            "success": False
        }), 500

@rule_blueprint.route("/get_rule_history_count", methods=['GET'])
# @login_required
def get_rule_history_count():
    rule_history_id = request.args.get('rule_id', type=int)
    count = RuleModel.get_rule_history_count(rule_history_id)
    if count is not None:
        return jsonify({"count": count}), 200
    else:
        return jsonify({"error": "Rule history not found"}), 404




@rule_blueprint.route("/get_history_rule", methods=['GET'])
@login_required
def get_history_rule():
    history_id = request.args.get('rule_id', type=int)

    if not history_id:
        return jsonify({"message": "Missing rule_id"}), 400

    history_rule = RuleModel.get_history_rule_by_id(history_id)

    if not history_rule:
        # 404 page
        # return render_template("404.html")
        return jsonify({"message": "Rule history not found"}), 404

    old_content = history_rule.old_content or ""
    new_content = history_rule.new_content or ""

    old_html, new_html = generate_side_by_side_diff_html(old_content, new_content)

    d = history_rule.to_json()
    d['old_diff_html'] = old_html
    d['new_diff_html'] = new_html
    d['metadata_changes'] = RuleModel.diff_rule_snapshots(history_rule.old_snapshot, history_rule.new_snapshot)
    # next update still waiting in the current user's list, for "Accept & next"
    from app.core.db_class.rule import RuleUpdateHistory
    nxt =RuleModel._pending_updates_base_query() \
        .filter(RuleUpdateHistory.id != history_rule.id) \
        .order_by(RuleUpdateHistory.analyzed_at.desc()) \
        .with_entities(RuleUpdateHistory.id).first()
    d['next_pending_id'] = nxt[0] if nxt else None

    return {
        "history_rule": d
    }

@rule_blueprint.route('/get_proposal', methods=['GET'])
@login_required
def get_proposal() -> jsonify:
    """Get the detail porposal"""
    from app.core.db_class.comment import UnifiedComment
    proposalId = as_db_id(request.args.get('id'))
    proposal = RuleModel.get_rule_proposal(proposalId) if proposalId else None
    if not proposal or not RuleModel.get_rule(proposal.rule_id):
        return jsonify({"success": False, "message": "Proposal not found"}), 404

    old_content = proposal.old_content or ""
    new_content = proposal.proposed_content or ""

    old_html, new_html = generate_side_by_side_diff_html(old_content, new_content)

    d = proposal.to_json()
    d['old_diff_html'] = old_html
    d['new_diff_html'] = new_html
    d['is_favorited'] = is_rule_favorited_by_user(user_id=current_user.id, rule_id=proposal.rule_id)

    # Include current rule version so accepted proposals can show the resulting version
    rule_obj = RuleModel.get_rule(proposal.rule_id)
    d['rule_version'] = rule_obj.version if rule_obj else None

    d['system_events'] = _build_proposal_system_events(proposal)

    thread = RuleModel.get_proposal_thread(proposal)
    d['thread_status'] = thread['status']
    d['thread_base_content'] = thread['root'].old_content
    d['thread'] = [{
        'id': p.id,
        'version': version,
        'depth': depth,
        'status': p.status,
        'previous_proposal_id': p.previous_proposal_id,
        'user_id': p.user_id,
        'user_name': f"{p.user.first_name} {p.user.last_name}" if p.user else "Unknown",
        'user_avatar': p.user.get_avatar_url() if p.user else None,
        'timestamp': p.timestamp.isoformat() if p.timestamp else None,
        'discuss_url': f"/rule/proposal_content_discuss?id={p.id}",
        'proposed_content': p.proposed_content,
        'message': p.message,
        'edit_type': p.edit_type,
        'reviewed_at': p.reviewed_at.isoformat() if p.reviewed_at else None,
        'reviewed_by_name': f"{p.reviewer.first_name} {p.reviewer.last_name}" if p.reviewer else None,
        'rejection_reason': p.rejection_reason,
        'comment_count': UnifiedComment.query.filter_by(object_type='proposal', object_id=p.id, is_active=True).count(),
    } for p, depth, version in thread['proposals']]
    d['version'] = next(v['version'] for v in d['thread'] if v['id'] == proposal.id)
    d['rule_content'] = rule_obj.to_string if rule_obj else None
    d['rule_format'] = rule_obj.format if rule_obj else None
    d['can_revise'] = RuleModel.can_revise_proposal(current_user, proposal)
    d['can_decide'] = bool(rule_obj) and proposal.status == 'pending' and (
        current_user.id == rule_obj.user_id or current_user.is_admin())

    return {
        "proposal": d,
    }


def _build_proposal_system_events(proposal) -> list:
    """Build the GitHub-style system-event feed for a proposal: created,
    justification edits, and the final accept/reject decision."""
    from app.core.db_class.activity_log import ActivityLog
    from app.core.db_class.rule_proposal import RuleEditProposal

    events = []

    if proposal.user:
        created_event = {
            "type": "created",
            "icon": "fa-solid fa-plus",
            "text": "created this proposal",
            "actor_id": proposal.user_id,
            "actor_name": f"{proposal.user.first_name} {proposal.user.last_name}",
            "actor_avatar": proposal.user.get_avatar_url(),
            "created_at": proposal.timestamp.isoformat(),
        }
        if proposal.previous_proposal_id:
            created_event["text"] = "proposed this as a revision of proposal #" + str(proposal.previous_proposal_id)
            created_event["link"] = f"/rule/proposal_content_discuss?id={proposal.previous_proposal_id}"
        events.append(created_event)

    edit_logs = (ActivityLog.query
                 .filter_by(target_type="proposal", target_id=proposal.id, action="proposal.message_edited")
                 .order_by(ActivityLog.created_at.asc())
                 .all())
    for log in edit_logs:
        events.append({
            "type": "edited",
            "icon": "fa-solid fa-pen",
            "text": "edited the justification",
            "actor_id": log.user_id,
            "actor_name": f"{log.user.first_name} {log.user.last_name}" if log.user else "Unknown",
            "actor_avatar": log.user.get_avatar_url() if log.user else None,
            "created_at": log.created_at.isoformat(),
        })

    for revision in proposal.revisions.order_by(RuleEditProposal.timestamp.asc()).all():
        events.append({
            "type": "revised",
            "icon": "fa-solid fa-code-branch",
            "text": "proposed a modification to this proposal",
            "actor_id": revision.user_id,
            "actor_name": f"{revision.user.first_name} {revision.user.last_name}" if revision.user else "Unknown",
            "actor_avatar": revision.user.get_avatar_url() if revision.user else None,
            "created_at": revision.timestamp.isoformat(),
            "link": f"/rule/proposal_content_discuss?id={revision.id}",
            "status": revision.status,
        })

    if proposal.status in ("accepted", "rejected", "superseded") and proposal.reviewed_at:
        events.append({
            "type": proposal.status,
            "icon": {"accepted": "fa-solid fa-check", "rejected": "fa-solid fa-xmark"}.get(
                proposal.status, "fa-solid fa-code-branch"),
            "text": {"accepted": "accepted this proposal",
                     "rejected": "rejected this proposal",
                     "superseded": "accepted another version of this thread — this one is superseded"}[proposal.status],
            "reason": proposal.rejection_reason if proposal.status in ("accepted", "rejected") else None,
            "actor_id": proposal.reviewed_by_id,
            "actor_name": (f"{proposal.reviewer.first_name} {proposal.reviewer.last_name}"
                           if proposal.reviewer else "Unknown"),
            "actor_avatar": proposal.reviewer.get_avatar_url() if proposal.reviewer else None,
            "created_at": proposal.reviewed_at.isoformat(),
        })

    events.sort(key=lambda e: e["created_at"])
    return events


@rule_blueprint.route('/edit_proposal_message/<int:proposal_id>', methods=['POST'])
@login_required
def edit_proposal_message(proposal_id) -> jsonify:
    """Edit the author's justification of a proposal (its author or an admin),
    whatever the proposal's status."""
    from app.core.db_class.rule_proposal import RuleEditProposal
    from app.core.utils.utils import json_object

    proposal = db.session.get(RuleEditProposal, proposal_id)
    if not proposal:
        return jsonify({"success": False, "message": "Proposal not found"}), 404
    if current_user.id != proposal.user_id and not current_user.is_admin():
        return jsonify({"success": False, "message": "Forbidden"}), 403

    new_message = json_object().get('message')
    if not isinstance(new_message, str) or not new_message.strip():
        return jsonify({"success": False, "message": "Justification cannot be empty"}), 400
    new_message = new_message.strip()

    result, status_code = RuleModel.update_proposal_message(proposal_id, new_message)
    if not result.get('success'):
        return jsonify(result), status_code

    log_activity(
        "proposal.message_edited",
        f"Edited justification for proposal id={proposal_id}",
        target_type="proposal", target_id=proposal_id,
        extra={"rule_id": proposal.rule_id},
        is_public=False,
    )

    return jsonify(result), status_code


@rule_blueprint.route('/edit_proposal_message/<int:proposal_id>', methods=['DELETE'])
@login_required
def delete_proposal_message(proposal_id) -> jsonify:
    """Delete the author's justification of a proposal (its author or an admin)."""
    from app.core.db_class.rule_proposal import RuleEditProposal

    proposal = db.session.get(RuleEditProposal, proposal_id)
    if not proposal:
        return jsonify({"success": False, "message": "Proposal not found"}), 404
    if current_user.id != proposal.user_id and not current_user.is_admin():
        return jsonify({"success": False, "message": "Forbidden"}), 403

    result, status_code = RuleModel.update_proposal_message(proposal_id, "")
    if result.get('success'):
        log_activity(
            "proposal.message_deleted",
            f"Deleted justification for proposal id={proposal_id}",
            target_type="proposal", target_id=proposal_id,
            extra={"rule_id": proposal.rule_id},
            is_public=False,
        )
    return jsonify(result), status_code



@rule_blueprint.route("/update_github/history_json/<int:history_id>", methods=['GET'])
@login_required
def history_diff_json(history_id):
    """Return old_content / new_content for inline diff display."""
    history = RuleModel.get_history_rule_by_id(history_id) if as_db_id(history_id) else None
    if not history:
        return {'message': 'Not found'}, 404
    return history.to_json(), 200


@rule_blueprint.route("/update_github/choose_changes", methods=['GET'])
@login_required
def choose_changes() -> render_template:
    """Redirect to updating interface for choose"""
    history_id = request.args.get('id', type=int)
    history = RuleModel.get_history_rule_by_id(history_id) if history_id else None
    rule = RuleModel.get_rule(history.rule_id) if history else None
    if not rule:
        return render_template("404.html"), 404
    return render_template("rule/update_github/updates_choose_changes.html",
                           history_id=history_id, rule=rule, **_nav_counts(rule.id))

#################################################
# Accept_all_changes in update pannel 3 section #
#################################################
@rule_blueprint.route("/accept_all_changes", methods=['GET'])
@login_required
def accept_all_changes() -> jsonify:
    """Accept all pending changes"""
    rep = RuleModel.get_all_pending_changes()
    if rep:
        for rule_change in rep:
            if rule_change.analyzed_by_user_id != current_user.id and not _is_github_manager():
                return jsonify({"success": False, "message": "Access denied", "toast_class": "danger-subtle"}), 403

            success = RuleModel.accept_rule_change(rule_change.id)
            if not success:
                return jsonify({"success": False, "message": "Failled to accept changes", "toast_class": "danger-subtle"}), 500
            
            # change in all the updater the statue of the concerned rule

            s = RuleModel.update_all_updater_status(rule_change.id, "accepted")
            if not s:
                return jsonify({"success": False, "message": "Failled to update updater status", "toast_class": "danger-subtle"}), 500



        return jsonify({"success": True, "message": "All changes accepted!", "toast_class": "success-subtle"}), 200
    return jsonify({"success": False, "message": "No pending changes", "toast_class": "danger-subtle"}), 404

###############################################
# Changes_decision in update pannel 3 section #
###############################################
@rule_blueprint.route("/changes_decision", methods=['GET'])
@login_required
def changes_decision() -> jsonify:
    """Update a rule from github"""
    history_id = as_db_id(request.args.get('history_id'))
    decision = request.args.get('decision')

    history = RuleModel.get_history_rule_by_id(history_id) if history_id else None
    if not history:
        return jsonify({"success": False, "message": "Update not found", "toast_class": "danger-subtle"}), 404
    rule_ = RuleModel.get_rule(history.rule_id)
    if not rule_:
        return jsonify({"success": False, "message": "Rule not found", "toast_class": "danger-subtle"}), 404

    if not (_is_github_manager() or rule_.user_id == current_user.id):
        return jsonify({"success": False, "message": "Access denied", "toast_class": "danger-subtle"}), 403
    if decision not in ('accepted', 'rejected'):
        return jsonify({"success": False, "message": "Unknown decision", "toast_class": "danger-subtle"}), 400

    # Check the new content BEFORE recording anything: an update that no
    # longer validates is a rejection, never an "accepted" that left the
    # rule unchanged.
    if decision == 'accepted':
        valide = RuleModel.verify_rule_syntaxe(rule_, history.new_content) if history.new_content else None
        if not valide or not valide.ok:
            decision = 'rejected_invalid'

    # change all the RuleStatus of every update check for this rule
    succ = RuleModel.update_all_updater_status(history_id, history.message)
    if not succ:
        return jsonify({"success": False, "message": "Failled to update updater status", "toast_class": "danger-subtle"}), 500

    if decision == 'accepted':
        rule_.to_string = history.new_content
        history.message = "accepted"
        db.session.commit()
        try:
            from app.features.rule.rule_quality.quality_score_core import recompute_rule_quality_score
            recompute_rule_quality_score(rule_)
        except Exception:
            pass
        return jsonify({"success": True, "message": "Rule content modified !", "toast_class": "success-subtle"}), 200

    history.message = "rejected"
    db.session.commit()
    if decision == 'rejected_invalid':
        return jsonify({"success": True, "message": "Rule content rejected because Invalide syntax !", "toast_class": "warning-subtle"}), 200
    return jsonify({"success": True, "message": "No change for the rule !", "toast_class": "success-subtle"}), 200

##################################
#   CHoose changes in diff page  #
##################################
@rule_blueprint.route("/update_github_rule", methods=['GET'])
@login_required
def update_github_rule() -> render_template:
    """Update a rule from github"""
    history_id = as_db_id(request.args.get('rule_id'))
    decision = request.args.get('decision')

    history = RuleModel.get_history_rule_by_id(history_id) if history_id else None
    if not history:
        return render_template("404.html"), 404
    rule_ = RuleModel.get_rule(history.rule_id)
    if not rule_:
        flash('Rule not found', 'danger')
        return redirect(safe_referrer())

    if _is_github_manager() or rule_.user_id == current_user.id:
        if decision == 'accepted':
            rule = RuleModel.get_rule(history.rule_id)
            # verify if the rule has a good syntaxe
            if not rule:
                flash('Rule not found', 'danger')
                return redirect(safe_referrer())

            # is the rule with a good syntaxe ?
            valide = RuleModel.verify_rule_syntaxe(rule , history.new_content)
            if not valide.ok:
                history.message = "rejected"
                flash('Rule content rejected because Invalide syntax !', 'warning')
                return redirect(f"/rule/detail_rule/{rule.id}")


            if rule:
                rule.to_string = history.new_content
                history.message = "accepted"
                db.session.commit()
                flash('Rule content modified !', 'success')
                return redirect(f"/rule/detail_rule/{rule.id}")

            flash('Error , no rule found !', 'danger')
            return redirect(safe_referrer())
        if decision == 'rejected':
            rule = RuleModel.get_rule(history.rule_id)
            if rule:
                history.message = "rejected"
                db.session.commit()
        flash('No change for the rule !', 'success')
        return redirect('/rule/update_github/update_rules_from_github')
    else:
        return render_template("access_denied.html"), 403

#########################################
#    Choose change in updater UUID page #
#########################################
@rule_blueprint.route("/update_github_rule/decision_rule", methods=['GET'])
@login_required
def decision_rule() -> jsonify:
    """Update a rule from github"""
    history_id = request.args.get('rule_id')
    decision = request.args.get('decision')
    sid = request.args.get('sid')
    
    updater = RuleModel.get_updater_result(sid)
    if not updater:
        return {"message": "Session Not found", 'toast_class': "danger-subtle"}, 404

    history_id = as_db_id(history_id)
    history = RuleModel.get_history_rule_by_id(history_id) if history_id else None
    if not history:
        return {"message": "History Not found", 'toast_class': "danger-subtle"}, 404
    rule_ = RuleModel.get_rule(history.rule_id)
    if not rule_:
        return {"message": "Rule Not found", 'toast_class': "danger-subtle"}, 404
    from app.core.db_class.git import RuleStatus
    if not RuleStatus.query.filter_by(rule_id=str(rule_.id), update_result_id=updater.id).first():
        return {"message": "This rule is not part of that update check", 'toast_class': "danger-subtle"}, 404

    if _is_github_manager() or rule_.user_id == current_user.id:
        if decision == 'accepted':
            mess= "Updated successfully"
        elif decision == 'rejected':
            mess= "Rejected successfully"
        else:
            return {"message": "Decision not found", 'toast_class': "danger-subtle"}, 404
        # get the rule associated to the rule statue by rule_id and change the update = false
        success_ , message_ = RuleModel.get_rule_update_from_updater_by_rule_id_and_change_statue(rule_.id, updater.id, mess, updater)

        if not success_:
            return {"message": message_, 'toast_class': "danger-subtle"}, 500

        if message_ == 'Rejected':
            decision = 'rejected'

        if decision == 'accepted':
            rule = RuleModel.get_rule(history.rule_id)
            if rule:
                rule.to_string = history.new_content
                history.message = "accepted"
                db.session.commit()
                return jsonify({
                    "message": "Rule content modified !",
                    "success": True,
                    "toast_class": "success-subtle"
                }), 200

            return jsonify({
                "message": "Error , no rule found !",
                "success": False,
                "toast_class": "danger-subtle"
            }), 500
        if decision == 'rejected':
            rule = RuleModel.get_rule(history.rule_id)
            if rule:
                history.message = "rejected"
                db.session.commit()

        return jsonify({
            "message": "Rule content rejected !",
            "success": True,
            "toast_class": "success-subtle"
        })
    else:
        return jsonify({
            "message": "Access denied !",
            "success": False,
            "toast_class": "danger-subtle"
        }), 403

@rule_blueprint.route("/github/update_github/update_rules_from_github", methods=['GET'])
@login_required
def get_update_page() -> render_template:
    """Redirect to updating interface"""
    return render_ui("rule/update_github/update_rules_from_github.html")


@rule_blueprint.route("/get_all_rules_owner")
@login_required
def get_all_rules_owner():
    search = request.args.get("search", None)
    rule_type = request.args.get("rule_type", None) 
    sourceFilter = request.args.get("source", None) 

    #sources = RuleModel.get_all_rule_sources_by_user()
    rules = RuleModel.get_all_rule_update(search=search , rule_type=rule_type , sourceFilter=sourceFilter)
    return jsonify([{"id": r.id, "title": r.title} for r in rules]), 200


@rule_blueprint.route('/get_all_sources_owner')
@login_required
def get_all_sources_owner():
    try:
        sources = RuleModel.get_all_rule_sources_by_user()

        def simplify_source(src):
            if not src:
                return None

            parsed = urlparse(src)
            if not RuleModel.is_valid_github_url(src):
                return None  # ignore sources that aren't git repositories

            path = parsed.path
            if path:
                clean_path = path.rstrip('.git').strip('/')
                return clean_path
            return None

        # Simplify and filter out non-GitHub or invalid sources
        simplified_sources = [
            simplified for s in sources
            if (simplified := simplify_source(s)) is not None
        ]

        return jsonify(simplified_sources)

    except Exception as e:
        return jsonify({'error': internal_error(e)}), 500


@rule_blueprint.route("/update_to_check", methods=['GET'])
def get_update_to_check():
    """Return the number of rule updates pending for validation"""
    if current_user.is_authenticated:
        count = RuleModel.get_update_pending()
    else:
        count = 0
    return jsonify({"count": count}), 200

@rule_blueprint.route("/get_license", methods=['GET'])
@login_required
def get_license() -> jsonify:
    """Import license"""
    licenses = []
    with open("app/features/rule/utils/import_licenses/licenses.txt", "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                licenses.append(line)
    return jsonify({"licenses": licenses})



@rule_blueprint.route("/how_validation_works")
def how_validation_works() -> render_template:
    """Public explainer for the errors/warnings shown on a rule's detail
    page — what validate() actually checks, and why a rule can be valid
    (accepted) while still showing format/documentation suggestions."""
    return render_template("rule/rule_validation_how_it_works.html")


#################
#   Bad rule    #
#################

@rule_blueprint.route("/bad_rules_summary")
@login_required
def bad_rules_summary() -> render_template:
    """Get the bad rules page"""
    return render_ui("rule/bad_rules_summary.html")

@rule_blueprint.route("/get_bad_rule")
@login_required
def get_bad_rule() -> jsonify:
    """Get all the bad rules ( rule with incorrect format)"""
    page = request.args.get('page', 1, type=int)
    bad_rules = BadRuleModel.get_bad_rules_page(page)
    total_rules = BadRuleModel.get_count_bad_rules_page()
    if bad_rules:
        rules_list = list()
        for rule in bad_rules:
            u = rule.to_json()
            rules_list.append(u)
        return {"rules": rules_list  , "user": current_user.first_name, "total_pages": bad_rules.pages, "total_rules": total_rules} 
    return {"message": "No Rule"}, 404

@rule_blueprint.route("/get_bads_rules_page_filter", methods=["GET"])
@login_required
def get_bads_rules_page_filter():
    """Get all the bad rules with filter and pagination."""
    params = request.args
    # page = request.args.get('page', 1, type=int)
    # search = request.args.get('search', '', type=str)
    # search_field = request.args.get('search_field', 'all', type=str)
    # error_messages = request.args.get('error_messages', '', type=str)
    # sources = request.args.get('sources', '', type=str)
    # rule_types = request.args.get('rule_types', '', type=str)
    # licenses = request.args.get('licenses', '', type=str)
    # user_id = request.args.get('user_id', type=int)

    paginated, total_rules = BadRuleModel.get_filtered_bad_rules_query(params=params)
   

    return jsonify({
        "rule": [r.to_json() for r in paginated.items],
        "total_rules": total_rules,
        "total_pages": paginated.pages,
        "user": current_user.first_name
    })

def _ai_fix_available_for(bad_rule) -> bool:
    """Gate for the "Try AI fix" button — off when the rule_fixer agent is
    disabled instance-wide, and restricted to YARA only for now: the prompt
    (rule_fixer_agent.py) and the fragment/length guard (bad_rule_core.py)
    have only been validated against real YARA rules so far, not the other
    formats' syntax quirks. This also transitively excludes script-based
    formats (Zeek/NSE) — a targeted edit to already-broken code would be
    exactly as dangerous as generating new code from scratch even if it
    were otherwise supported."""
    from app.core.db_class.ai import AIAgentConfig

    if (bad_rule.rule_type or '').lower() != 'yara':
        return False
    cfg = AIAgentConfig.query.filter_by(agent_key='rule_fixer').first()
    return cfg.enabled if cfg else True


def _suggested_dependency_for(bad_rule) -> dict | None:
    """When a YARA bad rule's compile error is an undefined identifier that
    isn't a builtin module/external (see YaraRule.validate's own auto-fix
    loop), it's likely another rule's name — YARA's cross-rule condition
    reference (e.g. `condition: Macho and ...`). Looks for a matching-titled
    rule already on this instance so the edit page can offer to link them
    and recompile together, instead of the user having to track it down
    themselves."""
    if (bad_rule.rule_type or '').lower() != 'yara' or not bad_rule.error_message:
        return None
    from app.features.rule.rule_format.available_format.yara_format import (
        extract_undefined_identifier, find_missing_dependency_rule,
    )
    var_name = extract_undefined_identifier(bad_rule.error_message)
    if not var_name:
        return None
    dep_rule = find_missing_dependency_rule(var_name, bad_rule)
    if not dep_rule:
        return None
    return {
        'var_name':    var_name,
        'rule_id':     dep_rule.id,
        'rule_uuid':   dep_rule.uuid,
        'rule_title':  dep_rule.title,
    }


@rule_blueprint.route('/bad_rule/<int:rule_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_bad_rule(rule_id):
    """Edit a bad rule to correct it"""
    bad_rule = BadRuleModel.get_invalid_rule_by_id(rule_id)
    if bad_rule:
        if _is_github_manager() or current_user.id == bad_rule.user_id:
            ai_fix_available = _ai_fix_available_for(bad_rule) and (
                current_user.is_admin() or current_user.has_permission('ai.use')
            )
            if request.method == 'POST':
                new_content = request.form.get('raw_content')
                # success, error = RuleModel.process_and_import_fixed_rule(bad_rule, new_content )

                success, error , rule = process_and_import_fixed_rule(bad_rule, new_content )

                if success:
                    log_activity(
                        "rule.bad_rule_edited",
                        f"Fixed and imported invalid rule id={rule_id} as rule '{rule.title}' (id={rule.id})",
                        target_type="rule", target_id=rule.id, target_uuid=rule.uuid,
                        extra={"bad_rule_id": rule_id},
                        is_public=False,
                    )
                    flash("Rule fixed and imported successfully.", "success")
                    #return redirect(url_for('rule.bad_rules_summary'))
                    return redirect(url_for('rule.detail_rule', rule_id=rule.id))
                else:
                    flash(f"Error: {error}", "danger")
                    bad_rule.error_message = error
                    return render_template('rule/edit_bad_rule.html', rule=bad_rule, new_content=new_content,
                                           ai_fix_available=ai_fix_available,
                                           suggested_dependency=_suggested_dependency_for(bad_rule))

            return render_template('rule/edit_bad_rule.html', rule=bad_rule, ai_fix_available=ai_fix_available,
                                   suggested_dependency=_suggested_dependency_for(bad_rule))
        return render_template("access_denied.html")
    return render_template('404.html')


@rule_blueprint.route('/bad_rule/<int:rule_id>/link_dependency', methods=['POST'])
@login_required
def bad_rule_link_dependency(rule_id):
    """Confirms a suggested cross-rule dependency (see
    _suggested_dependency_for above): compiles the bad rule TOGETHER with
    the target rule's own source to confirm the guess, and on success
    imports the bad rule as-is plus records the dependency as a
    RuleRelation('depends_on') — see import_bad_rule_with_dependency."""
    bad_rule = BadRuleModel.get_invalid_rule_by_id(rule_id)
    if not bad_rule:
        return jsonify({"success": False, "error": "Not found."}), 404
    if not (_is_github_manager() or current_user.id == bad_rule.user_id):
        return jsonify({"success": False, "error": "Forbidden."}), 403
    if (bad_rule.rule_type or '').lower() != 'yara':
        return jsonify({"success": False, "error": "Only supported for YARA rules."}), 400

    data = request.get_json(silent=True) or {}
    target_rule_id = data.get('target_rule_id')
    content = data.get('content') or bad_rule.raw_content
    if not target_rule_id:
        return jsonify({"success": False, "error": "target_rule_id required."}), 400

    from app.core.db_class.rule import Rule
    target_rule = Rule.query.get(int(target_rule_id))
    if not target_rule or target_rule.is_deleted:
        return jsonify({"success": False, "error": "Target rule not found."}), 404

    success, error, new_rule = import_bad_rule_with_dependency(bad_rule, content, target_rule, current_user)
    if not success:
        return jsonify({"success": False, "error": error}), 400

    if error == "DUPLICATE_REDIRECT":
        # An active/trashed rule already covers this exact content — the
        # bad_rule entry is already gone (see import_bad_rule_with_dependency),
        # so just point the caller at the real, already-existing rule instead
        # of a dead-end error.
        return jsonify({
            "success": True,
            "redirect": url_for('rule.detail_rule', rule_id=new_rule.id),
            "message": f'This rule already exists: "{new_rule.title}".',
        })

    log_activity(
        "rule.bad_rule_edited",
        f"Fixed and imported invalid rule id={rule_id} as rule '{new_rule.title}' (id={new_rule.id}), "
        f"linked to dependency rule '{target_rule.title}' (id={target_rule.id})",
        target_type="rule", target_id=new_rule.id, target_uuid=new_rule.uuid,
        extra={"bad_rule_id": rule_id, "dependency_rule_id": target_rule.id},
        is_public=False,
    )
    return jsonify({"success": True, "redirect": url_for('rule.detail_rule', rule_id=new_rule.id)})


@rule_blueprint.route('/bad_rule/<int:rule_id>/ai_fix', methods=['POST'])
@login_required
def bad_rule_ai_fix(rule_id):
    """Runs the Rule Fixer agent once against a bad rule's existing content
    and error message, proposing (never applying) a targeted fix — the human
    still has to explicitly click Save on the existing edit form above to
    commit it, same as a manual fix. One-shot: no retry loop, no automatic
    syntax re-validation (see bad_rule_core.py's module docstring).

    Streams newline-delimited JSON events as it progresses — the shared
    "thinking steps" protocol (AI_00_FOUNDATION.md §10): one
    {"type": "step", "stage": ..., "text": "..."} line per stage, then a
    final {"type": "result", ...} line — instead of one response at the end,
    so the "Try AI fix" button doesn't just spin silently, which reads as
    hung, not working."""
    bad_rule = BadRuleModel.get_invalid_rule_by_id(rule_id)
    if not bad_rule:
        return jsonify({"ok": False, "error": "Not found."}), 404
    if not (current_user.is_admin() or current_user.has_permission('ai.use')):
        return jsonify({"ok": False, "error": "Forbidden."}), 403
    if not _ai_fix_available_for(bad_rule):
        return jsonify({"ok": False, "error": "AI fix isn't available for this rule."}), 400

    # The generator body runs later, once werkzeug actually starts iterating
    # the streamed response — by then the request context that created
    # `bad_rule`/`current_user` has already been torn down (stream_with_context
    # pushes a fresh one just for iteration), so anything fetched via the old
    # session is detached. Re-fetch by plain id inside the generator instead
    # of carrying the ORM objects across that boundary.
    bad_rule_id = bad_rule.id
    user_id = current_user.id

    def generate():
        from app.core.db_class.user import User
        fresh_bad_rule = BadRuleModel.get_invalid_rule_by_id(bad_rule_id)
        fresh_user = User.query.get(user_id)
        for event in BadRuleModel.run_ai_fix_streaming(fresh_bad_rule, fresh_user):
            yield json.dumps(event) + "\n"

    # X-Accel-Buffering: no — behind nginx the step events must reach the
    # browser as they are produced, not all at once when the stream ends.
    return Response(stream_with_context(generate()), mimetype='application/x-ndjson',
                    headers={'X-Accel-Buffering': 'no', 'Cache-Control': 'no-cache'})

@rule_blueprint.route('/bad_rule/<int:rule_id>/delete', methods=['GET', 'POST'])
@login_required
def delete_bad_rule(rule_id) -> jsonify:
    """Delete a bad rule (error from import)"""
    bad_rule = BadRuleModel.get_invalid_rule_by_id(rule_id)
    if bad_rule:
        if _is_github_manager() or current_user.id == bad_rule.user_id :
            if request.method == 'POST':
                success = BadRuleModel.delete_bad_rule(rule_id)
                if success:
                    log_activity(
                        "rule.bad_rule_deleted",
                        f"Deleted invalid rule id={rule_id}",
                        extra={"bad_rule_id": rule_id},
                        is_public=False,
                    )
                    return jsonify({"success": True, "message": "Rule deleted!" , "toast_class": "success-subtle"}), 200
            return render_template('rule/edit_bad_rule.html', rule=bad_rule)
        return render_template("access_denied.html")
    return render_template("404.html")
    
@rule_blueprint.route('/bad_rule/delete_all_bad_rule', methods=['GET', 'POST'])
@login_required
def delete_all_bad_rule() -> jsonify:
    """
    Delete bad rules based on the active filters provided in the request.
    If no filters are provided, it clears all bad rules for the user (or all if admin).
    """
    filters = {
        'search': request.args.get('search', '', type=str),
        'search_field': request.args.get('search_field', 'all', type=str),
        'error_messages': request.args.get('error_messages', '', type=str),
        'sources': request.args.get('sources', '', type=str),
        'rule_types': request.args.get('rule_types', '', type=str),
        'user_id': request.args.get('user_id', type=int)
    }

    try:
        deleted_count = BadRuleModel.delete_all_bad_rules(filters)

        if deleted_count is None:
            return jsonify({
                "success": False,
                "toast_class": 'danger',
                "message": "System error during deletion."
            }), 500

        if deleted_count == 0:
             return jsonify({
                "success": True,
                "toast_class": 'info',
                "message": "No rules matched the filters to delete."
            }), 200

        log_activity(
            "rule.bad_rule_deleted",
            f"Bulk deleted {deleted_count} invalid rule(s)",
            extra={"deleted_count": deleted_count, "filters": filters},
            is_public=False,
        )
        return jsonify({
            "success": True,
            "toast_class": 'success',
            "message": f"Successfully deleted {deleted_count} rules!"
        }), 200

    except Exception as e:
        return jsonify({ 
            "success": False,
            "toast_class": 'danger',
            "message": internal_error(e, "System error during deletion.")
        }), 500


@rule_blueprint.route('/bad_rule/delete_list', methods=['POST'])
@login_required
def delete_bad_rule_list() -> jsonify:
    """Bulk-delete a specific set of invalid rules by id — the selection-based
    counterpart to delete_all_bad_rule's filter-based bulk delete, used by
    BadRuleList's mode='manage' bulk bar."""
    data = request.get_json() or {}
    rule_ids = data.get('ids', [])
    if not rule_ids:
        return jsonify({"success": False, "message": "No rules selected.", "toast_class": "danger"}), 400

    deleted_count = BadRuleModel.delete_bad_rules_by_ids(rule_ids)

    log_activity(
        "rule.bad_rule_deleted",
        f"Bulk deleted {deleted_count} invalid rule(s) by selection",
        extra={"bad_rule_ids": rule_ids, "deleted_count": deleted_count},
        is_public=False,
    )
    return jsonify({
        "success": True,
        "toast_class": "success-subtle",
        "message": f"Deleted {deleted_count} rule(s)." if deleted_count else "No matching rules to delete."
    }), 200


@rule_blueprint.route('/get_bad_rules_sources_usage', methods=['GET'])
def get_bad_rules_sources_usage():
    user_id = request.args.get('user_id', type=int)
    
    sources = BadRuleModel.get_sources_usage(user_id)
    
    return sources

# /get_bad_rules_error_messages_usage
@rule_blueprint.route('/get_bad_rules_error_messages_usage', methods=['GET'])
def get_bad_rules_error_messages_usage():
    user_id = request.args.get('user_id', type=int)
    
    error_messages = BadRuleModel.get_error_messages_usage(user_id)
    
    return error_messages
@rule_blueprint.route('/get_bad_rules_licenses_usage', methods=['GET'])
def get_bad_rules_licenses_usage():
    user_id = request.args.get('user_id', type=int)

    licenses = BadRuleModel.get_licenses_usage(user_id)

    return licenses

@rule_blueprint.route('/get_bad_rules_users_usage', methods=['GET'])
@login_required
def get_bad_rules_users_usage():
    """Distinct users with an invalid rule in the given source/format scope —
    feeds BadRuleList's Editor filter dropdown. Admin/GitHub-Manager only: a
    non-admin/non-GitHub-Manager is always scoped to their own invalid rules
    (see get_filtered_bad_rules_query), so a cross-user listing wouldn't be
    usable to them anyway, and it would otherwise leak other users'
    identities/activity for no reason."""
    if not _is_github_manager():
        return jsonify([])
    source    = request.args.get('sources', None, type=str)
    rule_type = request.args.get('rule_types', None, type=str)
    return jsonify(BadRuleModel.get_users_usage(source=source, rule_type=rule_type))


#####################
#   Repport rule    #
#####################

@rule_blueprint.route('/report/<int:rule_id>', methods=['GET', 'POST'])
@login_required
def report(rule_id):
    from flask import redirect
    return redirect(f'/rule/detail_rule/{rule_id}')

@rule_blueprint.route('/get_rule', methods=['GET', 'POST'])
@login_required
def get_rule() -> jsonify:
    """Return the rule info"""
    rule_id = request.args.get('rule_id', 1, type=int)
    rule = RuleModel.get_rule(rule_id)
    if rule :
        return {"rule": rule.to_json(),"success": True}, 200 
    return {"success": False}, 500 

@rule_blueprint.route('/report_rule', methods=['POST'])
@login_required
def report_rule():
    """Legacy endpoint — forward to unified report system."""
    from app.features.report.report_core import create_report, notify_admins, VALID_REASONS
    data      = request.get_json(silent=True) or {}
    rule_id   = data.get('rule_id')
    reason    = (data.get('reason') or '').strip()
    message   = (data.get('message') or '').strip()
    if not rule_id or not reason:
        return jsonify({'success': False, 'message': 'rule_id and reason required',
                        'toast_class': 'danger-subtle'}), 400
    try:
        rpt, is_new = create_report(current_user.id, 'rule', int(rule_id), reason, message)
        if is_new:
            notify_admins(rpt, current_user)
        return jsonify({'success': True, 'message': 'Report submitted.',
                        'toast_class': 'success-subtle'}), 200
    except Exception as e:
        return jsonify({'success': False, 'message': internal_error(e),
                        'toast_class': 'danger-subtle'}), 500

@rule_blueprint.route('/admin/rules_reported', methods=['GET'])
@login_required
def rules_repported():
    from flask import redirect
    return redirect('/report/admin')

@rule_blueprint.route("/repport_to_check")
def repport_to_check():
    from flask import redirect
    return redirect('/report/count')
    

################
#   History    #
################

@rule_blueprint.route("/get_rules_page_history_", methods=['GET'])
def get_rules_page_history_():
    """Get the history of the rule with HTML diff for each version"""
    page = request.args.get('page', type=int)
    rule_id = request.args.get('rule_id', type=int)
    per_page = request.args.get('per_page',5 ,type=int)

    rules = RuleModel.get_history_rule_(page, rule_id, per_page)

    if not rules.items:
        return jsonify({
            "success": True,
            "rule": [],
            "total_pages": None
        }), 200


    result = []
    for rule in rules.items:
        # Safely handle None
        old_content = rule.old_content or ""
        new_content = rule.new_content or ""

        analyzed_by = rule.analyzed_by
        rule_data = {
            "id": rule.id,
            "rule_title": rule.rule_title,
            "analyzed_at": rule.analyzed_at.strftime("%Y-%m-%d %H:%M") if rule.analyzed_at else "",
            "message": RuleModel.humanize_history_message(rule.message),
            "old_content": old_content,
            "new_content": new_content,
            "rule_id": rule.rule_id,
            "success": rule.success,
            "manuel_submit": bool(rule.manuel_submit),
            "analyzed_by_user_id": analyzed_by.id if analyzed_by else None,
            "analyzed_by_name": (f"{analyzed_by.first_name} {analyzed_by.last_name}".strip() if analyzed_by else None),
            "analyzed_by_avatar": (analyzed_by.get_avatar_url() if analyzed_by else None),
            "change_type": rule.change_type,
            "metadata_changes": RuleModel.diff_rule_snapshots(rule.old_snapshot, rule.new_snapshot),
            "version": (rule.new_snapshot or {}).get("version"),      # the rule's own version number then, when recorded
        }
        result.append(rule_data)

    return jsonify({
        "success": True,
        "rule": result,
        "total_pages": rules.pages
    }), 200


@rule_blueprint.route("/get_rule_changes", methods=['GET'])
@login_required
def get_rule_changes() -> jsonify:
    """Pending Updates page's DataTable fetchUrl — page/per_page/search/
    sort/dir/format in, {items, total, total_pages} out."""
    page       = request.args.get('page', 1, type=int)
    per_page   = request.args.get('per_page', 20, type=int)
    search     = request.args.get('search', '', type=str).strip() or None
    sort       = request.args.get('sort', '', type=str).strip() or None
    direction  = request.args.get('dir', 'desc', type=str)
    rule_format = request.args.get('format', '', type=str).strip() or None
    repo       = request.args.get('repo', '', type=str).strip() or None
    state      = request.args.get('state', '', type=str).strip() or None        # v2 filters (the classic page sends neither)
    checked_by = request.args.get('checked_by', None, type=int)

    rules = RuleModel.get_pending_updates_page(
        page=page, per_page=per_page, search=search, rule_format=rule_format,
        sort=sort, direction=direction, repo=repo, state=state, checked_by=checked_by,
    )
    return jsonify({
        "success": True,
        "items": [r.to_json(light=True) for r in rules.items],
        "total": rules.total,
        "total_pages": rules.pages,
    })


@rule_blueprint.route("/update_github/stats", methods=['GET'])
@login_required
def pending_updates_stats() -> jsonify:
    """KPIs of the Pending Updates page (same scope as the list: every
    pending update for an admin, the user's own otherwise)."""
    return jsonify({"success": True, **RuleModel.get_pending_updates_stats()})


@rule_blueprint.route("/update_github/facet", methods=['GET'])
@login_required
def pending_updates_facet() -> jsonify:
    """One filter's values with their count (format, repo, state, who), among the pending updates matching the
    page's other filters — the filter menus of the v2 Pending updates page only offer what exists."""
    field = request.args.get('field', 'format', type=str)
    filters = {k: (request.args.get(k, '', type=str).strip() or None) for k in ('search', 'format', 'repo', 'state')}
    filters['who'] = request.args.get('checked_by', None, type=int)
    return jsonify({"success": True, "items": RuleModel.pending_updates_facet(field, filters)})


@rule_blueprint.route("/update_github/repos", methods=['GET'])
@login_required
def pending_updates_repos() -> jsonify:
    """Repositories with pending updates (same scope as the list)."""
    return jsonify({"success": True, "repos": RuleModel.get_pending_updates_by_repo()})


# Above this count, a bulk decision (accept/reject/delete) runs as a
# background job instead of inline in the request — large enough that an
# inline loop could plausibly time out the request, small enough that most
# everyday selections (a page, a search-narrowed batch) still get an
# immediate result with no job/polling UI at all.
_PENDING_UPDATES_BULK_JOB_THRESHOLD = 100


@rule_blueprint.route("/update_github/bulk_decision", methods=['POST'])
@login_required
def bulk_pending_update_decision() -> jsonify:
    """Bulk Accept/Reject/Delete for the Pending Updates page. `ids` is
    either an explicit list of RuleUpdateHistory ids, or the string 'ALL'
    meaning every entry currently matching search/format (DataTable's
    "select all N items matching this filter" flow) — resolved server-side
    against the same filters, never trusting a client-supplied count."""
    data   = request.get_json(silent=True) or {}
    action = (data.get('action') or '').strip()
    ids    = data.get('ids')
    search = (data.get('search') or '').strip() or None
    rule_format = (data.get('format') or '').strip() or None

    if action not in ('accept', 'reject', 'delete'):
        return jsonify({"success": False, "message": "Invalid action."}), 400

    if ids == 'ALL':
        ids = RuleModel.get_pending_updates_ids(search=search, rule_format=rule_format,
                                                repo=(data.get('repo') or '').strip() or None,
                                                state=(data.get('state') or '').strip() or None,
                                                checked_by=int(data['checked_by']) if str(data.get('checked_by') or '').isdigit() else None)
    elif isinstance(ids, list):
        ids = [int(i) for i in ids if str(i).isdigit()]
    else:
        return jsonify({"success": False, "message": "ids must be a list or 'ALL'."}), 400

    if not ids:
        return jsonify({"success": False, "message": "Nothing matched — no pending update(s) to update."}), 400

    if len(ids) > _PENDING_UPDATES_BULK_JOB_THRESHOLD:
        from app.features.jobs.jobs_core import create_job
        job = create_job(
            job_type='pending_update_history_bulk_decision',
            payload={'action': action, 'ids': ids},
            label=f"{action.capitalize()} {len(ids)} pending update(s)",
            created_by=current_user.id,
            total=len(ids),
        )
        if not job:
            return jsonify({"success": False, "message": "Failed to queue job."}), 500
        log_activity('rule.quick_meta', f"Queued bulk {action} of {len(ids)} pending update(s)",
                     extra={"action": action, "count": len(ids)}, is_public=False)
        return jsonify({"success": True, "job": job.to_json()})

    action_fn = {
        'accept': RuleModel.accept_update_history,
        'reject': RuleModel.reject_update_history,
        'delete': RuleModel.delete_update_history,
    }[action]

    done = 0
    for history_id in ids:
        ok = action_fn(history_id)
        ok = ok[0] if isinstance(ok, tuple) else ok
        if ok:
            done += 1

    log_activity('rule.quick_meta', f"Bulk {action} of {done}/{len(ids)} pending update(s)",
                 extra={"action": action, "count": done}, is_public=False)
    return jsonify({"success": True, "message": f"{done}/{len(ids)} {action}ed.", "done": done})




####################
#   Rule formats   #
####################

@rule_blueprint.route("/replace_format_rule", methods=["POST"])
@login_required
def replace_format_rule():
    """Replace format for multiple rules"""
    if not current_user.is_admin():
        return render_template("access_denied.html")

    current_format = request.form.get("current_format")
    new_format = request.form.get("new_format")

    if not current_format or not new_format:
        flash("Both fields are required.", "warning")
        return redirect(url_for("rule.manage_format_rule"))
    
    if current_format == new_format:
        flash("Current format and new format cannot be the same.", "warning")
        return redirect(url_for("rule.manage_format_rule"))
    

    if not RuleModel.exists_format_in_rules(current_format):
        flash(f"Current format '{current_format}' does not exist.", "warning")
        return redirect(url_for("rule.manage_format_rule"))


    # update rules
    updated_count = RuleModel.replace_rule_format(current_format, new_format)

    if updated_count is None:
        flash("Error occurred while updating formats.", "error")
    else:
        log_activity(
            "admin.replace_format",
            f"Replaced format '{current_format}' → '{new_format}' on {updated_count} rule(s)",
            extra={"old_format": current_format, "new_format": new_format, "updated_count": updated_count},
            is_public=False,
        )
        flash(f"{updated_count} rule(s) updated from '{current_format}' to '{new_format}'.", "success")
    return redirect(url_for("rule.manage_format_rule"))


@rule_blueprint.route("/formats_data_table", methods=['GET'])
def formats_data_table():
    """Paginated + searchable format list for the admin component."""
    from app.core.db_class.rule import FormatRule
    page     = request.args.get('page', 1, type=int)
    per_page = min(request.args.get('per_page', 20, type=int), 100)
    search   = (request.args.get('search', '') or '').strip()
    sort_by  = request.args.get('sort', 'creation_date')
    sort_dir = request.args.get('dir', 'desc')
    from sqlalchemy import asc, desc
    query = FormatRule.query
    if search:
        query = query.filter(FormatRule.name.ilike(f'%{search}%'))
    _sort_map = {'creation_date': FormatRule.creation_date, 'name': FormatRule.name, 'id': FormatRule.id}
    sort_col  = _sort_map.get(sort_by, FormatRule.creation_date)
    query     = query.order_by(desc(sort_col) if sort_dir == 'desc' else asc(sort_col))
    pagination = query.paginate(page=page, per_page=per_page, error_out=False)
    return jsonify({
        'items': [f.to_json() for f in pagination.items],
        'total': pagination.total,
        'total_pages': pagination.pages,
    })


@rule_blueprint.route("/create_format_json", methods=['POST'])
@login_required
def create_format_json():
    """JSON endpoint to create a new rule format."""
    if not current_user.is_admin():
        return jsonify(success=False, message="Access denied"), 403
    data           = request.get_json(silent=True) or {}
    format_name    = (data.get('name') or '').strip()
    can_be_execute = bool(data.get('can_be_execute', False))
    if not format_name:
        return jsonify(success=False, message="Format name is required"), 400
    success, message = RuleModel.add_format_rule(format_name, current_user.id, can_be_execute)
    if success:
        log_activity(
            "tag.create",
            f"Created rule format '{format_name}'",
            extra={"format_name": format_name, "can_be_execute": can_be_execute},
            is_public=False,
        )
    return jsonify(success=success, message=message), (200 if success else 409)


@rule_blueprint.route("/rename_format_json", methods=['POST'])
@login_required
def rename_format_json():
    """JSON endpoint to rename a format across all rules."""
    if not current_user.is_admin():
        return jsonify(success=False, message="Access denied"), 403
    data           = request.get_json(silent=True) or {}
    current_format = (data.get('current_format') or '').strip()
    new_format     = (data.get('new_format') or '').strip()
    if not current_format or not new_format:
        return jsonify(success=False, message="Both fields are required"), 400
    if current_format == new_format:
        return jsonify(success=False, message="New name must differ from the current name"), 400
    updated = RuleModel.replace_rule_format(current_format, new_format)
    log_activity(
        "admin.replace_format",
        f"Renamed format '{current_format}' → '{new_format}' on {updated} rule(s)",
        extra={"old_format": current_format, "new_format": new_format, "updated_count": updated},
        is_public=False,
    )
    return jsonify(success=True, message=f"{updated} rule(s) updated from '{current_format}' to '{new_format}'.", updated=updated)


@rule_blueprint.route("/get_rules_formats", methods=['GET'])
def get_rules_format() -> dict:
    # asked by most pages and counts every rule: from the shared cache, new key on any change of
    # a rule (cache_versions) or of the formats themselves (added, renamed, removed)
    from app.core.db_class.rule import FormatRule
    known = sorted((f.id, f.name) for f in FormatRule.query.all())
    formats = cached_value(rules_key('formats', known), RuleModel.get_all_rule_format, timeout=600)
    if formats:
        return {"success": True, "formats": formats, "length": len(formats)}, 200
    return {"message": "No formats"}, 404

@rule_blueprint.route("/get_last_cve_rules", methods=['GET'])
def get_last_cve_rules() -> dict:
    rules = RuleModel.get_last_cve_rules()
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
        from app.core.db_class.rule import RuleVote as _RV2
        votes_map2 = {v.rule_id: v.vote_type for v in _RV2.query.filter(
            _RV2.rule_id.in_(rule_ids), _RV2.user_id == current_user.id
        ).all()}
        for item in serialized:
            item['user_vote'] = votes_map2.get(item['id'])
    else:
        for item in serialized:
            item['user_vote'] = None

    return {"success": True, "rules": serialized, "length": len(serialized)}, 200


# ── One-time health check for issue #61 (docs/design/suricata_sagan_rework.md):
# scans every format='suricata' rule through the tightened SuricataRule.
# validate() and buckets it as ok / should-be-sagan / genuinely-broken, so an
# admin can act on each bucket with one click instead of guessing. Temporary
# admin tool — remove once the migration has been run on a given instance.
@rule_blueprint.route("/admin/suricata_audit/run", methods=['POST'])
@login_required
def suricata_audit_run() -> jsonify:
    if not current_user.is_admin():
        return jsonify({"success": False, "message": "Forbidden"}), 403

    from app.features.jobs.jobs_core import create_job
    job = create_job(
        job_type='audit_suricata_rules',
        payload={},
        label="Audit Suricata rules (issue #61)",
        created_by=current_user.id,
    )
    if not job:
        return jsonify({"success": False, "message": "Failed to queue job."}), 500

    log_activity('admin.settings_changed', "Queued a Suricata rule audit (issue #61)", is_public=False)
    return jsonify({"success": True, "job": job.to_json()})


@rule_blueprint.route("/admin/suricata_audit/result/<string:job_uuid>", methods=['GET'])
@login_required
def suricata_audit_result(job_uuid) -> jsonify:
    if not current_user.is_admin():
        return jsonify({"success": False, "message": "Forbidden"}), 403

    from app.core.db_class.job import BackgroundJob
    job = BackgroundJob.query.filter_by(uuid=job_uuid, job_type='audit_suricata_rules').first()
    if not job:
        return jsonify({"success": False, "message": "Job not found."}), 404
    if job.status != 'done':
        return jsonify({"success": False, "message": f"Job is {job.status}, not done yet."}), 400

    payload = job.payload or {}
    sagan_ids  = payload.get('sagan_ids') or []
    broken_ids = payload.get('broken_ids') or []
    return jsonify({
        "success": True,
        "ok_count":     payload.get('ok_count', 0),
        "sagan_ids":    sagan_ids,
        "broken_ids":   broken_ids,
        "sagan_count":  len(sagan_ids),
        "broken_count": len(broken_ids),
    })


@rule_blueprint.route("/admin/suricata_deep_validate/run", methods=['POST'])
@login_required
def suricata_deep_validate_run() -> jsonify:
    """Trigger a bounded batch of real-engine deep validation (issue #61
    suggestion #1) — see docs/design/suricata_language_server_integration.md.
    `limit` is admin-chosen (capped at 5000 server-side) rather than the
    whole corpus: each rule is a real Suricata subprocess run
    (~0.5-5s), so a run against all ~86k rules would take hours — an
    admin runs this in bounded batches instead, reviewing between runs."""
    if not current_user.is_admin():
        return jsonify({"success": False, "message": "Forbidden"}), 403

    from app.features.rule.rule_format.deep_validate import is_deep_validation_configured
    if not is_deep_validation_configured():
        return jsonify({"success": False, "message": "Deep validation is not configured on this instance."}), 400

    data  = request.get_json(silent=True) or {}
    limit = min(int(data.get('limit') or 500), 5000)

    from app.features.jobs.jobs_core import create_job
    job = create_job(
        job_type='deep_validate_suricata_rules',
        payload={'limit': limit},
        label=f"Deep validate up to {limit} Suricata rule(s) (real engine)",
        created_by=current_user.id,
    )
    if not job:
        return jsonify({"success": False, "message": "Failed to queue job."}), 500

    log_activity('admin.settings_changed', f"Queued a real-engine deep validation batch (limit={limit})", is_public=False)
    return jsonify({"success": True, "job": job.to_json()})


@rule_blueprint.route("/admin/suricata_deep_validate/result/<string:job_uuid>", methods=['GET'])
@login_required
def suricata_deep_validate_result(job_uuid) -> jsonify:
    if not current_user.is_admin():
        return jsonify({"success": False, "message": "Forbidden"}), 403

    from app.core.db_class.job import BackgroundJob
    job = BackgroundJob.query.filter_by(uuid=job_uuid, job_type='deep_validate_suricata_rules').first()
    if not job:
        return jsonify({"success": False, "message": "Job not found."}), 404
    if job.status != 'done':
        return jsonify({"success": False, "message": f"Job is {job.status}, not done yet."}), 400

    payload = job.payload or {}
    failed  = payload.get('failed') or []
    return jsonify({
        "success":     True,
        "ok_count":    payload.get('ok_count', 0),
        "failed":      failed,
        "failed_count": len(failed),
    })


@rule_blueprint.route("/admin/suricata_audit/reclassify", methods=['POST'])
@login_required
def suricata_audit_reclassify() -> jsonify:
    """Reclassify the audit's 'should be Sagan' bucket — same job as a
    fresh get_mistagged_suricata_rule_ids() scan, just fed the already-
    computed ids instead of re-scanning the whole corpus."""
    if not current_user.is_admin():
        return jsonify({"success": False, "message": "Forbidden"}), 403

    data = request.get_json(silent=True) or {}
    ids = [int(i) for i in (data.get('ids') or []) if str(i).isdigit()]
    if not ids:
        return jsonify({"success": False, "message": "Nothing to reclassify."}), 400

    from app.features.jobs.jobs_core import create_job
    job = create_job(
        job_type='reclassify_suricata_to_sagan',
        payload={'ids': ids},
        label=f"Reclassify {len(ids)} Suricata rule(s) as Sagan",
        created_by=current_user.id,
        total=len(ids),
    )
    if not job:
        return jsonify({"success": False, "message": "Failed to queue job."}), 500

    log_activity('admin.settings_changed', f"Queued reclassification of {len(ids)} Suricata rule(s) as Sagan",
                 extra={"count": len(ids)}, is_public=False)
    return jsonify({"success": True, "job": job.to_json()})


@rule_blueprint.route("/admin/suricata_audit/trash", methods=['POST'])
@login_required
def suricata_audit_trash() -> jsonify:
    """Soft-deletes the audit's 'broken' bucket (moved to Trash, not hard-
    deleted — reversible from /rule/trash like any other soft delete). A
    single bulk SQL UPDATE (soft_delete_rule_list), so this runs inline —
    no job needed even for a few hundred rows."""
    if not current_user.is_admin():
        return jsonify({"success": False, "message": "Forbidden"}), 403

    data = request.get_json(silent=True) or {}
    ids = [int(i) for i in (data.get('ids') or []) if str(i).isdigit()]
    if not ids:
        return jsonify({"success": False, "message": "Nothing to trash."}), 400

    import uuid as _uuid
    batch_uuid = str(_uuid.uuid4())
    count = RuleModel.soft_delete_rule_list(ids, current_user.id, batch_uuid=batch_uuid)

    log_activity('admin.settings_changed',
                 f"Moved {count} broken Suricata rule(s) to trash (issue #61 audit)",
                 extra={"count": count, "batch_uuid": batch_uuid}, is_public=False)
    return jsonify({"success": True, "count": count})


# ── SID collision report (issue #61 suggestion #3) — a read-only report,
# not an automatic fix: some collisions are unrelated rules that all reused
# an obvious "example/dev" SID block, so a human picks which rule in each
# group keeps the SID. Safe to run on a live prod instance — it's a single
# GROUP BY query, no bulk write happens unless the admin explicitly trashes
# rows from the report afterwards.
@rule_blueprint.route("/admin/sid_collisions/report", methods=['GET'])
@login_required
def sid_collisions_report() -> jsonify:
    if not current_user.is_admin():
        return jsonify({"success": False, "message": "Forbidden"}), 403
    groups = RuleModel.get_sid_collision_groups()
    total_extra_rows = sum(len(g['rules']) - 1 for g in groups)
    return jsonify({"success": True, "groups": groups, "total_groups": len(groups),
                     "total_extra_rows": total_extra_rows})


@rule_blueprint.route("/admin/sid_collisions/trash", methods=['POST'])
@login_required
def sid_collisions_trash() -> jsonify:
    """Soft-deletes the rule ids a human picked to lose their SID collision
    (moved to Trash, reversible — see /rule/trash)."""
    if not current_user.is_admin():
        return jsonify({"success": False, "message": "Forbidden"}), 403

    data = request.get_json(silent=True) or {}
    ids = [int(i) for i in (data.get('ids') or []) if str(i).isdigit()]
    if not ids:
        return jsonify({"success": False, "message": "Nothing to trash."}), 400

    import uuid as _uuid
    batch_uuid = str(_uuid.uuid4())
    count = RuleModel.soft_delete_rule_list(ids, current_user.id, batch_uuid=batch_uuid)

    log_activity('admin.settings_changed',
                 f"Moved {count} rule(s) to trash (issue #61 SID collision cleanup)",
                 extra={"count": count, "batch_uuid": batch_uuid}, is_public=False)
    return jsonify({"success": True, "count": count})


@rule_blueprint.route("/admin/manage_format_rule", methods=["GET", "POST"])
@login_required
def manage_format_rule() -> render_template:
    if not current_user.is_admin():
        return render_template("access_denied.html")

    from app.features.rule.rule_format.deep_validate import is_deep_validation_configured
    suricata_deep_validation_configured = is_deep_validation_configured()

    from app.features.ui.ui_core import current_ui
    if current_ui() == 'v2':
        from app.core.db_class.rule import FormatRule
        ids = {(f.name or '').strip().lower(): f.id for f in FormatRule.query.all()}
        formats = [{**f, 'id': ids.get(f['key'])} for f in RuleModel.get_formats_overview()]
        return render_template("v2/admin/format.html", formats=formats, deep_validation=suricata_deep_validation_configured)

    form = CreateFormatRuleForm()

    if form.validate_on_submit():
        format_name = form.name.data.strip()
        can_be_execute = form.can_be_execute.data or False

        success, message = RuleModel.add_format_rule(
            format_name=format_name,
            user_id=current_user.id,
            can_be_execute=can_be_execute
        )

        flash(message, "success" if success else "danger")

        if success:
            return render_template("admin/format.html", form=form,
                                   suricata_deep_validation_configured=suricata_deep_validation_configured)

    return render_template("admin/format.html", form=form,
                           suricata_deep_validation_configured=suricata_deep_validation_configured)

@rule_blueprint.route("/get_rules_formats_pages", methods=['GET'])
def get_rules_formats_pages() -> dict:
    """Get the rules formats pages"""
    page = request.args.get('page', type=int, default=1)
    _formats = RuleModel.get_all_rule_format_page(page)

    if _formats.items:  
        return {
            "success": True,
            "rules_formats": [f.to_json() for f in _formats.items],
            "total_rules_formats": _formats.pages
        }, 200
    return {"message": "No formats"}, 404


@rule_blueprint.route('/delete_format_rule', methods=['GET', 'POST'])
@login_required
def delete_format_rule():
    id = request.args.get('id', type=int)
    if not current_user.is_admin():
        return jsonify(success=False, message="Access denied"), 403

    format_rule = RuleModel.get_rule_format_with_id(id)
    if not format_rule:
        return jsonify(success=False, message="Format not found"), 404
    
    rule_with_this_format = RuleModel.get_all_rule_with_this_format(format_rule.name)
    if rule_with_this_format:
        for rule in rule_with_this_format:
            rule.format = "No format"
    else:
        {"message": "Failled to change format",
            "success": False,
            "toast_class": "danger-subtle"}, 500
    

    success = RuleModel.delete_format(id)
    if success:
        return {"success": True,
                "message": "Format delete",
                "toast_class": "success-subtle"
            }, 200
    return {"message": "Failled to delete format",
            "success": False,
            "toast_class": "danger-subtle"}, 500

#
#   First attempt to parse all the rule in a github project (YARA)
#
#   to add and fix :
#       - import module on the top of the rule (pe)
#       - import licence and url in the parse_meta method (use **kwargs to give them)
#       - comment bug (found a solution to not mix a rule corp and a comment section)
#       - external variable ?
#
@rule_blueprint.route("/analyze_content", methods=['POST'])
@login_required
def analyze_rule_content():
    """Read a pasted rule without saving it: format (detected unless given), validity + errors,
    metadata found in its text, existing copy — the create page fills its form from this
    (rule_analyze_core.py). Body JSON: {content, format?, original_uuid?, title?, description?, several?} — title / uuid / description from the form, for the duplicate check before creating."""
    from app.features.rule.rule_analyze_core import analyze
    data = request.get_json(silent=True) or {}
    content = data.get("content")
    if not isinstance(content, str):
        return jsonify({"errors": ["Paste a rule first."]}), 400
    fmt = data.get("format") if isinstance(data.get("format"), str) else None
    uuid_ = data.get("original_uuid") if isinstance(data.get("original_uuid"), str) else None
    title = data.get("title") if isinstance(data.get("title"), str) else None
    description = data.get("description") if isinstance(data.get("description"), str) else None
    if data.get("several") is True and not fmt:          # the starting page: a paste may hold many rules
        from app.features.rule.rule_paste_core import analyze_paste
        many = analyze_paste(content, current_user)
        if many:
            return jsonify(many)
    return jsonify(analyze(content, fmt, current_user, original_uuid=uuid_, title=title, description=description))


@rule_blueprint.route("/create_pasted", methods=['POST'])
@login_required
def create_pasted_rules():
    """Create rules of a paste (rule_paste_core): {rules: [{content, format, title?, license?}]}, in the
    order given — the page sends them a few at a time to show the progress. One answer per rule."""
    from app.features.rule.rule_paste_core import create_pasted, max_rules
    entries = (request.get_json(silent=True) or {}).get("rules")
    if not isinstance(entries, list) or not entries or not all(isinstance(e, dict) for e in entries):
        return jsonify({"message": "No rule to create."}), 400
    if len(entries) > max_rules():
        return jsonify({"message": f"At most {max_rules()} rules at once."}), 400
    results = []
    for entry in entries:
        try:
            results.append(create_pasted(entry, current_user))
        except Exception as e:
            db.session.rollback()
            current_app.logger.exception(f"create_pasted failed: {e}")
            results.append({"status": "error", "title": str(entry.get("title") or "")[:200], "message": "It could not be created."})
    if any(r["status"] == "created" for r in results):
        profile = AccountModel.get_or_create_gamification_profile(current_user.id)
        if profile:
            AccountModel.update_rules_owned_gamification(profile.id, current_user.id)
    return jsonify({"results": results})


@rule_blueprint.route("/keep_invalid", methods=['POST'])
@login_required
def keep_invalid_rules():
    """Put rules of a paste that have an error aside in the user's Invalid rules: {rules: [{content, format, title?}]}."""
    from app.features.rule.rule_paste_core import keep_invalid, max_rules
    entries = (request.get_json(silent=True) or {}).get("rules")
    if not isinstance(entries, list) or not entries or len(entries) > max_rules() or not all(isinstance(e, dict) for e in entries):
        return jsonify({"message": f"Between 1 and {max_rules()} rules at once."}), 400
    results = []
    for entry in entries:
        try:
            results.append(keep_invalid(entry, current_user))
        except Exception as e:
            db.session.rollback()
            current_app.logger.exception(f"keep_invalid failed: {e}")
            results.append({"status": "error", "message": "It could not be kept."})
    return jsonify({"results": results})


@rule_blueprint.route("/same_title", methods=['GET'])
@login_required
def same_title_rules():
    """Rules that already have this title, asked while it is typed on the create page (?title=)."""
    from app.features.rule.rule_analyze_core import same_titles
    title = (request.args.get("title") or "").strip()[:500]
    return jsonify({"rules": same_titles(title, current_user) if len(title) >= 3 else []})


@rule_blueprint.route("/parse_rule", methods=['GET','POST'])
@login_required
def parse_rule() -> dict:
    """Parse a single rule to test if it's valid"""
    rule_content = request.form.get('content')
    format = request.form.get('format')
    if not format:
        flash(" Format is required", "danger")
        return redirect(url_for("rule.rule", tab="parse"))

    if not rule_content:
        flash(" Content is required", "danger")
        return redirect(url_for("rule.rule", tab="parse"))
    
    success , message, object_ = parse_rule_by_format(rule_content, current_user, format, None)


    if success == False:
        if object_ is None:
            flash( message , "danger")
            return redirect(url_for("rule.bad_rules_summary"))
        else:
            flash( message , "warning")
            return redirect(url_for("rule.detail_rule", rule_id=object_.id))

    

    flash(f"Rules imported.", "success")
    return redirect(url_for("rule.detail_rule", rule_id=object_.id))


@rule_blueprint.route("/import_from_json", methods=['POST'])
@login_required
def import_rule_from_json():
    """Import a single rule from its pasted JSON export (flat download or the
    detail page's nested "Json" tab — see rule_portable.py).

    Only the rule's own fields, its tags (by name) and ATT&CK techniques are
    read — everything else (id, user_id, votes, status, ...) is ignored.
    `user_id` is never taken from the pasted JSON: add_rule_core() always
    resolves it from the authenticated current_user for a live request,
    exactly like the Manual tab. Syntax validation and content-hash
    dedup reuse the same helpers as Manual/Parse; a uuid-based dedup
    check is added here since add_rule_core() only dedups by content.
    """
    raw = request.form.get('rule_json', '')

    if not raw or not raw.strip():
        flash('Paste the rule JSON first.', 'danger')
        return redirect(url_for('rule.rule', tab='json'))

    if len(raw) > 300_000:
        flash('That JSON is too large to import.', 'danger')
        return redirect(url_for('rule.rule', tab='json'))

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as e:
        flash(f'Invalid JSON: {e.msg} (line {e.lineno}, column {e.colno}).', 'danger')
        return redirect(url_for('rule.rule', tab='json'))

    if not isinstance(parsed, dict):
        flash('The pasted JSON must be a single rule object.', 'danger')
        return redirect(url_for('rule.rule', tab='json'))

    rule_dict, error = normalize_rule_json(parsed)
    if error:
        flash(error, 'danger')
        return redirect(url_for('rule.rule', tab='json'))

    valide, error = verify_syntax_rule_by_format(dict(rule_dict))
    if valide == False:
        flash(error, 'danger')
        return redirect(url_for('rule.rule', tab='json'))

    new_rule, message = create_rule_from_portable(rule_dict, current_user)
    if new_rule:
        profil_game_user = AccountModel.get_or_create_gamification_profile(current_user.id)
        if profil_game_user:
            AccountModel.update_rules_owned_gamification(profil_game_user.id, current_user.id)
        flash('Rule imported from JSON!', 'success')
        return redirect(url_for('rule.detail_rule', rule_id=new_rule.id))
    elif isinstance(message, str) and message.startswith("TRASH_CONFLICT:"):
        parts   = message.split(":", 3)
        t_uuid  = parts[1] if len(parts) > 1 else ''
        t_id    = parts[2] if len(parts) > 2 else ''
        t_title = parts[3] if len(parts) > 3 else 'deleted rule'
        flash(f'TRASH_CONFLICT:{t_uuid}:{t_id}:{t_title}', 'warning')
        return redirect(url_for('rule.rule', tab='json'))
    elif isinstance(message, str) and (message.startswith("DUPLICATE:") or message.startswith("UUID_DUPLICATE:")):
        # An active rule with this exact content (or the same uuid) already
        # exists — go straight to it instead of leaving the user with a
        # dead-end error.
        is_uuid_dup = message.startswith("UUID_DUPLICATE:")
        parts    = message.split(":", 3)
        dup_id   = parts[2] if len(parts) > 2 else ''
        dup_title = parts[3] if len(parts) > 3 else 'this rule'
        reason = 'this UUID' if is_uuid_dup else 'this exact content'
        if dup_id.isdigit():
            flash(f'A rule with {reason} already exists: "{dup_title}".', 'info')
            return redirect(url_for('rule.detail_rule', rule_id=int(dup_id)))
        flash(f'A rule with {reason} already exists: "{dup_title}".', 'danger')
        return redirect(url_for('rule.rule', tab='json'))
    else:
        flash(message, 'danger')
        return redirect(url_for('rule.rule', tab='json'))


@rule_blueprint.route("/import_from_json/preview", methods=['POST'])
@login_required
def preview_rule_from_json():
    """What /import_from_json would create from this JSON — nothing written."""
    raw = (json_object() or {}).get('rule_json', '')
    if not isinstance(raw, str) or not raw.strip():
        return jsonify({"success": False, "message": "Paste the rule JSON first."}), 400
    if len(raw) > 300_000:
        return jsonify({"success": False, "message": "That JSON is too large to import."}), 400
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as e:
        return jsonify({"success": False, "message": f"Invalid JSON: {e.msg} (line {e.lineno}, column {e.colno})."}), 400
    rule_dict, error = normalize_rule_json(parsed)
    if error:
        return jsonify({"success": False, "message": error}), 400
    preview = preview_rule(rule_dict)
    existing = preview.get('existing')
    if existing and existing.get('kind') != 'trash':     # what this user may do with the copy (claim, edit)
        from app.features.rule.rule_analyze_core import ownership
        copy = RuleModel.get_rule(existing['id'])
        if copy:
            existing.update(ownership(copy, current_user))
    return jsonify({"success": True, "preview": preview})


@rule_blueprint.route("/get_github_branches", methods=['GET'])
@login_required
def get_repo_branches():
    url = request.args.get('url', '').strip()
    if not url:
        return jsonify({'success': False, 'branches': [], 'error': 'No URL provided.'}), 400
    # Asking an arbitrary server is reserved to the people allowed to import
    # (a plain user could otherwise make this server probe internal hosts);
    # everyone else gets branch suggestions for well-known git hosts only.
    from app.features.rule.rule_format.utils_format.git_provider import is_known_git_host, split_repo_url
    if not (current_user.is_admin() or current_user.has_permission('github.manage')) \
            and not is_known_git_host(split_repo_url(url)[0]):
        return jsonify({'success': False, 'branches': [], 'error': 'Branch suggestions are only available for known git hosts.'}), 200
    if not valider_repo_github(url, is_generic_source=True):
        return jsonify({'success': False, 'branches': [], 'error': 'A repository link needs its owner and its name: https://github.com/owner/repository'}), 200
    if _hidden_repo(url):
        return jsonify({'success': False, 'branches': [], 'error': 'Repository not found or is private.'}), 200
    branches, error = get_github_branches(url)
    if error:
        return jsonify({'success': False, 'branches': [], 'error': error}), 200
    return jsonify({'success': True, 'branches': branches}), 200


def _import_force_format(value):
    """A rule format name chosen at import for files no format recognises by their extension (issue #9) —
    only a format this instance knows, else None."""
    from app.features.rule.rule_format.main_format import load_all_rule_formats
    from app.features.rule.rule_format.abstract_rule_type.rule_type_abstract import RuleType
    value = (value or '').strip().lower() if isinstance(value, str) else ''
    if not value:
        return None
    load_all_rule_formats()
    known = {(cls().format or '').lower() for cls in RuleType.__subclasses__()}
    return value if value in known else None


@rule_blueprint.route("/import_rules_from_github", methods=['POST'])
@login_required
def import_rules_from_github():
    """
    Clone or access a GitHub repo, then test all YARA rules in it,
    creating rules and classifying bad rules automatically.

    The clone/scan/import all happen in a background thread — this view
    only validates the URL and returns a session_uuid right away, so the
    caller can redirect to the loading page immediately instead of being
    stuck waiting (potentially minutes, for a big repo) on this request.
    """
    if not _is_github_manager():
        return {"message": "Admin access required. Non-admins can submit a proposal instead.", "toast_class": "danger-subtle"}, 403
    try:
        data = json_object()
        if not all(isinstance(data.get(k), (str, type(None))) for k in ('url', 'license', 'branch')):
            return {"message": "url, license and branch must be text.", "toast_class": "danger-subtle"}, 400
        repo_url = data.get('url')
        selected_license = data.get('license')
        branch = (data.get('branch') or '').strip() or None
        is_generic_source = bool(data.get('is_generic_source'))

        verif = valider_repo_github(repo_url, is_generic_source=is_generic_source)
        if not verif:
            return {"message": "This is not the link of a repository: it needs its owner and its name, like https://github.com/owner/repository.", "toast_class": "danger-subtle"}, 400

        info = {"origin": "github", "url": repo_url, "repo_url": repo_url}
        if branch:
            info['branch'] = branch
        force_format = _import_force_format(data.get('force_format'))
        if force_format:
            info['force_format'] = force_format      # files with no / an unknown extension (#9)

        session_th = SessionModel.Session_class(None, current_user, info)
        SessionModel.sessions.append(session_th)

        app_obj = current_app._get_current_object()
        user_obj = current_user._get_current_object()

        def _run_github_import():
            with app_obj.app_context():
                try:
                    # user_obj was loaded on the request's own (now-torn-down)
                    # session — re-merge it into this thread's fresh session
                    # before touching any attribute (id, username, …), same
                    # as Session_class.process() already does for its own
                    # worker thread. Skipping this raises DetachedInstanceError
                    # on first attribute access, which used to abort the whole
                    # import (surfaced to the loading page as "Import failed").
                    local_user = db.session.merge(user_obj)

                    repo_dir, _ = clone_or_access_repo(repo_url, branch=branch, is_generic_source=is_generic_source)
                    if not repo_dir:
                        raise Exception("Failed to clone or access the repository.")

                    if is_generic_source:
                        full_info = generic_repo_metadata(repo_url, selected_license, local_user)
                    else:
                        full_info = github_repo_metadata(repo_url, selected_license)
                    if branch:
                        full_info['branch'] = branch
                    session_th.repo_dir = repo_dir
                    session_th.info = full_info

                    session_th.start(app_obj=app_obj, user_obj=local_user)   # also queues the source's details

                    try:
                        from app.features.notification.notification_core import notify_admins_session_started
                        notify_admins_session_started(
                            user         = local_user,
                            session_type = 'github_import',
                            session_uuid = session_th.uuid,
                            label        = f'Git import running — {repo_url}',
                            link         = '/rule/github/manage',
                        )
                    except Exception as _e:
                        print(f"[rule] notify_admins_session_started (import) error: {_e}")

                    branch_label = f" (branch: {branch})" if branch else ""
                    log_activity("github.import_started",
                                 f"Started Git import from '{repo_url}'{branch_label}",
                                 target_type="github_import",
                                 target_uuid=session_th.uuid,
                                 extra={"url": repo_url, "branch": branch},
                                 is_public=True,
                                 icon="fa-brands fa-github",
                                 actor_id=local_user.id)
                except Exception as e:
                    session_th.error = str(e)
                    session_th.phase = 'error'

        Thread(target=_run_github_import, daemon=True).start()

        return {"message": "Go !", "toast_class": "success-subtle", "session_uuid": session_th.uuid}, 201
    except Exception as e:
        return {"message": f"An error occurred during import: {str(e)}", "toast_class": "danger-subtle"}, 400
    
# one rule file sent instead of a .zip (a bundle of rules in one .yar / .rules can be big)
_SINGLE_FILE_MAX = 20 * 1024 * 1024


def _save_single_rule_file(upload, dest_dir, force_format):
    """One rule file sent to the import instead of a .zip: written alone in dest_dir, so the same scan
    reads it. (format to force or None, None), or (None, error answer). A format is only forced when the
    extension says nothing: the user's choice, else the one recognised in the content."""
    from app.features.rule.rule_analyze_core import detect, known_formats
    from app.features.rule.rule_format.format_catalog import get_format_info
    from werkzeug.utils import secure_filename

    def refuse(message, **more):
        return None, ({"message": message, "toast_class": "danger-subtle", **more}, 400)

    stem, ext = os.path.splitext(secure_filename(upload.filename or ''))
    ext = ext.lower()                    # RULE.YAR is a .yar
    name = stem + ext
    formats = known_formats()
    claimed = any(f.get_rule_files(name) for f in formats.values())
    # only the extensions of the rule formats (setting formats.catalog), whatever the content says
    listed = {e.lower() for f in formats for e in get_format_info(f).get('extensions') or []}
    if not stem or not (claimed or ext in listed):
        return refuse(f"{ext} files are not accepted." if ext else "A file without extension is not accepted.", not_a_rule=True)
    data = upload.read(_SINGLE_FILE_MAX + 1)
    if len(data) > _SINGLE_FILE_MAX:
        return refuse("This file is too big (20 MB max): put the rules in a .zip.")
    if not data.strip():
        return refuse("This file is empty.")
    if b'\0' in data:
        return refuse("This is not a text file.", not_a_rule=True)
    if claimed:
        force_format = None
    elif not force_format:
        force_format = detect(data.decode('utf-8', errors='replace')[:500000], formats)[0]
        if not force_format:
            return refuse("Rulezet cannot tell the format of this file.", need_format=True)
    with open(os.path.join(dest_dir, name), 'wb') as f:
        f.write(data)
    return force_format, None


@rule_blueprint.route("/import_rules_from_zip", methods=["POST"])
@login_required
def import_rules_from_zip():
    """
    Import and process the rules of an uploaded ZIP file, or of a single rule file
    (same "zipfile" field). It is put in a temp folder, and processed the same way
    as GitHub repositories were.
    """
    if not _is_github_manager():
        return {"message": "Admin access required.", "toast_class": "danger-subtle"}, 403

    temp_dir = None      # deleted by the session once the import is over, or here if it never starts
    started = False
    try:

        if 'zipfile' not in request.files:
            return {"message": "No ZIP file provided.", "toast_class": "danger-subtle"}, 400

        zip_file = request.files['zipfile']
        selected_license = request.form.get('license')

        if not zip_file:
            return {"message": "No ZIP file provided.", "toast_class": "danger-subtle"}, 400

      
        filename = zip_file.filename
       

        temp_dir = tempfile.mkdtemp(prefix="rules_zip_")
        force_format = _import_force_format(request.form.get('force_format'))
        is_zip = (filename or '').lower().endswith('.zip')

        if not is_zip:
            force_format, refused = _save_single_rule_file(zip_file, temp_dir, force_format)
            if refused:
                return refused
        else:
            with zipfile.ZipFile(zip_file) as z:
                total_size = sum(m.file_size for m in z.infolist())
                if total_size > 500 * 1024 * 1024:
                    return {"message": "ZIP too large when uncompressed (max 500 MB).", "toast_class": "danger"}, 400
                real_temp = os.path.realpath(temp_dir)
                for member in z.infolist():
                    dest = os.path.realpath(os.path.join(real_temp, member.filename))
                    if not dest.startswith(real_temp + os.sep) and dest != real_temp:
                        return {"message": "Invalid ZIP: path traversal detected.", "toast_class": "danger"}, 400
                z.extractall(temp_dir)

        repo_dir = temp_dir  
        if filename:
            source = filename + " by " + current_user.first_name + " " + current_user.last_name  
        else:
            source = " File uploaded by " + current_user.first_name + " " + current_user.last_name

        info = {
            "origin": "zip_upload",
            "name": os.path.basename(temp_dir),
            "license": selected_license or "Unknown",
            "url": "zip_upload",
            "repo_url": source
        }
        if force_format:
            info['force_format'] = force_format      # files with no / an unknown extension (#9)

        session_th = SessionModel.Session_class(repo_dir, current_user, info)
        # Append before start(): start() spawns the background thread
        # immediately, and a fast-finishing run can reach its own
        # sessions.remove(self) before this line runs otherwise — since
        # removal is a no-op when self isn't in the list yet, the
        # already-finished session then gets appended right after and
        # never gets cleaned up.
        SessionModel.sessions.append(session_th)
        started = True
        session_th.start()

        log_activity("github.import_started",
                     f"Started {'ZIP' if is_zip else 'file'} import '{source}'",
                     target_type="github_import",
                     target_uuid=session_th.uuid,
                     extra={"source": source},
                     is_public=True,
                     icon="fa-solid fa-file-zipper" if is_zip else "fa-solid fa-file-lines")
        return {
            "message": f"{'ZIP' if is_zip else 'File'} uploaded and processing started!",
            "toast_class": "success-subtle",
            "session_uuid": session_th.uuid
        }, 201

    except zipfile.BadZipFile:
        return {"message": "This .zip cannot be opened: the file is damaged or is not a ZIP.", "toast_class": "danger-subtle"}, 400
    except Exception as e:
        return {
            "message": f"Error while importing ZIP: {str(e)}",
            "toast_class": "danger-subtle"
        }, 400
    finally:
        if temp_dir and not started:
            shutil.rmtree(temp_dir, ignore_errors=True)


@rule_blueprint.route("/import_loading/<sid>", methods=['GET'])
@login_required
def import_loading(sid):
    for s in SessionModel.sessions:
        if s.uuid == sid:
            return render_ui("rule/url_github/import_loading.html", sid=sid)
    r = RuleModel.get_importer_result(sid)
    if r:
        return render_ui("rule/url_github/import_loading.html", sid=sid)
    return render_template("404.html"), 404

@rule_blueprint.route("/import_loading_status/<sid>", methods=['GET'])
@login_required
def import_loading_status(sid):
    is_finished = request.args.get('is_finished', 'false', type=str)
    if not is_finished == 'true':
        for s in SessionModel.sessions:
            if s.uuid == sid:
                return jsonify(s.status())
        
    r = RuleModel.get_importer_result(sid)
    if r:
        loc = r.to_json()
        loc["complete"] = loc["total"]
        loc["remaining"] = 0
        # its rules today: still in Rulezet, or deleted since (the page says so instead of an empty list)
        try:
            from sqlalchemy import func
            from app.core.db_class.rule import Rule
            src = (loc.get("info") or {}).get("repo_url")
            if src:
                rows = dict(db.session.query(Rule.is_deleted, func.count(Rule.id)).filter(Rule.source == src).group_by(Rule.is_deleted).all())
                loc["rules_now"], loc["rules_deleted"] = int(rows.get(False, 0)), int(rows.get(True, 0))
        except Exception:
            db.session.rollback()
        
        
        # update the gamification section 
        profil_game_user_ = AccountModel.get_or_create_gamification_profile(r.user_id)
        if profil_game_user_:   
            _ = AccountModel.update_rules_owned_gamification(profil_game_user_.id, r.user_id)

        return loc
    return {"message": "Session Not found", 'toast_class': "danger-subtle"}, 404

@rule_blueprint.route("/import_get_info_session/<sid>", methods=['GET'])
@login_required
def import_get_info_session(sid):
    for s in SessionModel.sessions:
        if s.uuid == sid:
            return jsonify(s.info)
        
    r = RuleModel.get_importer_result(sid)
    if r:
        return json.loads(r.info)
    return {"message": "Session Not found", 'toast_class': "danger-subtle"}, 404

@rule_blueprint.route("/import/<sid>/skipped", methods=['GET'])
@login_required
def import_skipped_rules(sid):
    """The rules an import skipped because Rulezet already had them, with the rule each one matches:
    ?page=&per_page=&q=&format=. The person who ran it, admins and git managers only."""
    live = next((s for s in SessionModel.sessions if s.uuid == sid), None)
    if live is not None:
        owner, items, listed = live.user_id, list(live.skipped_rules), True
    else:
        r = RuleModel.get_importer_result(sid)
        if not r:
            return {"message": "Import not found.", "toast_class": "danger-subtle"}, 404
        owner, items, listed = r.user_id, list(r.skipped_rules or []), r.skipped_rules is not None
    if current_user.id != owner and not _is_github_manager():
        return {"message": "Not your import.", "toast_class": "danger-subtle"}, 403
    q = (request.args.get('q') or '').strip().lower()
    fmt = (request.args.get('format') or '').strip().lower()
    if q:
        items = [i for i in items if q in (i.get('name') or '').lower() or q in (i.get('path') or '').lower() or q in (i.get('rule_title') or '').lower()]
    if fmt:
        items = [i for i in items if (i.get('format') or '').lower() == fmt]
    page = max(1, request.args.get('page', 1, type=int))
    per_page = max(1, min(request.args.get('per_page', 25, type=int), 100))
    return {"listed": listed, "total": len(items), "page": page, "per_page": per_page,
            "skipped": items[(page - 1) * per_page: page * per_page]}, 200


@rule_blueprint.route("/github/manage", methods=['GET'])
@login_required
def manage_github():
    """Open to any logged-in user — shows only their own import/update
    history (see get_importer_list_page/get_updater_list_page). Admins and
    GitHub Managers see everyone's; the Schedule tab and proposal review
    section stay hidden to everyone else (see manage_github.html)."""
    return render_ui("rule/url_github/manage_github.html")


@rule_blueprint.route("/github_proposal_detail/<uuid>", methods=['GET'])
@login_required
def github_proposal_detail_page(uuid):
    from app.features.rule.rule_from_github.proposal import proposal_core as ProposalModel
    proposal = ProposalModel.get_proposal_by_uuid(uuid)
    if not proposal:
        return render_template("404.html"), 404
    if current_user.id != proposal.user_id and not _is_github_manager():
        return render_template("access_denied.html"), 403
    return render_template("rule/url_github/proposal_detail.html", proposal_uuid=uuid)


@rule_blueprint.route("/github/history_github_importer", methods=['GET'])
@login_required
def history_github_importer():
    # Old URL — kept as a permanent redirect so bookmarks/links still work.
    return redirect(url_for('rule.manage_github'), code=301)


@rule_blueprint.route("/history_github_importer/list", methods=['GET'])
@login_required
def history_github_importer_list():
    page = request.args.get('page', 1, type=int)
    per_page = request.args.get('per_page', 20, type=int)
    search = request.args.get('search', '', type=str).strip()
    sort = request.args.get('sort', 'query_date', type=str)
    direction = request.args.get('dir', 'desc', type=str)
    github_importer_list = RuleModel.get_importer_list_page(
        page, per_page, search, sort, direction,
        source=request.args.get('source', '', type=str), host=request.args.get('host', '', type=str),
        user_id=request.args.get('user_id', None, type=int), only=request.args.get('only', '', type=str))
    # who ran each import, read once for the page (the list shows them as user chips)
    from app.core.db_class.user import User
    ids = {g.user_id for g in github_importer_list.items if g.user_id}
    people = {u.id: u for u in User.query.filter(User.id.in_(ids)).all()} if ids else {}

    def row(g):
        d = g.to_json()
        u = people.get(g.user_id)
        d["user_name"] = (u.username or f"{u.first_name or ''} {u.last_name or ''}".strip()) if u else None
        d["user_avatar"] = u.get_avatar_url() if u else None
        return d
    return {"history": [row(g) for g in github_importer_list],
            "total_history": github_importer_list.total,
            "total_pages": github_importer_list.pages}, 200

@rule_blueprint.route("/history_github_importer/facet", methods=['GET'])
@login_required
def history_github_facet():
    """One filter's values with their count (Host, Source, Kind), among the imports / updates that match the
    page's other filters — the filter menus of the Import history page only offer what exists."""
    kind = request.args.get('kind', 'import', type=str)
    field = request.args.get('field', 'host', type=str)
    filters = {k: request.args.get(k, '', type=str) for k in ('search', 'source', 'host', 'mode', 'only')}
    filters['user_id'] = request.args.get('user_id', None, type=int)
    return {"items": RuleModel.history_facet(kind, field, filters)}, 200


@rule_blueprint.route("/history_github_importer/people", methods=['GET'])
@login_required
def history_github_people():
    """Who ran imports (kind=import) or updates (kind=update), with their count — the "Who" filter of the
    Import history page. Managers only (the others see their own history)."""
    if not _is_github_manager():
        return {"items": [], "has_more": False}, 200
    from sqlalchemy import func
    from app.core.db_class.git import ImporterResult, UpdateResult
    from app.core.db_class.user import User
    kind = request.args.get('kind', 'import', type=str)
    q = request.args.get('q', '', type=str).strip().lower()
    offset = max(0, request.args.get('offset', 0, type=int))
    if kind == 'update':
        rows = db.session.query(UpdateResult.user_id, func.count(UpdateResult.id)).group_by(UpdateResult.user_id).all()
        counts = {int(u): n for u, n in rows if str(u or '').isdigit()}
    else:
        rows = db.session.query(ImporterResult.user_id, func.count(ImporterResult.id)).group_by(ImporterResult.user_id).all()
        counts = {int(u): n for u, n in rows if u}
    people = User.query.filter(User.id.in_(list(counts))).all() if counts else []
    items = []
    for u in people:
        name = u.username or f"{u.first_name or ''} {u.last_name or ''}".strip() or f"user {u.id}"
        if q and q not in name.lower():
            continue
        items.append({"value": str(u.id), "label": name, "count": counts[u.id], "user_id": u.id, "avatar": u.get_avatar_url()})
    items.sort(key=lambda i: (-i["count"], i["label"].lower()))
    return {"items": items[offset:offset + 30], "has_more": len(items) > offset + 30}, 200


@rule_blueprint.route("/history_github_importer/find_page", methods=['GET'])
@login_required
def find_history_page():
    """Return the page number where a given session UUID appears in the history."""
    from app.core.db_class.git import ImporterResult, UpdateResult
    uuid_param = request.args.get('uuid', type=str)
    kind       = request.args.get('type', 'import')   # 'import' | 'update'
    per_page   = 20

    if not uuid_param:
        return jsonify({"page": 1})

    if kind == 'import':
        target = ImporterResult.query.filter_by(uuid=uuid_param).first()
        if not target:
            return jsonify({"page": 1})
        rank = ImporterResult.query.filter(ImporterResult.id <= target.id).count()
        page = (rank - 1) // per_page + 1
    else:
        target = UpdateResult.query.filter_by(uuid=uuid_param).first()
        if not target:
            return jsonify({"page": 1})
        if _is_github_manager():
            rank = UpdateResult.query.filter(UpdateResult.id <= target.id).count()
        else:
            rank = UpdateResult.query.filter(
                UpdateResult.id <= target.id,
                UpdateResult.user_id == str(current_user.id)
            ).count()
        page = (rank - 1) // per_page + 1

    return jsonify({"page": max(1, page)})


@rule_blueprint.route("/history_github_importer/delete", methods=['GET'])
@login_required
def history_github_importer_delete():
    if not _is_github_manager():
        return {"message": "Access denied", "toast_class": "danger-subtle"}, 403
    history_github_importer_id = request.args.get('uuid', type=str)
    if not history_github_importer_id:
        return {"message": "Missing uuid", "toast_class": "danger-subtle"}, 400
    success, msg = RuleModel.delete_importer_history(history_github_importer_id)

    if success:
        return {"message": msg, "toast_class": "success-subtle"}, 200
    return {"message": msg, "toast_class": "danger-subtle"}, (404 if msg.endswith("not found") else 500)


@rule_blueprint.route("/import_get_session_running", methods=['GET'])
@login_required
def import_get_session_running():
    """Return the running sessions by uuid and info (admin/GitHub-Manager or user case)"""

    is_admin = _is_github_manager()
    current_user_id = current_user.id

    import_sessions = [
        {"uuid": s.uuid, "info": s.info} 
        for s in SessionModel.sessions
        if is_admin or s.current_user.id == current_user_id
    ]

    update_sessions = [
        {"uuid": s.uuid, "info": s.info} 
        for s in UpdateModel.sessions
        if is_admin or s.current_user.id == current_user_id
    ]

    return {
        "import_sessions": import_sessions,
        "update_sessions": update_sessions
    }


#############
#   Update  #
#############

@rule_blueprint.route("/history_github_updater/list", methods=['GET'])
@login_required
def history_github_updater_list():
    page = request.args.get('page', 1, type=int)
    per_page = request.args.get('per_page', 20, type=int)
    search = request.args.get('search', '', type=str).strip()
    mode = request.args.get('mode', '', type=str)
    sort = request.args.get('sort', 'query_date', type=str)
    direction = request.args.get('dir', 'desc', type=str)
    github_updater_list = RuleModel.get_updater_list_page(
        page, per_page, search, mode, sort, direction,
        host=request.args.get('host', '', type=str), user_id=request.args.get('user_id', None, type=int),
        only=request.args.get('only', '', type=str))
    from app.core.db_class.user import User
    ids = {int(g.user_id) for g in github_updater_list.items if str(g.user_id or '').isdigit()}
    people = {u.id: u for u in User.query.filter(User.id.in_(ids)).all()} if ids else {}

    def row(g):
        d = g.to_json_list()
        u = people.get(int(g.user_id)) if str(g.user_id or '').isdigit() else None
        d["user_name"] = (u.username or f"{u.first_name or ''} {u.last_name or ''}".strip()) if u else None
        d["user_avatar"] = u.get_avatar_url() if u else None
        return d
    return {"history": [row(g) for g in github_updater_list], 
            "total_history": github_updater_list.total, 
            "total_pages": github_updater_list.pages}, 200

@rule_blueprint.route("/update_loading/<sid>", methods=['GET'])
@login_required
def update_loading(sid):
    for s in UpdateModel.sessions:
        if s.uuid == sid:
            return render_template("rule/update_github/update_loading.html", sid=sid)
    r = RuleModel.get_updater_result(sid)
    if r:
        return render_template("rule/update_github/update_loading.html", sid=sid)
    return render_template("404.html"), 404

@rule_blueprint.route("/update_loading_status/<sid>", methods=['GET'])
@login_required
def update_loading_status(sid):
    is_finished = request.args.get('is_finished', 'false', type=str)
    if not is_finished == 'true':
        for s in UpdateModel.sessions:
            if s.uuid == sid:
                return jsonify(s.status())
        
    r = RuleModel.get_updater_result(sid)

    if r:
        loc = r.to_json_list()
        loc["complete"] = loc["total"]
        loc["remaining"] = 0
        return loc
    return {"message": "Session Not found", 'toast_class': "danger-subtle"}, 404


@rule_blueprint.route("/update_loading_status/<sid>/get_news_rules", methods=['GET'])
@login_required
def get_news_rules(sid):
    def _tri(key):
        v = request.args.get(key, '')
        return True if v == 'true' else False if v == 'false' else None

    page = request.args.get('page', 1, type=int)
    paginated = RuleModel.get_updater_result_new_rule_page(
        sid, page=page,
        f_syntax_valid=_tri('syntax_valid'),
        f_accept=_tri('accept'),
        f_error=_tri('error'),
    )

    if not paginated:
        return {"message": "Session not found", "toast_class": "danger-subtle"}, 404
    rules = paginated.items
    rules_list = [rule.to_json() for rule in rules]
    return {
        "rules": rules_list,
        "total_pages": paginated.pages,
        "total_rules": paginated.total,
    }, 200

@rule_blueprint.route("/history_github_updater/delete", methods=['GET'])
@login_required
def history_github_updater_delete():
    if not _is_github_manager():
        return {"message": "Access denied", "toast_class": "danger-subtle"}, 403
    history_github_updater_id = request.args.get('uuid', type=str)
    if not history_github_updater_id:
        return {"message": "Missing uuid", "toast_class": "danger-subtle"}, 400
    success, msg = RuleModel.delete_updater_history(history_github_updater_id)

    if success:
        return {"message": msg, "toast_class": "success-subtle"}, 200
    return {"message": msg, "toast_class": "danger-subtle"}, (404 if msg.endswith("not found") else 500)

@rule_blueprint.route("/update_loading_status/<sid>/get_rules", methods=['GET'])
@login_required
def get_rules(sid):
    def _tri(key):
        v = request.args.get(key, '')
        return True if v == 'true' else False if v == 'false' else None

    page = request.args.get('page', 1, type=int)

    paginated = RuleModel.get_updater_result_rule_page(
        sid, page=page,
        f_update_available=_tri('update_available'),
        f_found=_tri('found'),
        f_error=_tri('error'),
        f_syntax_valid=_tri('syntax_valid'),
    )
    if not paginated :
        return {"message": "Session not found", "toast_class": "danger-subtle"}, 404

    rules = paginated.items

    updates_available = RuleModel.count_updates_available(sid)
    up_to_date        = RuleModel.count_up_to_date(sid)
    not_found          = RuleModel.count_rules_not_found(sid)
    if rules:
        rules_list = [rule.to_json() for rule in rules]
        return {
            "rules": rules_list,
            "total_pages": paginated.pages,
            "total_rules": paginated.total,
            "updates_available": updates_available,
            "up_to_date": up_to_date,
            "not_found": not_found,
        }, 200
    return {
        "rules": [],
        "updates_available": updates_available,
        "up_to_date": up_to_date,
        "not_found": not_found,
    }, 200

# accetped all change associate to a sid
@rule_blueprint.route("/bulk_update_decision/<sid>", methods=['POST'])
@login_required
def bulk_update_decision(sid):
    """Dispatch accept-all or reject-all update as a background job, respecting active filters."""
    updater = RuleModel.get_updater_result(sid)
    if not updater:
        return {'message': 'Session not found', 'toast_class': 'danger-subtle'}, 404
    if not _can_manage_update_session(updater):
        return {"message": "Access denied", "toast_class": "danger-subtle"}, 403
    data   = json_object()
    action = data.get('action')
    if action not in ('accept', 'reject'):
        return {'message': 'Invalid action', 'toast_class': 'danger-subtle'}, 400

    def _tri(k): v = data.get(k); return True if v is True else False if v is False else None

    import app.features.jobs.jobs_core as JobsModel
    verb  = 'Accept' if action == 'accept' else 'Reject'
    label = f"{verb} all pending updates ({sid[:8]}…)"

    # Count up-front so job.total is accurate from the first poll
    rules_preview, preview_count = RuleModel.get_rule_update_list_filtered(
        sid,
        f_found=_tri('f_found'),
        f_error=_tri('f_error'),
        f_syntax_valid=_tri('f_syntax_valid'),
    )
    job_total = max(preview_count, 1)

    job = JobsModel.create_job(
        job_type='bulk_update_decision',
        payload={'sid': sid, 'action': action,
                 'f_found': _tri('f_found'), 'f_error': _tri('f_error'),
                 'f_syntax_valid': _tri('f_syntax_valid')},
        label=label, created_by=current_user.id,
        total=job_total,
    )
    return {'message': f'Background job started: {label}', 'job_id': job.id, 'job_uuid': job.uuid, 'toast_class': 'success-subtle'}, 201


def _owner_param(value):
    """owner_id sent by the page: 'me', a user id, or nothing (automatic)."""
    if value in (None, '', 'auto'):
        return None
    if value == 'me':
        return current_user.id
    return value


@rule_blueprint.route("/new_rules_owner/<sid>", methods=['GET'])
@login_required
def new_rules_owner(sid):
    """Who the new rules of an update session would belong to: may the user choose, and the
    automatic choice (the owner of most rules of that source)."""
    updater = RuleModel.get_updater_result(sid)
    if not updater:
        return {'message': 'Session not found', 'toast_class': 'danger-subtle'}, 404
    source = RuleModel.updater_source_url(updater)
    me = {'id': current_user.id, 'name': f"{current_user.first_name or ''} {current_user.last_name or ''}".strip()}
    return {'can_choose': RuleModel.can_choose_new_rule_owner(current_user), 'source': source,
            'suggestion': RuleModel.source_owner_suggestion(source), 'me': me}, 200


@rule_blueprint.route("/bulk_new_rules_decision/<sid>", methods=['POST'])
@login_required
def bulk_new_rules_decision(sid):
    """Dispatch add-all or reject-all new rules as a background job."""
    if not _is_github_manager():
        return {"message": "Access denied", "toast_class": "danger-subtle"}, 403
    if not RuleModel.get_updater_result(sid):
        return {'message': 'Session not found', 'toast_class': 'danger-subtle'}, 404
    data = json_object()
    action = data.get('action')
    if action not in ('add', 'reject'):
        return {'message': 'Invalid action', 'toast_class': 'danger-subtle'}, 400
    import app.features.jobs.jobs_core as JobsModel
    label = f"{'Add' if action == 'add' else 'Reject'} all new rules ({sid[:8]}…)"

    # Count up-front so job.total is accurate from the first poll
    if action == 'add':
        job_total = max(len(RuleModel.get_valid_new_rules_by_sid(sid)), 1)
    else:
        job_total = max(RuleModel.count_pending_new_rules(sid), 1)

    owner = RuleModel.resolve_new_rule_owner(current_user, RuleModel.updater_source_url(RuleModel.get_updater_result(sid)),
                                             _owner_param(data.get('owner_id')))
    job = JobsModel.create_job(job_type='bulk_new_rules_decision',
                               payload={'sid': sid, 'action': action, 'user_id': current_user.id,
                                        'owner_id': owner.id if owner else None},
                               label=label, created_by=current_user.id,
                               total=job_total)
    return {'message': f'Background job started: {label}', 'job_id': job.id, 'job_uuid': job.uuid, 'toast_class': 'success-subtle'}, 201


@rule_blueprint.route("/accept_all_update/<sid>", methods=['GET'])
@login_required
def accept_all_update(sid):
    # found the session associate to the sid
    updater = RuleModel.get_updater_result(sid)
    if not updater:
        return {"message": "Session Not found", 'toast_class': "danger-subtle"}, 404
    if not _can_manage_update_session(updater):
        return {"message": "Access denied", "toast_class": "danger-subtle"}, 403
    # get all the rule with an update available with only correct syntaxe associatio to this uuid into the table rule_status
    rule_udpate_list , number = RuleModel.get_rule_update_list(sid)

    if not rule_udpate_list:
        return {"message": "No rule with update available", 'toast_class': "danger-subtle"}, 404
    if number == 0:
        return {"message": "No rule with update available", 'toast_class': "danger-subtle"}, 200
    success = RuleModel.accept_all_update(rule_udpate_list)
    if success:
        updater.updated = 0
        return {"message": "All rules updated successfully", 'toast_class': "success-subtle"}, 200
    else:
        return {"message": "Error while updating rules", 'toast_class': "danger-subtle"}, 500
    # get for each rule update the history_id and get the history associated and change the RuleUpdateHistory.message and RuleUpdateHistory.success
    


@rule_blueprint.route("/update_get_info_session/<sid>", methods=['GET'])
@login_required
def update_get_info_session(sid):
    for s in UpdateModel.sessions:
        if s.uuid == sid:
            return jsonify(s.info)
        
    r = RuleModel.get_updater_result(sid)
    if r:
        return json.loads(r.info)
    return {"message": "Session Not found", 'toast_class': "danger-subtle"}, 404


@rule_blueprint.route("/check_updates_by_url", methods=["POST"])
@login_required
def check_updates_by_url():
    """
    Check for updates across multiple GitHub URLs (repositories).
    Each repo is cloned/pulled, and rules inside are checked in parallel.
    """
    if not _is_github_manager():
        return {"message": "Admin access required.", "toast_class": "danger-subtle"}, 403

    # try:


    # except Exception as e:
    #     return {"message": f"Error while checking updates: {str(e)}", "toast_class": "danger-subtle"}, 500
    data = json_object()
    urls = data.get("url", None)
    # Each entry is {"url": ..., "branch": ...} — anything else is ignored.
    if isinstance(urls, list):
        urls = [u for u in urls if isinstance(u, dict) and isinstance(u.get("url"), str)
                and isinstance(u.get("branch"), (str, type(None)))]

    if not urls or not isinstance(urls, list):
        return {
            "message": "Invalid or missing URL list.",
            "nb_update": 0,
            "results": [],
            "success": False,
            "toast_class": "danger-subtle"
        }, 400

    valid_urls = [u.get("url") for u in urls if u.get("url") and valider_repo_github(u.get("url"))]
    if not valid_urls:
        return {"message": "No valid git repository URLs provided.", "toast_class": "danger-subtle"}, 400

    # Only urls[0] is ever actually used (Update_class only supports a single
    # repo per by_url session — see its __init__) — its branch (when the
    # GitHub Sources list row that triggered this represents one specific
    # branch of a multi-branch repo) must travel with it, or the update would
    # silently check the repo's default branch instead of the branch the
    # rules being checked actually came from.
    branch = next((u.get("branch") for u in urls if u.get("url") == valid_urls[0] and u.get("branch")), None)

    info = {
        "mode": "by_url",
        "count": len(valid_urls),
        "initiated_by": current_user.first_name,
        "repo_url": valid_urls[0],
        "branch": branch,
        "license": None,
        "author": current_user.last_name,
        "descriprtion": None
    }

    update_session = UpdateModel.Update_class(valid_urls, current_user, info, mode="by_url", branch=branch)
    UpdateModel.sessions.append(update_session)
    update_session.start()

    try:
        from app.features.notification.notification_core import notify_admins_session_started
        notify_admins_session_started(
            user         = current_user,
            session_type = 'github_update',
            session_uuid = update_session.uuid,
            label        = f'Git update check running — {len(valid_urls)} repo(s)',
            link         = '/rule/github/manage',
        )
    except Exception as _e:
        print(f"[rule] notify_admins_session_started (update_by_url) error: {_e}")

    log_activity("github.update_started",
                 f"Started Git update check on {len(valid_urls)} repo(s)",
                 target_type="github_update",
                 target_uuid=update_session.uuid,
                 extra={"urls": valid_urls},
                 is_public=False,
                 icon="fa-brands fa-github")
    return {
        "message": "Update check started successfully. Processing repositories...",
        "session_uuid": update_session.uuid,
        "toast_class": "success-subtle"
    }, 201


@rule_blueprint.route("/check_updates_by_rule", methods=["POST"])
@login_required
def check_updates_by_rule():
    """
    Check for updates on specific selected rules (by rule IDs).
    Rules are matched with their GitHub source and updated if needed.

    A non-GitHub-Manager can still run this for rules they own — the
    endpoint just silently drops any id that isn't theirs, rather than
    outright refusing, so an owner reviewing their own GitHub-sourced rules
    doesn't need the role to check whether any have upstream updates.
    """
    # try:


    # except Exception as e:
    #     return {"message": f"Error while checking rule updates: {str(e)}", "toast_class": "danger-subtle"}, 500


    data = json_object()
    rule_ids = data.get("rules", [])
    if isinstance(rule_ids, list):
        rule_ids = [rid for rid in (as_db_id(r) for r in rule_ids) if rid]

    if not rule_ids or not isinstance(rule_ids, list):
        return {
            "message": "No rule IDs provided or invalid format.",
            "nb_update": 0,
            "results": [],
            "success": False,
            "toast_class": "danger-subtle"
        }, 400

    if not _is_github_manager():
        rule_ids = [
            rid for rid in rule_ids
            if (r := RuleModel.get_rule(rid)) and r.user_id == current_user.id
        ]
        if not rule_ids:
            return {
                "message": "You can only check updates for rules you own.",
                "nb_update": 0,
                "results": [],
                "success": False,
                "toast_class": "danger-subtle"
            }, 403

    info = {"mode": "by_rule", "count": len(rule_ids), "initiated_by": current_user.first_name}

    update_session = UpdateModel.Update_class(rule_ids, current_user, info, mode="by_rule")
    UpdateModel.sessions.append(update_session)
    update_session.start()

    try:
        from app.features.notification.notification_core import notify_admins_session_started
        notify_admins_session_started(
            user         = current_user,
            session_type = 'github_update',
            session_uuid = update_session.uuid,
            label        = f'Git update check running — {len(rule_ids)} rule(s)',
            link         = '/rule/github/manage',
        )
    except Exception as _e:
        print(f"[rule] notify_admins_session_started (update_by_rule) error: {_e}")

    log_activity("github.update_started",
                 f"Started rule update check on {len(rule_ids)} rule(s)",
                 target_type="github_update",
                 target_uuid=update_session.uuid,
                 extra={"rule_ids": rule_ids},
                 is_public=False,
                 icon="fa-solid fa-rotate")
    return {
        "message": "Rule update verification started successfully.",
        "session_uuid": update_session.uuid,
        "toast_class": "success-subtle"
    }, 201


#########################
#   Github url section  #
#########################

@rule_blueprint.route("/github/list_github_url", methods=['GET'])
@login_required
def list_github_url() :
    """Go to the list of all github url — plain browsing/read page, open to
    any logged-in user (like the rule list itself); only the actions further
    down this file (import/update/sync/delete) require github.manage."""
    return render_ui("rule/url_github/list_url_github.html")



@rule_blueprint.route("/get_url_github", methods=['GET'])
@login_required
def get_url_github():
    search = request.args.get("search", default=None, type=str)
    search_field = request.args.get("search_field", default='url', type=str)
    format_filter = request.args.get("format", default=None, type=str)
    author_filter = request.args.get("author", "")
    license_filter = request.args.get("license", default=None, type=str)
    conflicts_only = request.args.get("conflicts_only", default='false', type=str) == 'true'
    provider_filter = request.args.get("provider", default=None, type=str) or None
    circl_only = request.args.get("circl_only", default='false', type=str) == 'true'
    quality_filter = request.args.get("quality", default=None, type=str) or None
    page = request.args.get("page", default=1, type=int)
    sort = request.args.get("sort", default=None, type=str)
    per_page = request.args.get("per_page", default=20, type=int)
    favorites_of = current_user.id if (request.args.get("favorites") == "true" and current_user.is_authenticated) else None
    sort_dir = request.args.get("dir", default='asc', type=str)

    authors_param = request.args.get("authors", "")
    editors_param = request.args.get("editors", "")
    author_names = [a for a in authors_param.split(',') if a] or None
    editor_names = [e for e in editors_param.split(',') if e] or None

    github_data, total_url, total_pages = RuleModel.get_optimized_github_data(
        page=page, per_page=per_page, favorites_of=favorites_of, include_private=_is_github_manager(), private_only=request.args.get("private_only") == "true",
        search=search,
        search_field=search_field,
        format_filter=format_filter,
        author_filter=author_filter,
        author_names=author_names,
        editor_names=editor_names,
        license_filter=license_filter,
        conflicts_only=conflicts_only,
        provider_filter=provider_filter,
        circl_only=circl_only,
        quality_filter=quality_filter,
        sort=sort,
        sort_dir=sort_dir
    )

    return jsonify({
        "success": True,
        "github_url": github_data,
        "total_url": total_url,
        "total_pages": total_pages
    }), 200


@rule_blueprint.route("/github_repo/circl_badge", methods=['POST'])
@login_required
def set_github_repo_circl_badge():
    """Admin or GitHub Manager: add / remove the organisation badge (setting git.org_badge) of a git repository, or give it back to the automatic rule."""
    if not _is_github_manager():
        return jsonify({"success": False, "message": "Admins and GitHub managers only"}), 403
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    value = data.get("value")
    if not url or value not in (True, False, None):
        return jsonify({"success": False, "message": "url and value (true, false or null) required"}), 400
    repo = RuleModel.set_circl_badge(url, value)
    if not repo:
        return jsonify({"success": False, "message": "Repository not found"}), 404
    state = {True: 'added', False: 'removed', None: 'set back to automatic'}[value]
    log_activity('git.circl_badge', f"Organisation badge {state} on {url}",
                 target_type='github_repo', target_id=repo.id, extra={'url': url, 'value': value})
    return jsonify({"success": True, "circl": RuleModel.has_circl_badge(repo), "circl_badge": repo.circl_badge}), 200


@rule_blueprint.route("/get_github_authors_usage", methods=['GET'])
@login_required
def get_github_authors_usage_route():
    search_query = request.args.get('q', '').strip()
    return jsonify(RuleModel.get_github_authors_usage(search_query=search_query, include_private=_is_github_manager()))


@rule_blueprint.route("/get_github_editors_usage", methods=['GET'])
@login_required
def get_github_editors_usage_route():
    search_query = request.args.get('q', '').strip()
    return jsonify(RuleModel.get_github_editors_usage(search_query=search_query))


@rule_blueprint.route("/get_github_providers_usage", methods=['GET'])
@login_required
def get_github_providers_usage_route():
    """Repositories per git host type (GitHub, GitLab, …) — the Host filter
    of the Git Sources list."""
    return jsonify(RuleModel.get_github_providers_usage(include_private=_is_github_manager()))


@rule_blueprint.route("/get_github_licenses_usage", methods=['GET'])
@login_required
def get_github_licenses_usage_route():
    return jsonify(RuleModel.get_github_licenses_usage(include_private=_is_github_manager()))


LARGE_DELETE_THRESHOLD = 200


@rule_blueprint.route("/delete_all_rule_github", methods=['GET', 'POST'])
@login_required
def delete_all_rule_github():
    if not _is_github_manager():
        return jsonify({"message": "Access denied", "toast_class": "danger-subtle"}), 403

    url = request.args.get("url")
    if not url:
        return jsonify({"message": "URL is required", "toast_class": "danger-subtle"}), 400

    # count how many rules are involved
    count = RuleModel.count_rules_by_url(url)

    if count > LARGE_DELETE_THRESHOLD:
        # ── large delete → background job ────────────────────────────────────
        import app.features.jobs.jobs_core as JobsModel
        from app.features.rule.rule_format.utils_format.git_provider import repo_display_name
        label = f"Delete {count} rule(s) from {repo_display_name(url)}"
        job = JobsModel.create_job(
            job_type='delete_github_rules',
            payload={'urls': [url.strip()]},
            label=label,
            created_by=current_user.id,
        )
        if not job:
            return jsonify({
                "message": "Failed to create background job.",
                "toast_class": "danger-subtle"
            }), 500

        log_activity("github.source_deleted",
                     f"Queued deletion of {count} rule(s) from git source '{url}'",
                     extra={"url": url, "rule_count": count, "job_uuid": job.uuid},
                     icon="fa-brands fa-github")
        return jsonify({
            "status":      "job_queued",
            "message":     f"{count} rules — deletion queued as background job.",
            "job_uuid":    job.uuid,
            "rule_count":  count,
            "toast_class": "info-subtle",
        }), 202

    # ── small delete → synchronous soft delete ───────────────────────────────
    success, message, nb = RuleModel.soft_delete_all_by_url(url, current_user.id)
    if success:
        log_activity("github.source_deleted",
                     f"Moved {nb} rule(s) from '{url}' to trash",
                     extra={"url": url, "deleted_count": nb},
                     icon="fa-brands fa-github")
    return jsonify({
        "status":        "done",
        "message":       message,
        "deleted_count": nb,
        "url":           url,
        "toast_class":   "success-subtle" if success else "danger-subtle",
    }), 202

@rule_blueprint.route("/bulk_action_github", methods=['POST'])
@login_required
def bulk_action_github():
    if not _is_github_manager():
        return jsonify({"message": "Access denied", "toast_class": "danger-subtle"}), 403

    data = json_object()
    action = data.get('action')
    mode = data.get('mode', 'partial')
    excluded_ids = data.get('excluded_ids') or []
    selected_ids = data.get('selected_ids') or []
    if not isinstance(excluded_ids, list) or not isinstance(selected_ids, list) or not all(
            isinstance(e, str) or (isinstance(e, dict) and isinstance(e.get('url'), str))
            for e in excluded_ids + selected_ids):
        return jsonify({"message": "selected_ids / excluded_ids must be lists of URLs.",
                        "toast_class": "danger-subtle"}), 400
    # mode='all' excludes are URL-level only — "select every GitHub source"
    # has no per-branch granularity there; a per-row exclude just drops that
    # repo's URL entirely from the global set.
    excluded_urls = [e.get('url') if isinstance(e, dict) else e for e in excluded_ids]

    if mode == 'all':
        target_urls = RuleModel.get_all_github_sources(exclude_urls=excluded_urls)
    else:
        # partial mode: each entry is {'url':, 'branch':} (branch may be
        # None) — branch narrows the action to that exact branch instead of
        # every branch of that url. See githubSelectionTable.js's per-row
        # checkbox / rowKey — a repo split into per-branch rows can now have
        # just one branch selected for delete/export.
        target_urls = data.get('selected_ids') or []
    if action == 'delete':
        if not target_urls:
            return jsonify({"message": "No URLs to delete", "status": "warning-subtle"}), 400
        
        success, message, nb = RuleModel.delete_all_rule_by_url(target_urls, current_user.id)
        if success:
            log_activity("github.source_deleted",
                         f"Bulk-deleted {nb} rule(s) from {len(target_urls)} git source(s)",
                         extra={"urls": target_urls, "deleted_count": nb},
                         icon="fa-brands fa-github")
        return jsonify({
            "status": "success" if success else "error",
            "message": message,
            "deleted_count": nb,
            "toast_class": "success-subtle" if success else "danger-subtle"
        }), 200

    elif action == 'export':
        if not target_urls:
            return jsonify({"message": "No URLs to export", "toast_class": "warning-subtle"}), 400
        
       
        try:
            return RuleModel.export_rules_by_urls_as_zip(target_urls)
        except Exception as e:
            return jsonify({"message": internal_error(e, "Export failed."), "toast_class": "danger-subtle"}), 500

    return jsonify({"message": "Action not supported"}), 400


@rule_blueprint.route("/github/resync_repos", methods=['POST'])
@login_required
def resync_github_repos():
    """Temporary admin action: full recompute of the GithubRepo cache table
    from Rule (the correctness backstop — see github_repo_core.py). Exists so
    drift from a missed incremental-sync call site, or from data that
    predates this table, can always be repaired in one click."""
    if not _is_github_manager():
        return jsonify({"message": "Access denied", "toast_class": "danger-subtle"}), 403

    from app.features.rule.github_repo_core import rebuild_github_repos_from_rules
    result = rebuild_github_repos_from_rules()
    log_activity("github.repos_resynced",
                 f"Resynced git repository registry: {result['repos']} repo(s), {result['rules_counted']} rule(s)",
                 extra=result, icon="fa-brands fa-github")
    return jsonify({
        "status": "success",
        "message": f"Resynced {result['repos']} repositories ({result['rules_counted']} rules).",
        "toast_class": "success-subtle",
        **result
    }), 200


@rule_blueprint.route("/github/refresh_repo_meta", methods=['POST'])
@login_required
def refresh_github_repo_meta():
    """Admin / git manager: queue a job that reads the details of the Git sources from their host
    (description, owner's picture, stars, topics… — github_repo_meta.py). Body: urls (list, empty =
    every source), only_missing (bool)."""
    if not _is_github_manager():
        return jsonify({"message": "Access denied", "toast_class": "danger-subtle"}), 403
    data = request.get_json(silent=True) or {}
    urls = [u for u in (data.get("urls") or []) if isinstance(u, str) and u.strip()][:5000] or None
    from app.features.rule.github_repo_meta_jobs import queue_meta_refresh
    job = queue_meta_refresh(urls, current_user.id, only_missing=bool(data.get("only_missing")))
    if not job:
        return jsonify({"message": "Failed to queue job.", "toast_class": "danger-subtle"}), 500
    log_activity("github.repo_meta_queued", f"Queued the refresh of {len(urls) if urls else 'every'} Git source(s)' details",
                 extra={"job_uuid": job.uuid, "count": len(urls) if urls else None}, is_public=False)
    return jsonify({"message": "Fetching the details from each host — track it on the Jobs page.",
                    "toast_class": "success-subtle", "job_uuid": job.uuid}), 201


@rule_blueprint.route("/github/favorites", methods=['GET'])
@login_required
def github_repo_favorites():
    """The current user's favourite Git sources (newest first), with their details for the panel."""
    from app.core.db_class.git import GitRepoFavorite, GithubRepo
    rows = (db.session.query(GithubRepo).join(GitRepoFavorite, GitRepoFavorite.repo_id == GithubRepo.id)
            .filter(GitRepoFavorite.user_id == current_user.id)
            .filter(GithubRepo.is_private.is_(False) if not _is_github_manager() else db.true()).order_by(GitRepoFavorite.created_at.desc()).limit(200).all())
    return jsonify([{"url": r.url, "git_provider": r.git_provider, "rule_count": r.rule_count,
                     "quality_score": r.quality_score, **r.meta_json()} for r in rows])


@rule_blueprint.route("/github/favorite", methods=['POST'])
@login_required
def toggle_github_repo_favorite():
    """Add / remove a Git source from the current user's favourites. Body: {url}."""
    from app.core.db_class.git import GitRepoFavorite, GithubRepo
    repo = GithubRepo.query.filter_by(url=((request.get_json(silent=True) or {}).get("url") or "").strip()).first()
    if not repo:
        return jsonify({"message": "Unknown Git source", "toast_class": "danger-subtle"}), 404
    fav = GitRepoFavorite.query.filter_by(user_id=current_user.id, repo_id=repo.id).first()
    if fav:
        db.session.delete(fav)
    else:
        db.session.add(GitRepoFavorite(user_id=current_user.id, repo_id=repo.id))
    db.session.commit()
    return jsonify({"favorite": not fav, "message": "Removed from your favourites" if fav else "Added to your favourites",
                    "toast_class": "success-subtle"})


@rule_blueprint.route("/github/repo_meta/edit", methods=['POST'])
@login_required
def edit_github_repo_meta():
    """Admins only: set a Git source's details by hand (when the host gives nothing — private repo,
    no API, no token). multipart form: url, values (JSON object of the fields), automatic (JSON list
    of fields to hand back to the host), avatar (file, optional), remove_avatar ('1')."""
    if not current_user.is_admin():
        return jsonify({"message": "Admins only", "toast_class": "danger-subtle"}), 403
    import json as _json
    from app.core.db_class.git import GithubRepo
    from app.features.rule.github_repo_meta import edit_repo
    repo = GithubRepo.query.filter_by(url=(request.form.get("url") or "").strip()).first()
    if not repo:
        return jsonify({"message": "Unknown Git source", "toast_class": "danger-subtle"}), 404
    try:
        values = _json.loads(request.form.get("values") or "{}")
        automatic = _json.loads(request.form.get("automatic") or "[]")
        if not isinstance(values, dict) or not isinstance(automatic, list):
            raise ValueError("Bad request")
        f = request.files.get("avatar")
        edit_repo(repo, values, automatic, avatar_bytes=f.read(2 * 1024 * 1024 + 1) if f else None,
                  remove_avatar=request.form.get("remove_avatar") == "1")
    except ValueError as e:
        return jsonify({"message": str(e), "toast_class": "danger-subtle"}), 400
    log_activity("github.repo_meta_edited", f"Edited the details of {repo.url}",
                 extra={"url": repo.url, "fields": sorted(values.keys()), "automatic": automatic}, is_public=False)
    return jsonify({"message": "Details saved.", "toast_class": "success-subtle", "repo": repo.meta_json()})


@rule_blueprint.route("/github/compute_repo_quality", methods=['POST'])
@login_required
def compute_github_repo_quality():
    """Admin / git manager: queue the quality score of every Git source (github_repo_quality.py, job
    compute_repo_quality — the same one the Workflows task "Git Sources — quality score" runs)."""
    if not _is_github_manager():
        return jsonify({"message": "Access denied", "toast_class": "danger-subtle"}), 403
    from app.features.jobs.jobs_core import create_job
    job = create_job(job_type='compute_repo_quality', payload={'scope': 'all'},
                     label='Quality score of every Git source', created_by=current_user.id)
    if not job:
        return jsonify({"message": "Failed to queue job.", "toast_class": "danger-subtle"}), 500
    log_activity("github.repo_quality_queued", "Queued the quality score of every Git source",
                 extra={"job_uuid": job.uuid}, is_public=False)
    return jsonify({"message": "Scoring every Git source — track it on the Jobs page.",
                    "toast_class": "success-subtle", "job_uuid": job.uuid}), 201


@rule_blueprint.route("/github/backfill_branches", methods=['POST'])
@login_required
def backfill_github_branches():
    """Admin action: queue a background job that stamps Rule.branch for
    rules imported before that column existed, using each repo's own
    GitHub-reported default branch (never a hardcoded "main" guess) — see
    github_repo_core.backfill_rule_branches_from_default. Backgrounded
    (unlike resync_github_repos) since it makes one GitHub API call per
    distinct repo in the registry."""
    if not _is_github_manager():
        return jsonify({"message": "Access denied", "toast_class": "danger-subtle"}), 403

    from app.features.jobs.jobs_core import create_job
    job = create_job(
        job_type='github_repo_branch_backfill',
        payload={},
        label="Backfill rule branches from each repository's default branch",
        created_by=current_user.id,
    )
    if not job:
        return jsonify({"message": "Failed to queue job.", "toast_class": "danger-subtle"}), 500

    log_activity("github.branch_backfill_queued", "Queued git rule-branch backfill job",
                 extra={"job_uuid": job.uuid}, is_public=False)
    return jsonify({
        "status": "success",
        "message": "Branch backfill started — track it on the Jobs page.",
        "toast_class": "success-subtle",
        "job_uuid": job.uuid,
    }), 201


@rule_blueprint.route("/github/rate_limit_status", methods=['GET'])
@login_required
def github_rate_limit_status():
    """Live GitHub API rate-limit status — admin/GitHub-manager only, same
    audience as Resync/Backfill branches, since it's only actionable
    context for those. GET /rate_limit doesn't itself cost a request."""
    if not _is_github_manager():
        return jsonify({"message": "Access denied", "toast_class": "danger-subtle"}), 403
    return jsonify(get_github_rate_limit_status()), 200


@rule_blueprint.route("/github/repo_live_info", methods=['GET'])
@login_required
def github_repo_live_info_route():
    """Server-side proxy (uses GITHUB_TOKEN) for the "GitHub Repository info"
    panel's live stars/forks/commits/branches/contributors data — open to
    any logged-in user, same audience as the page(s) embedding that panel
    (github_detail, github_proposal_detail_page). Replaces a client-side,
    unauthenticated direct call to api.github.com that both leaked the
    visitor's own IP in GitHub's raw rate-limit error body and hit the
    unauthenticated 60/hour cap constantly. See get_github_repo_live_info()."""
    url = request.args.get("url", type=str)
    if not url or not valider_repo_github(url):
        return jsonify({"message": "No valid git repository URL was provided."}), 400
    if _hidden_repo(url):
        return jsonify({"message": "Unknown source."}), 404
    info = get_github_repo_live_info(url)
    # read with the server's token, which may open repositories its owner keeps private
    repo_info = info.get('repo') if isinstance(info, dict) and isinstance(info.get('repo'), dict) else info
    if isinstance(repo_info, dict) and (repo_info.get('private') or repo_info.get('visibility') == 'private') and not _is_github_manager():
        return jsonify({"message": "Unknown source."}), 404
    return jsonify(info), 200


@rule_blueprint.route("/github_detail", methods=['GET'])
@login_required
def github_detail():
    """Display the detail page for a specific GitHub project URL — plain
    browsing/read page, open to any logged-in user, same as list_github_url."""
    url = request.args.get("url", type=str)

    if not url:
        flash("No git repository URL was provided.", "warning")
        return redirect(url_for("rule.list_github_url"))

    url = url.rstrip("/")
    if url.endswith(".git"):
        url = url[:-4]

    from app.core.db_class.git import GithubRepo
    repo_row = GithubRepo.query.filter_by(url=url).first()
    if repo_row and repo_row.is_private and not _is_github_manager():
        abort(404)   # private source (the host could not find it, or an admin said so)
    return render_template(
        "rule/url_github/detail_url_github.html",
        url=url,
        repo_uuid=repo_row.uuid if repo_row else None,
        repo_quality=(repo_row.quality_breakdown if repo_row and repo_row.quality_score is not None else None),
        repo_quality_at=(repo_row.quality_computed_at.strftime('%Y-%m-%d %H:%M') if repo_row and repo_row.quality_computed_at else None),
    )

def _csv_arg(name, args=None):
    raw = (args if args is not None else request.args).get(name, '', type=str)
    return [v.strip() for v in raw.split(',') if v.strip()] if raw else None


def _data_table_filter_kwargs(args):
    """Parse the RuleList / rule-data-table filter params from a MultiDict
    into build_rules_data_table_query() kwargs. Shared by /rule/data_table
    and bundle-from-filters so both see exactly the same filter set."""
    sources = _csv_arg('sources', args)
    source  = args.get('source', None, type=str)
    if source:
        sources = (sources or []) + [source]

    branches = _csv_arg('branches', args)
    branch   = args.get('branch', None, type=str)
    if branch:
        branches = (branches or []) + [branch]

    authors_list  = _csv_arg('authors', args)
    single_author = args.get('author', None, type=str)
    author_filter = authors_list or ([single_author] if single_author else None)

    ids_csv = _csv_arg('ids', args)
    ids = [int(i) for i in ids_csv if i.isdigit()] if ids_csv else None

    return dict(
        search=args.get('search', None, type=str),
        sort=args.get('sort', None, type=str),
        direction=args.get('dir', 'asc', type=str),
        source=sources,
        user_id=args.get('user_id', None, type=int),
        search_field=args.get('search_field', 'all', type=str),
        exact_match=args.get('exact_match', 'false', type=str) == 'true',
        rule_type=args.get('rule_type', None, type=str),
        author=author_filter,
        vulnerabilities=_csv_arg('vulnerabilities', args),
        licenses=_csv_arg('licenses', args),
        platforms=_csv_arg('platforms', args),
        malware=_csv_arg('malware', args),
        tags=_csv_arg('tags', args),
        editor_names=_csv_arg('editors', args),
        bundle_id=args.get('bundle_id', None, type=int),
        attacks=_csv_arg('attacks', args),
        status=args.get('status', None, type=str),
        workspace_uuid=args.get('workspace_uuid', None, type=str),
        exclude_workspace_uuid=args.get('exclude_workspace_uuid', None, type=str),
        ids=ids,
        has_cve=args.get('has_cve', 'false', type=str) == 'true',
        quality_score_min=args.get('quality_score_min', None, type=float),
        quality_score_max=args.get('quality_score_max', None, type=float),
        has_ai_analysis=args.get('has_ai_analysis', 'false', type=str) == 'true',
        has_relations=args.get('has_relations', 'false', type=str) == 'true',
        branch=branches,
        has_tags=args.get('has_tags', 'false', type=str) == 'true',
        has_license=args.get('has_license', 'false', type=str) == 'true',
        has_attack=args.get('has_attack', 'false', type=str) == 'true',
        org_badge=args.get('org_badge', 'false', type=str) == 'true',
    )


# ?ids_only=1 on the RuleList endpoints: every matching rule id (no paging, capped), for a selection
# "all matching" handed to another page (My rules → More actions…)
IDS_ONLY_MAX = 20000


def _ids_only_response(fetch):
    """fetch(page, per_page) -> pagination; returns {ids, total} for the first IDS_ONLY_MAX matches."""
    pagination = fetch(1, IDS_ONLY_MAX)
    return jsonify({"ids": [r.id for r in pagination.items], "total": pagination.total,
                    "truncated": pagination.total > IDS_ONLY_MAX}), 200


@rule_blueprint.route("/data_table", methods=['GET'])
def rules_data_table():
    """Generic rule listing for the rule-data-table component.
    Supports the full advanced filter set (search_field, exact_match,
    rule_type, author, sources, vulnerabilities, licenses, tags) on top of
    page / per_page / search / sort / dir.
    Response shape: { items, total, total_pages }."""
    if request.args.get('ids_only'):
        # the unpaginated query (get_rules_data_table caps a page at 100)
        q = RuleModel.build_rules_data_table_query(**_data_table_filter_kwargs(request.args))
        total = q.order_by(None).count()
        ids = [r.id for r in q.limit(IDS_ONLY_MAX).all()]
        return jsonify({"ids": ids, "total": total, "truncated": total > IDS_ONLY_MAX}), 200
    pagination = RuleModel.get_rules_data_table(
        page=request.args.get('page', 1, type=int),
        per_page=request.args.get('per_page', 10, type=int),
        **_data_table_filter_kwargs(request.args),
    )

    items = RuleModel.serialize_rules_for_data_table(pagination.items, current_user)

    return jsonify({
        "items":       items,
        "total":       pagination.total,
        "total_pages": pagination.pages,
    }), 200


@rule_blueprint.route("/<int:rule_id>/status", methods=['PATCH'])
@login_required
def update_rule_status(rule_id):
    from app.core.db_class.rule import Rule
    rule = RuleModel._active().filter(Rule.id == rule_id).first()
    if not rule:
        return jsonify({'success': False, 'message': 'Rule not found'}), 404
    if rule.user_id != current_user.id and not current_user.is_admin():
        return jsonify({'success': False}), 403
    status = json_object().get('status')
    if status not in ('draft', 'testing', 'production', 'deprecated'):
        return jsonify({'success': False, 'message': 'Invalid status'}), 400
    rule.status = status
    db.session.commit()
    log_activity('rule.status_change', f"Status changed to {status}", target_type='rule', target_id=rule.id, extra={'status': status})
    return jsonify({'success': True, 'status': status})


@rule_blueprint.route("/<int:rule_id>/quick_meta", methods=['PATCH'])
@login_required
def quick_meta(rule_id):
    """Patch tags, CVEs, and ATT&CK techniques on a rule from workspace quick-edit."""
    from app.core.db_class.rule import Rule
    from app.core.db_class.tag import RuleTagAssociation, Tag
    rule = RuleModel._active().filter(Rule.id == rule_id).first()
    if not rule:
        return jsonify({'success': False}), 404

    data = json_object()
    for key in ('tag_ids', 'cve_ids', 'technique_ids'):
        if key in data and not isinstance(data[key], list):
            return jsonify({'success': False, 'message': f'{key} must be a list'}), 400
    if 'cve_ids' in data and not all(isinstance(c, str) for c in data['cve_ids']):
        return jsonify({'success': False, 'message': 'cve_ids must be a list of strings'}), 400

    # Allow edit if owner, admin, or the rule is in one of the user's workspaces
    if rule.user_id != current_user.id and not current_user.is_admin():
        from app.core.db_class.workspace import Workspace, WorkspaceRule
        in_own_ws = (db.session.query(WorkspaceRule)
                     .join(Workspace, WorkspaceRule.workspace_id == Workspace.id)
                     .filter(WorkspaceRule.rule_id == rule_id, Workspace.user_id == current_user.id)
                     .first())
        if not in_own_ws:
            # A user with rule.tag_any may still patch this rule, but ONLY
            # its tag_ids — granting that permission must never also open
            # up CVEs/ATT&CK on a rule this user doesn't own.
            tag_only_patch = set(data.keys()) <= {'tag_ids'}
            if not (tag_only_patch and current_user.has_permission('rule.tag_any')):
                return jsonify({'success': False}), 403
    old_snapshot = RuleModel.rule_metadata_snapshot(rule)

    # Tags
    if 'tag_ids' in data:
        import uuid as _uuid
        tag_ids = [i for i in (as_db_id(t) for t in data['tag_ids']) if i]
        current_tag_ids = {a.tag_id for a in RuleTagAssociation.query.filter_by(rule_id=rule.id).all()}
        for tid in tag_ids:
            if tid not in current_tag_ids:
                tag = Tag.query.get(tid)
                if tag:
                    db.session.add(RuleTagAssociation(
                        uuid=str(_uuid.uuid4()),
                        rule_id=rule.id, tag_id=tid, user_id=current_user.id))

    # CVEs
    if 'cve_ids' in data:
        import json as _json
        rule.cve_id = _json.dumps(data['cve_ids']) if data['cve_ids'] else None

    # ATT&CK techniques
    if 'technique_ids' in data:
        from app.features.attack.attack_core import add_technique_to_rule
        for technique_id in data['technique_ids']:
            try:
                add_technique_to_rule(rule.id, technique_id, current_user.id, 'manual')
            except Exception:
                pass

    db.session.commit()

    try:
        from app.features.rule.rule_quality.quality_score_core import recompute_rule_quality_score
        recompute_rule_quality_score(rule)
    except Exception:
        pass

    new_snapshot = RuleModel.rule_metadata_snapshot(rule)
    if current_user.id != rule.user_id:
        RuleModel.add_contributor(current_user.id, rule.id)

    if new_snapshot != old_snapshot:
        log_activity("rule.quick_meta", f"Updated tags/vulnerabilities on rule '{rule.title}' (id={rule.id})",
                     target_type="rule", target_id=rule.id, target_uuid=rule.uuid)
        RuleModel.create_rule_history({
            "id": rule.id,
            "title": rule.title,
            "success": True,
            "manual_submit": False,
            "message": "Tags/vulnerabilities updated",
            "new_content": rule.to_string,
            "old_content": rule.to_string,
            "old_snapshot": old_snapshot,
            "new_snapshot": new_snapshot,
            "change_type": "metadata",
        })

    return jsonify({'success': True})


@rule_blueprint.route("/data_table_favorites", methods=['GET'])
@login_required
def rules_data_table_favorites():
    """Favorite rules listing in RuleList format."""
    per_page   = request.args.get('per_page', 12, type=int)
    page       = request.args.get('page', 1, type=int)
    search     = request.args.get('search', None, type=str)
    if request.args.get('ids_only'):
        return _ids_only_response(lambda pg, pp: RuleModel.get_rules_page_favorite(
            pg, current_user.id, search=search, per_page=pp))
    pagination = RuleModel.get_rules_page_favorite(
        page, current_user.id,
        search=search,
        per_page=per_page,
    )
    rule_ids     = [r.id for r in pagination.items]
    tags_by_rule = RuleModel.get_tags_for_rules_batch(rule_ids)
    items = []
    for r in pagination.items:
        d = r.to_json()
        d['tags']        = [t.to_json() for t in tags_by_rule.get(r.id, [])]
        d['is_favorited'] = True
        try:
            cves = json.loads(r.cve_id) if r.cve_id else []
            d['cves'] = cves if isinstance(cves, list) else []
        except (ValueError, TypeError):
            d['cves'] = []
        items.append(d)
    return jsonify({
        "items":       items,
        "total":       pagination.total,
        "total_pages": pagination.pages,
    }), 200


@rule_blueprint.route("/data_table_votes", methods=['GET'])
@login_required
def rules_data_table_votes():
    """Liked/disliked rules listing in RuleList format."""
    per_page   = request.args.get('per_page', 12, type=int)
    page       = request.args.get('page', 1, type=int)
    search     = request.args.get('search', None, type=str)
    vote_type  = request.args.get('vote_type', None, type=str)  # 'up' | 'down' | None (both)
    if request.args.get('ids_only'):
        return _ids_only_response(lambda pg, pp: RuleModel.get_rules_page_voted(
            pg, current_user.id, vote_type=vote_type, search=search, per_page=pp))
    pagination = RuleModel.get_rules_page_voted(
        page, current_user.id,
        vote_type=vote_type,
        search=search,
        per_page=per_page,
    )
    rule_ids     = [r.id for r in pagination.items]
    tags_by_rule = RuleModel.get_tags_for_rules_batch(rule_ids)

    from app.core.db_class.rule import RuleVote as _RV
    votes_map = {}
    if rule_ids:
        rows = _RV.query.filter(
            _RV.rule_id.in_(rule_ids),
            _RV.user_id == current_user.id
        ).all()
        votes_map = {v.rule_id: v.vote_type for v in rows}

    items = []
    for r in pagination.items:
        d = r.to_json()
        d['tags'] = [t.to_json() for t in tags_by_rule.get(r.id, [])]
        try:
            cves = json.loads(r.cve_id) if r.cve_id else []
            d['cves'] = cves if isinstance(cves, list) else []
        except (ValueError, TypeError):
            d['cves'] = []
        d['user_vote'] = votes_map.get(r.id)
        items.append(d)
    return jsonify({
        "items":       items,
        "total":       pagination.total,
        "total_pages": pagination.pages,
    }), 200


@rule_blueprint.route("/github_source_stats", methods=['GET'])
def github_source_stats():
    """Aggregate stats for one GitHub source URL (GitHub dashboard header)."""
    url = request.args.get('url', None, type=str)
    if not url:
        return jsonify({"message": "url is required"}), 400
    if _hidden_repo(url):
        return jsonify({"message": "Unknown source."}), 404
    return jsonify(RuleModel.get_github_source_stats(url)), 200


@rule_blueprint.route("/get_rule_url_github", methods=['GET'])
def get_rule_url_github():
    """List all the rule from GitHub URLs"""
    search = request.args.get("search", default=None, type=str)
    page = request.args.get("page", default=1, type=int)
    url = request.args.get("url", default=None, type=str)

    if _hidden_repo(url):
        return jsonify({"success": False, "message": "Unknown source."}), 404

    pagination, total = RuleModel.get_all_rule_by_url_github_page(page, search, url)
    return jsonify({
        "success": True,
        "rule_github_url": [rule.to_json() for rule in pagination.items],
        "total_rule": pagination.total,
        "total_pages": pagination.pages,
    }), 200


@rule_blueprint.route("/get_rules_with_github_url", methods=["GET"])
def get_rules_with_github_url():
    """Get all rules associated with a specific GitHub URL."""
    search = request.args.get("search", type=str, default=None)
    page = request.args.get("page", type=int, default=1)

    pagination , total = RuleModel.get_all_rule_by_github_url_page(search=search, page=page)

    return jsonify({
        "success": True,
        "github_rules": [rule.to_json() for rule in pagination.items],
        "total_rule": total,
        "total_pages": pagination.pages
    }), 200

@rule_blueprint.route('/fix_new_rule/<int:new_rule_id>', methods=['GET'])
@login_required
def fix_new_rule(new_rule_id: int):
    """
    Moves an invalid rule from the temporary NewRule table to InvalidRuleModel 
    for manual correction by the user, relying entirely on the RuleModel service layer.
    """
    
    temp_rule = RuleModel.get_new_rule(new_rule_id) 

    if not temp_rule:
        flash(f"Temporary rule ID {new_rule_id} not found.", "danger")
        return redirect(url_for('rule.rules_summary')) 

    if temp_rule.rule_syntax_valid:
        flash("This rule is already marked as valid. Use 'Add Rule' instead.", "info")
        return redirect(safe_referrer(url_for('rule.rules_summary')))

    result_obj, error_message = BadRuleModel.save_invalid_rule_from_new_rule(
        new_rule_obj=temp_rule, 
        user=current_user,
        github_path=temp_rule.github_path
    )

    if error_message:
        flash(f"Error saving rule for correction: {error_message}", "danger")
        return redirect(url_for('rule.rules_summary'))

    flash(f"Rule '{temp_rule.name_rule}' moved to manual correction.", "warning")
    
    return redirect(url_for('rule.edit_bad_rule', rule_id=result_obj.id))


@rule_blueprint.route('/add_new_rule', methods=['GET'])
@login_required
def add_new_rule():
    """
    Retrieves the valid rule content and imports it using the full parsing logic.
    """
    new_rule_id = request.args.get('new_rule_id', type=int, default=None)
    if not new_rule_id:
        return jsonify({"success": False, "message": "No new rule ID provided.", "toast_class": "danger-subtle"}), 400

    temp_rule = RuleModel.get_new_rule(new_rule_id) 
    
    if not temp_rule:
        return jsonify({"success": False, "message": f"Temporary rule ID {new_rule_id} not found.", "toast_class": "danger-subtle"}), 404

    if not temp_rule.rule_syntax_valid:
        return jsonify({"success": False, "message": f"Temporary rule ID {new_rule_id} is not valid.", "toast_class": "danger-subtle"}), 404

    content = temp_rule.rule_content
    format = temp_rule.format or "no format"

    # get the url 
    updater = RuleModel.get_updater_result_by_id(temp_rule.update_result_id)
    if not updater:
        return jsonify({"success": False, "message": "Updater not found", "toast_class": "danger-subtle"}), 404

    try:
        updater_info = json.loads(updater.info)
        repo_url = updater_info.get('repo_url')
        
        source_info = repo_url
        
    except (json.JSONDecodeError, AttributeError):
        source_info = "Unknown Source from Updater" 
        



    s = RuleModel.change_message_new_rule(new_rule_id, "imported")
    
    if not s:
        return jsonify({"success": False, "message": "Error while updating rule", "toast_class": "danger-subtle"}), 500
        
    # who the new rule belongs to: chosen on the page (admins / GitHub Managers), else the owner of
    # this source's other rules, else the user adding it
    owner = RuleModel.resolve_new_rule_owner(current_user, source_info, _owner_param(request.args.get('owner_id')))
    success, message, imported_object = parse_rule_by_format(content, owner, format, source_info, github_path=temp_rule.github_path) 
    
    if success:
        profil_game_user_ = AccountModel.get_or_create_gamification_profile(imported_object.user_id)
        if profil_game_user_ :
     
            _ = AccountModel.update_rules_owned_gamification(profil_game_user_.id, imported_object.user_id)

        return jsonify({"success": True, "message": message, "toast_class": "success-subtle"}), 200
    elif imported_object:

        return jsonify({"success": False, "message": message, "toast_class": "warning-subtle"}), 200
    else:
        return jsonify({"success": False, "message": message, "toast_class": "danger-subtle"}), 500
    

# get_popular_rules

@rule_blueprint.route('/get_popular_rules', methods=['GET'])
def get_popular_rules():
    popular_rules = RuleModel.get_popular_rules()
    return jsonify({"success": True, "rules": [rule.to_json() for rule in popular_rules]}), 200


# get_total_rules

@rule_blueprint.route('/get_total_rules', methods=['GET'])
def get_total_rules():
    total_rules = RuleModel.get_total_rules()
    return jsonify({"success": True, "total_rules": total_rules}), 200

# get_total_formats

@rule_blueprint.route('/get_total_formats', methods=['GET'])
def get_total_formats():
    total_formats = RuleModel.get_total_formats()
    return jsonify({"success": True, "total_formats": total_formats}), 200



@rule_blueprint.route('/similar_rules_detail/<int:rule_id>', methods=['GET'])
@login_required
def similar_rules_detail(rule_id):
    if not rule_id:
        flash("No rule ID provided.", "danger")
        return redirect(url_for('rule.rules_summary'))
    
    rule = RuleModel.get_rule(rule_id)
    if not rule:
        flash("Rule not found.", "danger")
        return redirect(url_for('rule.rules_summary'))

    return render_template("/rule/compare_rules/similar_rule.html", rule=rule)


@rule_blueprint.route('/get_similar_rule_page', methods=['GET'])
@login_required
def get_similar_rule_page():
    rule_id = request.args.get("rule_id", type=int)
    limit = request.args.get("limit", type=int, default=10)
    page = request.args.get("page", type=int, default=1)
    search = request.args.get("search", type=str, default=None)
    sort_by = request.args.get("sort_by", type=str, default="highest_match")
    pourcent = request.args.get("pourcent", type=int, default=111)

    if not rule_id:
        return jsonify({
            "message": "Missing rule_id",
            "similar_rules": []
        }), 400

    paginated_items, total_count, total_pages = RuleModel.get_similar_rules_paginated(
        rule_id=rule_id,
        page=page,
        per_page=limit,
        search=search,
        sort_by=sort_by,
        pourcent=pourcent
    )

    return jsonify({
        "similar_rules": paginated_items,  
        "total_count": total_count,
        "total_pages": total_pages,
        "current_page": page,
        "per_page": limit,
        "success": True,
        "toast_class": "success-subtle"
    }), 200



# delete_all_rule

@rule_blueprint.route('/delete_all_rule', methods=['GET'])
@login_required
def delete_all_rule():
    if current_user.is_admin() == False:
        return jsonify({"success": False, "message": "Access denied", "toast_class": "danger-subtle"}), 403
    url = request.args.get("url", type=str)
    if not url:
        return jsonify({"success": False, "message": "No url provided", "toast_class": "danger-subtle"}), 400

    success  = RuleModel.delete_all_rule_by_url(url)
    return jsonify({"success": True, "message": "All rules deleted", "toast_class": "success-subtle"}), 200
    


@rule_blueprint.route("/get_rules_page_filter_bundle", methods=['GET'])
def get_rules_page_filter_bundle() -> jsonify:
    """Get all the rules with filter"""
    page = int(request.args.get("page", 1))
    bundle_id = request.args.get("bundle_id", None)
    search = request.args.get("search", None)
    author = request.args.get("author", None)
    sort_by = request.args.get("sort_by", "newest")
    rule_type = request.args.get("rule_type", None) 

    if not bundle_id:
        return jsonify({"success": False, "message": "No bundle id provided", "toast_class": "danger-subtle"}), 400

    rules, total_rules = RuleModel.get_rules_page_filter_bundle_page(search, author, sort_by, rule_type ,page, bundle_id, 10)

    return jsonify({
        "rule": [r.to_json() for r in rules],
        "total_rules": total_rules,
        "total_pages": rules.pages
    }),200


@rule_blueprint.route("/get_all_rules_vulnerabilities_usage", methods=['GET'])
@memory_cache.cached(timeout=60, query_string=True)
def get_all_rules_vulnerabilities_usage():
    try:
        filters = RuleModel.parse_facet_filters(request.args, exclude=['vulnerabilities'])
        vulnerabilities = RuleModel.get_rules_vulnerabilities_usage(filters=filters)
        return jsonify({
            "success": True,
            "vulnerabilities": vulnerabilities
        })
    except Exception as e:

        return jsonify({"success": False, "message": internal_error(e)}), 500
    


@rule_blueprint.route('/get_rule_vulnerabilities_display/<int:rule_id>')
def get_rule_vulnerabilities_display(rule_id):
    """Returns the list of vulnerability identifier strings."""
    try:
        v_list = RuleModel.get_vulnerabilities_for_rule(rule_id)
        
        return jsonify({
            "success": True, 
            "vulnerabilities": v_list, 
            "total_vulnerabilities": len(v_list)
        })
    except Exception as e:
        return jsonify({"success": False, "message": internal_error(e)}), 500



@rule_blueprint.route('/test')
def test():
    return render_template('rule/test.html')


# The facet-usage endpoints below (sources/licenses/branches/authors/
# editors/tags/vulnerabilities, + attack.techniques_usage) back RuleList's
# filter dropdowns and are refetched on every OTHER filter change (each
# dropdown watches filterContext — see multiSourceFilter.js and siblings),
# so a single filter click can fan out into many of these at once. A short
# cache (60s, not the 24h home_charts uses — these need to stay reactive to
# rules being added/edited) absorbs that fan-out without going stale enough
# to matter. query_string=True: the cache key must include `q` (this
# facet's own search box) and the filter_context query string (every OTHER
# active filter) — two different filter states must never share a cached
# result.
@rule_blueprint.route('/get_rules_sources_usage')
@memory_cache.cached(timeout=60, query_string=True)
def get_rules_sources_usage():
    """Returns the list of sources, scoped to rules matching every other active filter."""
    search_query = request.args.get('q', '').strip()
    filters = RuleModel.parse_facet_filters(request.args, exclude=['source'])

    sources = RuleModel.get_sources_usage_with_filter(search_query, filters=filters)

    return jsonify([{"name": s.source, "count": s.count} for s in sources])

@rule_blueprint.route('/get_rules_licenses_usage')
@memory_cache.cached(timeout=60, query_string=True)
def get_rules_licenses_usage():
    """Returns the list of licenses, scoped to rules matching every other active filter."""
    search_query = request.args.get('q', '').strip()
    filters = RuleModel.parse_facet_filters(request.args, exclude=['license'])

    licenses = RuleModel.get_licenses_usage_with_filter(search_query, filters=filters)

    return jsonify([{"name": s.license, "count": s.count} for s in licenses])


@rule_blueprint.route('/get_rules_malware_usage')
@memory_cache.cached(timeout=60, query_string=True)
def get_rules_malware_usage():
    """Malware kinds (Ransomware, Stealer…) and their families, scoped to rules matching every other active filter."""
    filters = RuleModel.parse_facet_filters(request.args, exclude=['malware'])
    return jsonify(RuleModel.get_malware_usage_with_filter(filters=filters))

@rule_blueprint.route('/get_rules_platforms_usage')
@memory_cache.cached(timeout=60, query_string=True)
def get_rules_platforms_usage():
    """Platforms (Windows, Linux, AWS…) and their details, scoped to rules matching every other active filter."""
    filters = RuleModel.parse_facet_filters(request.args, exclude=['platforms'])
    return jsonify(RuleModel.get_platforms_usage_with_filter(filters=filters))


@rule_blueprint.route('/get_rules_branches_usage')
@memory_cache.cached(timeout=60, query_string=True)
def get_rules_branches_usage():
    """Returns the list of git branches, scoped to rules matching every other active filter."""
    search_query = request.args.get('q', '').strip()
    filters = RuleModel.parse_facet_filters(request.args, exclude=['branch'])

    branches = RuleModel.get_branches_usage_with_filter(search_query, filters=filters)

    return jsonify([{"name": b.branch, "count": b.count} for b in branches])


@rule_blueprint.route('/get_rules_authors_usage')
@memory_cache.cached(timeout=60, query_string=True)
def get_rules_authors_usage():
    """Returns distinct rule authors with their rule count, scoped to rules
    matching every other active filter."""
    search_query = request.args.get('q', '').strip()
    filters = RuleModel.parse_facet_filters(request.args, exclude=['author'])

    authors = RuleModel.get_authors_usage_with_filter(search_query=search_query, filters=filters)
    return jsonify([{"name": a.author, "count": a.count} for a in authors])


@rule_blueprint.route('/get_rules_editors_usage')
@memory_cache.cached(timeout=60, query_string=True)
def get_rules_editors_usage():
    """Returns distinct Rulezet editors (uploaders) with their rule count,
    scoped to rules matching every other active filter."""
    search_query = request.args.get('q', '').strip()
    filters = RuleModel.parse_facet_filters(request.args, exclude=['editor_names'])

    editors = RuleModel.get_editors_usage_with_filter(search_query=search_query, filters=filters)
    return jsonify([{"name": e.name, "count": e.count} for e in editors])



@rule_blueprint.route('/get_tags/<int:rule_id>')
def get_tags(rule_id):
    """Returns full tag objects associated with a rule for display purposes."""
    try:
        tags = RuleModel.get_tags_for_rule(rule_id)
        
        return jsonify({
            "success": True, 
            "tags": [t.to_json() for t in tags],
            "total_tags": len(tags)

        })
    except Exception as e:
        return jsonify({"success": False, "message": internal_error(e)}), 500
    
@rule_blueprint.route('/get_all_tags_usage')
# Only anonymous responses are cached: what's returned depends on who asks
# (private tags for their owner, every tag for an admin) and the cache key is
# the query string alone — cached for everyone, an admin's response could be
# served to a visitor.
@memory_cache.cached(timeout=60, query_string=True, unless=lambda: current_user.is_authenticated)
def get_all_tags_usage():
    try:
        filters = RuleModel.parse_facet_filters(request.args, exclude=['tags'])
        if request.args.get('view'):
            # Lazy MultiTagFilter: folders, one folder / search page, or the
            # selected chips — see tags_core.usage_view.
            from app.features.tags.tags_core import usage_view
            return jsonify({"success": True,
                            **usage_view(RuleModel.tag_usage_snapshot(filters), request.args)})
        tags = RuleModel.get_all_used_tags_with_counts(filters=filters)
        return jsonify({
            "success": True,
            "tags": tags
        })
    except Exception as e:
        return jsonify({"success": False, "message": internal_error(e)}), 500
    
@rule_blueprint.route('/get_rule_tags_display/<int:rule_id>')
def get_rule_tags_display(rule_id):
    """Returns full tag objects associated with a rule for display purposes."""
    try:
        tags = RuleModel.get_tags_for_rule(rule_id)
        
        return jsonify({
            "success": True, 
            "tags": [t.to_json() for t in tags],
            "total_tags": len(tags)

        })
    except Exception as e:
        return jsonify({"success": False, "message": internal_error(e)}), 500
    




from app.features.rule.utils.rule_export_names import ON_DUPLICATE, dedupe, duplicates, safe_filename


def _export_selection():
    """(rules, filters) of an export request — an explicit selection, the rules list's filters, or the older ones."""
    filters = {
        "search": request.args.get("search"),
        "search_field": request.args.get("search_field", "all"),
        "author": request.args.get("author"),
        "sort_by": request.args.get("sort_by", "newest"),
        "rule_type": request.args.get("rule_type"),
        "sources": request.args.get("sources"),
        "user_id": request.args.get("user_id"),
        "licenses": request.args.get("licenses"),
        "export_format": request.args.get("export_format", "json_each")
    }
    if filters["export_format"] not in ("json_each", "ext_each", "merged_by_type"):
        filters["export_format"] = "json_each"
    on_duplicate = request.args.get("on_duplicate", "rename")
    filters["on_duplicate"] = on_duplicate if on_duplicate in ON_DUPLICATE else "rename"

    vuln_raw = request.args.get("vulnerabilities", "")
    vuln_list = [v.strip() for v in vuln_raw.split(',') if v.strip()] if vuln_raw else []

    tag_raw = request.args.get("tags", "")
    tag_list = [t.strip() for t in tag_raw.split(',') if t.strip()] if tag_raw else []

    # Explicit selection takes precedence over filters (rule-data-table export)
    ids_raw = request.args.get("ids", "")
    ids = [int(i) for i in ids_raw.split(',') if i.strip().isdigit()] if ids_raw else []

    if ids:
        filters["ids"] = ids
        rules = RuleModel.get_active_rules_by_ids(ids)
    elif request.args.get("data_table_filters") == "1":
        # RuleList sends its full /rule/data_table filter set (ATT&CK,
        # branches, editors, CVE-only…) — apply it verbatim.
        rules = RuleModel.build_rules_data_table_query(**_data_table_filter_kwargs(request.args)).all()
    else:
        query = RuleModel.filter_rules(
            search=filters["search"],
            search_field=filters["search_field"],
            author=filters["author"],
            sort_by=filters["sort_by"],
            rule_type=filters["rule_type"],
            vulnerabilities=vuln_list,
            source=filters["sources"],
            user_id=filters["user_id"],
            license=filters["licenses"],
            tags=tag_list
        )
        rules = query.all()

    return rules, filters


@rule_blueprint.route('/export/check', methods=['GET'])
def check_rules_export():
    """Before a download: the names inside the rules that more than one exported rule holds (same arguments)."""
    rules, _ = _export_selection()
    found = duplicates(rules)
    return jsonify({"total": len(rules), "duplicates": found,
                    "rules_concerned": len({r['id'] for d in found for r in d['rules']})})


@rule_blueprint.route('/export/download', methods=['GET'])
def download_rules_export():
    rules, filters = _export_selection()
    if not rules:
        return "No rules found to export", 404

    memory_file = io.BytesIO()
    # unique file names (title_uuid); names inside the rules made unique or left out — never in JSON, which is re-imported
    mode = "keep" if filters["export_format"] == "json_each" else filters["on_duplicate"]
    exported, report = dedupe(rules, mode)

    with zipfile.ZipFile(memory_file, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("rules_export/metadata.json", json.dumps({
            "export_date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "total_rules": len(rules),
            "exported_rules": len(exported),
            "applied_filters": filters,
            "duplicate_names": report,
        }, indent=4))
        merged = {}
        for rule, content in exported:
            rtype = rule.format.upper() if rule.format else "UNKNOWN"
            if filters["export_format"] == 'json_each':
                zf.writestr(f"rules_export/{rtype}/{safe_filename(rule, 'json')}", json.dumps(rule_to_portable(rule), indent=4))
            elif filters["export_format"] == 'ext_each':
                zf.writestr(f"rules_export/{rtype}/{safe_filename(rule, rule.get_extension())}", content)
            else:
                ext = rule.get_extension()
                title = " ".join((rule.title or "").split())
                if ext == "xml":
                    header = ""
                elif ext in ("yml", "yaml", "kun"):
                    header = f"---\n# Rule: {title} ({rule.uuid})\n"            # one YAML document each
                else:
                    header = f"{'//' if ext in ('yar', 'nov', 'kql') else '#'} --- Rule: {title} ({rule.uuid}) ---\n"
                merged.setdefault((rtype, ext), []).append(f"\n{header}{content}\n")
        for (rtype, ext), contents in merged.items():
            zf.writestr(f"rules_export/{rtype}/{rtype}_merged.{ext}", "".join(contents))

    memory_file.seek(0)
    log_activity("rule.export", f"Exported {len(exported)} of {len(rules)} rule(s) (format={filters['export_format']}, duplicates={mode})",
                 extra={"format": filters["export_format"], "count": len(rules)}, is_public=False)
    return send_file(
        memory_file,
        mimetype='application/zip',
        as_attachment=True,
        download_name=f'rules_export_{datetime.now().strftime("%Y%m%d")}.zip'
    )
########################
#  Bundle from Filter  #
########################
@rule_blueprint.route('/bundle/create-from-filters', methods=['POST'])
@login_required
def bundle_from_filters():
    MAX_BUNDLE_RULES = 200
    data = request.json

    # Explicit ID selection takes priority over filters
    explicit_ids = data.get('ids')
    if explicit_ids:
        if len(explicit_ids) > MAX_BUNDLE_RULES:
            return jsonify({"message": f"Selection too large — maximum {MAX_BUNDLE_RULES} rules per bundle."}), 400
        rules_objects = RuleModel.get_active_rules_by_ids(explicit_ids)
    elif data.get('filter_query') is not None:
        # Same query string RuleList sends to /rule/data_table — so every
        # filter the list supports (ATT&CK, branches, editors, CVE-only,
        # quality range…) scopes the bundle exactly like what's on screen.
        from werkzeug.datastructures import MultiDict
        from urllib.parse import parse_qsl
        args = MultiDict(parse_qsl(str(data.get('filter_query') or '')))
        for k in ('page', 'per_page'):
            args.pop(k, None)
        if not any(v for k, v in args.items(multi=True) if k not in ('sort', 'dir', 'search_field', 'exact_match')):
            return jsonify({"message": "At least one filter must be active to create a bundle."}), 400
        query = RuleModel.build_rules_data_table_query(**_data_table_filter_kwargs(args))
        rules_objects = query.limit(MAX_BUNDLE_RULES + 1).all()
        if len(rules_objects) > MAX_BUNDLE_RULES:
            return jsonify({"message": f"Too many rules match these filters — maximum {MAX_BUNDLE_RULES}. Please refine your filters."}), 400
    else:
        # Legacy dict filters (older callers)
        filters = data.get('filters') or {}
        if not any([
            filters.get("search"), filters.get("rule_type"), filters.get("author"),
            filters.get("sources"), filters.get("tags"), filters.get("vulnerabilities"),
            filters.get("licenses"), filters.get("user_id"),
        ]):
            return jsonify({"message": "At least one filter must be active to create a bundle."}), 400

        query = RuleModel.filter_rules(
            search=filters.get("search"),
            search_field=filters.get("search_field", "all"),
            author=filters.get("author"),
            sort_by=filters.get("sort_by"),
            rule_type=filters.get("rule_type"),
            vulnerabilities=filters.get("vulnerabilities", []),
            source=filters.get("sources", []),
            user_id=filters.get("user_id"),
            license=filters.get("licenses", []),
            tags=filters.get("tags", []),
            exact_match=filters.get("exact_match", False)
        )
        rules_objects = query.limit(MAX_BUNDLE_RULES + 1).all()
        if len(rules_objects) > MAX_BUNDLE_RULES:
            return jsonify({"message": f"Too many rules match these filters — maximum {MAX_BUNDLE_RULES}. Please refine your filters."}), 400

    if not rules_objects:
        return jsonify({"message": "No rules found to bundle"}), 404

    rule_ids = [r.id for r in rules_objects]

    # This only resolves/creates the target bundle — it deliberately does NOT
    # add the matched rules to it. The user places them manually (drag or
    # "Add") from the rule library in the structure editor; auto-adding used
    # to dump everything into an "Unsorted" folder the user never asked for.
    try:
        existing_id = data.get('existing_bundle_id')

        if existing_id:
            bundle = BundleModel.get_bundle_by_id(existing_id)
            if not bundle:
                return jsonify({"message": "Bundle not found"}), 404
            if bundle.user_id != current_user.id and not current_user.is_admin():
                return jsonify({"message": "You don't have permission to edit this bundle"}), 403
        else:
            if BundleModel.bundle_name_taken(data.get('new_bundle_name'), current_user.id):
                return jsonify({"message": "You already have a bundle with this name"}), 409
            dict_form = {
                "name": data.get('new_bundle_name'),
                "description": data.get('new_bundle_description'),
                "public": data.get('is_public', True)
            }
            bundle = BundleModel.create_bundle(dict_form, current_user)
            if not bundle:
                return jsonify({"message": "Failed to create bundle"}), 500

        return jsonify({
            "success": True,
            "message": "Bundle processed successfully",
            "uuid": bundle.uuid,
            "id": bundle.id,
            "rule_ids": rule_ids
        }), 200

    except Exception as e:
        return jsonify({"message": internal_error(e)}), 500
    

#####################
#   Similar rules   #
#####################

@rule_blueprint.route("/similar_get_info_session/<sid>", methods=['GET'])
@login_required
def similar_get_info_session(sid):
    for s in SimilarityModel.sessions:
        if s.uuid == sid:
            return jsonify(s.info)

    r = RuleModel.get_similarity_result(sid)
    if r:
        if not r.info:
            return jsonify({"message": "No details available"}), 200
        
        try:
           
            return jsonify(json.loads(r.info))
        except (json.JSONDecodeError, TypeError):
            return jsonify({"info": r.info, "status": "completed"})

    return jsonify({"message": "Session Not found", 'toast_class': "danger-subtle"}), 404


@rule_blueprint.route("/similar_loading_status/<sid>", methods=['GET'])
@login_required
def similar_loading_status(sid):
    is_finished = request.args.get('is_finished', 'false', type=str)
    if not is_finished == 'true':
        for s in SimilarityModel.sessions:
            if s.uuid == sid:
                s.watched = True
                return jsonify(s.status())
        
    r = RuleModel.get_similarity_result(sid)
    if r:
        loc = r.to_json()
        if not loc:
            return {"error": "Session not found"}, 404

        if "total" not in loc:
            loc["total"] = 100

        loc["remaining"] = 0
        

        return loc
    return {"message": "Session Not found", 'toast_class': "danger-subtle"}, 404


@rule_blueprint.route("/similar_rules/update", methods=['GET' ,'POST'])
@login_required
def similar_update():
    def _notify_similarity(session):
        try:
            from app.features.notification.notification_core import notify_admins_session_started
            notify_admins_session_started(
                user         = current_user,
                session_type = 'similarity',
                session_uuid = session.uuid,
                label        = 'Similarity analysis running',
                link         = f'/rule/similar_loading/{session.uuid}',
            )
        except Exception as _e:
            print(f"[rule] notify_admins_session_started (similarity) error: {_e}")

    # Whole-instance runs (GET wipes every pair, 'all' / 'new_only' scan every rule) are admin work;
    # anyone signed in may only refresh one rule's similar rules (button on the rule page).
    if not current_user.is_admin():
        data = request.get_json(silent=True) or {}
        ids = data.get('selected_ids') if isinstance(data, dict) else None
        if request.method != "POST" or data.get('mode') != 'partial' or not isinstance(ids, list) or len(ids) != 1 \
                or not isinstance(ids[0], int):
            return {"message": "Only an admin can run the similarity analysis on many rules.",
                    "toast_class": "danger-subtle"}, 403

    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        similar_session = SimilarityModel.Similarity_class(current_user, "Update similar rules", mode="filter", params=data)
        # Append before start(): start() spawns the background thread
        # immediately, and a fast-finishing run (small target set) can reach
        # its own sessions.remove(self) before this line runs otherwise —
        # since removal is a no-op when self isn't in the list yet, the
        # already-finished session then gets appended right after and never
        # gets cleaned up.
        SimilarityModel.sessions.append(similar_session)
        similar_session.start()
        _notify_similarity(similar_session)

        return {
            "message": "Update check started successfully. Processing repositories...",
            "session_uuid": similar_session.uuid,
            "toast_class": "success-subtle"
        }, 201
    else:
        similar_session = SimilarityModel.Similarity_class(current_user, "Update similar rules", mode="global")
        SimilarityModel.sessions.append(similar_session)
        similar_session.start()
        _notify_similarity(similar_session)

        return {
            "message": "Update check started successfully. Processing repositories...",
            "session_uuid": similar_session.uuid,
            "toast_class": "success-subtle"
        }, 201


@rule_blueprint.route("/similar_loading/<sid>", methods=['GET'])
@login_required
def similar_loading(sid):
    
    for s in SimilarityModel.sessions:
        if s.uuid == sid:
            return render_template("rule/compare_rules/similar_rule.html", sid=sid)
    r = RuleModel.get_similarity_result(sid)
    if r:
        return render_template("rule/compare_rules/similar_rule.html", sid=sid)
    return render_template("404.html"), 404

@rule_blueprint.route("/similar_detail/<int:rule_id>")
@login_required
def similar_detail(rule_id):
    page = request.args.get('page', 1, type=int)
    per_page = min(request.args.get('per_page', 10, type=int), 50)

    pagination = RuleModel.get_similar_rules_query(rule_id).paginate(page=page, per_page=per_page)

    result = []
    for sim, rule_source, rule_target in pagination.items:
        result.append({
            "rule_id": rule_target.id, 
            "score": sim.score,
            "rule_a_data": {
                "id": rule_source.id,
                "title": rule_source.title,
                "content": rule_source.to_string if hasattr(rule_source, 'to_string') else "",
                **rule_source.to_json() 
            },
            "rule_b_data": {
                "id": rule_target.id,
                "title": rule_target.title,
                "content": rule_target.to_string if hasattr(rule_target, 'to_string') else "",
                **rule_target.to_json()
            }
        })
        
    return jsonify({
        "items": result,
        "has_next": pagination.has_next,
        "total": pagination.total,
        "total_pages": pagination.pages,
        "current_page": pagination.page
    })

@rule_blueprint.route("/similar_global_duplicates")
@login_required
def similar_global_duplicates():
    page = request.args.get('page', 1, type=int)
    per_page = min(request.args.get('per_page', 20, type=int), 50)
    min_score = request.args.get('min_score', 0.80, type=float)
    search = (request.args.get('search', '') or '').strip()

    filters = {
        "format": request.args.get('format'),
        "source_mode": request.args.get('source_mode', 'all'),
        "author_mode": request.args.get('author_mode', 'all')
    }

    pagination = RuleModel.get_top_global_duplicates_query(
        min_score=min_score,
        filters=filters,
        search=search
    ).paginate(page=page, per_page=per_page)

    result = []
    for sim, rule_a, rule_b in pagination.items:
        result.append({
            "score": sim.score,
            # Objet Rule A
            "rule_a_data": {
                "id": rule_a.id,
                "title": rule_a.title or f"Rule #{rule_a.id}",
                "content": rule_a.to_string if hasattr(rule_a, 'to_string') else "",
                **rule_a.to_json()
            },
            # Objet Rule B
            "rule_b_data": {
                "id": rule_b.id,
                "title": rule_b.title or f"Rule #{rule_b.id}",
                "content": rule_b.to_string if hasattr(rule_b, 'to_string') else "",
                **rule_b.to_json()
            }
        })
        
    return jsonify({
        "items": result,
        "has_next": pagination.has_next,
        "total": pagination.total,
        "total_pages": pagination.pages,
        "current_page": pagination.page
    })
@rule_blueprint.route("/similar_detail_page/<int:rule_id>")
@login_required
def similar_detail_page(rule_id):
    return redirect(url_for('rule.detail_rule_similarity', rule_id=rule_id))

@rule_blueprint.route("/history_updater/list", methods=['GET'])
@login_required
def history_updater_list():
    page = request.args.get('page', 1, type=int)
    per_page = min(request.args.get('per_page', 20, type=int), 50)
    running_uuids = {s.uuid for s in SimilarityModel.sessions}
    github_importer_list = RuleModel.get_similarity_list_page(page, per_page=per_page, exclude_uuids=running_uuids)

    return {"history": [g.to_json() for g in github_importer_list], 
            "total_history": github_importer_list.total, 
            "total_pages": github_importer_list.pages}, 200

@rule_blueprint.route("/history_updater/list_in_progress", methods=['GET'])
@login_required
def history_updater_list_in_progress():
    is_admin = current_user.is_admin()
    current_user_id = current_user.id
    unique_sessions = {
        s.uuid: {"uuid": s.uuid, "info": s.info, "date_time": s.start_time, "mode" : s.mode, "step" : s.status_message, "percentage" : s.indexing_progress} 
        for s in SimilarityModel.sessions
        if is_admin or s.current_user.id == current_user_id
    }

    return {"history": list(unique_sessions.values())}, 200

@rule_blueprint.route("/history_updater/delete/<uuid>", methods=['GET'])
@login_required
def history_updater_delete(uuid):
    if current_user.is_admin() == False:
        return {"message": "Access denied", 'toast_class': "danger-subtle", "success": False}, 403
    success = RuleModel.delete_similarity_history(uuid)
    if not success:
        return {"message": "Failled to delete history", 'toast_class': "danger-subtle","success": False}, 500
    return {"message": "History deleted", 'toast_class': "success-subtle", "success": True}, 200



@rule_blueprint.route("/similarity", methods=['GET'])
def similarity():
    rule_id = request.args.get('rule_id', None, type=int)
    number = request.args.get('number', None, type=int)
    
    results = RuleModel.get_similar_rule(rule_id, number)
    
    if not results:
        return {"success": False, "rules": []}, 200

    formatted_rules = []
    for similarity_entry, rule_info in results:
        formatted_rules.append({
            "id": rule_info.id,          
            "name": rule_info.title,    
            "format": rule_info.format,  
            "score": similarity_entry.score,
            "description": rule_info.description,
            "uuid": rule_info.uuid,
            "author": rule_info.author
        })

    return {"success": True, "rules": formatted_rules}, 200


@rule_blueprint.route('/bulk_tag', methods=['GET'])
@login_required
def bulk_tag():
    """Moved: Rule actions › Add / remove tags (Tag managers tag any rule there)."""
    return redirect('/rule-actions/?module=tags')


# ── Rule Scope (environment / "works for me") ─────────────────────────────────

@rule_blueprint.route('/get_scopes/<int:rule_id>', methods=['GET'])
def get_scope_list(rule_id):
    current_user_id = current_user.id if current_user.is_authenticated else None
    data = RuleModel.get_scopes(
        rule_id, current_user_id,
        page=request.args.get('page', 1, type=int),
        per_page=request.args.get('per_page', 20, type=int),
        works_filter=request.args.get('filter', 'all'),
        search=(request.args.get('q', '') or '')[:100],
        criterion=(request.args.get('crit_key', ''), request.args.get('crit_value', '')),
        notes_only=request.args.get('notes') == '1',
        sort=request.args.get('sort', 'newest'),
        author_id=(current_user_id if request.args.get('mine') == '1'
                   else request.args.get('author', type=int)),
    )
    return jsonify({'success': True, **data}), 200


@rule_blueprint.route('/scope/<int:rule_id>', methods=['POST'])
@login_required
def scope_upsert(rule_id):
    rule = RuleModel.get_rule(rule_id)
    if not rule:
        return jsonify({'success': False, 'message': 'Rule not found'}), 404
    data    = request.get_json() or {}
    works   = bool(data.get('works', True))
    entries = data.get('entries', [])
    comment = (data.get('comment') or '').strip()[:10000]   # Markdown, rendered client-side (sanitized)
    if not isinstance(entries, list):
        return jsonify({'success': False, 'message': 'entries must be a list'}), 400
    # Environment criteria: {key, value} strings only, bounded; empty values dropped.
    clean_entries = []
    for e in entries[:20]:
        if not isinstance(e, dict):
            continue
        key, value = e.get('key'), e.get('value')
        if not isinstance(key, str) or not isinstance(value, str):
            continue
        key, value = key.strip()[:40], value.strip()[:100]
        if key and value:
            clean_entries.append({'key': key, 'value': value})
    scope_id = data.get('scope_id')
    if scope_id is not None and not isinstance(scope_id, int):
        return jsonify({'success': False, 'message': 'Invalid declaration id'}), 400
    scope_json, is_new, error = RuleModel.save_scope(rule_id, current_user.id, works, clean_entries, comment, scope_id)
    if error == 'duplicate':
        return jsonify({'success': False, 'message': 'You already declared exactly this scope for this rule.'}), 409
    if error == 'not_found':
        return jsonify({'success': False, 'message': 'Declaration not found'}), 404
    action = 'rule.scope_add' if is_new else 'rule.scope_update'
    label  = 'Declared' if is_new else 'Updated'
    log_activity(action, f"{label} scope for rule '{rule.title}' — works={works}",
                 target_type='rule', target_id=rule_id, target_uuid=rule.uuid)
    return jsonify({'success': True, 'scope': scope_json}), 200


@rule_blueprint.route('/scope/<int:rule_id>/<int:scope_id>', methods=['DELETE'])
@login_required
def scope_delete(rule_id, scope_id):
    """Delete one scope declaration — its author or an admin."""
    rule = RuleModel.get_rule(rule_id)
    if not rule:
        return jsonify({'success': False, 'message': 'Rule not found'}), 404
    deleted = RuleModel.delete_scope(rule_id, scope_id, current_user)
    if not deleted:
        return jsonify({'success': False, 'message': 'No declaration found'}), 404
    log_activity('rule.scope_delete', f"Removed scope declaration for rule '{rule.title}'",
                 target_type='rule', target_id=rule_id, target_uuid=rule.uuid)
    return jsonify({'success': True}), 200


# ── Trash (soft delete management) ────────────────────────────────────────────

@rule_blueprint.route('/trash', methods=['GET'])
@login_required
def trash():
    if not current_user.is_admin():
        return render_template('access_denied.html'), 403
    return render_ui('rule/trash.html')


@rule_blueprint.route('/trash/data_table', methods=['GET'])
@login_required
def trash_data_table():
    """v2 page: RuleList's feed on the deleted rules (trash_core)."""
    if not current_user.is_admin():
        return jsonify({'success': False}), 403
    from app.features.rule import trash_core
    return jsonify(trash_core.page(_data_table_filter_kwargs(request.args), request.args, request.args.get('page', 1, type=int),
                                   request.args.get('per_page', 12, type=int), current_user))


@rule_blueprint.route('/trash/facet', methods=['GET'])
@login_required
def trash_facet():
    """v2 page: the values of one filter menu (fmt, src, when, by, batch) with their count."""
    if not current_user.is_admin():
        return jsonify({'success': False}), 403
    from app.features.rule import trash_core
    items = trash_core.facet(request.args.get('field', ''), _data_table_filter_kwargs(request.args), request.args)
    if items is None:
        return jsonify({'message': 'Unknown field'}), 400
    return jsonify({'items': items})


@rule_blueprint.route('/get_trash_rules', methods=['GET'])
@login_required
def get_trash_rules():
    if not current_user.is_admin():
        return jsonify({'success': False}), 403
    from app.core.db_class.user import User as UserModel
    page         = request.args.get('page', 1, type=int)
    search       = request.args.get('search', '').strip() or None
    source       = request.args.get('source', '').strip() or None
    batch_uuid   = request.args.get('batch_uuid', '').strip() or None
    fmt          = request.args.get('format', '').strip() or None
    deleted_from = request.args.get('deleted_from', '').strip() or None
    deleted_to   = request.args.get('deleted_to', '').strip() or None

    pagination = RuleModel.get_deleted_rules(
        page=page, search=search, source=source,
        batch_uuid=batch_uuid, fmt=fmt,
        deleted_from=deleted_from, deleted_to=deleted_to,
    )

    _user_cache = {}
    def _username(uid):
        if not uid:
            return None
        if uid not in _user_cache:
            u = UserModel.query.get(uid)
            _user_cache[uid] = (u.first_name + ' ' + u.last_name).strip() if u else None
        return _user_cache[uid]

    def rule_json(r):
        return {
            'id':                r.id,
            'uuid':              r.uuid,
            'title':             r.title,
            'format':            r.format,
            'source':            r.source,
            'branch':            r.branch,
            'author':            r.author,
            'description':       r.description,
            'to_string':         r.to_string,
            'deleted_at':        r.deleted_at.strftime('%Y-%m-%d %H:%M') if r.deleted_at else None,
            'deleted_by':        _username(r.deleted_by_id),
            'delete_batch_uuid': r.delete_batch_uuid,
        }

    return jsonify({
        'success':     True,
        'rules':       [rule_json(r) for r in pagination.items],
        'total':       pagination.total,
        'total_pages': pagination.pages,
        'page':        pagination.page,
        'batches':     RuleModel.get_deleted_batches(),
        'count':       RuleModel.count_deleted_rules(),
    }), 200


@rule_blueprint.route('/restore/<int:rule_id>', methods=['POST'])
@login_required
def restore_rule_route(rule_id):
    if not current_user.is_admin():
        return jsonify({'success': False}), 403
    rule = RuleModel.get_rule(rule_id, include_deleted=True)
    result = RuleModel.restore_rule(rule_id)

    if result is True:
        if rule:
            log_activity('rule.restore', f"Restored rule '{rule.title}' (id={rule_id})",
                         target_type='rule', target_id=rule_id, target_uuid=rule.uuid)
        return jsonify({'success': True}), 200

    if isinstance(result, tuple) and result[0] == "CONFLICT":
        active_rule = result[1]
        return jsonify({
            'success':    False,
            'conflict':   True,
            'trash_id':   rule_id,
            'trash_title': rule.title if rule else '',
            'active_id':   active_rule.id,
            'active_title': active_rule.title,
            'active_uuid':  active_rule.uuid,
            'active_created': active_rule.creation_date.strftime('%Y-%m-%d %H:%M') if active_rule.creation_date else '',
        }), 409

    return jsonify({'success': False}), 404


@rule_blueprint.route('/resolve_conflict', methods=['POST'])
@login_required
def resolve_conflict():
    """Admin chooses which rule to keep when a restore conflict occurs."""
    if not current_user.is_admin():
        return jsonify({'success': False}), 403
    data       = json_object()
    action     = data.get('action')          # 'keep_active' | 'keep_trash'
    trash_id   = as_db_id(data.get('trash_id'))
    active_id  = as_db_id(data.get('active_id'))
    if action in ('keep_active', 'keep_trash') and not (trash_id and active_id):
        return jsonify({'success': False, 'message': 'trash_id and active_id are required'}), 400

    if action == 'keep_active':
        # Just permanently delete the trashed copy
        ok = RuleModel.permanent_delete_rule(trash_id)
        log_activity('rule.conflict_resolved', f"Conflict resolved — kept active rule id={active_id}, discarded trash id={trash_id}")
        return jsonify({'success': ok}), 200

    if action == 'keep_trash':
        # Check everything BEFORE deleting anything: the two ids must really be
        # a trashed rule and the active rule holding the same content —
        # otherwise a wrong id would permanently delete an unrelated rule.
        trashed = RuleModel.get_rule(trash_id, include_deleted=True)
        active = RuleModel.get_rule(active_id)
        if not trashed or not trashed.is_deleted or not active:
            return jsonify({'success': False, 'message': 'Rule not found'}), 404
        if trashed.content_hash != active.content_hash:
            return jsonify({'success': False, 'message': 'These two rules are not in conflict'}), 400
        # Drop the active duplicate, then restore the trashed rule.
        RuleModel.soft_delete_rule(active.id, current_user.id)
        RuleModel.permanent_delete_rule(active.id)
        if RuleModel.restore_rule(trashed.id) is not True:
            return jsonify({'success': False, 'message': 'Could not restore the rule'}), 500
        log_activity('rule.conflict_resolved', f"Conflict resolved — restored trash id={trash_id}, removed active id={active_id}")
        return jsonify({'success': True}), 200

    return jsonify({'success': False, 'message': 'Unknown action'}), 400


TRASH_JOB_THRESHOLD = 50   # above this count → background job


def _create_trash_job(job_type: str, label: str, payload: dict):
    """Helper to create a background job for trash operations."""
    import app.features.jobs.jobs_core as JobsModel
    return JobsModel.create_job(job_type=job_type, payload=payload,
                                label=label, created_by=current_user.id)


def _trash_selection(data, all_flag):
    """What a bulk trash action targets: (ids, all, batch_uuid, error).
    Exactly one explicit choice is required — a list of ids, a batch uuid, a
    filter, or `<all_flag>: true` — so an empty or unreadable body never means
    "the whole trash". A filter comes as {matching: "<query string of the list>",
    expected: <the number of rules shown>}: if it now matches another number,
    nothing is done — what was confirmed is not what would be touched."""
    if 'matching' in data:
        matching, expected = data.get('matching'), data.get('expected')
        if not isinstance(matching, str) or not isinstance(expected, int) or isinstance(expected, bool):
            return [], False, None, 'matching (a query string) and expected (a number) are required'
        from urllib.parse import parse_qsl
        from werkzeug.datastructures import MultiDict
        from app.features.rule import trash_core
        args = MultiDict(parse_qsl(matching))
        ids = trash_core.ids(_data_table_filter_kwargs(args), args)
        if not ids:
            return [], False, None, 'No rule of the trash matches these filters.'
        if len(ids) != expected:
            return [], False, None, f'The trash changed: {len(ids)} rules match now, not {expected}. Check the list and try again.'
        return ids, False, None, None
    raw_ids = data.get('ids')
    if raw_ids:
        ids = [as_db_id(i) for i in raw_ids] if isinstance(raw_ids, list) else [None]
        if None in ids:
            return [], False, None, 'ids must be a list of rule ids'
        return ids, False, None, None
    batch_uuid = data.get('batch_uuid')
    if batch_uuid:
        if not isinstance(batch_uuid, str):
            return [], False, None, 'batch_uuid must be a string'
        return [], False, batch_uuid, None
    if data.get(all_flag) is True:
        return [], True, None, None
    return [], False, None, f'Nothing selected: send ids, batch_uuid or {all_flag}: true'


@rule_blueprint.route('/restore_bulk', methods=['POST'])
@login_required
def restore_rules_bulk():
    if not current_user.is_admin():
        return jsonify({'success': False}), 403
    rule_ids, restore_all, batch_uuid, error = _trash_selection(json_object(), 'restore_all')
    if error:
        return jsonify({'success': False, 'message': error}), 400
    if batch_uuid:
        return restore_batch(batch_uuid)
    count       = len(rule_ids) if rule_ids else RuleModel.count_deleted_rules()

    if count > TRASH_JOB_THRESHOLD:
        payload = {'ids': rule_ids, 'restore_all': restore_all, 'batch_uuid': batch_uuid}
        label   = f"Restore {count} rule(s) from trash"
        job     = _create_trash_job('trash_restore_bulk', label, payload)
        log_activity('rule.restore_bulk', f"Queued restore of {count} rule(s) via job",
                     extra={'job_uuid': job.uuid if job else None})
        return jsonify({'success': True, 'job': True, 'job_uuid': job.uuid if job else None,
                        'message': f'{count} rules — restore queued as background job.'}), 202

    restored = RuleModel.restore_rules_bulk(rule_ids) if rule_ids else \
               RuleModel.restore_rules_bulk([r.id for r in RuleModel.get_deleted_rules(page=1, per_page=10000).items])
    log_activity('rule.restore_bulk', f"Restored {restored} rule(s)", extra={'rule_ids': rule_ids})
    return jsonify({'success': True, 'restored': restored}), 200


@rule_blueprint.route('/restore_batch/<batch_uuid>', methods=['POST'])
@login_required
def restore_batch(batch_uuid):
    if not current_user.is_admin():
        return jsonify({'success': False}), 403
    from app.core.db_class.rule import Rule as _Rule
    count = _Rule.query.filter(_Rule.is_deleted == True, _Rule.delete_batch_uuid == batch_uuid).count()

    if count > TRASH_JOB_THRESHOLD:
        payload = {'batch_uuid': batch_uuid}
        label   = f"Restore batch of {count} rule(s)"
        job     = _create_trash_job('trash_restore_bulk', label, payload)
        log_activity('rule.restore_bulk', f"Queued batch restore of {count} rule(s)",
                     extra={'batch_uuid': batch_uuid, 'job_uuid': job.uuid if job else None})
        return jsonify({'success': True, 'job': True, 'job_uuid': job.uuid if job else None,
                        'message': f'{count} rules — restore queued as background job.'}), 202

    restored = RuleModel.restore_batch(batch_uuid)
    log_activity('rule.restore_bulk', f"Restored batch of {restored} rule(s)",
                 extra={'batch_uuid': batch_uuid})
    return jsonify({'success': True, 'restored': restored}), 200


@rule_blueprint.route('/permanent_delete/<int:rule_id>', methods=['POST'])
@login_required
def permanent_delete_rule(rule_id):
    if not current_user.is_admin():
        return jsonify({'success': False}), 403
    rule = RuleModel.get_rule(rule_id, include_deleted=True)
    title, uuid = (rule.title, rule.uuid) if rule else (rule_id, None)     # read before the row goes
    ok   = RuleModel.permanent_delete_rule(rule_id)
    if ok:
        log_activity('rule.permanent_delete',
                     f"Permanently deleted rule '{title}' (id={rule_id})",
                     target_type='rule', target_id=rule_id, target_uuid=uuid)
    return jsonify({'success': ok}), 200 if ok else 404


@rule_blueprint.route('/permanent_delete_bulk', methods=['POST'])
@login_required
def permanent_delete_bulk():
    if not current_user.is_admin():
        return jsonify({'success': False}), 403
    ids, delete_all, batch_uuid, error = _trash_selection(json_object(), 'delete_all')
    if error:
        return jsonify({'success': False, 'message': error}), 400
    if batch_uuid:
        from app.core.db_class.rule import Rule as _Rule
        ids = [r.id for r in _Rule.query.filter(_Rule.is_deleted == True,
                                                _Rule.delete_batch_uuid == batch_uuid).all()]
    count      = len(ids) if (ids or batch_uuid) else RuleModel.count_deleted_rules()

    if count > TRASH_JOB_THRESHOLD:
        payload = {'ids': ids, 'delete_all': delete_all, 'batch_uuid': batch_uuid}
        label   = f"Permanently delete {count} rule(s) from trash"
        job     = _create_trash_job('trash_permanent_delete_bulk', label, payload)
        log_activity('rule.permanent_delete_bulk', f"Queued permanent delete of {count} rule(s) via job",
                     extra={'job_uuid': job.uuid if job else None})
        return jsonify({'success': True, 'job': True, 'job_uuid': job.uuid if job else None,
                        'message': f'{count} rules — deletion queued as background job.'}), 202

    if delete_all:
        ids = [r.id for r in RuleModel.get_deleted_rules(page=1, per_page=10000).items]
    deleted = RuleModel.permanent_delete_bulk(ids)
    log_activity('rule.permanent_delete_bulk', f"Permanently deleted {deleted} rule(s)",
                 extra={'count': deleted})
    return jsonify({'success': True, 'deleted': deleted}), 200


@rule_blueprint.route('/rulelist_test', methods=['GET'])
def rulelist_test():
    """Dev/test page for the RuleList component — showcases all modes."""
    return render_template('rule/rulelist_test.html')


@rule_blueprint.route("/org_badge_owners", methods=['GET'])
def get_org_badge_owners():
    """Public: the repositories and users whose rules carry the organisation badge (CIRCL by
    default) — fetched once per page by the rules list."""
    return jsonify(RuleModel.org_badge_owners())


@rule_blueprint.app_template_global('rule_org_badge')
def _rule_org_badge(rule):
    return RuleModel.rule_org_badge(rule)
