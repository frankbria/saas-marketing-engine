"""Freeze tracked article text before review, including queued work when a hold starts."""

from app.models import Channel, ContentItem, ContentItemStatus, Product
from app.modules.metrics.utm import thread_utm_links


def hold_article(item: ContentItem, product: Product, channel: Channel) -> None:
    item.body = thread_utm_links(item.body, product, channel, item)
    item.status = ContentItemStatus.AWAITING_APPROVAL
    item.revision = 1
    item.scheduled_for = None
    item.idempotency_key = None
