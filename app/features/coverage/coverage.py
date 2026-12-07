"""Coverage pages (top menu → Coverage): Platforms and Malware & tools.

The pages render the logged-in user (navbar), so they are never cached; their data endpoint is
the same for every visitor and cached a few hours, like the ATT&CK heatmap's."""
from flask import Blueprint, abort, jsonify, render_template

from app import cache
from . import coverage_core as CoverageModel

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
