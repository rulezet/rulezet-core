"""
Tests for the pivotick blueprint (admin-configurable node/edge render style
for the rule/bundle/attack Pivotick graphs).
"""


def login_admin(client):
    client.post("/account/login", data={
        "email": "admin@admin.admin",
        "password": "admin",
        "remember_me": False,
    }, follow_redirects=True)
    return client


def login_user(client):
    client.post("/account/login", data={
        "email": "t@t.t",
        "password": "password1@A",
        "remember_me": False,
    }, follow_redirects=True)
    return client


# ── Public style endpoint ─────────────────────────────────────────────────────

def test_style_get_returns_default_config(client):
    r = client.get("/pivotick/style/rule")
    assert r.status_code == 200
    data = r.get_json()
    assert data["graph_type"] == "rule"
    assert "tag" in data["config"]["nodes"]["types"]
    assert data["config"]["nodes"]["types"]["tag"]["icon"] == "fa-solid fa-tag"


def test_style_get_unknown_graph_type_404(client):
    r = client.get("/pivotick/style/does-not-exist")
    assert r.status_code == 404


def test_style_vulnerability_is_not_a_triangle(client):
    # A triangle's narrow area clips the FontAwesome glyph rendered on top of it.
    for graph_type in ("rule", "bundle"):
        data = client.get(f"/pivotick/style/{graph_type}").get_json()
        assert data["config"]["nodes"]["types"]["vulnerability"]["shape"] != "triangle"


def test_style_has_attack_node_and_edge_type(client):
    for graph_type in ("rule", "bundle"):
        data = client.get(f"/pivotick/style/{graph_type}").get_json()
        assert data["config"]["nodes"]["types"]["attack"]["icon"] == "fa-solid fa-crosshairs"
        assert "attack" in data["config"]["edges"]["types"]


def test_style_get_does_not_require_login(client):
    # Anonymous visitors view public rule/bundle graphs too.
    r = client.get("/pivotick/style/bundle")
    assert r.status_code == 200


# ── Admin page ────────────────────────────────────────────────────────────────

def test_admin_page_requires_login(client):
    r = client.get("/admin/pivotick", follow_redirects=False)
    assert r.status_code in (302, 403)


def test_admin_page_requires_admin(client):
    login_user(client)
    r = client.get("/admin/pivotick")
    assert r.status_code == 403


def test_admin_page_loads_for_admin(client):
    login_admin(client)
    r = client.get("/admin/pivotick")
    assert r.status_code == 200
    assert b"pivotick-admin-app" in r.data


# ── Node / relation styles: built in, no longer edited by hand ────────────────

def test_style_routes_are_gone(client):
    login_admin(client)
    assert client.post("/admin/pivotick/style/rule", json={"nodes": {}, "edges": {}}).status_code in (404, 405)
    assert client.post("/admin/pivotick/style/rule/reset").status_code in (404, 405)


# ── On/off switch per graph + renderer choice (rule/bundle) ──────────────────

def test_graphs_enabled_by_default_and_converters_renderer(client):
    from app.features.pivotick.pivotick_core import graphs_enabled, graph_renderers
    with client.application.app_context():
        assert graphs_enabled() == {'rule': True, 'bundle': True, 'attack': True}
        assert graph_renderers() == {'rule': 'converters', 'bundle': 'converters'}


def test_toggle_and_renderer_require_admin(client):
    login_user(client)
    assert client.post('/admin/pivotick/rule/enabled', json={'enabled': False}).status_code == 403
    assert client.post('/admin/pivotick/rule/renderer', json={'renderer': 'rulezet'}).status_code == 403


def test_disabling_the_attack_graph_hides_its_view(client):
    login_admin(client)
    assert client.post('/admin/pivotick/attack/enabled', json={'enabled': False}).get_json()['success']
    assert "viewMode = 'graph'" not in client.get('/attack/heatmap').get_data(as_text=True)
    client.post('/admin/pivotick/attack/enabled', json={'enabled': True})
    assert "viewMode = 'graph'" in client.get('/attack/heatmap').get_data(as_text=True)


def test_renderer_choice_only_for_misp_graphs(client):
    login_admin(client)
    assert client.post('/admin/pivotick/bundle/renderer', json={'renderer': 'rulezet'}).get_json()['renderer'] == 'rulezet'
    assert client.post('/admin/pivotick/attack/renderer', json={'renderer': 'rulezet'}).status_code == 400
    assert client.post('/admin/pivotick/rule/renderer', json={'renderer': 'evil'}).status_code == 400
    assert client.post('/admin/pivotick/rule/enabled', json={'enabled': 'no'}).status_code == 400
