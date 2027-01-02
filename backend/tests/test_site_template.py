"""S2.1: Templated landing site + funnel contract + UTM.

Deterministic unit tests drive the render/build/deploy + worker wiring + budget gate with no
network (the AI copy call is injected, exactly like the S1.2 brand tests). The integration test
makes a real Anthropic call and is skipped unless SME_ANTHROPIC_API_KEY is set.
"""

import json
import re
import shutil
import subprocess

import pytest
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

from app import worker
from app.ai.client import BrandKit, SiteContent, VoiceDescriptor
from app.config import settings
from app.models import JobStatus, LifecycleState, Product, StrategyBrief
from app.modules.setup import site as site_mod
from app.worker import enqueue, run_due_jobs


@pytest.fixture
def session(tmp_path):
    db = tmp_path / "test.db"
    engine = create_engine(f"sqlite:///{db}", connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _pragmas(conn, _rec):
        cur = conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.close()

    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """Isolate workspace + nginx roots so build/deploy hit tmp dirs, not the repo."""
    monkeypatch.setattr(settings, "workspace_root", str(tmp_path / "ws"))
    monkeypatch.setattr(settings, "nginx_sites_root", str(tmp_path / "nginx"))
    monkeypatch.setattr(settings, "public_api_base_url", "https://api.example.com")
    return tmp_path


def _make_product(session, *, budget=0, brand=True, domain="autoauthor.app", state=None):
    product = Product(
        name="Auto Author",
        slug="auto-author",
        description="AI book-writing tool",
        token_budget_cents_month=budget,
        marketing_domain=domain,
        brand_json=_stub_kit().model_dump_json() if brand else None,
        lifecycle_state=state or LifecycleState.SETUP_READY,
    )
    session.add(product)
    session.commit()
    session.refresh(product)
    brief = StrategyBrief(
        product_id=product.id,
        icp_json="{}",
        pain_points_json="[]",
        positioning="The fastest way to a finished manuscript.",
        channel_plan_json="[]",
        content_pillars_json="[]",
        cadence_json="{}",
    )
    session.add(brief)
    session.commit()
    return product


def _stub_kit():
    return BrandKit(
        name="Auto Author",
        tone="encouraging and pragmatic",
        voice_descriptors=[
            VoiceDescriptor(descriptor="confident", guidance="state benefits plainly, no hedging")
        ],
        visual_seeds=["warm paper tones", "serif headlines"],
    )


def _stub_content(**overrides):
    base = dict(
        headline="Finish your book",
        subhead="From outline to manuscript, fast.",
        value_props=["AI drafts chapters", "Keeps your voice", "Export anywhere"],
        cta_label="Start free",
        primary_color="#1d4ed8",
        accent_color="#f59e0b",
        font_family="Georgia, serif",
    )
    base.update(overrides)
    return SiteContent(**base)


# ---- schema --------------------------------------------------------------------------------


def test_site_content_rejects_non_hex_color():
    with pytest.raises(ValueError):
        _stub_content(primary_color="blue")


def test_site_content_rejects_css_injection_in_font():
    # font_family lands verbatim in a <style> block — a CSS-delimiter payload must be rejected.
    with pytest.raises(ValueError):
        _stub_content(font_family="serif} body{display:none} .x{")


# ---- render: funnel contract + brand tokens ------------------------------------------------


def test_render_wires_all_four_contract_components():
    html = site_mod.render_site("auto-author", _stub_content(), api_base_url="https://api.x.com")

    # AnalyticsSnippet (visit), EmailCapture (lead), StripeCheckout (checkout) hit the public funnel
    assert '"https://api.x.com"' in html  # api base injected as a JS string literal
    assert '"auto-author"' in html  # slug injected as a JS string literal
    assert "/visit" in html and "/lead" in html and "/checkout" in html
    assert 'id="email-capture"' in html  # EmailCapture form
    assert 'id="checkout"' in html  # StripeCheckout button
    # UTM capture → first-touch cookie + client_reference_id carried to checkout
    assert "first_touch_token" in html
    assert "client_reference_id" in html


def test_quoted_family_is_raw_css():
    family = "'Nunito Sans', system-ui, sans-serif"
    page = site_mod.render_site("sample", _stub_content(font_family=family), api_base_url="")
    assert f"font-family: {family};" in page
    with pytest.raises(ValueError):
        _stub_content(font_family="'unterminated")
    with pytest.raises(ValueError):
        _stub_content(font_family="123, sans-serif")


def test_low_contrast_generated_text_and_button_labels():
    from app.site_theme import readable

    assert readable("#FFFFFF", "#EEEEEE") == "#000000"
    assert readable("#111111", "#222222") == "#FFFFFF"
    assert readable("#FFF7EA", "#C2410C") == "#C2410C"


def test_render_injects_brand_tokens_and_copy():
    html = site_mod.render_site("auto-author", _stub_content(), api_base_url="https://api.x.com")
    assert "--primary: #1d4ed8" in html
    assert "--accent: #f59e0b" in html
    assert "Georgia, serif" in html
    assert "Finish your book" in html
    assert "AI drafts chapters" in html


def test_render_autoescapes_ai_copy():
    """AI/owner copy is a trust boundary — a script payload in a slot must not render live."""
    html = site_mod.render_site(
        "auto-author",
        _stub_content(headline="<script>alert(1)</script>Boost"),
        api_base_url="https://api.x.com",
    )
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_render_labels_email_input():
    """Email input has an associated visually hidden <label> for screen readers."""
    html = site_mod.render_site("auto-author", _stub_content(), api_base_url="https://api.x.com")
    assert '<label for="email-input" class="sr-only">Email address</label>' in html
    assert 'id="email-input"' in html
    assert ".sr-only" in html


def test_render_signup_shows_error_state_instead_of_unconditional_thanks():
    """Issue #150: a failed signup must not thank the visitor. The page carries an inline error
    element, gates the thank-you on `r.ok`, handles network failures, and disables the submit
    button while the request is in flight."""
    html = site_mod.render_site("auto-author", _stub_content(), api_base_url="https://api.x.com")

    assert 'id="email-error"' in html  # inline error element, hidden until a signup fails
    assert 'role="alert"' in html  # announced to screen readers when it appears
    # the thank-you only follows an OK response; HTTP errors (fetch resolves on those) are errors
    assert "r.ok" in html
    assert html.index("r.ok") < html.index("Thanks")
    assert ".catch(" in html  # network failure -> error state, not silence
    assert "submitButton.disabled = true" in html  # no double submit while in flight
    assert "submitButton.disabled = false" in html  # visitor can try again after an error


# Runs the rendered page's inline script in Node against a minimal DOM stub, so the signup
# handler's behaviour (not just its text) is checked. Scenarios drive the stubbed `fetch`.
_SIGNUP_HARNESS = r"""
const scenario = process.argv[process.argv.length - 1];
const script = require("fs").readFileSync(0, "utf8");
const realSetTimeout = setTimeout;
const make = (extra) => Object.assign({ listeners: {}, hidden: false, disabled: false,
  textContent: "", innerHTML: "",
  addEventListener(t, fn) { this.listeners[t] = fn; } }, extra);
const button = make({});
const form = make({ email: { value: "a@b.co" }, querySelector: () => button });
const error = make({ hidden: true });
const els = { "email-capture": form, "email-error": error, checkout: make({}) };
const leads = [];
const respond = {
  ok: () => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) }),
  422: () => Promise.resolve({ ok: false, status: 422 }),
  429: () => Promise.resolve({ ok: false, status: 429 }),
  500: () => Promise.resolve({ ok: false, status: 500 }),
  network: () => Promise.reject(new TypeError("Failed to fetch")),
};
global.document = { cookie: "", getElementById: (id) => els[id] };
global.window = {};
global.location = { search: "" };
global.fetch = (url, opts) => {
  if (!url.endsWith("/lead")) return respond.ok();
  leads.push(JSON.parse(opts.body).email);
  if (scenario !== "hang") return respond[scenario]();
  return new Promise((_, reject) =>
    opts.signal.addEventListener("abort", () => reject(new Error("aborted"))));
};
global.setTimeout = (fn, ms) => realSetTimeout(fn, ms === 10000 ? 0 : ms);
(0, eval)(script);
const submit = () => form.listeners.submit({ preventDefault() {} });
submit();
const inFlight = button.disabled;
submit(); // a second click while in flight must not send a second lead
realSetTimeout(() => {
  console.log(JSON.stringify({ inFlight, leads: leads.length, errorHidden: error.hidden,
    errorText: error.textContent, buttonDisabled: button.disabled, form: form.innerHTML,
    email: form.email.value }));
}, 50);
"""

_THANKS = "<p>Thanks — check your inbox.</p>"


def _run_signup(scenario):
    html = site_mod.render_site("auto-author", _stub_content(), api_base_url="https://api.x.com")
    script = re.search(r"<script>(.*?)</script>", html, re.S).group(1)
    out = subprocess.run(
        ["node", "-e", _SIGNUP_HARNESS, scenario],
        input=script,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return json.loads(out.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="requires node to run the page script")
def test_signup_success_thanks_visitor_and_locks_button_in_flight():
    r = _run_signup("ok")
    assert r["inFlight"] is True  # button disabled while the request is pending
    assert r["leads"] == 1  # the second submit while in flight was ignored
    assert r["form"] == _THANKS
    assert r["errorHidden"] is True


@pytest.mark.skipif(shutil.which("node") is None, reason="requires node to run the page script")
@pytest.mark.parametrize(
    ("scenario", "message"),
    [
        ("422", "Check your email address"),
        ("429", "try again in a moment"),
        ("500", "try again in a moment"),
        ("network", "check your connection"),
        ("hang", "check your connection"),  # stalled request is aborted by the timeout
    ],
)
def test_signup_failure_shows_error_not_thanks_and_allows_retry(scenario, message):
    r = _run_signup(scenario)
    assert r["inFlight"] is True
    assert r["leads"] == 1
    assert r["form"] != _THANKS  # never thank a visitor whose signup failed
    assert r["form"] == ""  # form not replaced
    assert r["email"] == "a@b.co"  # the typed email is kept for the retry
    assert r["errorHidden"] is False
    assert message in r["errorText"]
    assert r["buttonDisabled"] is False  # visitor can try again


# Same idea for the Subscribe button: click, click again while in flight, let it settle, and (on a
# redirect) come back from Stripe to a page restored from the back/forward cache.
_CHECKOUT_HARNESS = r"""
const scenario = process.argv[process.argv.length - 1];
const script = require("fs").readFileSync(0, "utf8");
const make = (extra) => Object.assign({ listeners: {}, hidden: false, disabled: false,
  textContent: "", addEventListener(t, fn) { this.listeners[t] = fn; } }, extra);
const button = make({ textContent: "Subscribe" });
const error = make({ hidden: true });
const els = { "email-capture": make({ querySelector: () => make({}) }),
  "email-error": make({}), checkout: button, "checkout-error": error };
const json = (status, body) => Promise.resolve({ ok: status < 400, status,
  json: () => Promise.resolve(body) });
const respond = {
  ok: () => json(200, { url: "https://checkout.stripe.com/c/1" }),
  http: () => json(500, { url: "https://example.com/error-page" }),
  no_url: () => json(200, {}),
  null_body: () => json(200, null),
  network: () => Promise.reject(new TypeError("Failed to fetch")),
};
let posts = 0;
global.document = { cookie: "", getElementById: (id) => els[id] };
global.window = {};
global.location = { search: "", href: "" };
global.fetch = (url) => {
  if (!url.endsWith("/checkout")) return json(201, {});
  posts += 1;
  return respond[scenario]();
};
(0, eval)(script);
const click = () => { if (!button.disabled) button.listeners.click(); }; // as a browser does
const state = () => ({ disabled: button.disabled, label: button.textContent,
  errorHidden: error.hidden, error: error.textContent, posts, href: location.href });
click();
click();
const inFlight = state();
setTimeout(() => {
  const settled = state();
  window.onpageshow({ persisted: true });
  const restored = state();
  click();
  console.log(JSON.stringify({ inFlight, settled, restored, retry: state() }));
}, 50);
"""


def _run_checkout(scenario):
    html = site_mod.render_site("auto-author", _stub_content(), api_base_url="https://api.x.com")
    script = re.search(r"<script>(.*?)</script>", html, re.S).group(1)
    out = subprocess.run(
        ["node", "-e", _CHECKOUT_HARNESS, scenario],
        input=script,
        capture_output=True,
        encoding="utf-8",
        timeout=30,
        check=True,
    )
    return json.loads(out.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="requires node to run the page script")
def test_checkout_locks_button_until_redirect():
    r = _run_checkout("ok")
    for state in (r["inFlight"], r["settled"]):  # stays locked while the browser navigates away
        assert state["disabled"] is True
        assert state["label"] == "Starting checkout…"
        assert state["errorHidden"] is True
        assert state["posts"] == 1  # the second click did not start a second session
    assert r["settled"]["href"] == "https://checkout.stripe.com/c/1"
    assert r["restored"]["disabled"] is False  # Back from Stripe: usable again
    assert r["restored"]["label"] == "Subscribe"


@pytest.mark.skipif(shutil.which("node") is None, reason="requires node to run the page script")
@pytest.mark.parametrize("scenario", ["http", "no_url", "null_body", "network"])
def test_checkout_failure_shows_error_and_allows_retry(scenario):
    r = _run_checkout(scenario)
    assert r["inFlight"]["disabled"] is True
    assert r["settled"]["posts"] == 1
    assert r["settled"]["href"] == ""  # not redirected
    assert r["settled"]["errorHidden"] is False
    assert "couldn't start checkout" in r["settled"]["error"]
    assert r["settled"]["disabled"] is False
    assert r["settled"]["label"] == "Subscribe"
    assert r["retry"]["posts"] == 2
    assert r["retry"]["errorHidden"] is True  # the old error clears while retrying


# ---- build (static export) + deploy (nginx) ------------------------------------------------


def test_build_writes_static_index_to_workspace(session, workspace):
    product = _make_product(session)
    site_dir = site_mod.build_site(product, _stub_content())
    index = site_dir / "index.html"
    assert index.is_file()
    assert "https://api.example.com" in index.read_text()  # uses configured public API base


def test_deploy_serves_the_built_site_and_emits_vhost(session, workspace):
    """S4.5.1/#78: the workspace tree is served in place, so `deploy_site` returns the built dir
    and roots the vhost there. The reachability contract itself lives in test_served_site.py."""
    product = _make_product(session)
    site_dir = site_mod.build_site(product, _stub_content())
    dest = site_mod.deploy_site(product, site_dir)

    assert dest == site_dir
    assert (dest / "index.html").is_file()
    vhost = (workspace / "nginx" / "autoauthor.app.conf").read_text()
    assert "server_name autoauthor.app;" in vhost
    assert f"root {site_dir};" in vhost  # root points at the built site tree


def test_deploy_is_idempotent(session, workspace):
    product = _make_product(session)
    site_dir = site_mod.build_site(product, _stub_content())
    site_mod.deploy_site(product, site_dir)
    dest = site_mod.deploy_site(product, site_dir)  # second run rewrites the vhost, no error
    assert (dest / "index.html").is_file()


def test_deploy_requires_marketing_domain(session, workspace):
    product = _make_product(session, domain=None)
    site_dir = site_mod.build_site(product, _stub_content())
    with pytest.raises(RuntimeError, match="no marketing_domain"):
        site_mod.deploy_site(product, site_dir)


@pytest.mark.parametrize(
    "evil", ["../../etc", "/etc/nginx", "a/b", "foo;rm -rf", "..", "localhost"]
)
def test_deploy_rejects_non_hostname_domain(session, workspace, evil):
    """A path-traversal / metacharacter domain must not reach the `.conf` filename or the vhost."""
    product = _make_product(session, domain=evil)
    site_dir = site_mod.build_site(product, _stub_content())
    with pytest.raises(RuntimeError, match="not a valid hostname"):
        site_mod.deploy_site(product, site_dir)
    # nothing escaped the configured root
    assert not (workspace / "nginx").exists() or not any((workspace / "nginx").iterdir())


# ---- handler: persistence-free, returns cost -----------------------------------------------


def test_queued_rebuild_does_not_replace_site_after_qa(session, workspace):
    product = _make_product(session, domain="example.com")
    job = enqueue(session, "setup_site", product_id=product.id)
    product.lifecycle_state = LifecycleState.QA
    session.commit()
    with pytest.raises(RuntimeError, match="setup"):
        site_mod.build_product_site(job, session, generate=lambda *_: (_stub_content(), 9))


def test_external_signup_deploy_unlocks_smoke(session, workspace):
    product = _make_product(session, domain="example.com")
    product.external_signup_url = "https://example.com/start"
    session.commit()
    job = enqueue(session, "setup_site", product_id=product.id)
    site_mod.build_product_site(job, session, generate=lambda *_: (_stub_content(), 9))
    session.commit()  # The worker commits the handler's changes before smoke testing.
    assert product.lifecycle_state == LifecycleState.SETUP_DONE
    with _client(session) as client:
        assert client.post(f"/api/private/qa/{product.id}/smoke-test").json()["passed"]


def test_build_product_site_renders_deploys_and_returns_cost(session, workspace):
    product = _make_product(session)
    job = enqueue(session, "setup_site", product_id=product.id)

    cost = site_mod.build_product_site(
        job, session, generate=lambda p, k, pos, r: (_stub_content(), 9)
    )

    assert cost == 9
    assert product.lifecycle_state == LifecycleState.SETUP_READY
    # S4.5.1/#78: served in place from the workspace, so the deployed page IS the built page.
    deployed = workspace / "ws" / "auto-author" / "site" / "index.html"
    assert deployed.is_file()
    assert "Finish your book" in deployed.read_text()
    assert (workspace / "nginx" / "autoauthor.app.conf").is_file()


def test_build_product_site_passes_positioning_to_generate(session, workspace):
    product = _make_product(session)
    job = enqueue(session, "setup_site", product_id=product.id)
    captured = {}

    def _capture(p, kit, positioning, remaining):
        captured["positioning"] = positioning
        captured["kit_name"] = kit.name
        return _stub_content(), 1

    site_mod.build_product_site(job, session, generate=_capture)
    assert captured["positioning"] == "The fastest way to a finished manuscript."
    assert captured["kit_name"] == "Auto Author"  # brand_json parsed back to a BrandKit


def test_no_brand_kit_raises(session, workspace):
    product = _make_product(session, brand=False)
    job = enqueue(session, "setup_site", product_id=product.id)
    with pytest.raises(RuntimeError, match="no brand kit"):
        site_mod.build_product_site(
            job, session, generate=lambda p, k, pos, r: (_stub_content(), 1)
        )


# ---- budget gate ---------------------------------------------------------------------------


def test_budget_exceeded_raises_before_generate(session, workspace):
    product = _make_product(session, budget=100)
    spent = enqueue(session, "setup_site", product_id=product.id)
    spent.token_cost_cents = 100
    session.add(spent)
    session.commit()
    job = enqueue(session, "setup_site", product_id=product.id)

    def _boom(*_a):
        raise AssertionError("generate called despite over-budget")

    with pytest.raises(RuntimeError, match="over monthly token budget"):
        site_mod.build_product_site(job, session, generate=_boom)


def test_zero_budget_is_unlimited(session, workspace):
    product = _make_product(session, budget=0)
    job = enqueue(session, "setup_site", product_id=product.id)
    captured = {}

    def _capture(p, k, pos, r):
        captured["remaining"] = r
        return _stub_content(), 1

    site_mod.build_product_site(job, session, generate=_capture)
    assert captured["remaining"] is None


def test_remaining_budget_is_capped_to_unspent(session, workspace):
    product = _make_product(session, budget=100)
    spent = enqueue(session, "setup_site", product_id=product.id)
    spent.token_cost_cents = 40
    session.add(spent)
    session.commit()
    job = enqueue(session, "setup_site", product_id=product.id)
    captured = {}

    def _capture(p, k, pos, r):
        captured["remaining"] = r
        return _stub_content(), 1

    site_mod.build_product_site(job, session, generate=_capture)
    assert captured["remaining"] == 60  # 100 cap − 40 already spent this month


def test_real_generate_reserves_budget_for_synthesis(session, workspace, monkeypatch):
    product = _make_product(session, budget=0)
    monkeypatch.setattr(site_mod, "build_client", lambda: object())

    def _no_call(*a, **k):
        raise AssertionError("generate_site_content must not run when it can't be afforded")

    monkeypatch.setattr(site_mod, "generate_site_content", _no_call)

    with pytest.raises(RuntimeError, match="reserve for site content"):
        site_mod._real_generate(product, _stub_kit(), "positioning", 2)


# ---- worker path ---------------------------------------------------------------------------


def test_seed_copy_without_brand(session, workspace, monkeypatch):
    product = _make_product(session, brand=False)
    monkeypatch.setattr(site_mod, "_GENERATE", lambda *args: pytest.fail("unexpected generation"))
    with _client(session) as client:
        payload = {
            "landing_copy": {
                "headline": "Write your first chapter",
                "subhead": "Give your ideas a home.",
                "value_props": ["Organize notes", "Outline a draft"],
                "meta_description": "Turn notes into chapters.",
            },
            "pricing_url": "https://example.com/pricing",
            "terms_url": "https://example.com/terms",
            "privacy_url": "https://example.com/privacy",
            "button_color": "#C2410C",
            "cta_note": "No card needed",
        }
        path = f"/api/private/products/{product.id}"
        assert client.patch(path, json=payload).status_code == 200
        assert client.post(f"/api/private/setup/{product.id}/site").status_code == 202
        run_due_jobs(session)
        root = workspace / "ws" / product.slug / "site"
        html = (root / "index.html").read_text()
        assert "Write your first chapter" in html and ">Sign up</button>" in html


def test_worker_saves_copy_and_rebuilds_for_free(session, workspace, monkeypatch):
    product = _make_product(session, domain="example.com", budget=55)
    calls = []

    def generate(*args):
        calls.append(1)
        return _stub_content(headline=f"Edition {len(calls)}", meta_description="Try it"), 55

    monkeypatch.setattr(site_mod, "_GENERATE", generate)
    first = enqueue(session, "setup_site", product_id=product.id)
    run_due_jobs(session)
    root = workspace / "ws" / product.slug / "site"
    html = (root / "index.html").read_text()
    css = (root / "site.css").read_text()
    assert first.token_cost_cents == 55
    second = enqueue(session, "setup_site", product_id=product.id)
    run_due_jobs(session)
    assert second.status == JobStatus.DONE and second.token_cost_cents == 0
    assert len(calls) == 1 and "Edition 1" in html
    assert (root / "index.html").read_text() == html
    assert (root / "site.css").read_text() == css
    with _client(session) as client:
        path = f"/api/private/products/{product.id}"
        copy = client.get(path).json()["landing_copy"]
        assert copy["headline"] == "Edition 1" and copy["meta_description"] == "Try it"
        copy.update(headline="A <script> & B", meta_description='A "quote"')
        patch = {
            "landing_copy": copy,
            "pricing_url": "https://example.com/pricing",
            "cta_note": "No card needed",
            "button_color": "#C2410C",
        }
        assert client.patch(path, json=patch).status_code == 200
        monkeypatch.setattr(settings, "company_postal_address", "Sample Company")
        rebuild = f"/api/private/setup/{product.id}/site"
        assert client.post(rebuild).status_code == 202
        run_due_jobs(session)
        updated = (root / "index.html").read_text()
        assert "<address>Sample Company</address>" in updated
        assert "A &lt;script&gt; &amp; B" in updated and len(calls) == 1
        assert 'name="description" content="A &#34;quote&#34;"' in updated
        assert 'href="https://example.com/pricing"' in updated and "No card needed" in updated
        assert "#C2410C" in (root / "site.css").read_text()
        assert client.patch(path, json={"token_budget_cents_month": 110}).status_code == 200
        assert client.post(rebuild + "?regenerate=true").status_code == 202
        run_due_jobs(session)
        assert len(calls) == 2
        assert client.get(path).json()["landing_copy"]["headline"] == "Edition 2"


def test_worker_runs_handler_and_records_cost(session, workspace, monkeypatch):
    product = _make_product(session)
    monkeypatch.setattr(site_mod, "_GENERATE", lambda p, k, pos, r: (_stub_content(), 55))
    job = enqueue(session, "setup_site", product_id=product.id)

    assert "setup_site" in worker._HANDLERS  # registered at import
    run_due_jobs(session)

    session.refresh(job)
    assert job.status == JobStatus.DONE
    assert job.token_cost_cents == 55


# ---- API route -----------------------------------------------------------------------------


def _client(session):
    from fastapi.testclient import TestClient

    from app.db import get_session
    from app.main import create_app

    app = create_app()
    app.dependency_overrides[get_session] = lambda: session
    return TestClient(app)


def test_route_enqueues_site_job(session):
    product = _make_product(session)
    with _client(session) as client:
        resp = client.post(f"/api/private/setup/{product.id}/site")
    assert resp.status_code == 202
    assert resp.json()["status"] == JobStatus.QUEUED


def test_route_404_for_missing_product(session):
    with _client(session) as client:
        resp = client.post("/api/private/setup/999/site")
    assert resp.status_code == 404


def test_route_409_when_not_setup_ready(session):
    product = _make_product(session, state=LifecycleState.STRATEGY)
    with _client(session) as client:
        resp = client.post(f"/api/private/setup/{product.id}/site")
    assert resp.status_code == 409


def test_route_400_when_no_brand_kit(session):
    product = _make_product(session, brand=False)
    with _client(session) as client:
        resp = client.post(f"/api/private/setup/{product.id}/site")
    assert resp.status_code == 400


# ---- real-API integration (key-gated) ------------------------------------------------------


@pytest.mark.skipif(
    settings.anthropic_api_key is None,
    reason="requires SME_ANTHROPIC_API_KEY (real API call); set it in the env or backend/.env",
)
def test_integration_real_site_content(session, workspace):
    product = _make_product(session)
    job = enqueue(session, "setup_site", product_id=product.id)

    cost = site_mod.build_product_site(job, session, generate=site_mod._real_generate)

    assert cost > 0  # real token spend recorded
    deployed = workspace / "nginx" / "autoauthor.app" / "index.html"
    html = deployed.read_text()
    assert "/visit" in html and "/lead" in html  # contract plumbing present on the real site
