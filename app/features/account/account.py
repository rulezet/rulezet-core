from typing import Union
import threading
import time
import datetime
from app.core.db_class.connector import InstanceConfig, RegisteredInstance
from app.core.db_class.user import User
from ... import db
from ... import oauth
from flask import Blueprint, jsonify, render_template, redirect, url_for, request, flash, session, current_app, abort
from app.core.utils.official_instance import is_official_instance
from app.core.utils.moved_settings import sign_up_open
from .form import LoginForm, EditUserForm, AddNewUserForm, ForgotPasswordForm, ResetPasswordForm
from ..rule import rule_core as RuleModel
from . import account_core as AccountModel
from . import people_core as PeopleModel
from . import oidc_core as OIDCModel
from ..bundle import bundle_core as BundleModel
from ...core.utils.utils import as_db_id, form_to_dict, generate_api_key, json_object, safe_referrer
from ...core.utils.activity_log import log_activity
from flask_login import current_user, login_required, login_user, logout_user
from datetime import datetime, timedelta, timezone
from collections import Counter
from urllib.parse import urlparse

# Login brute-force guard: failed password attempts per client IP, kept on the
# SERVER (a counter stored in the user's own session cookie can be reset just
# by dropping the cookie). In-process, so per gunicorn worker — enough to make
# online guessing impractical; a multi-worker deployment would want Redis.
RATE_LIMIT_WINDOW  = 300  # seconds
MAX_LOGIN_ATTEMPTS = 5    # failed attempts per IP per window

_login_failures = {}

# Longest text a user search looks for — nobody's name is longer, and an
# unbounded LIKE pattern is a cheap way to make the database work hard.
MAX_SEARCH_LENGTH = 100
_login_failures_lock = threading.Lock()

account_blueprint = Blueprint(
    'account',
    __name__,
    template_folder='templates',
    static_folder='static'
)


def get_client_ip():
    """Client IP. Never read X-Forwarded-For / X-Real-IP here — any client can
    send them; behind a reverse proxy, ProxyFix (app/__init__.py, PROXY_COUNT)
    already turns the trusted hop into request.remote_addr."""
    return request.remote_addr or 'unknown'


def is_safe_next_url(target):
    """Return True if ``target`` is a safe local redirect target."""
    if not target or any(c in target for c in '\r\n\t'):
        return False
    parsed = urlparse(target)
    if parsed.scheme or parsed.netloc:
        return False
    # Reject protocol-relative URLs like //evil and backslash variants.
    return target.startswith('/') and not target.startswith('//') and not target.startswith('/\\')


def _post_login_redirect(default='/', target=None):
    target = target if target is not None else request.args.get('next')
    if is_safe_next_url(target):
        return redirect(target)
    return redirect(default)


def _login_blocked_for():
    """Seconds left before this IP may try again, or 0 if it may."""
    ip, now = get_client_ip(), time.time()
    with _login_failures_lock:
        recent = [t for t in _login_failures.get(ip, []) if now - t < RATE_LIMIT_WINDOW]
        if recent:
            _login_failures[ip] = recent
        else:
            _login_failures.pop(ip, None)
        if len(recent) >= MAX_LOGIN_ATTEMPTS:
            return int(RATE_LIMIT_WINDOW - (now - recent[0])) + 1
    return 0


def _record_login_failure():
    ip, now = get_client_ip(), time.time()
    with _login_failures_lock:
        _login_failures.setdefault(ip, []).append(now)
        # Bound memory: forget IPs whose last failure is out of the window.
        if len(_login_failures) > 10000:
            for key in [k for k, v in _login_failures.items() if now - v[-1] >= RATE_LIMIT_WINDOW]:
                _login_failures.pop(key, None)


def _clear_login_failures():
    with _login_failures_lock:
        _login_failures.pop(get_client_ip(), None)

###############
# User action #
###############

@account_blueprint.route("/")
@login_required
def index() -> render_template:
    """Redirect to the user section"""
    from app.features.roles.roles_core import get_user_roles
    return render_template("account/account_index.html", user=current_user,
                            user_roles=get_user_roles(current_user.id))

@account_blueprint.route("/admin/instances")
@login_required
def admin_instances():
    import uuid as _uuid_mod
    from flask import current_app, abort
    from sqlalchemy import func
    from app import db
    from app.core.db_class.connector import RemotePullLog
    if not current_user.is_admin() or not is_official_instance():
        abort(404)
    instances = RegisteredInstance.query.order_by(RegisteredInstance.last_seen.desc()).all()
    own_cfg   = InstanceConfig.query.first()

    # Pull counts per instance UUID (one query)
    pull_counts = {
        row.instance_uuid: row.cnt
        for row in db.session.query(
            RemotePullLog.instance_uuid,
            func.count(RemotePullLog.id).label('cnt'),
        ).group_by(RemotePullLog.instance_uuid).all()
        if row.instance_uuid
    }
    # Last pull date per instance UUID
    last_pulls = {
        row.instance_uuid: row.last
        for row in db.session.query(
            RemotePullLog.instance_uuid,
            func.max(RemotePullLog.created_at).label('last'),
        ).group_by(RemotePullLog.instance_uuid).all()
        if row.instance_uuid
    }

    # Same GitHub-release cache the update banner uses (see
    # _start_update_checker in app/__init__.py) — reused here instead of a
    # second live GitHub call, so this list can flag a registered instance
    # as outdated too.
    latest_release = current_app.config.get('LATEST_RELEASE') or {}
    latest_version = latest_release.get('version')

    instances_data = []
    for inst in instances:
        d = inst.to_json()
        d['pull_count'] = pull_counts.get(inst.uuid, 0)
        last = last_pulls.get(inst.uuid)
        d['last_pull'] = last.strftime('%Y-%m-%d %H:%M') if last else None
        d['is_outdated'] = bool(
            latest_version and inst.version and inst.version.lstrip('v') != latest_version
        )
        instances_data.append(d)

    return render_template(
        "admin/instances.html",
        instances=instances_data,
        own_uuid=own_cfg.uuid if own_cfg else None,
        latest_version=latest_version,
    )


@account_blueprint.route("/admin/instances/<string:instance_uuid>/pulls")
@login_required
def admin_instance_pulls(instance_uuid):
    from flask import current_app, abort, jsonify
    from app.core.db_class.connector import RemotePullLog
    if not current_user.is_admin() or not is_official_instance():
        abort(404)
    logs = (RemotePullLog.query
            .filter_by(instance_uuid=instance_uuid)
            .order_by(RemotePullLog.created_at.desc())
            .limit(100)
            .all())
    return jsonify([l.to_json() for l in logs])


@account_blueprint.route("/admin/all_users")
@login_required
def user_list() -> render_template:
    """Redirect to the user section"""
    if not current_user.is_admin():
        return render_template("access_denied.html"), 403
    from app.features.ui.ui_core import render_ui
    return render_ui("admin/user_list.html")


@account_blueprint.route("/admin/organisations")
@login_required
def organisations_page() -> render_template:
    """Admin: the organisations (v2 page; the classic interface manages them from its user list)."""
    if not current_user.is_admin():
        return render_template("access_denied.html"), 403
    from app.features.ui.ui_core import current_ui
    if current_ui() != 'v2':
        return redirect(url_for('account.user_list'))
    return render_template("v2/admin/organisations.html")

@account_blueprint.route("/detail_user/<int:user_id>")
@login_required
def detail_user(user_id) -> render_template:
    """Redirect to the detail user section"""
    user = AccountModel.get_user(user_id)
    if not user:
        flash("User not found.", "error")
        # redirect to the previous page
        return redirect(safe_referrer())
    is_owner_or_admin = current_user.id == user.id or current_user.is_admin()
    from app.features.roles.roles_core import get_user_roles
    user_dict = user.to_json(include_private=is_owner_or_admin)
    user_dict['roles'] = get_user_roles(user.id)
    return render_template("account/detail_user.html" , user=user_dict)

@account_blueprint.route("/user_mini/<int:user_id>")
def user_mini(user_id):
    """Lightweight public user card — used by UserChip tooltip."""
    user = AccountModel.get_user(user_id)
    if not user:
        return jsonify({"error": "not found"}), 404
    rules_count = RuleModel._active().filter_by(user_id=user.id).count()
    followers_count = user.followers.count() if hasattr(user, 'followers') else 0
    from app.features.roles.roles_core import get_user_roles
    # This endpoint has no @login_required — it's hit by anyone hovering a
    # UserChip. is_admin must stay just as gated here as it is on
    # detail_user/get_user, or it re-opens the admin-status-enumeration
    # issue those were fixed for: only the profile owner or an admin sees it.
    viewer_may_see_admin = current_user.is_authenticated and (current_user.id == user.id or current_user.is_admin())
    return jsonify({
        "id":        user.id,
        "username":  user.get_username(),
        "avatar":    user.get_avatar_url(),
        "bio":       (user.bio or "")[:120] if user.bio else None,
        "location":  user.location,
        "created_at": user.created_at.strftime("%b %Y") if user.created_at else None,
        "rules_count": rules_count,
        "followers": followers_count,
        "roles":     get_user_roles(user.id),
        "is_admin":  user.is_admin() if viewer_may_see_admin else False,
        "organisations": [o.to_json() for o in user.organisations],
        "identity_verified": bool(user.identity_verified),
        "links":     user.profile_links(),        # profile links with their icon (setting user.social_links)
    })


@account_blueprint.route("/verified_ids")
def verified_ids():
    """Ids of the accounts verified by an admin (public, like the badge): the UserChips of a page
    fetch it once to show the check next to the name. Cached; reset when a verification changes."""
    from app import cache
    ids = cache.get('identity_verified_ids')
    if ids is None:
        ids = [uid for (uid,) in db.session.query(User.id).filter(User.identity_verified.is_(True)).all()]
        cache.set('identity_verified_ids', ids, timeout=3600)
    return jsonify({"ids": ids})


@account_blueprint.route("/search_mentionable_users")
@login_required
def search_mentionable_users():
    """Lightweight user search for the @mention picker in comments — any
    logged-in user, not admin-gated like /get_all_users."""
    q = (request.args.get('q') or '').strip()[:MAX_SEARCH_LENGTH]
    if len(q) < 2:
        return jsonify({"users": []})
    return jsonify({"users": AccountModel.search_users_lite(q, limit=8, exclude_id=current_user.id)})


@account_blueprint.route("/get_user")
@login_required
def get_user() -> jsonify:
    """Give the user section — full record (incl. email/admin status) is only
    ever returned for yourself or, if you're an admin, anyone."""
    user_id = request.args.get('user_id', type=int)
    if user_id != current_user.id and not current_user.is_admin():
        return jsonify({"success": False, "message": "Forbidden"}), 403
    my_user = AccountModel.get_user(user_id)
    if my_user:
        return jsonify({"success": True, "user": my_user.to_json()})
    else:
        return jsonify({"success": False, "message": "no user found"})

