"""Admin → Integrations: the entry page (integrations_core.py). Admins only."""
from flask import Blueprint, abort, redirect, render_template, url_for
from flask_login import current_user

from app.features.admin.integrations import integrations_core

integrations_admin_blueprint = Blueprint('integrations_admin', __name__)


@integrations_admin_blueprint.before_request
def _require_admin():
    if not current_user.is_authenticated:
        return redirect(url_for('account.login'))
    if not current_user.is_admin():
        abort(403)


@integrations_admin_blueprint.route('/admin/integrations', methods=['GET'])
def integrations():
    return render_template('admin/integrations.html', s=integrations_core.summary())
