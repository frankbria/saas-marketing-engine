"""S2.3: the stdlib Stripe client — request building, response parsing and error surfacing.

No network and no Stripe key: `urllib.request.urlopen` is patched, so each test asserts on the exact
request that would have been sent. The real-API round trips live in test_checkout.py and
test_stripe_setup.py, gated on SME_STRIPE_API_KEY.
"""

import io
import json
import urllib.error
import urllib.parse
import urllib.request

import pytest
from pydantic import SecretStr

from app.config import settings
from app.integrations import stripe_api


@pytest.fixture
def stripe(monkeypatch):
    """Stand in for Stripe: records each request and answers with `reply` (raised if an error)."""

    class FakeStripe:
        reply: object = {"id": "obj_1"}

        def __init__(self):
            self.requests = []
            self.timeouts = []

        def urlopen(self, req, timeout=None):
            self.requests.append(req)
            self.timeouts.append(timeout)
            if isinstance(self.reply, Exception):
                raise self.reply
            return io.BytesIO(json.dumps(self.reply).encode())

        def fields(self):
            (req,) = self.requests
            return urllib.parse.parse_qsl(req.data.decode(), strict_parsing=True)

    fake = FakeStripe()
    monkeypatch.setattr(settings, "stripe_api_key", SecretStr("fake-key"))
    monkeypatch.setattr(urllib.request, "urlopen", fake.urlopen)
    return fake


def test_missing_key_raises_before_any_request(stripe, monkeypatch):
    monkeypatch.setattr(settings, "stripe_api_key", None)
    with pytest.raises(RuntimeError, match="SME_STRIPE_API_KEY is not set"):
        stripe_api.create_product("Auto Author")
    assert stripe.requests == []


def test_create_product_sends_authenticated_form_post(stripe):
    stripe.reply = {"id": "prod_1"}

    assert stripe_api.create_product("Auto Author & Co") == "prod_1"

    (req,) = stripe.requests
    assert req.get_method() == "POST"
    assert req.full_url == "https://api.stripe.com/v1/products"
    assert req.get_header("Authorization") == "Bearer fake-key"
    assert req.get_header("Content-type") == "application/x-www-form-urlencoded"
    assert stripe.timeouts == [30]  # a stalled Stripe call must not hang the worker
    assert stripe.fields() == [("name", "Auto Author & Co")]


@pytest.mark.parametrize(("kwargs", "currency"), [({}, "usd"), ({"currency": "eur"}, "eur")])
def test_create_price_sends_recurring_price(stripe, kwargs, currency):
    stripe.reply = {"id": "price_1"}

    assert stripe_api.create_price("prod_1", 2900, "month", **kwargs) == "price_1"

    assert stripe.requests[0].full_url == "https://api.stripe.com/v1/prices"
    assert stripe.fields() == [
        ("product", "prod_1"),
        ("unit_amount", "2900"),
        ("currency", currency),
        ("recurring[interval]", "month"),
    ]


_CHECKOUT_FIELDS = [
    ("mode", "subscription"),
    ("line_items[0][price]", "price_1"),
    ("line_items[0][quantity]", "1"),
    ("success_url", "https://example.com/?ok=1"),
    ("cancel_url", "https://example.com/"),
]


@pytest.mark.parametrize(
    ("client_reference_id", "metadata", "extra"),
    [
        (None, None, []),
        (
            "tok_1",
            {"product_id": 7, "utm_source": None},  # None values are dropped, others stringified
            [("client_reference_id", "tok_1"), ("metadata[product_id]", "7")],
        ),
    ],
)
def test_create_checkout_session_sends_attribution(stripe, client_reference_id, metadata, extra):
    stripe.reply = {"id": "cs_1", "url": "https://checkout.stripe.com/c/cs_1"}

    url = stripe_api.create_checkout_session(
        price_id="price_1",
        client_reference_id=client_reference_id,
        success_url="https://example.com/?ok=1",
        cancel_url="https://example.com/",
        metadata=metadata,
    )

    assert url == "https://checkout.stripe.com/c/cs_1"
    assert stripe.requests[0].full_url == "https://api.stripe.com/v1/checkout/sessions"
    assert stripe.fields() == _CHECKOUT_FIELDS + extra


def test_http_error_surfaces_status_path_and_stripe_body(stripe):
    body = b'{"error": {"message": "Invalid API Key provided"}}'
    stripe.reply = urllib.error.HTTPError(
        "https://api.stripe.com/v1/products", 401, "Unauthorized", {}, io.BytesIO(body)
    )

    with pytest.raises(RuntimeError, match=r"/products failed \(401\)") as raised:
        stripe_api.create_product("Auto Author")

    assert "Invalid API Key provided" in str(raised.value)
    assert raised.value.__cause__ is stripe.reply
