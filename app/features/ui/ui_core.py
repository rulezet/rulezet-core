"""Rulezet v2 interface — the switch between the classic UI and v2.

Everything v2 lives apart so either UI can be removed one day:
templates in `templates/v2/`, CSS in `static/css/v2/`, JS in `static/js/v2/`,
this module in `features/ui/`. See docs/design/ui_v2.md.

`render_ui(name, **ctx)` replaces `render_template` in a route that has a v2
page: in v2 mode it renders `v2/<name>` when that file exists, else the classic
page — so pages move to v2 one by one without breaking anything.
"""
from flask import current_app, render_template, request

COOKIE = 'rz_ui'
MODES = ('classic', 'v2')
DEFAULT = 'classic'


def current_ui() -> str:
    mode = request.cookies.get(COOKIE, DEFAULT)
    return mode if mode in MODES else DEFAULT


def has_v2(name: str) -> bool:
    try:
        current_app.jinja_env.get_template(f'v2/{name}')
        return True
    except Exception:
        return False


def render_ui(name: str, **ctx):
    if current_ui() == 'v2' and has_v2(name):
        return render_template(f'v2/{name}', **ctx)
    return render_template(name, **ctx)
