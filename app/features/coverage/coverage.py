"""Coverage pages (top menu → Coverage): Platforms and Malware & tools.

The pages render the logged-in user (navbar), so they are never cached; their data endpoint is
the same for every visitor and cached a few hours, like the ATT&CK heatmap's."""
from flask import Blueprint, abort, jsonify, render_template, request, send_file, url_for
from flask_login import current_user, login_required

from app import cache
from . import coverage_core as CoverageModel
from . import coverage_kit_core as KitModel

coverage_blueprint = Blueprint('coverage_blueprint', __name__)

PAGES = {
    'platforms': {'title': 'Platforms', 'icon': 'fa-desktop',
                  'text': 'Which operating systems, clouds and products the rules are written for — '
                          'read from each rule\'s metadata. Open one to see its rules.'},
    'malware':   {'title': 'Malware & tools', 'icon': 'fa-virus',
                  'text': 'The malware families and offensive tools the rules name in their title, '
                          'description and metadata. Open one to see its rules.'},
}


@coverage_blueprint.route('/<kind>')
def coverage_page(kind):
    if kind not in PAGES:
        abort(404)
    return render_template('coverage/coverage.html', kind=kind, page=PAGES[kind])


@coverage_blueprint.route('/<kind>/data')
@cache.cached(timeout=60 * 60 * 6)
def coverage_page_data(kind):
    if kind not in PAGES:
        abort(404)
    return jsonify(CoverageModel.coverage_data(kind))


# ── One platform / malware family or kind: a kit page like the CVE and ATT&CK ones ──

def _item_or_404(kind, item):
    if kind not in PAGES:
        abort(404)
    item = KitModel.clean_item(item)
    if not item:
        abort(404)
    return item


@coverage_blueprint.route('/<kind>/<path:item>/kit_data')
def item_kit_data(kind, item):
    item = _item_or_404(kind, item)
    return jsonify(KitModel.build_kit(kind, item))


@coverage_blueprint.route('/<kind>/<path:item>/kit_stats')
def item_kit_stats(kind, item):
    """The Coverage card's charts — fetched only when the card is opened."""
    item = _item_or_404(kind, item)
    return jsonify(KitModel.build_stats(kind, item))


@coverage_blueprint.route('/<kind>/<path:item>/download')
def item_download(kind, item):
    from app.core.utils.activity_log import log_activity
    item = _item_or_404(kind, item)
    buffer, count = KitModel.build_zip(kind, item)
    if not count:
        return jsonify({'success': False, 'message': 'There is no rule for it yet.'}), 404
    log_activity('coverage.kit_download', f'Downloaded the {item} detection kit ({count} rules)',
                 extra={'kind': kind, 'item': item, 'rules': count}, is_public=False, icon='fa-solid fa-file-zipper')
    safe = ''.join(c if c.isalnum() or c in '-_.' else '_' for c in item)[:80]
    return send_file(buffer, mimetype='application/zip', as_attachment=True, download_name=f'rulezet-{safe}.zip')


@coverage_blueprint.route('/<kind>/<path:item>/bundle', methods=['POST'])
@login_required
def item_bundle(kind, item):
    from app.core.utils.activity_log import log_activity
    item = _item_or_404(kind, item)
    public = (request.get_json(silent=True) or {}).get('public', True) is not False
    bundle, message = KitModel.create_kit_bundle(kind, item, current_user, public=public)
    if not bundle:
        return jsonify({'success': False, 'message': message}), 400
    log_activity('coverage.kit_bundle', f'Created the bundle "{bundle.name}" from the {item} page',
                 target_type='bundle', target_id=bundle.id, target_uuid=bundle.uuid,
                 icon='fa-solid fa-boxes-stacked')
    return jsonify({'success': True, 'message': message, 'url': f'/bundle/detail/{bundle.id}'})


@coverage_blueprint.route('/<kind>/<path:item>')
def item_page(kind, item):
    item = _item_or_404(kind, item)
    if not KitModel.item_exists(kind, item):
        abort(404)
    name, _, detail = item.partition(':')
    return render_template('coverage/item.html', kind=kind, item=item, page=PAGES[kind],
                           item_name=name, item_detail=detail or None)
