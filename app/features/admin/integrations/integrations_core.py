"""Admin → Integrations (/admin/integrations): the entry page of the integrations — one card per kind
(Rulezet connectors, Velociraptor, MISP, Rulesets mirror) with what is set up and how it went. Read-only figures,
no secret (tokens, keys, certificates never leave their own pages)."""
from app.core.db_class.connector import Connector
from app.core.db_class.git import RuleMirrorConfig
from app.core.db_class.misp import MispServer
from app.core.db_class.velociraptor import VelociraptorServer


def _fmt(d):
    return d.strftime('%Y-%m-%d %H:%M') if d else None


def _servers(model, last_col, count_col):
    rows = model.query.all()
    return {
        'total': len(rows),
        'active': sum(1 for r in rows if r.is_active),
        'verified': sum(1 for r in rows if r.is_verified),
        'errors': sum(1 for r in rows if r.last_error),
        'last': _fmt(max((getattr(r, last_col) for r in rows if getattr(r, last_col)), default=None)),
        'pushed': sum(getattr(r, count_col) or 0 for r in rows),
    }


def _state(total, working, errors):
    """The card's badge: 'on' set up and working · 'error' set up, the last run or test failed ·
    'pending' added, never tested / run or switched off · 'off' nothing set up."""
    if working:
        return 'on'
    if errors:
        return 'error'
    return 'pending' if total else 'off'


def summary():
    conns = Connector.query.all()
    mirrors = RuleMirrorConfig.query.all()
    out = {
        'connectors': {
            'total': len(conns),
            'errors': sum(1 for c in conns if c.last_error),
            'last': _fmt(max((c.last_sync_at for c in conns if c.last_sync_at), default=None)),
        },
        'velociraptor': _servers(VelociraptorServer, 'last_push_at', 'artifacts_pushed'),
        'misp': _servers(MispServer, 'last_push_at', 'pushes_count'),
        'mirror': {
            'total': len(mirrors),
            'active': sum(1 for m in mirrors if m.enabled),
            'errors': sum(1 for m in mirrors if m.last_error),
            'last': _fmt(max((m.last_synced_at for m in mirrors if m.last_synced_at), default=None)),
        },
    }
    # the official connector (is_system) is made at install: alone and never pulled, nothing is set up yet
    mine = [c for c in conns if not c.is_system or c.last_sync_at or c.last_error]
    out['connectors']['state'] = _state(len(mine), any(c.last_sync_at and not c.last_error for c in mine), any(c.last_error for c in mine))
    for key, model in (('velociraptor', VelociraptorServer), ('misp', MispServer)):
        rows = model.query.all()
        out[key]['state'] = _state(len(rows), any(r.is_active and r.is_verified and not r.last_error for r in rows), any(r.last_error for r in rows))
    out['mirror']['state'] = _state(len(mirrors), any(m.enabled and (m.is_verified or m.last_synced_at) and not m.last_error for m in mirrors),
                                    any(m.last_error for m in mirrors))
    return out
