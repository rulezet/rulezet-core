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
    ctx = {'modules': modules, 'is_admin': is_admin,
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