@account_blueprint.route("/get_user_donne")
@login_required
def get_user_donne() -> jsonify:
    """Return the user activity and metadata — self or admin only, same
    reasoning as get_user above (this also exposes email/admin status)."""
    user_id = request.args.get('user_id', type=int)
    if user_id != current_user.id and not current_user.is_admin():
        return jsonify({"success": False, "message": "Forbidden"}), 403
    user_data = AccountModel.get_user_data_full(user_id)
    if user_data:
        return jsonify({"success": True, "donne": user_data})
    else:
        return jsonify({"success": False, "message": "User not found"})


@account_blueprint.route("/promote_remove_admin", methods=['POST'])
@login_required
def promote_remove_admin() -> jsonify:
    """Return the user activity and metadata."""
    data    = json_object()
    user_id = as_db_id(data.get('userId'))
    action  = data.get('action')

    if current_user.is_admin():
        if user_id is None:
            return jsonify({"success": False, "message": "Missing or invalid userId"}), 400
        response = AccountModel.promote_remove_user_admin(user_id, action)
        if response:
            if action == "remove":
                log_activity("admin.demote_user", f"Removed admin rights from user id={user_id}",
                             target_type="user", target_id=user_id)
                return jsonify({"success": True , "admin": False})
            else:
                log_activity("admin.promote_user", f"Granted admin rights to user id={user_id}",
                             target_type="user", target_id=user_id)
                return jsonify({"success": True , "admin": True})
        else:
            return jsonify({"success": False})
    else:
        return jsonify({"success": False, "message": "Forbidden"}), 403

@account_blueprint.route("/toggle_user_verified", methods=['POST'])
@login_required
def toggle_user_verified() -> jsonify:
    """Admin action: flip a user's verified badge on/off (Users admin list)."""
    if not current_user.is_admin():
        return jsonify({"success": False, "message": "Forbidden"}), 403

    user_id = as_db_id(json_object().get('userId'))
    if not user_id:
        return jsonify({"success": False, "message": "Missing or invalid userId"}), 400

    success, verified = AccountModel.toggle_user_verified(user_id)
    if not success:
        return jsonify({"success": False, "message": "User not found"}), 404

    log_activity("admin.settings_changed",
                 f"{'Verified' if verified else 'Unverified'} user id={user_id}",
                 target_type="user", target_id=user_id)
    return jsonify({"success": True, "verified": verified})


@account_blueprint.route("/identity_verification/<int:user_id>", methods=['GET'])
@login_required
def identity_verification_history(user_id):
    """Admin: who verified (or withdrew) this person's identity, when, and why."""
    if not current_user.is_admin():
        return jsonify({"success": False, "message": "Forbidden"}), 403
    from app.core.db_class.user import UserIdentityVerification
    user = AccountModel.get_user(user_id)
    if not user:
        return jsonify({"success": False, "message": "User not found"}), 404
    rows = (UserIdentityVerification.query.filter_by(user_id=user_id)
            .order_by(UserIdentityVerification.created_at.desc(), UserIdentityVerification.id.desc()).all())
    return jsonify({"success": True, "identity_verified": bool(user.identity_verified),
                    "history": [r.to_json() for r in rows]})


@account_blueprint.route("/identity_verification", methods=['POST'])
@login_required
def set_identity_verification():
    """Admin: confirm a person is really who they claim to be (badge "Verified by an admin"), or
    withdraw it — always with a justification, kept in the history."""
    if not current_user.is_admin():
        return jsonify({"success": False, "message": "Forbidden"}), 403
    from app.core.db_class.user import UserIdentityVerification
    data = json_object()
    user_id = as_db_id(data.get('userId'))
    verified = data.get('verified')
    justification = (data.get('justification') or '').strip()
    if not user_id or verified not in (True, False):
        return jsonify({"success": False, "message": "userId and verified (true / false) required"}), 400
    if len(justification) < 10 or len(justification) > 2000:
        return jsonify({"success": False, "message": "A justification of 10 to 2000 characters is required"}), 400
    user = AccountModel.get_user(user_id)
    if not user:
        return jsonify({"success": False, "message": "User not found"}), 404
    user.identity_verified = verified
    from app import cache
    cache.delete('identity_verified_ids')
    db.session.add(UserIdentityVerification(user_id=user.id, verified=verified,
                                            justification=justification, by_user_id=current_user.id))
    db.session.commit()
    log_activity("admin.identity_verification",
                 f"{'Verified' if verified else 'Withdrew'} the identity of user id={user.id}: {justification[:200]}",
                 target_type="user", target_id=user.id)
    return jsonify({"success": True, "identity_verified": verified})


# ── Organisations (admin) — informative: shown on the profile and the UserChip ──

def _clean_website(value):
    from app.core.utils.urls import with_scheme
    value = with_scheme(value)             # 'circl.lu' → 'https://circl.lu'
    if not value:
        return None
    if not value.lower().startswith(('http://', 'https://')) or len(value) > 256 or any(c in value for c in ' "<>'):
        raise ValueError('The website must be an http(s) URL')
    return value


def _org_fields(data, org=None):
    """name, website and the badge's colour / icon / text from a request, checked: raises ValueError."""
    import re as _re
    from sqlalchemy import func
    from app.core.db_class.user import Organisation
    out = {}
    if org is None or 'name' in data:
        name = (data.get('name') or '').strip()
        if not 2 <= len(name) <= 100:
            raise ValueError("A name of 2 to 100 characters is required")
        same = Organisation.query.filter(func.lower(Organisation.name) == name.lower()).first()
        if same and (org is None or same.id != org.id):
            raise ValueError("This organisation already exists")
        out['name'] = name
    if 'website' in data:
        out['website'] = _clean_website(data.get('website'))
    if 'color' in data:
        color = (data.get('color') or '').strip()
        if color and not _re.fullmatch(r'#[0-9a-fA-F]{3}([0-9a-fA-F]{3})?', color):
            raise ValueError("The colour must be a hex code like #6f42c1")
        out['color'] = color or None
    if 'icon' in data:
        icon = (data.get('icon') or '').strip()
        if icon and not _re.fullmatch(r'fa-[a-z0-9-]{1,40}', icon):
            raise ValueError("The icon must be a Font Awesome name like fa-building")
        out['icon'] = icon or None
    if 'label' in data:
        label = (data.get('label') or '').strip()
        if len(label) > 40:
            raise ValueError("The badge text is 40 characters at most")
        out['label'] = label or None
    return out


@account_blueprint.route("/organisations/<int:org_id>", methods=['POST'])
@login_required
def update_organisation(org_id):
    """Admin: rename an organisation, change its website or its badge (colour, icon, text)."""
    if not current_user.is_admin():
        return jsonify({"success": False, "message": "Forbidden"}), 403
    from app.core.db_class.user import Organisation
    org = Organisation.query.get(org_id)
    if not org:
        return jsonify({"success": False, "message": "Organisation not found"}), 404
    try:
        fields = _org_fields(json_object(), org)
    except ValueError as e:
        return jsonify({"success": False, "message": str(e)}), 400
    for k, v in fields.items():
        setattr(org, k, v)
    db.session.commit()
    from app.features.rule.rule_core import reset_org_badge_owners
    reset_org_badge_owners()
    log_activity("admin.organisation", f"Edited the organisation {org.name}", target_type="organisation", target_id=org.id)
    return jsonify({"success": True, "organisation": org.to_json()})


@account_blueprint.route("/organisations", methods=['GET'])
@login_required
def list_organisations():
    if not current_user.is_admin():
        return jsonify({"success": False, "message": "Forbidden"}), 403
    from sqlalchemy import func
    from app.core.db_class.user import Organisation, user_organisation
    counts = dict(db.session.query(user_organisation.c.organisation_id, func.count(user_organisation.c.user_id))
                  .group_by(user_organisation.c.organisation_id).all())
    people = PeopleModel.people_by_organisation() if request.args.get('people') == '1' else None   # v2 page: a few faces each
    return jsonify({"success": True, "organisations": [
        {**o.to_json(), "members": counts.get(o.id, 0), **({"people": people.get(o.id, [])} if people is not None else {})}
        for o in Organisation.query.order_by(func.lower(Organisation.name)).all()
    ]})


@account_blueprint.route("/organisations/<int:org_id>/members", methods=['GET', 'POST'])
@login_required
def organisation_members(org_id):
    """Admin: who is in an organisation; POST {userId, member: true | false} adds or removes one person
    (organisation_assign sets every organisation of a user at once)."""
    if not current_user.is_admin():
        return jsonify({"success": False, "message": "Forbidden"}), 403
    from app.core.db_class.user import Organisation
    org = Organisation.query.get(org_id)
    if not org:
        return jsonify({"success": False, "message": "Organisation not found"}), 404
    if request.method == 'POST':
        data = json_object()
        user = AccountModel.get_user(as_db_id(data.get('userId')))
        member = data.get('member')
        if not user:
            return jsonify({"success": False, "message": "User not found"}), 404
        if member not in (True, False):
            return jsonify({"success": False, "message": "member (true / false) required"}), 400
        if PeopleModel.set_member(org, user, member):
            log_activity("admin.organisation", f"{'Added' if member else 'Removed'} user id={user.id} {'to' if member else 'from'} {org.name}",
                         target_type="organisation", target_id=org.id)
    return jsonify({"success": True, "members": PeopleModel.organisation_people(org.id)})


@account_blueprint.route("/users_facet")
@login_required
def users_facet():
    """Admin: the values of one filter of the v2 user list, with how many users have each among those the
    other filters keep (?field=role|org|verified|identity|provider|seen + the list's own filters)."""
    if not current_user.is_admin():
        return jsonify({"error": "Unauthorized"}), 403
    items = PeopleModel.facet(request.args.get('field', ''), request.args)
    if items is None:
        return jsonify({"error": "Unknown field"}), 400
    return jsonify({"items": items})


@account_blueprint.route("/organisations", methods=['POST'])
@login_required
def create_organisation():
    if not current_user.is_admin():
        return jsonify({"success": False, "message": "Forbidden"}), 403
    from sqlalchemy import func
    from app.core.db_class.user import Organisation
    try:
        fields = _org_fields(json_object())
    except ValueError as e:
        return jsonify({"success": False, "message": str(e)}), 409 if 'exists' in str(e) else 400
    org = Organisation(created_by=current_user.id, **fields)
    db.session.add(org)
    db.session.commit()
    from app.features.rule.rule_core import reset_org_badge_owners
    reset_org_badge_owners()
    log_activity("admin.organisation", f"Created the organisation {org.name}", target_type="organisation", target_id=org.id)
    return jsonify({"success": True, "organisation": org.to_json()}), 201


