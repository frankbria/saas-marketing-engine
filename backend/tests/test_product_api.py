"""S0.3: product CRUD API — roundtrip, workspace/vault creation, G7 (multi-product)."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

from app import workspace
from app.db import get_session
from app.main import create_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    db = tmp_path / "test.db"
    engine = create_engine(f"sqlite:///{db}", connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _pragmas(conn, _rec):
        cur = conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.close()

    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(workspace.settings, "workspace_root", str(tmp_path / "ws"))

    def _session_override():
        with Session(engine) as s:
            yield s

    app = create_app()
    app.dependency_overrides[get_session] = _session_override
    with TestClient(app) as c:
        yield c, tmp_path / "ws"


def test_create_product_persists_and_scaffolds(client):
    c, ws_root = client
    resp = c.post(
        "/api/private/products",
        json={
            "name": "Auto Author",
            "repo_url": "https://github.com/frankbria/auto-author",
            "description": "AI book writing",
            "marketing_domain": "autoauthor.app",
            "token_budget_cents_month": 10000,
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["slug"] == "auto-author"
    assert body["lifecycle_state"] == "draft"
    assert body["monetization_model"] == "cc_sub"
    assert body["token_budget_cents_month"] == 10000
    # isolated workspace + empty credentials vault created on disk
    assert (ws_root / "auto-author" / "vault").is_dir()


def test_external_signup(client):
    c, _ = client
    products = "/api/private/products"
    url = "https://example.com/trial"
    data = {"name": "Widget", "external_signup_url": url}
    product = c.post(products, json=data).json()
    assert product["external_signup_url"] == url
    path = f"{products}/{product['id']}"
    for bad in ["http://example.com", "javascript:alert(1)", "https://", "https://bad host"]:
        assert c.patch(path, json={"external_signup_url": bad}).status_code == 422
        assert c.post(products, json={**data, "external_signup_url": bad}).status_code == 422
    base = "/api/funnel/widget"
    assert c.post(f"{base}/lead", json={"email": "test@example.com"}).status_code == 409
    assert c.post(f"{base}/checkout", json={"client_reference_id": "x"}).status_code == 409
    for action in ("visit", "click"):
        assert c.post(f"{base}/{action}", json={}).status_code == 201
    counts = c.get(f"/api/private/metrics/{product['id']}/funnel").json()["stages"]
    assert counts["visits"] == counts["clicks"] == 1
    assert counts["signups"] == 0
    assert c.patch(path, json={"external_signup_url": ""}).json()["external_signup_url"] is None
    assert c.post(f"{base}/click", json={}).status_code == 409


def test_exact_site_theme(client):
    c, _ = client
    theme = {
        "primary_color": "#1F3B3A",
        "accent_color": "#C2410C",
        "background_color": "#FFF7EA",
        "text_color": "#1F3B3A",
        "font_family": "Nunito Sans",
    }
    product = c.post("/api/private/products", json={"name": "Sample", "site_theme": theme}).json()
    path = f"/api/private/products/{product['id']}"
    assert c.get(path).json()["site_theme"] == theme
    for field, bad in [
        ("font_family", "</style><script>"),
        ("font_family", "serif; color:red"),
        ("text_color", "#FFF7EA"),
        ("background_color", "url(example.com)"),
    ]:
        assert c.patch(path, json={"site_theme": {**theme, field: bad}}).status_code == 422
    assert c.patch(path, json={"site_theme": None}).json()["site_theme"] is None


def test_landing_settings(client):
    c, _ = client
    copy = dict(
        headline="Title", subhead="Details", value_props=["Benefit"], meta_description="Intro"
    )
    product = c.post("/api/private/products", json={"name": "Sample", "landing_copy": copy}).json()
    assert product["landing_copy"]["headline"] == "Title"
    path = f"/api/private/products/{product['id']}"
    for key in ("pricing_url", "privacy_url", "terms_url"):
        for bad in ("http://example.com", "javascript:alert(1)", "https://user@example.com"):
            assert c.patch(path, json={key: bad}).status_code == 422
        assert c.patch(path, json={key: ""}).json()[key] is None
    for edit in (
        {"headline": " "},
        {"value_props": []},
        {"value_props": [""]},
        {"meta_description": ""},
    ):
        assert c.patch(path, json={"landing_copy": {**copy, **edit}}).status_code == 422
    assert c.patch(path, json={"button_color": "red;"}).status_code == 422
    assert c.patch(path, json={"cta_note": "a" * 200}).status_code == 422


def test_list_and_get(client):
    c, _ = client
    pid = c.post("/api/private/products", json={"name": "Widget"}).json()["id"]

    listed = c.get("/api/private/products").json()
    assert any(p["id"] == pid for p in listed)

    got = c.get(f"/api/private/products/{pid}")
    assert got.status_code == 200
    assert got.json()["slug"] == "widget"

    assert c.get("/api/private/products/99999").status_code == 404


def test_update_config_fields(client):
    c, _ = client
    pid = c.post("/api/private/products", json={"name": "Widget"}).json()["id"]
    resp = c.patch(
        f"/api/private/products/{pid}",
        json={"marketing_domain": "widget.app", "token_budget_cents_month": 2500},
    )
    assert resp.status_code == 200
    assert resp.json()["marketing_domain"] == "widget.app"
    assert resp.json()["token_budget_cents_month"] == 2500


def test_lifecycle_not_editable_via_patch(client):
    """lifecycle_state is a state machine, not raw-settable config (PATCH ignores it)."""
    c, _ = client
    pid = c.post("/api/private/products", json={"name": "Widget"}).json()["id"]
    resp = c.patch(f"/api/private/products/{pid}", json={"lifecycle_state": "live"})
    assert resp.status_code == 200
    assert resp.json()["lifecycle_state"] == "draft"


def test_delete_removes_workspace(client):
    c, ws_root = client
    pid = c.post("/api/private/products", json={"name": "Gone"}).json()["id"]
    assert (ws_root / "gone").is_dir()
    assert c.delete(f"/api/private/products/{pid}").status_code == 204
    assert c.get(f"/api/private/products/{pid}").status_code == 404
    assert not (ws_root / "gone").exists()


def test_two_products_no_hardcoding(client):
    """G7: a second product with different values runs through identically."""
    c, ws_root = client
    a = c.post("/api/private/products", json={"name": "Auto Author"}).json()
    b = c.post(
        "/api/private/products",
        json={"name": "Other SaaS", "marketing_domain": "other.app"},
    ).json()

    assert a["slug"] != b["slug"]
    assert (ws_root / a["slug"] / "vault").is_dir()
    assert (ws_root / b["slug"] / "vault").is_dir()


def test_duplicate_name_gets_unique_slug(client):
    c, _ = client
    s1 = c.post("/api/private/products", json={"name": "Same"}).json()["slug"]
    s2 = c.post("/api/private/products", json={"name": "Same"}).json()["slug"]
    assert s1 == "same"
    assert s2 == "same-2"


def test_blank_name_rejected(client):
    c, _ = client
    assert c.post("/api/private/products", json={"name": "   "}).status_code == 422


def test_negative_budget_rejected(client):
    c, _ = client
    resp = c.post("/api/private/products", json={"name": "Widget", "token_budget_cents_month": -5})
    assert resp.status_code == 422


def test_patch_bumps_updated_at(client):
    c, _ = client
    created = c.post("/api/private/products", json={"name": "Widget"}).json()
    patched = c.patch(
        f"/api/private/products/{created['id']}", json={"description": "now with words"}
    ).json()
    assert patched["updated_at"] >= created["updated_at"]
    assert patched["updated_at"] != created["updated_at"]
