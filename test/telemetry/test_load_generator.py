# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""Spans and logs the load generator emits while it drives the demo."""

import json
import re

import pytest
import requests

from conftest import FRONTEND_PROXY_URL, JAEGER_URL, poll_until
from demo_client import (
    find_recent_traces,
    find_spans,
    flag_variant,
    phrase,
    search_logs,
    span_tags,
)

AGENT_PROMPTS = {
    "Show all available products in the store.",
    "What currencies are supported by the Astronomy Shop?",
    "What current promotions are available on binoculars?",
}

# Canonical 8-4-4-4-12 hex UUID.
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)


def recent_traces(operation, limit=20):
    """Recent load-generator traces whose root operation is `operation`."""
    return poll_until(
        lambda: find_recent_traces("load-generator", operation=operation, limit=limit),
        f"load-generator {operation} traces in Jaeger",
        timeout=180,
        interval=10,
    )


def load_generator_spans(operation, limit=20):
    out = []
    for trace in recent_traces(operation, limit):
        out.extend(find_spans(trace, "load-generator", operation))
    assert out, f"no {operation} span in recent traces"
    return out


def children(trace, parent):
    return [
        span for span in trace["spans"]
        if any(ref.get("spanID") == parent["spanID"] for ref in span.get("references", []))
    ]


def ask_agent_messages():
    return [json.loads(span_tags(span)["gen_ai.input.messages"]) for span in load_generator_spans("user_ask_agent")]


def test_emits_user_ask_agent_spans():
    assert load_generator_spans("user_ask_agent")


def test_ask_agent_input_messages_is_single_user_message():
    for messages in ask_agent_messages():
        assert isinstance(messages, list)
        assert len(messages) == 1
        assert messages[0]["role"] == "user"


def test_ask_agent_prompt_is_a_known_prompt():
    for messages in ask_agent_messages():
        texts = [part.get("content") for part in messages[0].get("parts", [])]
        assert texts and all(text in AGENT_PROMPTS for text in texts), messages


def test_ask_agent_posts_to_agent_prompt_endpoint():
    for trace in recent_traces("user_ask_agent"):
        for span in find_spans(trace, "load-generator", "user_ask_agent"):
            urls = []
            for child in children(trace, span):
                tags = span_tags(child)
                if child["operationName"].startswith("POST"):
                    urls.append(tags.get("url.full") or tags.get("http.url"))
            assert "http://agent:8010/prompt" in urls, urls


def test_ask_agent_log_reaches_opensearch():
    def check():
        hits = search_logs([phrase("resource.service.name", "load-generator"), phrase("body", "User asking agent:")])
        return [hit for hit in hits if hit["body"].removeprefix("User asking agent: ") in AGENT_PROMPTS]

    poll_until(check, "'User asking agent: <prompt>' log from load-generator", timeout=180, interval=10)


@pytest.mark.parametrize(
    "operation,present,absent",
    [
        ("user_browse_product", ["demo.product.id"], ["product.id"]),
        ("user_get_recommendations", ["demo.product.id"], ["product.id"]),
        ("user_add_to_cart", ["demo.product.id", "demo.product.quantity"], ["product.id", "quantity"]),
        ("user_get_ads", ["demo.ad.category"], ["category"]),
        ("user_checkout_multi", ["demo.cart.items.count"], ["item.count"]),
    ],
)
def test_span_uses_demo_attributes(operation, present, absent):
    for span in load_generator_spans(operation):
        tags = span_tags(span)
        for key in present:
            assert key in tags, f"{operation} lacks {key}: {tags}"
        for key in absent:
            assert key not in tags, f"{operation} carries legacy {key}: {tags}"


def test_checkout_multi_items_count_is_two_to_four():
    for span in load_generator_spans("user_checkout_multi"):
        assert span_tags(span)["demo.cart.items.count"] in (2, 3, 4)


def test_session_start_has_index_and_home_page_request():
    traces = recent_traces("user_session_start")
    found = False
    for trace in traces:
        for start in find_spans(trace, "load-generator", "user_session_start"):
            for index in children(trace, start):
                if index["operationName"] != "user_index":
                    continue
                for request in children(trace, index):
                    tags = span_tags(request)
                    url = tags.get("url.full") or tags.get("http.url") or ""
                    if request["operationName"].startswith("GET") and url.endswith(":8080/"):
                        found = True
    assert found, "no user_session_start -> user_index -> GET / chain in recent traces"


def test_no_product_reviews_or_ai_assistant_traffic():
    resp = requests.get(f"{JAEGER_URL}/jaeger/ui/api/services/load-generator/operations", timeout=15)
    resp.raise_for_status()
    operations = resp.json()["data"]
    assert operations, "Jaeger knows no load-generator operations"
    assert "user_get_product_reviews" not in operations
    assert "user_ask_product_ai_assistant" not in operations

    stats = requests.get(f"{FRONTEND_PROXY_URL}/loadgen/stats/requests", timeout=15)
    stats.raise_for_status()
    names = [entry["name"] for entry in stats.json()["stats"]]
    assert names, "Locust reports no requests"
    for name in names:
        assert "/api/product-reviews/" not in name
        assert "/api/product-ask-ai-assistant/" not in name


def test_get_ads_grpc_span_carries_session_id():
    spans = []
    for trace in recent_traces("user_get_ads"):
        spans.extend(find_spans(trace, "ad", "oteldemo.AdService/GetAds"))
    assert spans, "no ad GetAds span in user_get_ads traces"
    for span in spans:
        assert UUID_RE.match(str(span_tags(span).get("session.id", ""))), span_tags(span)


def checkout_single_spans(service, operation):
    spans = []
    for trace in recent_traces("user_checkout_single"):
        spans.extend(find_spans(trace, service, operation))
    assert spans, f"no {service}/{operation} span in user_checkout_single traces"
    return spans


def test_checkout_place_order_marked_synthetic():
    for span in checkout_single_spans("checkout", "oteldemo.CheckoutService/PlaceOrder"):
        assert span_tags(span).get("user_agent.synthetic.type") == "test"


def test_payment_charge_not_charged_and_synthetic():
    for span in checkout_single_spans("payment", "charge"):
        tags = span_tags(span)
        assert tags.get("demo.payment.charged") is False, tags
        assert tags.get("user_agent.synthetic.type") == "test", tags


def test_flood_homepage_span_carries_demo_flood_count():
    with flag_variant("loadGeneratorFloodHomepage", "on", kind="Int"):
        def check():
            spans = []
            for trace in find_recent_traces("load-generator", operation="user_flood_home", limit=5, lookback="5m"):
                spans.extend(find_spans(trace, "load-generator", "user_flood_home"))
            return spans

        spans = poll_until(check, "user_flood_home spans", timeout=180, interval=10)
    for span in spans:
        tags = span_tags(span)
        assert tags.get("demo.request.flood.count") == 100, tags
        assert "flood.count" not in tags, tags
