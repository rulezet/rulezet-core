from flask import Blueprint, redirect

from app.core.utils.utils import safe_referrer
from .ui_core import COOKIE, MODES, current_ui

ui_blueprint = Blueprint('ui', __name__)


@ui_blueprint.route('/switch/<mode>', methods=['GET'])
def switch(mode):
    """Choose the classic or the v2 interface (cookie, one year), back to the page."""
    resp = redirect(safe_referrer('/'))
    if mode in MODES:
        resp.set_cookie(COOKIE, mode, max_age=365 * 24 * 3600, samesite='Lax')
    return resp


@ui_blueprint.app_context_processor
def inject_ui_mode():
    return {'ui_mode': current_ui()}


@ui_blueprint.app_template_global('current_ui')
def current_ui_global():
    """The interface in use, also inside macros imported without context
    (e.g. macros/admin_nav.html, hidden in v2)."""
    return current_ui()
