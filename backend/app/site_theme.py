"""Validated CSS tokens shared by the private product API and site renderer."""

from typing import Annotated

from pydantic import BaseModel, Field, model_validator

DEFAULT_THEME = {
    "background_color": "#FFFFFF",
    "text_color": "#111111",
    "primary_color": "#1F3B3A",
    "accent_color": "#C2410C",
    "font_family": "system-ui, sans-serif",
}

Color = Annotated[str, Field(pattern=r"^#[0-9A-Fa-f]{6}$")]
# Restrict each family to simple names, optionally enclosed in matching quotes.
_WORD = r"-?[A-Za-z_][A-Za-z0-9_-]*"
_FAMILY = rf"""(?:{_WORD}(?: +{_WORD})*|'[\w .-]+'|"[\w .-]+")"""
FontStack = Annotated[str, Field(pattern=rf"^{_FAMILY}(?: *, *{_FAMILY})*$", max_length=200)]


def _luminance(color: str) -> float:
    def linear(i: int) -> float:
        c = int(color[i : i + 2], 16) / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * linear(1) + 0.7152 * linear(3) + 0.0722 * linear(5)


def readable(background: str, preferred: str) -> str:
    """Keep the chosen foreground if AA for normal text, else use black or white."""
    bg = _luminance(background) + 0.05
    fg = _luminance(preferred) + 0.05
    if max(bg, fg) / min(bg, fg) >= 4.5:
        return preferred
    return "#000000" if bg / 0.05 >= 4.5 else "#FFFFFF"


class SiteTheme(BaseModel):
    background_color: Color
    text_color: Color
    primary_color: Color
    accent_color: Color
    font_family: FontStack

    @model_validator(mode="after")
    def check_contrast(self):
        if readable(self.background_color, self.text_color) != self.text_color:
            raise ValueError("Text and background need at least 4.5:1 contrast")
        return self
