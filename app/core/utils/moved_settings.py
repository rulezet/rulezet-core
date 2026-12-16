"""
moved_settings.py — three switches that moved from Admin → Server to Admin → Configuration:
email features, local sign-up and telemetry (settings accounts.email_features, accounts.sign_up,
instance.telemetry).

They used to live elsewhere (InstanceConfig.email_enabled / .telemetry_enabled in the database,
SIGN_UP_ENABLED in .env). Nothing changes for an instance that never touches Configuration:
  - the value an admin saved on the Configuration page wins;
  - without one, the old place is read, exactly as before (tests and scripts that set it still work);
  - at start-up, an old value that differs from the setting's default is copied to Configuration once
    (seed_moved_settings), so the page shows the value really in use;
  - the old routes (classic Server page) write both places.
"""

from flask import current_app

from app.core.utils.app_settings import _default, _stored_values, set_setting

EMAIL_KEY, SIGN_UP_KEY, TELEMETRY_KEY = 'accounts.email_features', 'accounts.sign_up', 'instance.telemetry'
_MISSING = object()


def _admin_value(key):
    """The value saved on the Configuration page, or _MISSING."""
    return _stored_values().get(key, _MISSING)


def email_features_on(legacy_enabled=True) -> bool:
    v = _admin_value(EMAIL_KEY)
    return bool(legacy_enabled) if v is _MISSING else bool(v)


def sign_up_open() -> bool:
    v = _admin_value(SIGN_UP_KEY)
    return bool(current_app.config.get('SIGN_UP_ENABLED', True)) if v is _MISSING else bool(v)


def telemetry_on(legacy_enabled=True) -> bool:
    v = _admin_value(TELEMETRY_KEY)
    return bool(legacy_enabled) if v is _MISSING else bool(v)


def save(key, value, user_id=None):
    """Write the setting (the old routes call it too, after writing the old place)."""
    set_setting(key, bool(value), user_id=user_id)


def seed_moved_settings(app):
    """Once per start: copy an old value that differs from the setting's default into Configuration.
    Never overwrites a value an admin saved there. Silent if the tables are not there yet."""
    from app import db
    from app.core.db_class.connector import InstanceConfig
    with app.app_context():
        try:
            stored = _stored_values()
            cfg = InstanceConfig.query.first()
            legacy = {
                EMAIL_KEY: None if cfg is None else bool(cfg.email_enabled),
                SIGN_UP_KEY: bool(app.config.get('SIGN_UP_ENABLED', True)),
                TELEMETRY_KEY: None if cfg is None else bool(cfg.telemetry_enabled),
            }
            for key, old in legacy.items():
                if old is None or key in stored:
                    continue
                if old != bool(_default(key)['value']):
                    set_setting(key, old, action='saved')
        except Exception:
            db.session.rollback()
