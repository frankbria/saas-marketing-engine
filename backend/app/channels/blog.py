"""Owned-blog publish adapter (TECH_SPEC §7, story S4.5).

The owned site carries zero ToS risk, so this is a direct file write into the product's workspace
site tree (`site/blog/<post-slug>.html`) — the same tree S2.1 renders and deploys under the
product's `marketing_domain`. Serving/redeploy of the new file is operational (like site.py's deploy
note). Pure filesystem, no network: idempotent by construction (writing the same path overwrites),
so the file's existence *is* the remote check.
"""

from __future__ import annotations

import json
import re
from base64 import b64encode
from pathlib import Path

from markdown_it import MarkdownIt
from markupsafe import Markup

from app.channels.base import PublishResult
from app.config import settings
from app.models import Channel, ContentItem, Product
from app.models.channel import ChannelType
from app.modules.metrics.utm import utm_params
from app.site_pages import (
    POST_SLUG,
    edit_site,
    install_theme,
    installed_assets,
    refresh_index,
    stylesheet,
    templates,
    write_file,
)
from app.site_theme import DEFAULT_THEME, SiteTheme


class _ArticleMarkdown(MarkdownIt):
    def validateLink(self, url: str) -> bool:
        # Only web links, site paths and same-page anchors. No data URLs or custom schemes.
        return url.lower().startswith(("https://", "http://", "#")) or (
            url.startswith("/") and not url.startswith("//")
        )


_markdown = _ArticleMarkdown("commonmark", {"html": False}).disable("image")

# The post slug becomes a filename — sanitize hard. It can originate from LLM `meta_json.slug`, so
# strip it to a safe slug (lowercase alnum + dashes) to close path traversal; empty ⇒ item-id.
_SLUG_STRIP = re.compile(r"[^a-z0-9]+")


def _post_slug(item: ContentItem) -> str:
    # The LLM-provided slug is only a human-readable prefix — always suffix the item id so two items
    # that happen to share a slug get distinct files/URLs (no cross-item overwrite), while
    # re-publishing the *same* item stays on the same path (idempotent on item id).
    raw = ""
    if item.meta_json:
        raw = (json.loads(item.meta_json) or {}).get("slug") or ""
    base = _SLUG_STRIP.sub("-", raw.lower()).strip("-") or "post"
    return f"{base}-{item.id}"


def _external_url(product: Product, post_slug: str) -> str:
    base = (
        f"https://{product.marketing_domain}"
        if product.marketing_domain
        else settings.public_api_base_url.rstrip("/")
    )
    return f"{base}/blog/{post_slug}"


def render_article(
    item: ContentItem, product: Product, channel: Channel, root: Path, *, preview: bool = False
) -> str:
    title = item.title or "Untitled"
    meta = json.loads(item.meta_json or "{}") or {}
    tokens = _markdown.parse(item.body)
    # Compare the visible heading, ignoring emphasis and links. Leave later headings alone.
    if tokens and tokens[0].type == "heading_open" and tokens[0].tag == "h1":
        heading = "".join(child.content for child in tokens[1].children or [])
        if heading.split() == title.split():
            del tokens[:3]  # heading_open, inline, heading_close
    # The page supplies its own h1. Keep the Markdown body subordinate to it.
    for token in tokens:
        if token.tag == "h1":
            token.tag = "h2"
    css = None
    logo = None
    if preview:
        theme = product.site_theme or product.generated_site_theme or DEFAULT_THEME
        css = stylesheet(SiteTheme.model_validate(theme), product.button_color)
        if "logo.png" in installed_assets(root) and not (root / "logo.png").is_symlink():
            logo = "data:image/png;base64," + b64encode((root / "logo.png").read_bytes()).decode()
    return templates.get_template("articles.html.j2").render(
        product=product,
        assets=installed_assets(root),
        preview=preview,
        css=css,
        logo=logo,
        api_base_url=settings.public_api_base_url.rstrip("/"),
        attribution=(utm_params(product, channel, item) if product.external_signup_url else {}),
        title=title,
        description=meta.get("meta_description") or title,
        body=Markup(_markdown.renderer.render(tokens, _markdown.options, {})),
    )


class BlogAdapter:
    type = ChannelType.BLOG
    credential_key = None  # owned site: no external credential
    # Owned infra has no platform counter to poll and cannot be shadowbanned — nobody else decides
    # whether these pages are shown. Excluded from the zero-reach alert by this flag (S6.2.1);
    # measuring owned traffic is an nginx-log/analytics problem, deliberately out of scope.
    has_platform_reach = False

    def fetch_reach(
        self, item: ContentItem, product: Product, channel: Channel, creds: str | None
    ) -> int | None:
        return None

    def publish(
        self, item: ContentItem, product: Product, channel: Channel, creds: str | None
    ) -> PublishResult:
        post_slug = _post_slug(item)
        with edit_site(product) as root:
            page = render_article(item, product, channel, root)
            if not (root / "site.css").exists():
                # First publication can predate the landing build on an older site.
                theme = product.site_theme or product.generated_site_theme or DEFAULT_THEME
                install_theme(root, SiteTheme.model_validate(theme), product.button_color)
            blog_dir = root / "blog"
            blog_dir.mkdir(exist_ok=True)
            write_file(blog_dir / f"{post_slug}.html", page)
            refresh_index(root, product)
        return PublishResult(external_url=_external_url(product, post_slug))

    def delete(
        self, external_url: str, product: Product, channel: Channel, creds: str | None
    ) -> None:
        # Derive the file from the URL's last path segment; no-op if already gone (retract, S4.7).
        post_slug = external_url.rstrip("/").rsplit("/", 1)[-1]
        if not POST_SLUG.fullmatch(post_slug):
            raise ValueError("invalid article slug")
        with edit_site(product) as root:
            (root / "blog" / f"{post_slug}.html").unlink(missing_ok=True)
            refresh_index(root, product)
