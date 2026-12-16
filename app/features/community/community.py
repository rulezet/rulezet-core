from flask import Blueprint, render_template
from flask_login import login_required

community_blueprint = Blueprint(
    'community',
    __name__,
    template_folder='templates',
)


@community_blueprint.route('/comments')
@login_required
def comments_hub():
    from app.features.ui.ui_core import render_ui
    return render_ui('community/comments_hub.html')