@account_blueprint.route("/organisations/<int:org_id>/delete", methods=['POST'])
@login_required
def delete_organisation(org_id):
    if not current_user.is_admin():
        return jsonify({"success": False, "message": "Forbidden"}), 403
    from app.core.db_class.user import Organisation, user_organisation
    org = Organisation.query.get(org_id)
    if not org:
        return jsonify({"success": False, "message": "Organisation not found"}), 404
    db.session.execute(user_organisation.delete().where(user_organisation.c.organisation_id == org.id))
    name = org.name
    db.session.delete(org)
    db.session.commit()
    from app.features.rule.rule_core import reset_org_badge_owners
    reset_org_badge_owners()
    log_activity("admin.organisation", f"Deleted the organisation {name}", target_type="organisation", target_id=org_id)
    return jsonify({"success": True})


@account_blueprint.route("/organisation_assign", methods=['POST'])
@login_required
def assign_organisation():
    """Admin: the organisations of a user (organisationIds: a list, empty for none)."""
    if not current_user.is_admin():
        return jsonify({"success": False, "message": "Forbidden"}), 403
    from app.core.db_class.user import Organisation
    data = json_object()
    user = AccountModel.get_user(as_db_id(data.get('userId')))
    if not user:
        return jsonify({"success": False, "message": "User not found"}), 404
    raw = data.get('organisationIds')
    if not isinstance(raw, list) or len(raw) > 50:
        return jsonify({"success": False, "message": "organisationIds (a list) required"}), 400
    ids = {as_db_id(x) for x in raw}
    if None in ids:
        return jsonify({"success": False, "message": "Invalid organisation id"}), 400
    orgs = Organisation.query.filter(Organisation.id.in_(ids)).all() if ids else []
    if len(orgs) != len(ids):
        return jsonify({"success": False, "message": "Organisation not found"}), 404
    user.organisations = orgs
    db.session.commit()
    names = ', '.join(o.name for o in user.organisations) or 'none'
    from app.features.rule.rule_core import reset_org_badge_owners
    reset_org_badge_owners()
    log_activity("admin.organisation", f"Organisations of user id={user.id}: {names}",
                 target_type="user", target_id=user.id)
    return jsonify({"success": True, "organisations": [o.to_json() for o in user.organisations]})


@account_blueprint.route("/delete_user", methods=['POST'])
@login_required
def delete_user() -> render_template:
    """Delete an user"""
    user_id = as_db_id(json_object().get('id'))
    if current_user.is_admin():
        if user_id is None:
            return {"message": "Missing or invalid id", "success": False, "toast_class": "danger-subtle"}, 400
        target = AccountModel.get_user(user_id)
        if not target:
            return {"message": "User not found", "success": False, "toast_class": "danger-subtle"}, 404
        if AccountModel.is_protected_system_user(target):
            return {"message": "This is a system account (e.g. a connector's shadow user) and can't be deleted",
                    "success": False,
                    "toast_class" : "danger-subtle"}, 400
        delete = AccountModel.delete_user_core(user_id)
        if delete:
            log_activity("admin.delete_user", f"Deleted user id={user_id}",
                         target_type="user", target_id=user_id)
            return {"message": "User Deleted",
                    "success": True,
                    "toast_class" : "success-subtle"}, 200
        return {"message": "Failed to delete",
                "success": False,
                "toast_class" : "danger-subtle"}, 500
    else:
        return {"message": "Forbidden", "success": False, "toast_class": "danger-subtle"}, 403

@account_blueprint.route("/users_data_table")
@login_required
def users_data_table():
    """Paginated user list for the admin UserList component."""
    if not current_user.is_admin():
        return jsonify({"error": "Unauthorized"}), 403

    from sqlalchemy import asc, desc
    from app.core.db_class.rule import Rule

    page     = request.args.get('page',     1,        type=int)
    per_page = min(request.args.get('per_page', 20,   type=int), 100)
    sort_by  = request.args.get('sort',     'created_at')
    sort_dir = request.args.get('dir',      'desc')

    query = PeopleModel.filter_users(User.query, request.args)

    _sort_map = {
        'created_at': User.created_at, 'last_seen': User.last_seen,
        'first_name': User.first_name,  'id': User.id,
    }
    if sort_by in PeopleModel.SORTS:      # v2 list: rules owned, last activity with "never" at the end
        query = PeopleModel.sort_users(query, sort_by, sort_dir)
    else:
        sort_col = _sort_map.get(sort_by, User.created_at)
        query = query.order_by(desc(sort_col) if sort_dir == 'desc' else asc(sort_col))

    pagination = query.paginate(page=page, per_page=per_page, error_out=False)

    from sqlalchemy import func
    from app.core.db_class.bundle import Bundle
    from app import db

    user_ids = [u.id for u in pagination.items]

    rule_counts = dict(
        db.session.query(Rule.user_id, func.count(Rule.id))
        .filter(Rule.user_id.in_(user_ids), Rule.is_deleted == False)
        .group_by(Rule.user_id)
        .all()
    ) if user_ids else {}

    bundle_counts = dict(
        db.session.query(Bundle.user_id, func.count(Bundle.id))
        .filter(Bundle.user_id.in_(user_ids))
        .group_by(Bundle.user_id)
        .all()
    ) if user_ids else {}

    from app.core.db_class.role import Role, UserRole
    roles_by_user = {}
    if user_ids:
        role_rows = (
            db.session.query(UserRole.user_id, Role.id, Role.name)
            .join(Role, Role.id == UserRole.role_id)
            .filter(UserRole.user_id.in_(user_ids))
            .all()
        )
        for uid, rid, rname in role_rows:
            roles_by_user.setdefault(uid, []).append({'id': rid, 'name': rname})

    from app.core.db_class.connector import Connector
    protected_user_ids = set(
        uid for (uid,) in db.session.query(Connector.shadow_user_id)
        .filter(Connector.shadow_user_id.in_(user_ids), Connector.is_system == True)
        .all()
    ) if user_ids else set()

    items = []
    for u in pagination.items:
        j = u.to_json()
        j['rule_count']   = rule_counts.get(u.id, 0)
        j['bundle_count'] = bundle_counts.get(u.id, 0)
        j['roles']        = roles_by_user.get(u.id, [])
        # Shadow user of a system connector (e.g. "Rulezet Official") —
        # owns synced content, can't be deleted from here (see
        # account_core.is_protected_system_user).
        j['is_protected_system_user'] = u.id in protected_user_ids
        items.append(j)

    return jsonify({'items': items, 'total': pagination.total, 'total_pages': pagination.pages})


@account_blueprint.route("/get_all_users")
@login_required
def get_all_users() -> Union[render_template, dict]:
    """Get all the users"""
    page = request.args.get('page', 1, type=int)
    search = (request.args.get("search") or "")[:MAX_SEARCH_LENGTH] or None
    connected = request.args.get("connected", None)
    admin = request.args.get("admin", None)

    users_filter = AccountModel.get_users_page_filter(page , search , connected, admin)

    if current_user.is_admin():
        if users_filter:
            return {"user": [user.to_json() for user in users_filter],
                    "total_pages": users_filter.pages,
                    "total_users": users_filter.total ,
                    "success": True}, 200
        return {"message": "No User",
                "toast_class": "danger-subtle"}, 404
    else:
        return {"message": "Forbidden", "toast_class": "danger-subtle"}, 403

@account_blueprint.before_app_request
def _update_last_seen():
    if current_user.is_authenticated:
        AccountModel.update_last_seen(current_user.id)


def _first_login_pending() -> bool:
    """A new instance whose first admin has not logged in and changed the generated password yet."""
    from app.core.db_class.user import User
    return User.query.filter_by(admin=True, must_change_password=True).first() is not None


# Pages still reachable while the password must be changed (first admin of a new instance)
_PASSWORD_CHANGE_ALLOWED = {'account.edit_user', 'account.logout', 'static'}


@account_blueprint.before_app_request
def _force_password_change():
    """The first admin (app.py -i) has a generated password: nothing else until it is changed.
    Page loads are sent back to the profile page; other requests (data the page fetches, forms
    elsewhere) are refused; images, styles and scripts load as usual."""
    if not current_user.is_authenticated or not getattr(current_user, 'must_change_password', False):
        return None
    endpoint = request.endpoint or ''
    if (endpoint in _PASSWORD_CHANGE_ALLOWED or endpoint.endswith('static')
            or request.path.startswith(('/static/', '/media/', '/api/', '/editor-api/assets/'))):
        return None
    # what the profile page itself loads: avatar previews, images, styles, fonts, scripts
    if request.method == 'GET' and (endpoint == 'account.avatar_preview'
                                    or request.headers.get('Sec-Fetch-Dest') in ('image', 'style', 'font', 'script')):
        return None
    navigating = request.method == 'GET' and (request.headers.get('Sec-Fetch-Mode') == 'navigate'
                                               or request.accept_mimetypes.best == 'text/html')
    if not navigating:
        return jsonify({'error': 'Change your password first.'}), 403
    flash('Welcome! Choose your own password before anything else: the one created at install time '
          'must be replaced.', 'warning')
    return redirect(url_for('account.edit_user', change_password=1))



