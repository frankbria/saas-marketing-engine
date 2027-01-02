"""Static assets and navigation shared by the site builder and blog publisher."""

import fcntl
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from html import unescape
from pathlib import Path

from jinja2 import Environment, FileSystemLoader
from pydantic import TypeAdapter

from app.config import settings
from app.models import Product
from app.site_theme import Color, SiteTheme, readable
from app.workspace import workspace_path

TEMPLATES = Path(__file__).resolve().parents[2] / "site-template"
templates = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=True)
templates.globals["postal_address"] = lambda: settings.company_postal_address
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


ASSETS = ("logo.png", "favicon.png")


def installed_assets(root: Path) -> tuple[str, ...]:
    return tuple(name for name in ASSETS if (root / name).is_file())


def install_assets(root: Path) -> tuple[str, ...]:
    """Copy only operator-staged local PNGs. There is no public upload surface."""
    brand = root.parent / "brand"
    images = {}
    for name in ASSETS:
        path = brand / name
        if brand.is_symlink() or path.is_symlink():
            raise ValueError("Brand files must be local")
        if path.is_file():
            with path.open("rb") as image:
                data = image.read(1048577)
            if len(data) > 1048576 or not data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"):
                raise ValueError(f"Expected a PNG up to 1 MiB for {name}")
            images[name] = data
    for name in ASSETS:
        if name in images:
            write_file(root / name, images[name])
        else:
            (root / name).unlink(missing_ok=True)
    return tuple(images)


def stylesheet(theme: SiteTheme, button_color: str | None = None) -> str:
    return templates.get_template("site.css.j2").render(
        theme=theme,
        readable=readable,
        button_color=TypeAdapter(Color | None).validate_python(button_color),
    )


def install_theme(root: Path, theme: SiteTheme, button_color: str | None = None) -> None:
    if "nunito sans" in theme.font_family.lower():
        for name in ("nunito-sans.woff2", "OFL.txt"):
            write_file(root / name, (TEMPLATES / name).read_bytes())
    write_file(root / "site.css", stylesheet(theme, button_color))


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
        assets=installed_assets(root),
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
