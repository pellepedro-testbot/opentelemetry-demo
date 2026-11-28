# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""Storefront HTTP API: request logging, cart, shipping quotes, removed
product-review routes and proxy redirects."""

import json
import re
from datetime import datetime, timezone

import pytest
import requests

from conftest import FRONTEND_PROXY_URL
from demo_client import (
    ADDRESS_US,
    add_to_cart,
    empty_cart,
    flag_variant,
    frontend_log_lines,
    messages,
    get_cart,
    new_user_id,
    prom_series,
    traced_get,
    traced_request,
)


def logged(path, method="GET", **kwargs):
    started_at = datetime.now(timezone.utc)
    resp, trace_id = traced_request(method, path, **kwargs)
    return resp, frontend_log_lines(trace_id, started_at)


def shipping_quote(quantity):
    resp = requests.get(
        f"{FRONTEND_PROXY_URL}/api/shipping",
        params={
            "itemList": json.dumps([{"productId": "LS4PSXUNUM", "quantity": quantity}]),
            "currencyCode": "USD",
            "address": json.dumps(ADDRESS_US),
        },
        timeout=15,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.fixture(scope="module")
def products_logs():
    resp, lines = logged("/api/products", params={"currencyCode": "USD"})
    assert resp.status_code == 200
    return lines


@pytest.fixture(scope="module")
def shipping_failure():
    return logged("/api/shipping")


# --- request logging -----------------------------------------------------------------------------


def test_products_logs_one_request_completed_info_line(products_logs):
    lines = messages(products_logs, "API request completed")
    assert len(lines) == 1, products_logs
    assert lines[0]["level"] == 30


def test_request_completed_url_path_has_no_query_string(products_logs):
    assert [line["url.path"] for line in messages(products_logs, "API request completed")] == ["/api/products"]


def test_add_to_cart_logs_method_and_path():
    _, lines = logged("/api/cart", method="POST",
                      json={"userId": new_user_id(), "item": {"productId": "LS4PSXUNUM", "quantity": 1}})
    completed = messages(lines, "API request completed")
    assert completed, lines
    assert (completed[0]["http.request.method"], completed[0]["url.path"]) == ("POST", "/api/cart")


def test_throwing_handler_answers_500_and_logs_request_failed(shipping_failure):
    resp, lines = shipping_failure
    assert resp.status_code == 500
    failed = messages(lines, "API request failed")
    assert failed, lines
    assert failed[0]["level"] == 50


def test_request_failed_line_has_method_path_and_status(shipping_failure):
    _, lines = shipping_failure
    failed = messages(lines, "API request failed")
    assert failed, lines
    line = failed[0]
    assert (line["http.request.method"], line["url.path"], line["http.response.status_code"]) == (
        "GET", "/api/shipping", 500)


def test_request_completed_line_has_method_and_200(products_logs):
    line = messages(products_logs, "API request completed")[0]
    assert (line["http.request.method"], line["http.response.status_code"]) == ("GET", 200)


def test_product_request_logs_full_product_path():
    _, lines = logged("/api/products/OLJCESPC7Z")
    assert [line["url.path"] for line in messages(lines, "API request completed")] == ["/api/products/OLJCESPC7Z"]


def test_get_checkout_answers_405_and_logs_it():
    resp, lines = logged("/api/checkout")
    assert resp.status_code == 405
    assert [line["http.response.status_code"] for line in messages(lines, "API request completed")] == [405]


def test_request_failed_line_holds_the_error(shipping_failure):
    _, lines = shipping_failure
    failed = messages(lines, "API request failed")
    assert failed, lines
    err = failed[0].get("err")
    assert isinstance(err, dict) and err.get("message"), failed[0]


def test_throwing_handler_logs_no_request_completed(shipping_failure):
    _, lines = shipping_failure
    assert messages(lines, "API request failed"), lines
    assert not messages(lines, "API request completed")


def test_frontend_no_longer_exports_request_counter(products_logs):
    assert products_logs, "no storefront API traffic was logged"
    assert prom_series('{__name__=~"app_frontend_requests_total"}') == []


# --- pages and routes ----------------------------------------------------------------------------


def test_product_review_routes_are_gone():
    reviews, _ = traced_get("/api/product-reviews/OLJCESPC7Z")
    avg, _ = traced_get("/api/product-reviews-avg-score/OLJCESPC7Z")
    assert (reviews.status_code, avg.status_code) == (404, 404)


def test_ask_ai_assistant_route_is_gone():
    resp, _ = traced_request("POST", "/api/product-ask-ai-assistant/OLJCESPC7Z", json={"question": "Is it good?"})
    assert resp.status_code == 404


def test_header_cart_icon_src_is_relative():
    html = requests.get(f"{FRONTEND_PROXY_URL}/", timeout=15).text
    # The <img> tag whose alt is "Cart icon".
    tag = re.search(r'<img[^>]*alt="Cart icon"[^>]*>', html)
    assert tag, "cart icon <img> not in server-rendered HTML"
    # The src="..." attribute of that tag (not srcSet).
    src = re.search(r'\ssrc="([^"]*)"', tag.group(0)).group(1)
    assert src.startswith("/icons/CartIcon.svg?w="), src
    assert "http://localhost:8080" not in tag.group(0)


@pytest.mark.parametrize("path", ["/opamp", "/profiles", "/chatbot"])
def test_proxy_redirects_to_trailing_slash(path):
    resp = requests.get(f"{FRONTEND_PROXY_URL}{path}", allow_redirects=False, timeout=15)
    assert resp.status_code == 301
    assert resp.headers["location"].endswith(f"{path}/"), resp.headers["location"]


# --- cart ----------------------------------------------------------------------------------------


def cart_items(user_id):
    resp = get_cart(user_id)
    assert resp.status_code == 200, resp.text
    return [(item["productId"], item["quantity"]) for item in resp.json()["items"]]


def test_new_users_cart_is_empty():
    resp = get_cart(new_user_id())
    assert resp.status_code == 200
    assert resp.json()["items"] == []


def test_adding_same_product_adds_quantity():
    user_id = new_user_id()
    try:
        add_to_cart(user_id, "66VCHSJNUP", 2)
        add_to_cart(user_id, "66VCHSJNUP", 3)
        assert cart_items(user_id) == [("66VCHSJNUP", 5)]
    finally:
        empty_cart(user_id)


def test_adding_new_product_stores_its_quantity():
    user_id = new_user_id()
    try:
        add_to_cart(user_id, "OLJCESPC7Z", 4)
        assert cart_items(user_id) == [("OLJCESPC7Z", 4)]
    finally:
        empty_cart(user_id)


def test_delete_cart_empties_it():
    user_id = new_user_id()
    add_to_cart(user_id, "OLJCESPC7Z", 1)
    resp = empty_cart(user_id)
    assert resp.status_code == 204
    assert cart_items(user_id) == []


def test_cart_failure_keeps_items_when_emptying_fails():
    user_id = new_user_id()
    add_to_cart(user_id, "OLJCESPC7Z", 1)
    try:
        with flag_variant("cartFailure", "100%", kind="Float"):
            resp = empty_cart(user_id)
        assert resp.status_code != 204
        assert resp.status_code >= 400
        assert cart_items(user_id) == [("OLJCESPC7Z", 1)]
    finally:
        empty_cart(user_id)


# --- shipping quotes -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "quantity,units,nanos",
    [(1, 8, 990000000), (2, 17, 980000000), (4, 35, 960000000), (5, 44, 950000000), (10, 89, 900000000)],
)
def test_shipping_quote_per_item_count(quantity, units, nanos):
    quote = shipping_quote(quantity)
    assert (quote["currencyCode"], quote["units"], quote["nanos"]) == ("USD", units, nanos)


def test_shipping_quote_for_three_items_rounds_to_26_97():
    quote = shipping_quote(3)
    assert round(quote["units"] + quote["nanos"] / 1e9, 2) == 26.97