@account_blueprint.route("/edit", methods=['GET', 'POST'])
@login_required
def edit_user():
    """Edit the user"""
    form = EditUserForm()
    is_sso = current_user.auth_provider != 'local'

    first_setup_errors = []
    if form.is_submitted() and current_user.must_change_password and not is_sso:
        from app.core.utils.init_db import DEFAULT_ADMIN_EMAIL
        if not form.change_password.data or not form.password.data:
            first_setup_errors.append('Choose your own password.')
        if (form.email.data or '').strip().lower() in ('', DEFAULT_ADMIN_EMAIL):
            first_setup_errors.append('Replace admin@admin.admin with your own email address.')
        elif (form.email.data or '').strip().lower() != current_user.email.lower() and \
                User.query.filter(db.func.lower(User.email) == form.email.data.strip().lower()).first():
            first_setup_errors.append('This email address is already used by another account.')
        for message in first_setup_errors:
            flash(message, 'danger')

    # The other profile links (LinkedIn, Bluesky…, setting user.social_links) — fields social_<key>
    from app.features.account import social_links_core as SocialLinks
    social_cleaned, social_errors = {}, {}
    if request.method == 'POST':
        social_cleaned, social_errors = SocialLinks.clean_links(
            {n['key']: request.form[f"social_{n['key']}"] for n in SocialLinks.networks()
             if n['key'] not in SocialLinks.COLUMNS and f"social_{n['key']}" in request.form})

    was_first_setup = current_user.must_change_password
    form_ok = form.validate_on_submit()          # always run: every field gets its own error at once
    if not first_setup_errors and not social_errors and form_ok:
        form_dict     = form_to_dict(form)
        # An omitted field keeps its value; a submitted empty field clears it (a link field is not shown
        # when its network was taken out of the setting user.social_links).
        for column in ("website_url", "github_url", "twitter_url", "mastodon_url"):
            if column not in request.form:
                form_dict.pop(column, None)
        avatar_file   = form.profile_picture.data
        remove_avatar = request.form.get("remove_avatar") == "1"
        built_avatar = None
        avatar_mode = request.form.get("avatar_mode")
        if avatar_mode in ("rulezy", "icon"):
            choice = request.form.get("rulezy_pose" if avatar_mode == "rulezy" else "avatar_icon", "")
            built_avatar = (avatar_mode, choice, request.form.get("avatar_bg", ""),
                            request.form.get("avatar_border", "none"))
        # Only include password if change_password is checked, and never for SSO accounts
        if not form.change_password.data or is_sso:
            form_dict.pop("password", None)
            form_dict.pop("password2", None)
        success, pending_email = AccountModel.edit_user_core(
            form_dict,
            current_user.id,
            avatar_file=avatar_file,
            remove_avatar=remove_avatar,
            is_sso=is_sso,
            built_avatar=built_avatar,
        )
        if success and social_cleaned:
            SocialLinks.save_links(current_user, social_cleaned)
            db.session.commit()
        if success:
            log_activity("user.edit_profile", "Updated profile",
                         target_type="user", target_id=current_user.id)
            if pending_email:
                email_ok = AccountModel.request_email_change_core(current_user.id, pending_email)
                if email_ok:
                    flash(
                        f'Profile updated. A confirmation link was sent to {pending_email}. '
                        'Your email address will be updated once you confirm it.',
                        'info'
                    )
                else:
                    flash(
                        f'Profile updated, but the email address {pending_email} is already in use by another account.',
                        'warning'
                    )
            elif not was_first_setup:
                flash('Profile updated successfully!', 'success')
            if was_first_setup:                 # account set up: on to the home page, where the tour starts
                session['rz_just_setup'] = True          # confetti + the tour at once (tour_core.context)
                return redirect(url_for('home.home'))
            return redirect("/account")
    elif form.is_submitted():
        # each error is shown under its own field (red outline); only the ones with no field
        # on the page (expired form, email of an SSO account) come up as a message
        for name, errs in form.errors.items():
            if name == 'csrf_token':
                flash('The form expired — please save again.', 'danger')
            elif name == 'email' and is_sso:
                flash(f"Email: {errs[0]}", 'danger')
    else:
        # first admin of a new instance, or a link asking for it: the password part opened
        if current_user.must_change_password or request.args.get('change_password'):
            form.change_password.data = True
        form.first_name.data  = current_user.first_name
        form.last_name.data   = current_user.last_name
        form.email.data       = current_user.email
        form.username.data    = current_user.username
        form.bio.data         = current_user.bio
        form.location.data    = current_user.location
        form.website_url.data = current_user.website_url
        form.github_url.data  = current_user.github_url
        form.twitter_url.data = current_user.twitter_url
        form.mastodon_url.data = current_user.mastodon_url

    social_networks = SocialLinks.networks()
    social_values = SocialLinks.form_values(current_user)
    if request.method == 'POST':           # what was typed stays in the form after an error
        social_values.update({k: request.form.get(f"social_{k}", '') for k in social_values
                              if f"social_{k}" in request.form})
    return render_template("account/edit_user.html", form=form, is_sso=is_sso,
                           social_networks=social_networks, social_values=social_values, social_errors=social_errors,
                           social_columns=SocialLinks.COLUMNS,
                           rulezy_poses=AccountModel.get_rulezy_poses(),
                           avatar_icons=AccountModel.get_avatar_icons(),
                           avatar_backgrounds=AccountModel.AVATAR_BACKGROUNDS,
                           avatar_borders=AccountModel.AVATAR_BORDERS)


@account_blueprint.route('/avatar_preview.png', methods=['GET'])
@login_required
def avatar_preview():
    """Preview of a built avatar (Rulezy pose or icon, background, outline),
    exactly as it would be saved — used by the picker on /account/edit.
    Read-only, nothing stored."""
    from flask import Response, abort
    size = 128 if request.args.get('size') == 'small' else 256
    data = AccountModel.render_built_avatar(request.args.get('kind', ''), request.args.get('choice', ''),
                                            request.args.get('bg', ''), request.args.get('border', 'none'), size)
    if data is None:
        abort(404)
    resp = Response(data, mimetype='image/png')
    resp.headers['Cache-Control'] = 'private, max-age=86400'
    return resp


@account_blueprint.route('/regenerate_api_key', methods=['POST'])
@login_required
def regenerate_api_key():
    """Regenerate the current user's API key, invalidating the old one."""
    new_key = AccountModel.regenerate_api_key_core(current_user.id)
    if not new_key:
        return jsonify({"success": False, "message": "Could not regenerate the API key."}), 400
    log_activity("user.regenerate_api_key", "Regenerated API key",
                 target_type="user", target_id=current_user.id)
    return jsonify({"success": True, "api_key": new_key})


@account_blueprint.route('/confirm-email-change/<token>')
@login_required
def confirm_email_change(token):
    """Apply a pending email change after the user clicks the confirmation link."""
    success, message = AccountModel.confirm_email_change_core(token, current_user.id)
    if success:
        log_activity("user.email_change", "Changed email address",
                     target_type="user", target_id=current_user.id)
        flash(message, 'success')
    else:
        flash(message, 'warning')
    return redirect('/account')

 



@account_blueprint.route('/login', methods=['GET', 'POST'])
def login() -> redirect:
    """Log in an existing user."""
    if current_user.is_authenticated:
        return _post_login_redirect()

    form = LoginForm()
    if form.validate_on_submit():
        remaining_time = _login_blocked_for()
        if remaining_time:
            current_app.logger.warning(f"Login rate limit hit, IP={get_client_ip()}")
            flash(f"Too many failed login attempts. Please try again in {remaining_time} seconds.", "warning")
            return render_template("account/login.html", form=form, show_reset_link=False, first_login=_first_login_pending())

        user = User.query.filter_by(email=form.email.data).first()

        if user is not None and user.password_hash is not None and user.verify_password(form.password.data):
            if not user.is_verified:
                flash("Please verify your email first.", "warning")
                return redirect(f"/account/verify/{user.id}")
            _clear_login_failures()
            login_user(user, form.remember_me.data)
            AccountModel.connected(current_user)
            log_activity("user.login", f"User '{user.get_username()}' logged in",
                         target_type="user", target_id=user.id)
            flash('You are now logged in. Welcome back!', 'success')
            return _post_login_redirect()
        else:
            _record_login_failure()
            flash("Invalid email or password.", "warning")
            # No email in the log: failed attempts are often typos of
            # someone's password typed into the email field, or enumeration.
            current_app.logger.warning(f"Failed login attempt, IP={get_client_ip()}")

    return render_template('account/login.html', form=form, first_login=_first_login_pending())

@account_blueprint.route('/logout')
@login_required
def logout() -> redirect:
    """Log out a User"""
    current_app.logger.info(f"User logged out: id={current_user.id}")
    log_activity("user.logout", f"User '{current_user.get_username()}' logged out",
                 target_type="user", target_id=current_user.id)
    AccountModel.disconnected(current_user)
    # Clear the session BEFORE logout_user(): logout_user() leaves a flag in
    # the session telling Flask-Login to delete the "remember me" cookie —
    # clearing afterwards wiped that flag, so a remembered user stayed logged
    # in (the cookie logged them straight back in on the next request).
    session.clear()
    logout_user()

    flash('You have been logged out.', 'info')
    # return redirect(url_for('home.home'))
    # we dont want ti go back to home or the connection page we juste want to stay in the page where I am 
    return redirect(url_for('home.home'))

@account_blueprint.route('/register', methods=['GET', 'POST'])
def add_user() -> redirect:
    """Add a new user"""
    if not sign_up_open():
        abort(404)
    form = AddNewUserForm()
    if form.validate_on_submit():
        form_dict = form_to_dict(form)
        form_dict["key"] = generate_api_key()
        user, success = AccountModel.add_user_core(form_dict)

        if not success:
            flash('Error during the registration. Please try again !', 'error')
            return redirect("/account/register")
        if not user:
            flash('Error during the registration. Please try again !', 'error')
            return redirect("/account/register")

        log_activity("user.register", f"New user registered: '{user.get_username()}'",
                     target_type="user", target_id=user.id, actor_id=user.id)
        flash('Registration successful. Please check your email for verification.', 'success')
        return redirect(f"/account/verify/{user.id}")
    return render_template("account/register_user.html", form=form)

@account_blueprint.route('/favorite')
@login_required
def favorite() -> render_template:
    """Favorites now live in the "Favorites" tab of the "My rules" page."""
    return redirect("/rule/owner_rules")

@account_blueprint.route("/profil")
@login_required
def profil() -> render_template:
    """Profile page"""
    from app.features.roles.roles_core import get_user_roles
    return render_template("account/account_index.html", user=current_user,
                            user_roles=get_user_roles(current_user.id))

@account_blueprint.route("/acces_denied")
@login_required
def acces_denied() -> render_template:
    """acces_denied page"""
    return render_template("access_denied.html")

#############
#   Email   #
#############

@account_blueprint.route('/verify/<int:user_id>', methods=['GET', 'POST'])
def verify(user_id):
    user = AccountModel.get_user(user_id)
    if not user:
        flash("User not found.", "warning")
        return redirect("/account/login")
    # The code only ever confirms a new account: once verified, it must not
    # stay a second (6-digit, guessable) password that logs anyone in.
    if user.is_verified:
        flash("This account is already verified. Please log in.", "info")
        return redirect("/account/login")

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    # Never delete an already-verified account just because this stale
    # timestamp is in the past — verification_expiration only means anything
    # for an account that's still awaiting its first verification. Without
    # this guard, anyone could delete an arbitrary verified user by hitting
    # this route once their (now-irrelevant) original code had expired.
    if not user.is_verified and user.verification_expiration and now > user.verification_expiration:
        # delete user
        AccountModel.delete_user_core(user_id)
        flash("Code expired. Your account has been deleted. Please register again.", "warning")
        return redirect("/account/register")

    if request.method == 'POST':
        input_code = request.form.get('verification_code')
        if not input_code:
            flash("Please enter a code.", "warning")
            return redirect(f"/account/verify/{user_id}")
        if input_code == user.verification_code:
            success = AccountModel.verify_user_core(user_id)
            if not success:
                flash("Failed to verify account.", "warning")
                return redirect("/account/login")
            log_activity(
                "user.verified",
                f"User '{user.get_username()}' verified their account",
                target_type="user", target_id=user_id,
                is_public=False,
                actor_id=user_id,
            )
            # New member: land on their profile, invited to finish it (picture, bio…)
            flash("Welcome to Rulezet! Your account is verified. You can now complete your profile: "
                  "add a profile picture, a bio and your links.||/account/edit", "success")
            login_user(user, remember=True)
            return redirect("/account/profil")
        else:
            flash("Invalid code.", "warning")
            
    return render_template("account/verify.html", user_id=user_id)

