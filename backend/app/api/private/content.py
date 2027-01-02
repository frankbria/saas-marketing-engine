"""Content API (private dashboard, story S4.7 — retract).

Surfaces published/retracted items so the operator can pull a bad live post. `POST .../retract`
calls the §7 channel adapter's `delete(external_url)`, flips the item to `retracted`, and removes
the remote post where the API allows. Retract is only valid on a `published` item (409 otherwise);
a transient adapter failure surfaces as 503 so the operator retries rather than lose the live post.
"""

import json
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, update
from sqlmodel import Session, col, select

from app.channels.base import Retryable
from app.channels.blog import render_article
from app.db import get_session
from app.models import Channel, ContentItem, Product, StrategyBrief
from app.models.content_item import ContentItemStatus
from app.modules.crank.guard import check_content
from app.modules.crank.retract import retract_item
from app.modules.metrics.funnel import metrics_by_content_item, zero_metrics
from app.modules.metrics.utm import thread_utm_links
from app.workspace import workspace_path

router = APIRouter(prefix="/content", tags=["content"])

SessionDep = Annotated[Session, Depends(get_session)]


def _require_product(session: Session, product_id: int) -> Product:
    product = session.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="product not found")
    return product


@router.get("/{product_id}")
def list_content(product_id: int, session: SessionDep) -> list[ContentItem]:
    """Published + retracted items for the dashboard retract list (newest first)."""
    _require_product(session, product_id)
    return session.exec(
        select(ContentItem)
        .where(
            ContentItem.product_id == product_id,
            col(ContentItem.status).in_([ContentItemStatus.PUBLISHED, ContentItemStatus.RETRACTED]),
        )
        .order_by(col(ContentItem.published_at).desc(), col(ContentItem.id).desc())
    ).all()


@router.get("/{product_id}/calendar")
def content_calendar(product_id: int, session: SessionDep) -> list[dict]:
    """S6.3 calendar: every item across all statuses, newest-first by when it went (or will go)
    live — COALESCE(published_at, scheduled_for, created_at) — each carrying its attributed funnel
    metrics (zeros when nothing has been attributed to it yet)."""
    product = _require_product(session, product_id)
    per_item = metrics_by_content_item(session, product)
    items = session.exec(
        select(ContentItem)
        .where(ContentItem.product_id == product_id)
        .order_by(
            func.coalesce(
                col(ContentItem.published_at),
                col(ContentItem.scheduled_for),
                col(ContentItem.created_at),
            ).desc(),
            col(ContentItem.id).desc(),
        )
    ).all()
    return [
        {
            "id": item.id,
            "channel_id": item.channel_id,
            "content_type": item.content_type,
            "title": item.title,
            "status": item.status,
            "spot_check": item.spot_check,
            "critic_score": item.critic_score,
            "scheduled_for": item.scheduled_for,
            "published_at": item.published_at,
            "created_at": item.created_at,
            "external_url": item.external_url,
            "metrics": per_item.get(item.id, zero_metrics()),
        }
        for item in items
    ]


@router.get("/{product_id}/spot-check")
def spot_check_queue(product_id: int, session: SessionDep) -> list[ContentItem]:
    """S4.9 review queue: items flagged `spot_check=true` for async human review (newest first).
    Reviewing is optional/async — the queue never gates publishing."""
    _require_product(session, product_id)
    return session.exec(
        select(ContentItem)
        .where(ContentItem.product_id == product_id, ContentItem.spot_check)
        .order_by(col(ContentItem.id).desc())
    ).all()


@router.post("/{product_id}/{item_id}/retract")
def retract_content(product_id: int, item_id: int, session: SessionDep) -> ContentItem:
    """Retract a published item: delete the remote post + mark `retracted`."""
    _require_product(session, product_id)
    item = session.get(ContentItem, item_id)
    if item is None or item.product_id != product_id:
        raise HTTPException(status_code=404, detail="content item not found for this product")
    if item.status != ContentItemStatus.PUBLISHED:
        raise HTTPException(
            status_code=409, detail=f"item is {item.status}, only a published item can be retracted"
        )
    if not item.external_url:
        # Broken invariant (published without a remote handle): don't mark it retracted while the
        # live post is unreachable — surface it instead.
        raise HTTPException(status_code=409, detail="published item has no external_url to retract")
    try:
        return retract_item(session, item)
    except Retryable as exc:
        # Transient adapter failure — the post is still live. Surface so the operator retries.
        raise HTTPException(status_code=503, detail=f"retract failed transiently: {exc}") from exc
    except LookupError as exc:
        # Orphaned channel/product row (no FKs in v1) — a clean 409 beats an opaque 500.
        raise HTTPException(status_code=409, detail=str(exc)) from exc


