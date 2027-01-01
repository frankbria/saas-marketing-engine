"""Landing-site build handler (TECH_SPEC §6.1 / story S2.1).

The engine builds each site from one maintained `site-template/`, injecting AI-written copy slots +
brand tokens (from `product.brand_json`); layout/plumbing stay constant. Mirrors the S1.2 brand
handler: budget pre-check → one structured Opus call for the site content → render → static export
to the product workspace → deploy under `product.marketing_domain`. The handler returns its token
cost; the worker adds it to `job_run.token_cost_cents` and commits atomically.

Render/build/deploy are pure filesystem + templating (no network) so the wiring is testable without
spending tokens; only the AI copy call is injected (`generate`), exactly like brand.py.

ponytail: "deploy" emits an nginx vhost rooted at the product's workspace site tree — the tree is
served in place, not copied (S4.5.1/#78: a copy went stale as soon as the crank published into the
workspace). `nginx -s reload`, TLS/cert issuance, and serving from a host other than the engine's
are operational steps the live smoke test (S2.7) and end-to-end DoD (S6.4) exercise.
"""

from __future__ import annotations

import re
import shlex
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from sqlmodel import Session, select

from app.ai.client import (
    SITE_MAX_TOKENS,
    SITE_MODEL,
    BrandKit,
    LandingCopy,
    SiteContent,
    build_client,
    generate_site_content,
)
from app.ai.pricing import cost_cents
from app.config import settings
from app.models import LifecycleState, Product, StrategyBrief
from app.modules.strategy.brief import month_to_date_cost_cents
from app.site_pages import (
    edit_site,
    install_assets,
    install_theme,
    refresh_index,
    stylesheet,
    templates,
)
from app.site_theme import DEFAULT_THEME, SiteTheme, readable
from app.worker import handler

# marketing_domain becomes a filesystem path component AND an nginx `server_name` — both dangerous
# if it isn't a real hostname. The product API takes it as a free-form string, so reject anything
# that isn't a plain DNS hostname (no path separators, `..`, control chars, or nginx metacharacters)
# at the point of use, closing path-traversal (rmtree/copytree) and config-injection.
_HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)

# generate(product, brand_kit, positioning, remaining_cents) -> (content, cost_cents)
# remaining_cents is the month's unspent budget (None = unlimited); generate must refuse before the
# Opus call if it can't reserve the call's worst-case cost.
GenerateFn = Callable[[Product, BrandKit, str, "int | None"], "tuple[SiteContent, int]"]


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _generated_theme(content: SiteContent) -> SiteTheme:
    return SiteTheme(
        background_color=content.background_color,
        text_color=readable(content.background_color, content.text_color),
        primary_color=content.primary_color,
        accent_color=content.accent_color,
        font_family=content.font_family,
    )


def render_site(
    slug: str,
    content: SiteContent,
    *,
    api_base_url: str,
    external_signup_url: str | None = None,
    product_name: str = "",
    inline_css: bool = True,
    product: Product | None = None,
    assets: tuple[str, ...] = (),
) -> str:
    """Render the landing page HTML for one product. Pure: template + injected content only."""
    return templates.get_template("index.html.j2").render(
        css=stylesheet(_generated_theme(content)) if inline_css else None,
        product_name=product_name,
        product=product,
        assets=assets,
        slug=slug,
        content=content,
        api_base_url=api_base_url,
        external_signup_url=external_signup_url,
    )


def build_site(product: Product, content: SiteContent) -> Path:
    """Static export: render + write `index.html` into the workspace. Returns the site dir.

    Written atomically (temp + `os.replace`) like the blog/podcast adapters: since S4.5.1/#78 this
    tree is nginx's document root, so a rebuild of a live site must never expose a half-written
    page. Same reason those adapters have always done it.
    """
    theme = (
        SiteTheme.model_validate(product.site_theme)
        if product.site_theme
        else _generated_theme(content)
    )
    with edit_site(product) as site_dir:
        assets = install_assets(site_dir)
        html = render_site(
            product.slug,
            content,
            api_base_url=settings.public_api_base_url,
            external_signup_url=product.external_signup_url,
            product_name=product.name,
            inline_css=False,
            product=product,
            assets=assets,
        )
        install_theme(site_dir, theme, product.button_color)
        refresh_index(site_dir, product, html)
    return site_dir


