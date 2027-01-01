"""Static assets and navigation shared by the site builder and blog publisher."""

import fcntl
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from html import unescape
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from app.config import settings
from app.models import Product
from app.site_theme import SiteTheme, readable
from app.workspace import workspace_path

TEMPLATES = Path(__file__).resolve().parents[2] / "site-template"
templates = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=True)
BLOG_MARKER = "<!-- published-articles -->"
BLOG_LINK = '<a class="articles" href="/blog/">Read articles →</a>'
POST_SLUG = re.compile(r"[a-z0-9-]+-[0-9]+")


@contextmanager
def edit_site(product: Product) -> Iterator[Path]:
    """Serialize landing and index updates across workers, outside the public tree."""
    root = workspace_path(product.slug) / "site"
    root.mkdir(parents=True, exist_ok=True)
    with (root.parent / ".site.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield root


def write_file(path: Path, data: str | bytes) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_bytes(data.encode() if isinstance(data, str) else data)
    os.replace(tmp, path)


def stylesheet(theme: SiteTheme) -> str:
    return templates.get_template("site.css.j2").render(theme=theme, readable=readable)


def install_theme(root: Path, theme: SiteTheme) -> None:
    if "nunito sans" in theme.font_family.lower():
        for name in ("nunito-sans.woff2", "OFL.txt"):
            write_file(root / name, (TEMPLATES / name).read_bytes())
    write_file(root / "site.css", stylesheet(theme))


def refresh_index(root: Path, product: Product, landing_html: str | None = None) -> None:
    """Use the served files as the source of truth, including posts from older releases."""
    blog = root / "blog"
    blog.mkdir(exist_ok=True)
    posts = []
    for path in blog.glob("*.html"):
        if not POST_SLUG.fullmatch(path.stem):
            continue
        title = re.search(r"<title>(.*?)</title>", path.read_text(encoding="utf-8"), re.S)
        posts.append((path.stem, unescape(title[1]) if title and title[1] else path.stem))
    posts.sort(key=lambda post: int(post[0].rsplit("-", 1)[1]), reverse=True)
    page = templates.get_template("articles.html.j2").render(
        product=product,
        posts=posts,
        api_base_url=settings.public_api_base_url.rstrip("/"),
        attribution={"utm_source": "blog", "utm_medium": "blog_index"},
    )
    write_file(blog / "index.html", page)
    landing = root / "index.html"
    if landing_html is not None:
        write_file(landing, landing_html.replace(BLOG_MARKER, BLOG_LINK) if posts else landing_html)
    elif landing.exists():
        html = landing.read_text(encoding="utf-8")
        updated = (
            html.replace(BLOG_MARKER, BLOG_LINK) if posts else html.replace(BLOG_LINK, BLOG_MARKER)
        )
        if updated != html:
            write_file(landing, updated)
