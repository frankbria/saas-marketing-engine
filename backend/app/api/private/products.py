"""Product registry CRUD (private dashboard API, TECH_SPEC §4 / S0.3).

Register a product via the onboarding form; persistence creates an isolated workspace
dir + empty credentials vault and starts the product in the `draft` lifecycle state.
No auth — the private surface is firewalled at deploy time (NFR-1).
"""

import json
import re
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, HttpUrl, field_validator
from sqlmodel import Session, select

from app.ai.client import LandingCopy
from app.db import get_session
from app.models.product import LifecycleState, MonetizationModel, Product
from app.site_theme import Color, SiteTheme
from app.workspace import create_workspace, remove_workspace

router = APIRouter(prefix="/products", tags=["products"])

SessionDep = Annotated[Session, Depends(get_session)]


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "product"


class SiteConfig(BaseModel):
    site_theme: SiteTheme | None = None
    landing_copy: LandingCopy | None = None
    button_color: Color | None = None
    pricing_url: str | None = None
    terms_url: str | None = None
    privacy_url: str | None = None
    cta_note: str | None = Field(default=None, max_length=160)
    external_signup_url: str | None = None

    @field_validator("cta_note")
    @classmethod
    def _note(cls, value: str | None) -> str | None:
        return (value or "").strip() or None

    @field_validator("external_signup_url", "pricing_url", "terms_url", "privacy_url")
    @classmethod
    def _https_link(cls, value: str | None) -> str | None:
        if not value or not (value := value.strip()):
            return None
        if not re.match(r"^https://[^/\\?#]", value, re.I) or re.search(r"[\s\\\x00-\x1f]", value):
            raise ValueError("Enter an absolute HTTPS URL")
        url = HttpUrl(value)
        if url.username or url.password:
            raise ValueError("Site URLs must not contain credentials")
        return value


class ProductCreate(SiteConfig):
    name: str = Field(min_length=1)
    repo_url: str | None = None
    repo_local_path: str | None = None
    description: str | None = None
    monetization_model: MonetizationModel = MonetizationModel.CC_SUB
    marketing_domain: str | None = None
    token_budget_cents_month: int = Field(default=0, ge=0)

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("name must not be blank")
        return v.strip()


# lifecycle_state is intentionally NOT editable here — transitions go through the
# state machine via dedicated actions in later phases (S1.4 approve, S3.2 go-live),
# not a raw field set. This PATCH edits product *config* only.
class ProductUpdate(SiteConfig):
    name: str | None = None
    repo_url: str | None = None
    repo_local_path: str | None = None
    description: str | None = None
    monetization_model: MonetizationModel | None = None
    marketing_domain: str | None = None
    token_budget_cents_month: int | None = Field(default=None, ge=0)
    # Pricing is recommended by S1.3 and editable by the owner here. Interval stays a free string to
    # match the column; the recommender constrains its own output to month/year.
    price_amount_cents: int | None = Field(default=None, gt=0)
    price_interval: str | None = None
    # Brand kit (S1.2) is owner-editable here (S1.4 review). Stored as a JSON string; guard
    # well-formedness so an edit can't corrupt the brand the crank reads.
    brand_json: str | None = None

    @field_validator("brand_json")
    @classmethod
    def _well_formed_brand(cls, v: str | None) -> str | None:
        if v is not None:
            json.loads(v)  # raises → 422 via pydantic
        return v


def _unique_slug(session: Session, name: str) -> str:
    """Slug from name; append -2, -3, … if taken (concurrent-safe enough for one operator)."""
    base = slugify(name)
    slug, n = base, 2
    while session.exec(select(Product).where(Product.slug == slug)).first() is not None:
        slug = f"{base}-{n}"
        n += 1
    return slug


@router.post("", status_code=201)
def create_product(payload: ProductCreate, session: SessionDep) -> Product:
    product = Product(slug=_unique_slug(session, payload.name), **payload.model_dump())
    # Scaffold the workspace BEFORE persisting the row: if it fails the operator gets a
    # 500 with nothing in the DB to retry around. create_workspace is idempotent, so a
    # later commit failure leaves only a harmless empty dir that the retry reuses.
    create_workspace(product.slug)
    session.add(product)
    session.commit()
    session.refresh(product)
    return product


@router.get("")
def list_products(session: SessionDep) -> list[Product]:
    return list(session.exec(select(Product).order_by(Product.created_at.desc())).all())


@router.get("/{product_id}")
def get_product(product_id: int, session: SessionDep) -> Product:
    product = session.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="product not found")
    return product


@router.patch("/{product_id}")
def update_product(product_id: int, payload: ProductUpdate, session: SessionDep) -> Product:
    product = session.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="product not found")
    prev_amount, prev_interval = product.price_amount_cents, product.price_interval
    changes = payload.model_dump(exclude_unset=True)
    if payload.landing_copy:
        changes["landing_copy"] = payload.landing_copy.model_dump()
    if any(
        changes[key] != getattr(product, key)
        for key in changes.keys() & SiteConfig.model_fields.keys()
    ):
        if product.lifecycle_state in (
            LifecycleState.QA,
            LifecycleState.LIVE,
            LifecycleState.PAUSED,
        ):
            raise HTTPException(status_code=409, detail="site settings are locked after setup")
        product.smoke_test_json = None
        product.launch_checklist_json = None
    for field, value in changes.items():
        setattr(product, field, value)
    # Keep the invariant "stripe_price_id is set ⟹ product is a priced cc_sub" (S2.3). Clear it only
    # on a *real* change: a different price (the old Stripe Price is stale — Prices are immutable, a
    # change means a new one) or the model moving off cc_sub (Checkout must not bill a now-trial/
    # freemium product). Compare to the pre-edit values so a no-op full-form resubmit (dashboards
    # often POST the whole object) doesn't needlessly disable checkout. Next stripe setup recreates.
    price_changed = (
        product.price_amount_cents != prev_amount or product.price_interval != prev_interval
    )
    if price_changed or product.monetization_model != MonetizationModel.CC_SUB:
        product.stripe_price_id = None
    product.updated_at = datetime.now(UTC)
    session.add(product)
    session.commit()
    session.refresh(product)
    return product


@router.delete("/{product_id}", status_code=204)
def delete_product(product_id: int, session: SessionDep) -> None:
    product = session.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="product not found")
    slug = product.slug
    session.delete(product)
    session.commit()
    remove_workspace(slug)
