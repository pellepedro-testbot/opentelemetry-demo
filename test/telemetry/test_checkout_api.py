# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""Storefront checkout API: payment declines answer 422, other failures 500,
and the frontend logs and spans each outcome."""

import pytest

from demo_client import (
    checkout,
    flag_variant,
    frontend_log_lines,
    messages,
    get_cart,
    is_error_span,
    phrase,
    product_catalog_failure_on,
    span_events,
    term,
    wait_for_logs,
    wait_for_span,
)

DECLINE_MESSAGE = "Your payment could not be processed. Please check your card details and try again."


def frontend_checkout_span(trace_id):
    """The frontend span the /api/checkout handler runs in."""
    return wait_for_span(trace_id, "frontend", "executing api route (pages) /api/checkout")[1]


def cart_product_ids(user_id):
    resp = get_cart(user_id)
    assert resp.status_code == 200, resp.text
    return [item["productId"] for item in resp.json()["items"]]


@pytest.fixture(scope="module")
def declined():
    """Checkout with a card number that fails validation."""
    return checkout(card_number="1234")


@pytest.fixture(scope="module")
def declined_logs(declined):
    return frontend_log_lines(declined.trace_id, declined.started_at)


@pytest.fixture(scope="module")
def placed():
    return checkout()


@pytest.fixture(scope="module")
def placed_logs(placed):
    return frontend_log_lines(placed.trace_id, placed.started_at)


@pytest.fixture(scope="module")
def catalog_failure():
    """Checkout that fails in product-catalog, before payment, then the cart read after the flag is off."""
    with product_catalog_failure_on():
        result = checkout(product_id="OLJCESPC7Z")
    result.cart_after = cart_product_ids(result.user_id)
    return result


@pytest.fixture(scope="module")
def catalog_failure_logs(catalog_failure):
    return frontend_log_lines(catalog_failure.trace_id, catalog_failure.started_at)


@pytest.fixture(scope="module")
def payment_unreachable():
    with flag_variant("paymentUnreachable", "on"):
        result = checkout()
    result.cart_after = cart_product_ids(result.user_id)
    return result


@pytest.fixture(scope="module")
def payment_failure():
    with flag_variant("paymentFailure", "100%", kind="Float"):
        return checkout()


# --- declined card -------------------------------------------------------------------------------


def test_invalid_card_number_answers_422(declined):
    assert declined.status == 422, declined.response.text


def test_decline_error_text_is_worded_for_the_shopper(declined):
    assert declined.json().get("error") == DECLINE_MESSAGE


def test_expired_card_answers_422_payment_failed():
    result = checkout(expiration_year=2020)
    assert result.status == 422, result.response.text
    assert result.json().get("code") == "PAYMENT_FAILED"


def test_payment_failure_flag_answers_422_payment_failed(payment_failure):
    assert payment_failure.status == 422, payment_failure.response.text
    assert payment_failure.json().get("code") == "PAYMENT_FAILED"


def test_cart_keeps_items_after_decline(declined):
    assert "LS4PSXUNUM" in cart_product_ids(declined.user_id)


def test_decline_log_details_name_the_charge_failure(declined_logs):
    lines = messages(declined_logs, "Checkout payment declined")
    assert lines, f"no 'Checkout payment declined' line in {declined_logs}"
    assert lines[0]["details"].startswith("failed to charge card:"), lines[0]


def test_declined_checkout_span_has_error_status(declined):
    assert is_error_span(frontend_checkout_span(declined.trace_id))


def test_decline_log_reaches_opensearch_with_details(declined):
    records = wait_for_logs(
        [term("resource.service.name", "frontend"), term("traceId", declined.trace_id),
         phrase("body", "Checkout payment declined")],
        "'Checkout payment declined' in OpenSearch",
    )
    assert "details" in records[0]["attributes"], records[0]["attributes"]


def test_invalid_card_answer_has_payment_failed_code(declined):
    assert declined.json().get("code") == "PAYMENT_FAILED"


def test_decline_body_holds_only_error_and_code(declined):
    assert set(declined.json()) == {"error", "code"}


def test_unaccepted_card_type_answers_422_payment_failed():
    result = checkout(card_number="378282246310005")
    assert result.status == 422, result.response.text
    assert result.json().get("code") == "PAYMENT_FAILED"


def test_payment_failure_answer_hides_internal_text(payment_failure):
    body = payment_failure.response.text
    assert "Invalid token" not in body
    assert "loyalty_level" not in body


def test_decline_logs_one_info_line(declined_logs):
    lines = messages(declined_logs, "Checkout payment declined")
    assert len(lines) == 1, declined_logs
    assert lines[0]["level"] == 30


def test_decline_logs_no_failed_to_place_order_line(declined_logs):
    assert declined_logs, "no frontend log lines found for the declined checkout"
    assert not messages(declined_logs, "Checkout failed to place order")


def test_declined_checkout_span_has_exception_event(declined):
    span = frontend_checkout_span(declined.trace_id)
    assert any(name == "exception" for name, _ in span_events(span)), span_events(span)


def test_decline_logs_request_completed_with_422(declined_logs):
    lines = messages(declined_logs, "API request completed")
    assert [line["http.response.status_code"] for line in lines] == [422], declined_logs


# --- other failures ------------------------------------------------------------------------------


def test_catalog_failure_answers_500(catalog_failure):
    assert catalog_failure.status == 500, catalog_failure.response.text


def test_payment_unreachable_answers_500(payment_unreachable):
    assert payment_unreachable.status == 500, payment_unreachable.response.text


def test_empty_order_answers_500_failed_to_place_order():
    result = checkout(seed=False, body={})
    assert result.status == 500, result.response.text
    assert result.json() == {"error": "Failed to place order."}


def test_catalog_failure_logs_no_decline(catalog_failure_logs):
    assert catalog_failure_logs, "no frontend log lines found for the failed checkout"
    assert not messages(catalog_failure_logs, "Checkout payment declined")


def test_catalog_failure_span_has_error_status(catalog_failure):
    assert is_error_span(frontend_checkout_span(catalog_failure.trace_id))


def test_catalog_failure_body_is_exactly_failed_to_place_order(catalog_failure):
    assert catalog_failure.json() == {"error": "Failed to place order."}


def test_payment_unreachable_answer_has_no_code(payment_unreachable):
    assert "code" not in payment_unreachable.json()


def test_catalog_failure_logs_error_with_err(catalog_failure_logs):
    lines = messages(catalog_failure_logs, "Checkout failed to place order")
    assert lines, catalog_failure_logs
    assert lines[0]["level"] == 50
    assert "err" in lines[0]


def test_failed_to_place_order_log_reaches_opensearch_with_exception(catalog_failure):
    records = wait_for_logs(
        [term("resource.service.name", "frontend"), term("traceId", catalog_failure.trace_id),
         phrase("body", "Checkout failed to place order")],
        "'Checkout failed to place order' in OpenSearch",
    )
    assert "exception.message" in records[0]["attributes"], records[0]["attributes"]


def test_cart_keeps_items_after_non_payment_failure(catalog_failure, payment_unreachable):
    assert "OLJCESPC7Z" in catalog_failure.cart_after
    assert "LS4PSXUNUM" in payment_unreachable.cart_after


# --- successful order ----------------------------------------------------------------------------


def test_successful_checkout_answers_order(placed):
    assert placed.status == 200, placed.response.text
    body = placed.json()
    for key in ("orderId", "shippingTrackingId", "shippingCost", "shippingAddress", "items"):
        assert body.get(key), f"{key} missing from {body}"


def test_order_placed_log_carries_order_id(placed, placed_logs):
    lines = messages(placed_logs, "Order placed successfully")
    assert lines, placed_logs
    assert lines[0]["demo.order.id"] == placed.json()["orderId"]


def test_successful_checkout_logs_no_failure(placed_logs):
    assert placed_logs, "no frontend log lines found for the checkout"
    assert not messages(placed_logs, "Checkout payment declined")
    assert not messages(placed_logs, "Checkout failed to place order")


def test_checkout_in_eur_answers_eur_costs():
    result = checkout(currency_code="EUR", currency="EUR")
    assert result.status == 200, result.response.text
    body = result.json()
    assert body["shippingCost"]["currencyCode"] == "EUR"
    assert [item["cost"]["currencyCode"] for item in body["items"]] == ["EUR"]


def test_successful_checkout_logs_one_info_line(placed_logs):
    lines = messages(placed_logs, "Order placed successfully")
    assert len(lines) == 1, placed_logs
    assert lines[0]["level"] == 30


def test_order_placed_log_reaches_opensearch_with_order_id(placed):
    records = wait_for_logs(
        [term("resource.service.name", "frontend"), term("traceId", placed.trace_id),
         phrase("body", "Order placed successfully")],
        "'Order placed successfully' in OpenSearch",
    )
    assert records[0]["attributes"].get("demo.order.id") == placed.json()["orderId"]


def test_cart_is_empty_after_successful_checkout(placed):
    assert placed.status == 200
    assert cart_product_ids(placed.user_id) == []


def test_checkout_shipping_cost_matches_shipping_quote(placed):
    shipping = placed.json()["shippingCost"]
    assert (shipping["currencyCode"], shipping["units"], round(shipping["nanos"] / 1e7)) == ("USD", 8, 99)