# /resend-verification-code

@account_blueprint.route('/resend-verification-code/<int:user_id>', methods=['POST'])
def resend_verification_code(user_id):
    user = AccountModel.get_user(user_id)
    if not user:
        flash("User not found.", "warning")
        return redirect("/account/login")

    # Registration logs the user in immediately, pre-verification, so a
    # logged-in caller here should only ever be resending their own code —
    # otherwise they could reset an arbitrary unverified account's code by
    # editing this URL. An anonymous caller (no session) is left alone since
    # that's how a stale, pre-login "verify" page can legitimately reach this.
    if current_user.is_authenticated and current_user.id != user_id and not current_user.is_admin():
        flash("You can only resend a code for your own account.", "warning")
        return redirect("/account/login")

    success = AccountModel.resend_verification_code_core(user_id)
    if not success:
        flash("Failed to resend verification code.", "warning")
        return redirect(f"/account/verify/{user_id}")
    flash("Verification code resent.", "success")
    return render_template("account/verify.html", user_id=user_id)


@account_blueprint.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    if current_user.is_authenticated:
        return redirect('/')
    form = ForgotPasswordForm()
    if form.validate_on_submit():
        AccountModel.request_password_reset_core(form.email.data)
        flash('If this email is registered, a reset link has been sent. Check your inbox.', 'info')
        return redirect('/account/forgot-password')
    return render_template('account/forgot_password.html', form=form)


@account_blueprint.route('/reset-password/<token>', methods=['GET', 'POST'])
def reset_password(token):
    if current_user.is_authenticated:
        return redirect('/')
    form = ResetPasswordForm()
    if form.validate_on_submit():
        success, message = AccountModel.reset_password_core(token, form.password.data)
        if success:
            flash('Password reset successfully. You can now log in.', 'success')
            return redirect('/account/login')
        flash(message, 'warning')
        return redirect(f'/account/reset-password/{token}')
    return render_template('account/reset_password.html', form=form, token=token)

@account_blueprint.route('/oidc/login')
def oidc_login():
    """Redirect user to OIDC for authentication."""
    if not current_app.config.get('OIDC_ENABLED'):
        abort(404)

    # Remember where to land after the round-trip to the IdP (the callback
    # URL itself carries no `next`); validated again on the way back.
    target = request.args.get('next')
    session['oidc_next'] = target if is_safe_next_url(target) else None
    redirect_uri = url_for('account.oidc_callback', _external=True)
    return oauth.oidc.authorize_redirect(redirect_uri)


@account_blueprint.route('/oidc/authorize')
def oidc_callback():
    """Handle the OAuth2 redirect from OIDC Server."""
    if not current_app.config.get('OIDC_ENABLED'):
        abort(404)

    # authorize_access_token() checks the OAuth state, exchanges the code
    # (PKCE) and validates the ID token — signature, issuer, audience, expiry
    # and the nonce saved by authorize_redirect() — before exposing its
    # claims as token["userinfo"]. Never re-parse the ID token with a blank
    # nonce: that would throw away the replay protection.
    try:
        token = oauth.oidc.authorize_access_token()
    except Exception as e:
        # User cancelled at the IdP, expired/mismatched state, IdP error…
        current_app.logger.warning(f"OIDC callback failed ({type(e).__name__}), IP={get_client_ip()}")
        flash('Single sign-on failed or was cancelled. Please try again.', 'warning')
        return redirect(url_for('account.login'))

    user_info = (token or {}).get('userinfo')
    if not user_info:
        current_app.logger.warning(f"OIDC callback without a validated ID token, IP={get_client_ip()}")
        flash('Single sign-on failed: the identity provider returned no ID token.', 'warning')
        return redirect(url_for('account.login'))

    user, error = OIDCModel.get_or_create_sso_user(user_info)

    if not user:
        flash(f'Access denied: {error}', 'warning')
        current_app.logger.warning(f"OIDC login denied, IP={get_client_ip()}: {error}")
        return redirect(url_for('account.login'))

    login_user(user)
    AccountModel.connected(current_user)
    log_activity("user.login", f"User '{user.get_username()}' logged in (OIDC)",
                 target_type="user", target_id=user.id)
    current_app.logger.info(f"OIDC login successful, user id={user.id}")
    flash('Logged in via OIDC.', 'success')
    return _post_login_redirect(target=session.pop('oidc_next', None) or request.args.get('next'))


############
# Favorite #
############

@account_blueprint.route("/favorite/get_rules_page_favorite",  methods=['GET'])
@login_required
def get_rules_page_favorite() -> jsonify:
    """Rule favorite page"""
    page = request.args.get('page', 1, type=int)
    search = request.args.get("search", None)
    author = request.args.get("author", None)
    sort_by = request.args.get("sort_by", "newest")
    rule_type = request.args.get("rule_type", None)
    rules = RuleModel.get_rules_page_favorite(page, current_user.id , search,author, sort_by, rule_type)

    if rules:
        return {"rule": [rule.to_json() for rule in rules], "total_pages": rules.pages}
    return {"message": "No Rule"}, 404

@account_blueprint.route("/favorite/delete_rule",  methods=['GET','POST'])
@login_required
def remove_rule_favorite() -> jsonify:
    """Remove a rule from favorite"""
    rule_id = as_db_id(request.args.get('id'))
    if rule_id is None:
        return jsonify({"success": False, "message": "Missing or invalid rule id"}), 400
    rep = AccountModel.remove_favorite(current_user.id, rule_id)
    if rep:
        log_activity(
            "rule.unfavorite",
            f"Removed rule id={rule_id} from favorites",
            target_type="rule", target_id=rule_id,
            is_public=False,
        )
        return jsonify({"success": True, "message": "Rule deleted!"})
    return jsonify({"success": False, "message": "Access denied"}), 403


#####################
#    contributor    #
#####################
@account_blueprint.route("/contributor")
@login_required
def contributor() -> str:
    """Contributor page"""
    from app.core.db_class.gamification import LEVEL_THRESHOLDS, POINTS
    from app.features.ui.ui_core import render_ui
    # v2 page (My contributions): what each action is worth and the levels, from the same settings as the scores
    sources = [{**copy, 'key': key, 'points': POINTS[key]} for key, copy in _POINT_SOURCE_COPY.items() if key in POINTS]
    return render_ui("account/contributor.html", point_sources=sources,
                     level_thresholds=sorted(LEVEL_THRESHOLDS.items()))


_POINT_SOURCE_COPY = {
    'suggestions_accepted':        {'label': 'Suggestion Accepted',   'icon': 'fa-check-circle',    'description': 'An edit suggestion of yours gets approved.'},
    'rules_owned':                 {'label': 'Rule Ownership',        'icon': 'fa-cloud-upload-alt', 'description': 'You author or import a rule (soft-deleted rules don\'t count).'},
    'bundles_owned':                {'label': 'Bundle Published',      'icon': 'fa-layer-group',      'description': 'You publish a bundle.'},
    'rule_tests_contributed':       {'label': 'Rule Testing',          'icon': 'fa-flask',            'description': 'You run at least one rule test on a given day (counted per day, not per test).'},
    'attack_mappings_contributed':  {'label': 'ATT&CK Mapping',        'icon': 'fa-crosshairs',       'description': 'You manually map a rule to a MITRE ATT&CK technique.'},
    'rules_popular_score':          {'label': 'Popular Score',         'icon': 'fa-star',             'description': 'Rules you own get upvoted by the community (net of downvotes).'},
    'rules_liked_or_disliked':      {'label': 'Casting a Vote',        'icon': 'fa-thumbs-up',        'description': 'You upvote or downvote a rule or bundle.'},
    'consecutive_days_active':      {'label': 'Daily Streak',          'icon': 'fa-fire-alt',         'description': 'You contribute something on consecutive days.'},
}


@account_blueprint.route("/how_to_earn_points")
@login_required
def how_to_earn_points() -> str:
    """Explains every point source and the full badge catalog — reads
    straight from POINTS (db.py) and BADGES (badges.py) so it can never
    drift out of sync with the real values, unlike the old hand-duplicated
    frontend copy this replaces."""
    from app.core.db_class.gamification import LEVEL_THRESHOLDS, POINTS
    from .badges import badges_catalog_json, secret_badges_json
    from app.core.db_class.gamification import UserBadge

    point_sources = [
        {**copy, 'key': key, 'points': POINTS[key]}
        for key, copy in _POINT_SOURCE_COPY.items()
    ]

    from app.core.db_class.gamification import Gamification
    from app.features.ui.ui_core import render_ui
    me = Gamification.query.filter_by(user_id=current_user.id).first()
    return render_ui(
        "account/how_to_earn_points.html",
        my_points=(me.total_points or 0) if me else 0,   # v2 page: where you stand on the levels
        point_sources=point_sources,
        level_thresholds=sorted(LEVEL_THRESHOLDS.items()),
        badges=badges_catalog_json(),
        secret_badges=secret_badges_json(),
        my_badge_keys={b.badge_key for b in UserBadge.query.filter_by(user_id=current_user.id)},
    )


@account_blueprint.route("/badges_catalog")
@login_required
def badges_catalog():
    """JSON badge catalog — used by UserContributionStatsComponent to show
    the full set (locked + unlocked) instead of only whichever ones a user
    has already earned. Same source as how_to_earn_points, just as JSON."""
    from .badges import badges_catalog_json
    return jsonify({"badges": badges_catalog_json()})


_VALID_LEADERBOARD_SORTS = ['total_points', 'suggestions_accepted', 'rules_owned',
                            'rules_popular_score', 'last_contribution_date',
                            'bundles_owned', 'rule_tests_contributed', 'attack_mappings_contributed']
_VALID_ACTIVE_SINCE = ['week', 'month', 'year']