class Review(BaseModel):
    revision: int = Field(ge=1)


class ArticleEdit(Review):
    title: str | None = None
    body: str | None = None
    meta_description: str | None = None

    @field_validator("title", "body", "meta_description")
    @classmethod
    def _nonblank(cls, value: str | None) -> str:
        if value is None or not value.strip():
            raise ValueError("Article fields cannot be blank")
        return value


def _review_data(item: ContentItem) -> dict:
    meta = json.loads(item.meta_json or "{}") or {}
    return {**item.model_dump(), "meta_description": meta.get("meta_description")}


@router.get("/{product_id}/pending")
def pending_articles(product_id: int, session: SessionDep) -> list[dict]:
    _require_product(session, product_id)
    items = session.exec(
        select(ContentItem)
        .where(
            ContentItem.product_id == product_id,
            ContentItem.status == ContentItemStatus.AWAITING_APPROVAL,
        )
        .order_by(ContentItem.id)
    )
    return [_review_data(item) for item in items]


def _draft(session: Session, product_id: int, item_id: int, revision: int):
    product = _require_product(session, product_id)
    item = session.get(ContentItem, item_id)
    if not item or item.product_id != product_id:
        raise HTTPException(404, "Article not found")
    if item.status != ContentItemStatus.AWAITING_APPROVAL or item.revision != revision:
        raise HTTPException(409, "Article changed. Refresh before reviewing.")
    channel = session.get(Channel, item.channel_id)
    if not channel or channel.product_id != product_id:
        raise HTTPException(404, "Channel not found")
    return product, channel, item


def _save_review(session: Session, item: ContentItem, **changes) -> ContentItem:
    # Compare and update in one statement so two browser tabs cannot approve different text.
    result = session.execute(
        update(ContentItem)
        .where(
            ContentItem.id == item.id,
            ContentItem.status == ContentItemStatus.AWAITING_APPROVAL,
            ContentItem.revision == item.revision,
        )
        .values(**changes)
    )
    if not result.rowcount:
        raise HTTPException(409, "Article changed. Refresh before reviewing.")
    session.commit()
    session.refresh(item)
    return item


@router.patch("/{product_id}/{item_id}")
def edit_article(product_id: int, item_id: int, payload: ArticleEdit, session: SessionDep) -> dict:
    product, channel, item = _draft(session, product_id, item_id, payload.revision)
    brief = session.exec(
        select(StrategyBrief).where(StrategyBrief.product_id == product_id)
    ).first()
    if not brief:
        raise HTTPException(409, "Missing strategy brief")
    if not (payload.title or payload.body or payload.meta_description):
        raise HTTPException(422, "Provide a title, body or search description")

    changes = {}
    if payload.title is not None:
        changes["title"] = payload.title
    if payload.body is not None:
        changes["body"] = thread_utm_links(payload.body, product, channel, item)
    meta = json.loads(item.meta_json or "{}") or {}
    if payload.meta_description is not None:
        meta["meta_description"] = payload.meta_description
        changes["meta_json"] = json.dumps(meta)

    raw = thread_utm_links(payload.body or item.body, product, channel, item, strip_generated=True)
    error = check_content(payload.title or item.title, raw, brief, product)
    if not error and meta.get("meta_description"):
        error = check_content(None, meta["meta_description"], brief, product)
    if error:
        raise HTTPException(422, error)
    saved = _save_review(session, item, revision=item.revision + 1, **changes)
    return _review_data(saved)


@router.get("/{product_id}/{item_id}/preview")
def preview_article(product_id: int, item_id: int, revision: int, session: SessionDep) -> dict:
    product, channel, item = _draft(session, product_id, item_id, revision)
    root = workspace_path(product.slug) / "site"
    return {"html": render_article(item, product, channel, root, preview=True)}


@router.post("/{product_id}/{item_id}/{decision}")
def decide_article(
    product_id: int,
    item_id: int,
    decision: Literal["approve", "reject"],
    payload: Review,
    session: SessionDep,
) -> ContentItem:
    _, _, item = _draft(session, product_id, item_id, payload.revision)
    status = ContentItemStatus.APPROVED if decision == "approve" else ContentItemStatus.REJECTED
    return _save_review(session, item, status=status)
