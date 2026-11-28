# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""Shipping, quote, ad and recommendation services: international shipping
slowdown, log events, span attributes and metrics."""

import json
import os
import re
import shutil
from datetime import datetime, timezone

import pytest
import requests

from demo_client import (
    ADDRESS_US,
    checkout,
    docker,
    docker_logs,
    find_spans,
    flag_variant,
    get_trace,
    phrase,
    poll_until,
    prom_query,
    prom_series,
    prom_value,
    span_events,
    span_tags,
    term,
    traced_get,
    wait_for_logs,
    wait_for_span,
)

ADDRESS_FR = {
    "streetAddress": "5 Avenue Anatole France",
    "city": "Paris",
    "state": "IDF",
    "country": "FR",
    "zipCode": "75007",
}


def shipping_quote(quantity):
    resp, trace_id = traced_get(
        "/api/shipping",
        params={
            "itemList": json.dumps([{"productId": "LS4PSXUNUM", "quantity": quantity}]),
            "currencyCode": "USD",
            "address": json.dumps(ADDRESS_US),
        },
    )
    assert resp.status_code == 200, resp.text
    return trace_id


# --- international shipping slowdown -------------------------------------------------------------


@pytest.fixture(scope="module")
def slowdown_orders():
    with flag_variant("intlShippingSlowdown", "5sec", kind="Float"):
        fr = checkout(address=ADDRESS_FR, timeout=60)
        us = checkout()
        united_states = checkout(address=dict(ADDRESS_US, country="United States"))
    return {"fr": fr, "us": us, "united_states": united_states}


def test_international_order_is_delayed(slowdown_orders):
    fr = slowdown_orders["fr"]
    assert fr.status == 200, fr.response.text
    assert fr.elapsed >= 5, fr.elapsed
    _, span = wait_for_span(fr.trace_id, "shipping", "POST /ship-order")
    assert span["duration"] >= 5_000_000, span["duration"]


@pytest.mark.parametrize("which", ["us", "united_states"])
def test_us_order_is_not_delayed(slowdown_orders, which):
    order = slowdown_orders[which]
    assert order.status == 200, order.response.text
    assert order.elapsed < 4, order.elapsed


def test_international_delay_is_logged(slowdown_orders):
    fr = slowdown_orders["fr"]
    records = wait_for_logs(
        [term("resource.service.name", "shipping"), term("traceId", fr.trace_id),
         phrase("body", "Delaying international shipment due to intlShippingSlowdown feature flag")],
        "shipping slowdown record",
    )
    assert records[0].get("eventName") == "shipping.international.slowdown"
    assert records[0]["attributes"].get("delay_secs") == 5


def test_flag_evaluation_event_for_international_order():
    order = checkout(address=ADDRESS_FR)
    assert order.status == 200, order.response.text
    records = wait_for_logs(
        [term("resource.service.name", "shipping"), term("traceId", order.trace_id),
         term("eventName", "shipping.feature_flag.evaluated")],
        "shipping.feature_flag.evaluated record",
    )
    attrs = records[0]["attributes"]
    assert (attrs.get("feature_flag_key"), attrs.get("feature_flag_provider_name"), attrs.get("feature_flag_variant")) == (
        "intlShippingSlowdown", "flagd", "off")


# --- shipping logs and spans ---------------------------------------------------------------------


def test_shipping_prints_quote_lines_on_stdout():
    started_at = datetime.now(timezone.utc)
    shipping_quote(1)
    text = poll_until(lambda: (lambda t: t if "Sending Quote" in t else None)(docker_logs("shipping", started_at)),
                      "shipping stdout quote lines", timeout=20, interval=2)
    assert "Sending Quote" in text and "Requesting quote" in text


@pytest.fixture(scope="module")
def one_item_quote():
    return shipping_quote(1)


def test_sending_quote_log_event(one_item_quote):
    records = wait_for_logs([term("resource.service.name", "shipping"), term("traceId", one_item_quote),
                             phrase("body", "Sending Quote")], "shipping 'Sending Quote' record")
    record = records[0]
    assert record.get("eventName") == "shipping.quote.sent"
    attrs = record["attributes"]
    assert (attrs.get("dollars"), attrs.get("cents")) == (8, 99)
    for old in ("quote.dollars", "quote.cents", "name"):
        assert old not in attrs


def test_requesting_quote_log_event(one_item_quote):
    records = wait_for_logs([term("resource.service.name", "shipping"), term("traceId", one_item_quote),
                             phrase("body", "Requesting quote")], "shipping 'Requesting quote' record")
    assert records[0].get("eventName") == "shipping.quote.requested"
    assert records[0]["attributes"].get("quote_service_addr")


def test_tracking_id_log_event_matches_checkout():
    order = checkout()
    assert order.status == 200, order.response.text
    records = wait_for_logs([term("resource.service.name", "shipping"), term("traceId", order.trace_id),
                             phrase("body", "Tracking ID Created")], "shipping 'Tracking ID Created' record")
    assert records[0].get("eventName") == "shipping.tracking_id.created"
    assert records[0]["attributes"].get("tracking_id") == order.json()["shippingTrackingId"]


def test_shipping_logs_server_started():
    records = wait_for_logs([term("resource.service.name", "shipping"), phrase("body", "Shipping service is running")],
                            "shipping start-up record", timeout=30)
    assert records[0].get("eventName") == "shipping.server.started"
    assert str(records[0]["attributes"].get("addr", "")).endswith(":50050"), records[0]["attributes"]


def test_get_quote_span_cost_total_and_event(one_item_quote):
    _, span = wait_for_span(one_item_quote, "shipping", "POST /get-quote")
    tags = span_tags(span)
    assert tags.get("demo.shipping.cost.total") == "8.99"
    assert "app.shipping.cost.total" not in tags
    events = span_events(span)
    received = [fields for name, fields in events if name == "shipping.quote.received"]
    assert received and received[0].get("demo.shipping.cost.total") == "8.99", events
    assert "Received Quote" not in [name for name, _ in events]


def test_ten_item_cost_total_has_two_cent_digits():
    _, span = wait_for_span(shipping_quote(10), "shipping", "POST /get-quote")
    assert span_tags(span).get("demo.shipping.cost.total") == "89.90"


def test_shipped_items_metric_grows_by_item_count():
    query = 'sum(demo_shipping_items_shipped_total{service_name="shipping"})'
    poll_until(lambda: prom_query(query), "demo_shipping_items_shipped_total")
    assert prom_series('{__name__=~"app_shipping_items_count.*"}') == []
    before = prom_value(query)
    shipping_quote(7)
    poll_until(lambda: prom_value(query) >= before + 7, "demo_shipping_items_shipped_total to grow by 7")


def test_quote_span_attributes_for_three_items():
    _, span = wait_for_span(shipping_quote(3), "quote", "calculate-quote")
    tags = span_tags(span)
    assert tags.get("demo.shipping.quote.items_count") == 3
    assert tags.get("demo.shipping.quote.cost.total") == 26.97
    assert not [key for key in tags if key.startswith("app.quote.")]


def test_quote_processed_event_carries_cost_total(one_item_quote):
    def find():
        trace = get_trace(one_item_quote)
        if not trace:
            return None
        for span in find_spans(trace, "quote"):
            for name, fields in span_events(span):
                if name == "Quote processed, response sent back":
                    return fields
        return None

    fields = poll_until(find, "quote 'Quote processed, response sent back' event", timeout=90, interval=3)
    assert fields.get("demo.shipping.quote.cost.total") == 8.99
    assert "app.quote.cost.total" not in fields


# --- ads -----------------------------------------------------------------------------------------


def ads(context_keys=None, baggage=None):
    params = {"contextKeys": context_keys} if context_keys else None
    resp, trace_id = traced_get("/api/data", params=params, headers={"baggage": baggage} if baggage else None)
    assert resp.status_code == 200, resp.text
    return trace_id


def test_targeted_get_ads_span_attributes():
    tags = span_tags(wait_for_span(ads("accessories"), "ad", "oteldemo.AdService/GetAds")[1])
    assert tags.get("demo.ad.context_keys") == "[accessories]"
    assert tags.get("demo.ad.context_keys.count") == 1
    assert tags.get("demo.ad.count") == 3
    assert (tags.get("demo.ad.request_type"), tags.get("demo.ad.response_type")) == ("TARGETED", "TARGETED")
    assert not [key for key in tags if key.startswith("app.ads.")]


def test_untargeted_get_ads_span_attributes():
    trace_id = ads()
    tags = span_tags(wait_for_span(trace_id, "ad", "oteldemo.AdService/GetAds")[1])
    assert (tags.get("demo.ad.request_type"), tags.get("demo.ad.response_type")) == ("NOT_TARGETED", "RANDOM")
    assert span_tags(wait_for_span(trace_id, "ad", "getRandomAds")[1]).get("demo.ad.count") == 2


def test_ads_by_category_span_attributes():
    tags = span_tags(wait_for_span(ads("accessories"), "ad", "getAdsByCategory")[1])
    assert (tags.get("demo.ad.category"), tags.get("demo.ad.count")) == ("accessories", 3)
    assert "app.ads.category" not in tags


def test_get_ads_span_carries_enduser_from_baggage():
    tags = span_tags(wait_for_span(ads("accessories", baggage="session.id=s1,enduser.id=u1"), "ad",
                                   "oteldemo.AdService/GetAds")[1])
    assert tags.get("enduser.id") == "u1"


def test_ad_requests_metric_is_renamed():
    ads("accessories")
    poll_until(lambda: prom_query(
        'demo_ad_requests_total{demo_ad_request_type="TARGETED",demo_ad_response_type="TARGETED"}'),
        "demo_ad_requests_total TARGETED/TARGETED")
    assert prom_series('{__name__=~"app_ads_ad_requests.*"}') == []


def ad_metrics_url():
    """The ad container's Prometheus endpoint: by service name on the demo network, or
    through its published port when the tests run on the docker host."""
    port = os.environ.get("AD_PROMETHEUS_PORT", "9465")
    if shutil.which("docker"):
        published = docker("port", "ad", port).stdout.splitlines()[0].rsplit(":", 1)[1]
        return f"http://localhost:{published}/metrics"
    return f"http://ad:{port}/metrics"


def ad_served(category):
    text = requests.get(ad_metrics_url(), timeout=10).text
    # A demo_ad_served_total sample line labelled with this category; captures its value.
    pattern = r'^demo_ad_served_total\{[^}]*category="' + re.escape(category) + r'"[^}]*\}\s+([0-9.eE+]+)'
    values = [float(v) for v in re.findall(pattern, text, re.MULTILINE)]
    return sum(values), text


@pytest.mark.parametrize("category,context_keys,served", [("accessories", "accessories", 3), ("random", None, 2)])
def test_ad_metrics_endpoint_counts_served_ads(category, context_keys, served):
    before, text = ad_served(category)
    assert "demo_ad_served_total" in text
    ads(context_keys)
    after, _ = ad_served(category)
    assert after - before == served


def test_ad_logs_metrics_endpoint_started():
    logs = docker("logs", "ad")
    assert "Prometheus metrics endpoint started, listening on 9465/metrics" in logs.stdout + logs.stderr


# --- recommendations -----------------------------------------------------------------------------


def recommendations():
    resp, trace_id = traced_get("/api/recommendations", params={"productIds": "OLJCESPC7Z"})
    assert resp.status_code == 200, resp.text
    return resp, trace_id


def test_list_recommendations_span_count():
    _, trace_id = recommendations()
    tags = span_tags(wait_for_span(trace_id, "recommendation", "oteldemo.RecommendationService/ListRecommendations")[1])
    assert tags.get("demo.product.recommended.count") == 5
    assert "app.products_recommended.count" not in tags


def test_product_list_span_with_cache_off():
    _, trace_id = recommendations()
    tags = span_tags(wait_for_span(trace_id, "recommendation", "get_product_list")[1])
    assert tags.get("demo.feature_flag.recommendation_cache") is False
    assert "demo.product.count" in tags and "demo.product.filtered.count" in tags
    assert not [key for key in tags if key.startswith("app.")]


def test_product_list_span_lists_returned_ids():
    resp, trace_id = recommendations()
    tags = span_tags(wait_for_span(trace_id, "recommendation", "get_product_list")[1])
    listed = json.loads(tags["demo.product.filtered.list"])
    # The recommendation service answers 5 ids; the storefront shows the first 4 of them.
    assert len(listed) == 5
    assert [p["id"] for p in resp.json()] == listed[:4]
    assert "app.filtered_products.list" not in tags


def test_product_list_span_with_cache_on():
    with flag_variant("recommendationCacheFailure", "on"):
        _, trace_id = recommendations()
    tags = span_tags(wait_for_span(trace_id, "recommendation", "get_product_list")[1])
    assert tags.get("demo.feature_flag.recommendation_cache") is True
    assert isinstance(tags.get("demo.recommendation.cache_hit"), bool), tags
    assert "app.cache_hit" not in tags