@account_blueprint.route('/leaderboard/global', methods=['GET'])
def get_global_leaderboard():
    """Recup the global leaderboard — paginated, sortable, searchable by name"""

    page = request.args.get('page', 1, type=int)
    per_page = request.args.get('per_page', 10, type=int)
    sort_by = request.args.get('sort_by', 'total_points', type=str)
    direction = request.args.get('dir', 'desc', type=str)
    search = (request.args.get('search', None, type=str) or '')[:MAX_SEARCH_LENGTH] or None
    active_since = request.args.get('active_since', None, type=str)

    if sort_by not in _VALID_LEADERBOARD_SORTS:
        return jsonify({"error": "Invalid sort_by parameter"}), 400
    if active_since and active_since not in _VALID_ACTIVE_SINCE:
        return jsonify({"error": "Invalid active_since parameter"}), 400

    pagination_data = AccountModel.get_leaderboard_cached(
        page=page, per_page=per_page, sort_by=sort_by, direction=direction,
        search=search, active_since=active_since,
    )

    return jsonify(pagination_data)


@account_blueprint.route('/leaderboard/category', methods=['GET'])
def get_category_leaderboard():
    """Recup the category leaderboard — same generic paginated/sortable/searchable
    leaderboard as /leaderboard/global, just with a different default sort column."""

    page = request.args.get('page', 1, type=int)
    per_page = request.args.get('per_page', 5, type=int)
    sort_by = request.args.get('sort_by', 'suggestions_accepted', type=str)
    direction = request.args.get('dir', 'desc', type=str)
    search = (request.args.get('search', None, type=str) or '')[:MAX_SEARCH_LENGTH] or None
    active_since = request.args.get('active_since', None, type=str)

    if sort_by not in _VALID_LEADERBOARD_SORTS:
        return jsonify({"error": "Invalid sort_by parameter"}), 400
    if active_since and active_since not in _VALID_ACTIVE_SINCE:
        return jsonify({"error": "Invalid active_since parameter"}), 400

    pagination_data = AccountModel.get_leaderboard_cached(
        page=page, per_page=per_page, sort_by=sort_by, direction=direction,
        search=search, active_since=active_since,
    )

    return jsonify(pagination_data)


@account_blueprint.route('/my_contributions', methods=['GET'])
@login_required
def get_my_contributions():
    """Recup the my contributions"""
    
    user_id = current_user.id
    
   
    data = AccountModel.get_user_contributions_data(user_id=user_id)
    
    if not data or not data.get('user_stats'):
        # create the user_stats if it doesn't exist
        success = AccountModel.get_or_create_gamification_profile(user_id=user_id)
        if not success:
            return jsonify({"error": "Failed to create user_stats"}), 500
        data = AccountModel.get_user_contributions_data(user_id=user_id)
    
  
    return jsonify(data)


@account_blueprint.route('/user_contributions/<int:user_id>', methods=['GET'])
@login_required
def get_user_contributions(user_id):
    """Recup the user contributions"""
    if current_user.id != user_id and not current_user.is_admin():
        return jsonify({"error": "Forbidden"}), 403
    if not AccountModel.get_user(user_id):
        return jsonify({"error": "User not found"}), 404

    data = AccountModel.get_user_contributions_data(user_id=user_id)
    
    if not data or not data.get('user_stats'):
        # create the user_stats if it doesn't exist
        success = AccountModel.get_or_create_gamification_profile(user_id=user_id)
        if not success:
            return jsonify({"error": "Failed to create user_stats"}), 500
        data = AccountModel.get_user_contributions_data(user_id=user_id)
    
  
    return jsonify(data)

#refresh
@account_blueprint.route('/refresh', methods=['GET'])
@login_required
def refresh():
    """Queue a full gamification recompute as a background job. Used to
    run synchronously inside this request (looping every user with
    several unbatched queries each) — see
    job_handlers.handle_recompute_gamification /
    account_core.recompute_gamification_batch for why that doesn't scale
    and what replaced it."""
    if not current_user.is_admin():
        return jsonify({"message": "Admin access required", "success": False, "toast_class": "danger-subtle"}), 403

    from app.features.jobs.jobs_core import create_job
    job = create_job(
        job_type='recompute_gamification',
        label='Gamification — recompute all users',
        payload={},
        created_by=current_user.id,
    )
    log_activity('admin.gamification_recompute_triggered', 'Triggered a full gamification recompute',
                 target_type='job', target_id=job.id)

    return jsonify({"message": "Recompute job queued", "success": True, "toast_class": "success-subtle",
                     "job_uuid": job.uuid}), 200

# get_total_users
@account_blueprint.route('/get_total_users', methods=['GET'])
def get_total_users():
    total_users = AccountModel.get_total_users()
    if not total_users:
        return jsonify({"message": "Failed to get total users", "success": False , "toast_class" : "danger-subtle"}), 500

    return jsonify({"total_users": total_users, "success": True , "toast_class" : "success-subtle"}), 200


@account_blueprint.route('/admin', methods=['GET'])
def admin():
    if current_user.is_admin():
        return jsonify({"message": "Access granted", "success": True , "toast_class" : "success-subtle"}), 200
    return jsonify({"message": "Access denied", "success": False , "toast_class" : "danger-subtle"}), 403


# ── Bulk Field Parser ────────────────────────────────────────────────────────

@account_blueprint.route('/admin/bulk_parse_fields', methods=['GET'])
@login_required
def bulk_parse_fields_page():
    """Moved to the Rule actions page — old links and bookmarks land on the same module."""
    from flask import redirect
    args = request.args.to_dict()
    if 'module' not in args:
        args['module'] = 'platforms' if (args.get('job') or not current_user.is_admin()) else 'fields'
    return redirect(url_for('rule_actions.hub', **args))


def _module_refused(key):
    """403 JSON when the Rule actions module `key` is switched off or not for this user, else None."""
    from app.features.rule_actions.rule_actions_core import module_allowed
    if module_allowed(current_user, key):
        return None
    return jsonify({'success': False, 'message': 'This module is switched off or not available to you.'}), 403


@account_blueprint.route('/admin/bulk_parse_fields/test_extract', methods=['POST'])
@login_required
def bulk_parse_fields_test_extract():
    """
    Live preview for the Field Parsing Rules tester: runs the EXACT same
    extraction function the background job uses (keyword or regex mode,
    whichever the field is currently configured with), so what you see here
    is guaranteed to match what the job would extract.
    """
    refused = _module_refused('fields')
    if refused:
        return refused
    if not current_user.is_admin():
        return jsonify({'success': False, 'message': 'Admin only'}), 403
    from app.features.rule.field_parser_core import locate_field_match

    data    = request.get_json(force=True) or {}
    content = data.get('content', '') or ''
    field_cfg = {
        'keywords': data.get('keywords', []),
        'regex':    data.get('regex', ''),
    }
    mode = 'regex' if (field_cfg['regex'] or '').strip() else 'keywords'
    value, start, end, line_index = locate_field_match(content, field_cfg)
    return jsonify({
        'success': True, 'mode': mode, 'value': value,
        'match_start': start, 'match_end': end, 'line_index': line_index,
    })


@account_blueprint.route('/admin/bulk_parse_fields/trigger', methods=['POST'])
@login_required
def bulk_parse_fields_trigger():
    refused = _module_refused('fields')
    if refused:
        return refused
    if not current_user.is_admin():
        return jsonify({'success': False, 'message': 'Admin only'}), 403
    from app.features.jobs.jobs_core import create_job
    data = request.get_json(force=True)
    rule_ids      = data.get('rule_ids', 'ALL')
    fields_config = data.get('fields_config', {})
    format_filter = (data.get('format_filter') or '').strip() or None
    rescan_cve    = bool(data.get('rescan_cve'))
    enabled = [k for k, v in fields_config.items() if v.get('enabled')]
    if not enabled and not rescan_cve:
        return jsonify({'success': False, 'message': 'No fields enabled'}), 400
    count = len(rule_ids) if isinstance(rule_ids, list) else (format_filter or 'ALL')
    label_bits = list(enabled) + (['cve/vulnerability'] if rescan_cve else [])
    job = create_job(
        job_type='bulk_parse_fields',
        label=f'Bulk parse fields ({", ".join(label_bits)})',
        payload={'rule_ids': rule_ids, 'format_filter': format_filter,
                 'fields_config': fields_config, 'rescan_cve': rescan_cve},
        created_by=current_user.id,
    )
    log_activity('admin.bulk_parse_fields', f'Triggered bulk field parse for {count} rules, fields: {", ".join(label_bits)}',
                 target_type='job', target_id=job.id)
    return jsonify({'success': True, 'job_uuid': job.uuid, 'job': job.to_json()})


@account_blueprint.route('/admin/bulk_parse_fields/trigger_platform_tags', methods=['POST'])
@login_required
def bulk_parse_fields_trigger_platform_tags():
    """Scan every rule's title/description/content for OS mentions and attach
    the matching tag, following an admin-defined, saved pattern config — see
    handle_bulk_tag_platforms in job_handlers.py.

    config_id is required and is re-validated here (not just trusted from
    save time): every referenced tag must still exist right now, and every
    regex must still compile, or the job is refused outright and nothing is
    queued. The job handler re-validates again immediately before it starts
    scanning, since a tag could still be deleted in the gap between this
    request and the job actually running.
    """
    refused = _module_refused('platforms')
    if refused:
        return refused
    if not current_user.is_admin() and not current_user.has_permission('rule.tag_any'):
        return jsonify({'success': False, 'message': 'Admin or Tag manager only'}), 403
    from app.features.jobs.jobs_core import create_job
    from app.features.rule.field_parser_core import (
        get_config, validate_platform_tag_config, combine_all_platform_tag_patterns,
        CONFIG_TYPE_PLATFORM_TAGS, ALL_PLATFORM_CONFIGS,
    )

    data          = request.get_json(force=True) or {}
    config_id     = data.get('config_id')
    rule_ids      = data.get('rule_ids', 'ALL')
    format_filter = (data.get('format_filter') or '').strip() or None
    if not config_id:
        return jsonify({'success': False, 'message': 'config_id is required — save a platform-tag config first.'}), 400
    if rule_ids != 'ALL' and not isinstance(rule_ids, list):
        return jsonify({'success': False, 'message': 'rule_ids must be "ALL" or a list of rule ids.'}), 400

    if config_id == ALL_PLATFORM_CONFIGS:
        ok, error, resolved = combine_all_platform_tag_patterns()
        if not ok:
            return jsonify({'success': False, 'message': error}), 400
        cfg_name = f'All saved configs — {len(resolved)} pattern(s) combined'
    else:
        cfg = get_config(config_id, config_type=CONFIG_TYPE_PLATFORM_TAGS)
        if not cfg:
            return jsonify({'success': False, 'message': 'Platform-tag config not found.'}), 404

        ok, error, _resolved = validate_platform_tag_config(cfg.config)
        if not ok:
            return jsonify({'success': False, 'message': f'Config is invalid, not launching: {error}'}), 400
        cfg_name = cfg.name

    scope_desc = f'{len(rule_ids)} selected rule(s)' if rule_ids != 'ALL' else (f'format={format_filter}' if format_filter else 'all rules')
    job = create_job(
        job_type='bulk_tag_platforms',
        label=f'Detect & tag platforms ({cfg_name}) — {scope_desc}',
        payload={'rule_ids': rule_ids, 'format_filter': format_filter, 'config_id': config_id},
        created_by=current_user.id,
    )
    if not job:
        return jsonify({'success': False, 'message': 'Failed to create job'}), 500
    log_activity('admin.bulk_tag_platforms', f'Triggered platform-tag detection ({scope_desc}) using config "{cfg_name}"',
                 target_type='job', target_id=job.id, target_uuid=job.uuid)
    return jsonify({'success': True, 'job': job.to_json(), 'message': 'Platform tagging job queued!'})