def deploy_site(product: Product, site_dir: Path) -> Path:
    """Point nginx at the product's workspace site tree + emit a vhost. Returns the served root.

    The workspace tree **is** the served root — it is deliberately not copied. The crank's
    owned-infra adapters write published artifacts straight into this tree (blog posts, S4.5;
    podcast episodes + `feed.xml`, S5.2), so a copy taken at setup time went stale the moment the
    first post published and every `external_url` 404'd (issue #78). One source of truth removes
    that whole failure class: publish and retract are reachable/unreachable by construction, with
    no sync step to drift, fail, or briefly `rmtree` a live site.

    `build_site` and both adapters write atomically (temp file + `os.replace`), so nginx never
    observes a partially-written file despite serving a tree the engine mutates.
    """
    domain = product.marketing_domain
    if not domain:
        raise RuntimeError(f"product {product.id} has no marketing_domain; cannot deploy site")
    if not _HOSTNAME_RE.match(domain):
        # Still load-bearing: `domain` is interpolated into the vhost `server_name` and used as the
        # `.conf` filename, so a traversal/metacharacter value would escape the root or inject
        # config — even though it is no longer a served-directory name.
        raise RuntimeError(
            f"product {product.id} marketing_domain {domain!r} is not a valid hostname; refusing "
            "to use it as a filesystem path / nginx server_name"
        )
    # nginx resolves a relative `root` against its own prefix (/etc/nginx), NOT this process's cwd —
    # and `workspace_root` defaults to a relative "./workspace". Emitting that verbatim would point
    # the vhost at /etc/nginx/workspace/... and 404 every published URL: exactly the failure class
    # #78 exists to close, just relocated. Resolve to an absolute path before interpolating.
    site_dir = site_dir.resolve()
    # `site_dir` embeds `product.slug`, which is slugified at creation but not re-checked here.
    # Containment is the point-of-use guard (same philosophy as `_HOSTNAME_RE` above): a slug
    # carrying `..` or nginx metacharacters must not be able to aim the document root elsewhere.
    workspace_root = Path(settings.workspace_root).resolve()
    if not site_dir.is_relative_to(workspace_root):
        raise RuntimeError(
            f"product {product.id} site dir {site_dir} escapes the workspace root "
            f"{workspace_root}; refusing to use it as an nginx document root"
        )
    root = Path(settings.nginx_sites_root)
    root.mkdir(parents=True, exist_ok=True)
    snippets = Path(settings.nginx_snippets_root)
    # ponytail: HTTP-only vhost; TLS termination + `nginx -s reload` are operational (S2.7/S6.4).
    #
    # `$uri.html` maps the extensionless post URLs BlogAdapter returns (`/blog/<slug>`) onto the
    # `<slug>.html` it writes. Published content hard-404s instead of falling back to `/index.html`:
    # a retracted post whose URL still returned the landing page under a 200 would stay indexed and
    # make a retract undetectable by status code. Only the marketing site's own routes fall back.
    #
    # This document root is mutated by the engine at runtime, so it is locked down accordingly:
    # `disable_symlinks` stops any future stray link under `site/` from publishing what it points
    # at, and the dotfile/`.tmp` deny hides the in-flight atomic-write sidecars.
    vhost = (
        f"server {{\n"
        f"    listen 80;\n"
        f"    server_name {domain};\n"
        f"    root {site_dir};\n"
        f"    index index.html;\n"
        f"    disable_symlinks on;\n"
        # TLS lives in a *wildcard* include, not in this file (S0.5/#80). This file is regenerated
        # on every setup_site run, so certbot's `--nginx` plugin edits would be silently erased,
        # leaving a valid certificate nobody serves. A wildcard include is legal when it matches
        # nothing, so the same generated vhost works before and after a cert exists — and
        # enable-tls.sh owns the directory it points at.
        f"    include {snippets}/sme-tls/{domain}/*.conf;\n"
        # ACME before the dotfile deny. `^~` (inside the snippet) makes nginx resolve this prefix
        # location ahead of any regex location, which is what stops the `location ~ /\.` deny
        # below from swallowing /.well-known/acme-challenge/ and silently failing every
        # certificate issuance (#78's dotfile deny; predicted in #80's comment).
        f"    include {snippets}/sme-acme.conf;\n"
        # The public API allowlist: only /api/funnel/* and /api/stripe/webhook are proxied, and
        # everything else under /api/ 404s. v1 has no auth on /api/private/*, so this include is
        # the only thing keeping the operator API off the internet.
        f"    include {snippets}/sme-public-api.conf;\n"
        f"    location ~ /\\. {{ deny all; }}\n"
        f"    location ~ \\.tmp$ {{ deny all; }}\n"
        f"    location = /blog/ {{ try_files /blog/index.html =404; }}\n"
        f"    location /blog/ {{ try_files $uri $uri.html =404; }}\n"
        f"    location /podcast/ {{ try_files $uri =404; }}\n"
        f"    location / {{ try_files $uri $uri.html $uri/ /index.html; }}\n"
        f"}}\n"
    )
    (root / f"{domain}.conf").write_text(vhost, encoding="utf-8")
    _reload_nginx()
    return site_dir