@account_blueprint.route('/admin/bulk_parse_fields/imported_tags/preview', methods=['POST'])
@login_required
def bulk_parse_fields_imported_tags_preview():
    """Live preview for the Imported Tags tab: the exact extraction the job
    (and every new rule) uses, on pasted rule content."""
    refused = _module_refused('imported')
    if refused:
        return refused
    if not current_user.is_admin():
        return jsonify({'success': False, 'message': 'Admin only'}), 403
    from app.features.tags.imported_tags_core import extract_native_tags, FORMAT_TAG_SOURCES
    data = request.get_json(silent=True) or {}
    fmt = (data.get('format') or '').strip().lower()
    if fmt not in FORMAT_TAG_SOURCES:
        return jsonify({'success': False, 'message': f'Unsupported format: {fmt or "none"}'}), 400
    content = data.get('content') or ''
    if not isinstance(content, str) or len(content) > 1_000_000:
        return jsonify({'success': False, 'message': 'Content must be text (max 1 MB)'}), 400
    return jsonify({'success': True, 'format': fmt, 'tags': extract_native_tags(fmt, content)})


@account_blueprint.route('/admin/bulk_parse_fields/trigger_imported_tags', methods=['POST'])
@login_required
def bulk_parse_fields_trigger_imported_tags():
    """Queue the `import_native_tags` job: re-parse existing rules of the
    selected formats and attach their author's tags as public Imported tags
    owned by the admin launching it (GitHub #70)."""
    refused = _module_refused('imported')
    if refused:
        return refused
    if not current_user.is_admin():
        return jsonify({'success': False, 'message': 'Admin only'}), 403
    from app.features.jobs.jobs_core import create_job
    from app.features.tags.imported_tags_core import FORMAT_TAG_SOURCES

    data     = request.get_json(silent=True) or {}
    formats  = data.get('formats') or []
    rule_ids = data.get('rule_ids', 'ALL')
    if not isinstance(formats, list) or not formats:
        return jsonify({'success': False, 'message': 'Select at least one format.'}), 400
    unknown = [f for f in formats if f not in FORMAT_TAG_SOURCES]
    if unknown:
        return jsonify({'success': False, 'message': f'Unsupported format(s): {", ".join(map(str, unknown))}'}), 400
    if rule_ids != 'ALL' and not (isinstance(rule_ids, list) and all(isinstance(i, int) for i in rule_ids)):
        return jsonify({'success': False, 'message': 'rule_ids must be "ALL" or a list of rule ids.'}), 400

    scope_desc = f'{len(rule_ids)} selected rule(s)' if rule_ids != 'ALL' else 'all rules'
    job = create_job(
        job_type='import_native_tags',
        label=f'Import native tags ({", ".join(formats)}) — {scope_desc}',
        payload={'formats': formats, 'rule_ids': rule_ids},
        created_by=current_user.id,
    )
    if not job:
        return jsonify({'success': False, 'message': 'Failed to create job'}), 500
    log_activity('admin.import_native_tags',
                 f'Triggered native tag import for {", ".join(formats)} ({scope_desc})',
                 target_type='job', target_id=job.id, target_uuid=job.uuid)
    return jsonify({'success': True, 'job': job.to_json(), 'message': 'Imported tags job queued!'})


@account_blueprint.route('/admin/bulk_parse_fields/rule_metadata/preview', methods=['POST'])
@login_required
def bulk_parse_fields_rule_metadata_preview():
    """Live preview for the References & metadata tab: the exact extraction every rule gets."""
    refused = _module_refused('metadata')
    if refused:
        return refused
    if not current_user.is_admin():
        return jsonify({'success': False, 'message': 'Admin only'}), 403
    from app.features.rule.rule_metadata_core import extract_rule_metadata, display_metadata
    data = request.get_json(silent=True) or {}
    fmt = (data.get('format') or '').strip().lower()
    content = data.get('content') or ''
    if not isinstance(content, str) or len(content) > 1_000_000:
        return jsonify({'success': False, 'message': 'Content must be text (max 1 MB)'}), 400
    found = extract_rule_metadata(fmt, content)
    return jsonify({'success': True, 'format': fmt, 'references': found['references'],
                    'extra': display_metadata(found['extra'])})


@account_blueprint.route('/admin/bulk_parse_fields/trigger_rule_metadata', methods=['POST'])
@login_required
def bulk_parse_fields_trigger_rule_metadata():
    """Queue the `reparse_rule_metadata` job: read references and other metadata again from
    the text of existing rules (only those two columns are written)."""
    refused = _module_refused('metadata')
    if refused:
        return refused
    if not current_user.is_admin():
        return jsonify({'success': False, 'message': 'Admin only'}), 403
    from app.features.jobs.jobs_core import create_job
    data     = request.get_json(silent=True) or {}
    formats  = data.get('formats', 'ALL')
    rule_ids = data.get('rule_ids', 'ALL')
    if formats != 'ALL' and not (isinstance(formats, list) and formats and all(isinstance(f, str) for f in formats)):
        return jsonify({'success': False, 'message': 'Select at least one format.'}), 400
    if rule_ids != 'ALL' and not (isinstance(rule_ids, list) and all(isinstance(i, int) for i in rule_ids)):
        return jsonify({'success': False, 'message': 'rule_ids must be "ALL" or a list of rule ids.'}), 400
    scope = 'all formats' if formats == 'ALL' else ', '.join(formats)
    job = create_job(
        job_type='reparse_rule_metadata',
        label=f'References & metadata ({scope})',
        payload={'formats': formats, 'rule_ids': rule_ids},
        created_by=current_user.id,
    )
    if not job:
        return jsonify({'success': False, 'message': 'Failed to create job'}), 500
    log_activity('admin.reparse_rule_metadata', f'Triggered references & metadata re-parse ({scope})',
                 target_type='job', target_id=job.id, target_uuid=job.uuid)
    return jsonify({'success': True, 'job': job.to_json(), 'message': 'References & metadata job queued!'})


@account_blueprint.route('/admin/bulk_parse_fields/trigger_malware', methods=['POST'])
@login_required
def bulk_parse_fields_trigger_malware():
    """Queue the `detect_rule_malware` job: look again for malware families and tools
    (setting rule.malware_families) in every rule — only Rule.malware is written."""
    refused = _module_refused('malware')
    if refused:
        return refused
    if not current_user.is_admin():
        return jsonify({'success': False, 'message': 'Admin only'}), 403
    from app.features.jobs.jobs_core import create_job
    data    = request.get_json(silent=True) or {}
    formats = data.get('formats', 'ALL')
    rule_ids = data.get('rule_ids', 'ALL')
    if formats != 'ALL' and not (isinstance(formats, list) and formats and all(isinstance(f, str) for f in formats)):
        return jsonify({'success': False, 'message': 'Select at least one format.'}), 400
    if rule_ids != 'ALL' and not (isinstance(rule_ids, list) and all(isinstance(i, int) for i in rule_ids)):
        return jsonify({'success': False, 'message': 'rule_ids must be "ALL" or a list of rule ids.'}), 400
    scope = (f'{len(rule_ids)} selected rule(s)' if rule_ids != 'ALL'
             else 'all formats' if formats == 'ALL' else ', '.join(formats))
    job = create_job(job_type='detect_rule_malware', label=f'Malware & tools detection ({scope})',
                     payload={'formats': formats, 'rule_ids': rule_ids, 'replace': bool(data.get('replace'))},
                     created_by=current_user.id)
    if not job:
        return jsonify({'success': False, 'message': 'Failed to create job'}), 500
    log_activity('admin.detect_rule_malware', f'Triggered malware & tools detection ({scope})',
                 target_type='job', target_id=job.id, target_uuid=job.uuid)
    return jsonify({'success': True, 'job': job.to_json(), 'message': 'Malware & tools job queued!'})


@account_blueprint.route('/admin/bulk_parse_fields/malware_try', methods=['POST'])
@login_required
def bulk_parse_fields_malware_try():
    """What the detection finds in a pasted title / description (nothing saved)."""
    refused = _module_refused('malware')
    if refused:
        return refused
    if not current_user.is_admin():
        return jsonify({'success': False, 'message': 'Admin only'}), 403
    from app.features.rule.malware_core import detect_malware, malware_badges, encode_malware
    data = request.get_json(silent=True) or {}
    title, description = str(data.get('title') or '')[:2000], str(data.get('description') or '')[:20000]
    return jsonify({'success': True, 'badges': malware_badges(encode_malware(detect_malware(title, description, None)))})


@account_blueprint.route('/admin/bulk_parse_fields/malware_stats', methods=['GET'])
@login_required
def bulk_parse_fields_malware_stats():
    """Rules naming a malware family / tool, per kind and top families (grouped on the stored column)."""
    refused = _module_refused('malware')
    if refused:
        return refused
    if not current_user.is_admin():
        return jsonify({'success': False, 'message': 'Admin only'}), 403
    from app.features.rule.rule_core import get_malware_usage_with_filter, _active
    from app.core.db_class.rule import Rule
    from app.features.rule.malware_core import _defs
    kinds = get_malware_usage_with_filter({})
    d = _defs()
    return jsonify({'success': True,
                    'rules_total': _active().count(),
                    'rules_with': _active().filter(Rule.malware.isnot(None)).count(),
                    'families_known': d['count'],
                    'kinds': kinds})


@account_blueprint.route('/admin/bulk_parse_fields/configs', methods=['GET'])
@login_required
def bulk_parse_fields_configs_list():
    if not current_user.is_admin():
        return jsonify({'success': False}), 403
    from app.features.rule.field_parser_core import get_all_configs, CONFIG_TYPE_FIELD_PARSER
    cfgs = get_all_configs(config_type=CONFIG_TYPE_FIELD_PARSER)
    return jsonify({'configs': [c.to_json() for c in cfgs]})


@account_blueprint.route('/admin/bulk_parse_fields/configs', methods=['POST'])
@login_required
def bulk_parse_fields_configs_save():
    if not current_user.is_admin():
        return jsonify({'success': False}), 403
    from app.features.rule.field_parser_core import save_config, CONFIG_TYPE_FIELD_PARSER
    data = request.get_json(force=True)
    name = (data.get('name') or '').strip()
    config = data.get('config', {})
    if not name:
        return jsonify({'success': False, 'message': 'Name is required'}), 400
    cfg = save_config(name=name, config=config, user_id=current_user.id, config_type=CONFIG_TYPE_FIELD_PARSER)
    return jsonify({'success': True, 'config': cfg.to_json()})


@account_blueprint.route('/admin/bulk_parse_fields/configs/<int:config_id>', methods=['PATCH'])
@login_required
def bulk_parse_fields_configs_update(config_id):
    if not current_user.is_admin():
        return jsonify({'success': False}), 403
    from app.features.rule.field_parser_core import get_config, CONFIG_TYPE_FIELD_PARSER
    cfg = get_config(config_id, config_type=CONFIG_TYPE_FIELD_PARSER)
    if not cfg:
        return jsonify({'success': False, 'message': 'Config not found'}), 404
    data = request.get_json(force=True)
    if 'name' in data:
        cfg.name = data['name'].strip() or cfg.name
    if 'config' in data:
        cfg.config = data['config']
    db.session.commit()
    return jsonify({'success': True, 'config': cfg.to_json()})


@account_blueprint.route('/admin/bulk_parse_fields/configs/<int:config_id>', methods=['DELETE'])
@login_required
def bulk_parse_fields_configs_delete(config_id):
    if not current_user.is_admin():
        return jsonify({'success': False}), 403
    from app.features.rule.field_parser_core import delete_config, CONFIG_TYPE_FIELD_PARSER
    ok = delete_config(config_id, config_type=CONFIG_TYPE_FIELD_PARSER)
    return jsonify({'success': ok})


# ── Platform-tag pattern configs ─────────────────────────────────────────────
# Same generic FieldParserConfig table as above, scoped to config_type
# 'platform_tags' so the two tools' saved configs never mix in either's list.

@account_blueprint.route('/admin/bulk_parse_fields/platform_configs', methods=['GET'])
@login_required
def platform_tag_configs_list():
    if not current_user.is_admin() and not current_user.has_permission('rule.tag_any'):
        return jsonify({'success': False}), 403
    from app.features.rule.field_parser_core import get_all_configs, CONFIG_TYPE_PLATFORM_TAGS
    cfgs = get_all_configs(config_type=CONFIG_TYPE_PLATFORM_TAGS)
    return jsonify({'configs': [c.to_json() for c in cfgs]})


@account_blueprint.route('/admin/bulk_parse_fields/platform_configs/validate', methods=['POST'])
@login_required
def platform_tag_configs_validate():
    """Validate-only, no save — lets the form show errors as the admin builds
    the pattern list, before they even try to save or launch anything."""
    if not current_user.is_admin() and not current_user.has_permission('rule.tag_any'):
        return jsonify({'success': False}), 403
    from app.features.rule.field_parser_core import validate_platform_tag_config
    data = request.get_json(force=True) or {}
    ok, error, resolved = validate_platform_tag_config(data.get('config', {}))
    return jsonify({'success': True, 'valid': ok, 'message': error, 'resolved_patterns': resolved})


@account_blueprint.route('/admin/bulk_parse_fields/platform_configs', methods=['POST'])
@login_required
def platform_tag_configs_save():
    if not current_user.is_admin() and not current_user.has_permission('rule.tag_any'):
        return jsonify({'success': False}), 403
    from app.features.rule.field_parser_core import save_config, validate_platform_tag_config, CONFIG_TYPE_PLATFORM_TAGS
    data   = request.get_json(force=True) or {}
    name   = (data.get('name') or '').strip()
    config = data.get('config', {})
    if not name:
        return jsonify({'success': False, 'message': 'Name is required'}), 400
    ok, error, resolved = validate_platform_tag_config(config)
    if not ok:
        return jsonify({'success': False, 'message': error}), 400
    # Persist the re-resolved patterns (tag_name/icon/color filled in fresh
    # from the DB), not whatever the client sent — this is what the config
    # editor needs to render a real tag chip on load without another lookup,
    # and it's guaranteed accurate since it just came from validation above.
    cfg = save_config(name=name, config={'patterns': resolved}, user_id=current_user.id, config_type=CONFIG_TYPE_PLATFORM_TAGS)
    return jsonify({'success': True, 'config': cfg.to_json()})


@account_blueprint.route('/admin/bulk_parse_fields/platform_configs/<int:config_id>', methods=['PATCH'])
@login_required
def platform_tag_configs_update(config_id):
    if not current_user.is_admin() and not current_user.has_permission('rule.tag_any'):
        return jsonify({'success': False}), 403
    from app.features.rule.field_parser_core import get_config, validate_platform_tag_config, CONFIG_TYPE_PLATFORM_TAGS
    cfg = get_config(config_id, config_type=CONFIG_TYPE_PLATFORM_TAGS)
    if not cfg:
        return jsonify({'success': False, 'message': 'Config not found'}), 404
    data = request.get_json(force=True) or {}
    new_config = data.get('config', cfg.config)
    ok, error, resolved = validate_platform_tag_config(new_config)
    if not ok:
        return jsonify({'success': False, 'message': error}), 400
    if 'name' in data:
        cfg.name = data['name'].strip() or cfg.name
    cfg.config = {'patterns': resolved}
    db.session.commit()
    return jsonify({'success': True, 'config': cfg.to_json()})


@account_blueprint.route('/admin/bulk_parse_fields/platform_configs/<int:config_id>', methods=['DELETE'])
@login_required
def platform_tag_configs_delete(config_id):
    if not current_user.is_admin() and not current_user.has_permission('rule.tag_any'):
        return jsonify({'success': False}), 403
    from app.features.rule.field_parser_core import delete_config, CONFIG_TYPE_PLATFORM_TAGS
    ok = delete_config(config_id, config_type=CONFIG_TYPE_PLATFORM_TAGS)
    return jsonify({'success': ok})




@account_blueprint.route('/user_activity_stats/<int:user_id>')
@login_required
def get_user_activity_stats(user_id):
    if not AccountModel.get_user(user_id):
        return jsonify({"error": "User not found"}), 404
    # Same for every viewer: from the shared cache, new key on any rule change (cache_versions),
    # setting cache.user_activity_seconds bounds the bundle figures (docs/future/caching.md)
    from app.core.utils.cache_versions import rules_key
    from app.core.utils.page_cache import cached_value, seconds
    return jsonify(cached_value(rules_key('user_activity', user_id), lambda: _user_activity_stats(user_id),
                                timeout=seconds('cache.user_activity_seconds', 300)))


def _user_activity_stats(user_id):
    """Votes, formats and timeline of a user's rules and bundles — only the 4 columns needed
    (a big contributor has thousands of rules: never load them whole)."""
    from app.core.db_class.rule import Rule as _Rule
    from app.core.db_class.bundle import Bundle as _Bundle
    from app.features.rule.rule_core import _active
    rules = _active().filter(_Rule.user_id == user_id).with_entities(
        _Rule.format, _Rule.creation_date, _Rule.vote_up, _Rule.vote_down).all()
    bundles = _Bundle.query.filter_by(user_id=user_id).with_entities(_Bundle.vote_up, _Bundle.vote_down).all()

    formats_counts = Counter([r.format for r in rules if r.format])
    timeline_data = Counter([r.creation_date.strftime('%Y-%m') for r in rules if r.creation_date])
    sorted_timeline = dict(sorted(timeline_data.items()))

    r_likes = sum(r.vote_up or 0 for r in rules)
    r_dislikes = sum(r.vote_down or 0 for r in rules)
    b_likes = sum(b.vote_up or 0 for b in bundles)
    b_dislikes = sum(b.vote_down or 0 for b in bundles)

    total_votes = r_likes + r_dislikes + b_likes + b_dislikes
    # None (not 100) when there's nothing to evaluate — defaulting to 100
    # made a brand new user with zero votes look like a proven top
    # contributor, which isn't a real trust score, just an absence of data.
    trust_score = round((r_likes + b_likes) / total_votes * 100, 1) if total_votes > 0 else None

    return {
        "activity_stats": {
            "rules_likes": r_likes,
            "rules_dislikes": r_dislikes,
            "bundles_likes": b_likes,
            "bundles_dislikes": b_dislikes,
            "total_rules": len(rules),
            "total_bundles": len(bundles),
            "trust_score": trust_score
        },
        "format_distribution": dict(formats_counts),
        "timeline": sorted_timeline
    }

@account_blueprint.route('/user_edit_proposals/<int:user_id>')
@login_required
def get_user_edit_proposals(user_id):
    if not AccountModel.get_user(user_id):
        return jsonify({"error": "User not found"}), 404
    proposals = RuleModel.get_all_rule_proposal_user_id(user_id)

    if not proposals:
        return jsonify({
            "proposals": [],
            "stats": {
                "total": 0,
                "pending": 0,
                "accepted": 0,
                "rejected": 0
            }
        })

    return jsonify({
        "proposals": [p.to_json_for_discuss() for p in proposals],
        "stats": {
            "total": len(proposals),
            "pending": len([p for p in proposals if p.status == 'pending']),
            "accepted": len([p for p in proposals if p.status == 'accepted']),
            "rejected": len([p for p in proposals if p.status == 'rejected'])
        }
    })

@account_blueprint.route("/badges/check", methods=['POST'])
@login_required
def check_new_badges():
    """Called by a page only when the user's points just moved (flag set by
    gamification.mark_badge_check): the badges just unlocked, saved now and returned once —
    the page shows a congratulations alert."""
    from app import cache
    from app.core.db_class.gamification import Gamification, BADGE_CHECK_KEY
    from .badges import BADGES_BY_KEY
    cache.delete(BADGE_CHECK_KEY.format(current_user.id))
    stats = Gamification.query.filter_by(user_id=current_user.id).first()
    keys = AccountModel.evaluate_badges(stats) if stats else []
    return jsonify({"new_badges": [
        {k: BADGES_BY_KEY[key][k] for k in ('key', 'name', 'description', 'icon', 'color', 'rulezy_pose')}
        for key in keys if key in BADGES_BY_KEY
    ]}), 200