def _reload_nginx() -> None:
    """Make nginx re-read the vhost just written (S0.5/#80).

    Before this, `deploy_site` wrote the config and left the reload as an "operational" step — so
    a freshly deployed site was live in the filesystem and invisible on the wire until a human
    remembered. Empty command (dev/CI default) is a no-op; production points it at the
    tested-first helper.

    A failed reload raises. It is tempting to log-and-continue, since the vhost *is* written — but
    that reports a deployed site nobody can reach, which is the same class of silent failure as
    #78. The file is deliberately left on disk so the operator can fix the cause and reload by
    hand instead of re-running a job that spends tokens.
    """
    command = settings.nginx_reload_command.strip()
    if not command:
        return
    result = subprocess.run(shlex.split(command), capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(
            f"nginx reload failed ({result.returncode}): "
            f"{(result.stderr or result.stdout or '').strip()[:500]}"
        )


def _real_generate(
    product: Product, brand_kit: BrandKit, positioning: str, remaining_cents: int | None
) -> tuple[SiteContent, int]:
    client = build_client()

    # Reserve a conservative upper bound before the Opus call so a small remaining budget can't be
    # blown past it (mirrors brand.py). ~3 chars/token under-estimates → higher reserve → err toward
    # refusing.
    if remaining_cents is not None:
        PROMPT_OVERHEAD_CHARS = 700  # fixed system + user template text around the inputs
        input_chars = (
            len(product.name)
            + len(product.description or "")
            + len(positioning)
            + len(product.brand_json or "")
            + PROMPT_OVERHEAD_CHARS
        )
        reserve = cost_cents(SITE_MODEL, input_chars // 3, SITE_MAX_TOKENS)
        if reserve > remaining_cents:
            raise RuntimeError(
                f"insufficient budget to reserve for site content for product {product.id} "
                f"(need ~{reserve}, have {remaining_cents} cents)"
            )

    return generate_site_content(client, product.name, product.description, brand_kit, positioning)


def build_product_site(job, session: Session, *, generate: GenerateFn = _real_generate) -> int:
    """Generate + render + deploy the landing site for `job.product_id`. Returns cost in cents."""
    if job.product_id is None:
        raise LookupError("setup_site job has no product_id")
    product = session.get(Product, job.product_id)
    if product is None:
        raise LookupError(f"product {job.product_id} not found")

    setup_states = (LifecycleState.SETUP_READY, LifecycleState.SETUP_DONE)
    if product.lifecycle_state not in setup_states:
        raise RuntimeError("site build requires an approved product still in setup")

    previous = product.landing_copy
    if previous is None or job.kind == "regenerate_site":
        content, cost = _generate_content(product, session, generate)
        session.refresh(product)
        if product.lifecycle_state not in setup_states:
            return cost
        # An operator edit made during generation wins over the model response.
        if product.landing_copy != previous:
            return cost
        product.landing_copy = content.model_dump(include=set(LandingCopy.model_fields))
        product.generated_site_theme = _generated_theme(content).model_dump()
    else:
        theme = product.generated_site_theme or DEFAULT_THEME
        content = SiteContent.model_validate({**theme, **previous})
        cost = 0
    product.updated_at = _utcnow()
    site_dir = build_site(product, content)
    product.smoke_test_json = None
    if product.marketing_domain:
        deploy_site(product, site_dir)
        if product.external_signup_url and product.lifecycle_state == LifecycleState.SETUP_READY:
            product.lifecycle_state = LifecycleState.SETUP_DONE
    return cost


def _generate_content(
    product: Product, session: Session, generate: GenerateFn
) -> tuple[SiteContent, int]:
    # The brand kit is the site's grounding (S2.1 depends on S1.2). Without it there's nothing to be
    # on-brand for — surface rather than rendering a blank site.
    if not product.brand_json:
        raise RuntimeError(f"product {product.id} has no brand kit; run the brand kit first")
    brand_kit = BrandKit.model_validate_json(product.brand_json)

    # Positioning sharpens the headline; the brief is guaranteed to exist (brand kit needs it) but
    # stay defensive about a missing/blank value.
    brief = session.exec(
        select(StrategyBrief).where(StrategyBrief.product_id == product.id)
    ).first()
    positioning = brief.positioning if brief else ""

    # Budget gate: 0 means unset/unlimited (onboarding default). Pre-check blocks an already-over
    # run; `remaining` lets generate refuse before the costly Opus call.
    budget = product.token_budget_cents_month
    remaining: int | None = None
    if budget > 0:
        spent = month_to_date_cost_cents(session, product.id, _utcnow())
        if spent >= budget:
            raise RuntimeError(
                f"product {product.id} over monthly token budget ({spent} >= {budget} cents)"
            )
        remaining = budget - spent

    return generate(product, brand_kit, positioning, remaining)


# Indirection so tests can drive the full enqueue → run_due_jobs path with a stub generator
# (no network), while production uses the real LLM implementation.
_GENERATE: GenerateFn = _real_generate


@handler("regenerate_site")
@handler("setup_site")
def _setup_site_handler(job, session: Session) -> int:
    return build_product_site(job, session, generate=_GENERATE)
