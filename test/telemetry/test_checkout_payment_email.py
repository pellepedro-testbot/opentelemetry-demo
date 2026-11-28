# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""Checkout, payment and email telemetry for an order: span attributes,
raw-PII handling, log records, metrics and resilience to a hanging email
service."""

import hashlib
import re
from datetime import datetime, timezone

import pytest

from demo_client import (
    VALID_EMAIL,
    checkout,
    docker,
    docker_logs,
    flag_variant,
    frontend_log_lines,
    inspect,
    is_error_span,
    json_lines,
    phrase,
    poll_until,
    prom_query,
    prom_series,
    search_logs,
    span_events,
    span_tags,
    term,
    wait_for_logs,
    wait_for_span,
    wait_healthy,
)

PLACE_ORDER = "oteldemo.CheckoutService/PlaceOrder"


def place_order_span(trace_id):
    return span_tags(wait_for_span(trace_id, "checkout", PLACE_ORDER)[1])


def charge_span(trace_id):
    return wait_for_span(trace_id, "payment", "charge")[1]


def checkout_order_logs(order_id, body):
    return wait_for_logs(
        [term("resource.service.name", "checkout"), phrase("attributes.demo.order.id", order_id), phrase("body", body)],
        f"checkout log '{body}' for order {order_id}",
    )


@pytest.fixture(scope="module")
def pii_off_order():
    result = checkout()
    assert result.status == 200, result.response.text
    return result


@pytest.fixture(scope="module")
def pii_on_order():
    with flag_variant("emitRawPii", "on"):
        result = checkout()
    assert result.status == 200, result.response.text
    return result


@pytest.fixture(scope="module")
def pii_off_again_order(pii_on_order):
    result = checkout()
    assert result.status == 200, result.response.text
    return result


# --- raw PII on the checkout span ----------------------------------------------------------------


def test_pii_off_place_order_has_no_email(pii_off_order):
    assert "user.email" not in place_order_span(pii_off_order.trace_id)


def test_pii_off_place_order_has_no_cvv(pii_off_order):
    assert "demo.payment.card_cvv" not in place_order_span(pii_off_order.trace_id)


def test_pii_off_place_order_keeps_selected_currency(pii_off_order):
    assert place_order_span(pii_off_order.trace_id).get("demo.user_context.selected_currency") == "USD"


def test_pii_off_place_order_has_no_redaction_ignored_count(pii_off_order):
    assert "redaction.ignored.count" not in place_order_span(pii_off_order.trace_id)


def test_pii_on_collector_removes_cvv_from_place_order(pii_on_order):
    assert "demo.payment.card_cvv" not in place_order_span(pii_on_order.trace_id)


def test_pii_on_place_order_has_email_hash(pii_on_order):
    expected = hashlib.sha256(VALID_EMAIL.encode()).hexdigest()
    assert place_order_span(pii_on_order.trace_id).get("user.hash") == expected


def test_turning_pii_off_drops_card_number_from_next_order(pii_on_order, pii_off_again_order):
    assert "demo.payment.card_number" in place_order_span(pii_on_order.trace_id)
    assert "demo.payment.card_number" not in place_order_span(pii_off_again_order.trace_id)


def test_pii_off_place_order_has_no_card_number(pii_off_order):
    assert "demo.payment.card_number" not in place_order_span(pii_off_order.trace_id)


def test_pii_off_place_order_keeps_user_id(pii_off_order):
    assert place_order_span(pii_off_order.trace_id).get("user.id") == pii_off_order.user_id


def test_pii_off_place_order_has_no_user_hash(pii_off_order):
    assert "user.hash" not in place_order_span(pii_off_order.trace_id)


def test_pii_on_place_order_card_number_is_masked(pii_on_order):
    assert place_order_span(pii_on_order.trace_id).get("demo.payment.card_number") == "****-****-****-0454"


def test_pii_on_collector_removes_email_from_place_order(pii_on_order):
    assert "user.email" not in place_order_span(pii_on_order.trace_id)


def test_pii_on_place_order_counts_one_ignored_attribute(pii_on_order):
    assert place_order_span(pii_on_order.trace_id).get("redaction.ignored.count") == 1


# --- payment charge span -------------------------------------------------------------------------


def test_pii_off_charge_has_no_cvv(pii_off_order):
    assert "demo.payment.card_cvv" not in span_tags(charge_span(pii_off_order.trace_id))


def test_pii_off_charge_marks_valid_card(pii_off_order):
    assert span_tags(charge_span(pii_off_order.trace_id)).get("demo.payment.card_valid") is True


def test_pii_on_charge_card_number_is_masked(pii_on_order):
    assert span_tags(charge_span(pii_on_order.trace_id)).get("demo.payment.card_number") == "****-****-****-0454"


def test_pii_off_charge_has_no_card_number(pii_off_order):
    assert "demo.payment.card_number" not in span_tags(charge_span(pii_off_order.trace_id))


def test_pii_off_charge_keeps_card_type(pii_off_order):
    assert span_tags(charge_span(pii_off_order.trace_id)).get("demo.payment.card_type") == "visa"


def test_pii_off_charge_keeps_loyalty_level(pii_off_order):
    assert span_tags(charge_span(pii_off_order.trace_id)).get("demo.user_context.loyalty_level")


def test_pii_on_charge_has_no_cvv(pii_on_order):
    assert "demo.payment.card_cvv" not in span_tags(charge_span(pii_on_order.trace_id))


def test_payment_charge_server_span_is_exported(pii_off_order):
    trace, span = wait_for_span(pii_off_order.trace_id, "payment", "oteldemo.PaymentService/Charge")
    assert span_tags(span).get("span.kind") == "server"


def test_synthetic_baggage_marks_place_order_and_charge():
    result = checkout(baggage="synthetic_request=true")
    assert result.status == 200, result.response.text
    assert place_order_span(result.trace_id).get("user_agent.synthetic.type") == "test"
    charge = span_tags(charge_span(result.trace_id))
    assert charge.get("user_agent.synthetic.type") == "test"
    assert charge.get("demo.payment.charged") is False


def test_order_without_synthetic_baggage_is_not_synthetic(pii_off_order):
    assert "user_agent.synthetic.type" not in place_order_span(pii_off_order.trace_id)


def test_order_without_synthetic_baggage_is_charged(pii_off_order):
    charge = span_tags(charge_span(pii_off_order.trace_id))
    assert charge.get("demo.payment.charged") is True
    assert "app.payment.charged" not in charge
    assert "user_agent.synthetic.type" not in charge


def test_enduser_baggage_reaches_charge_span():
    result = checkout(baggage="enduser.id=telemetry-enduser-42")
    assert result.status == 200, result.response.text
    assert span_tags(charge_span(result.trace_id)).get("enduser.id") == "telemetry-enduser-42"


def test_invalid_card_charge_span_records_the_error():
    result = checkout(card_number="1234")
    assert result.status == 422
    span = charge_span(result.trace_id)
    assert is_error_span(span)
    messages = [fields.get("exception.message") for name, fields in span_events(span) if name == "exception"]
    assert messages == ["Credit card info is invalid."], span_events(span)
    assert span_tags(span).get("error.type") == "Error"


def test_payment_failure_charge_span_status_and_loyalty_level():
    with flag_variant("paymentFailure", "100%", kind="Float"):
        result = checkout()
    assert result.status == 422
    tags = span_tags(charge_span(result.trace_id))
    assert tags.get("otel.status_code") == "ERROR"
    assert tags.get("otel.status_description") == (
        "Payment request failed. Invalid token. demo.user_context.loyalty_level=gold")
    assert tags.get("demo.user_context.loyalty_level") == "gold"


def test_charge_server_span_carries_payment_amount(pii_off_order):
    _, span = wait_for_span(pii_off_order.trace_id, "payment", "oteldemo.PaymentService/Charge")
    tags = span_tags(span)
    charged = search_logs([term("traceId", pii_off_order.trace_id), term("resource.service.name", "payment"),
                           phrase("body", "Transaction complete.")])
    assert charged, "no 'Transaction complete.' record for the order"
    amount = charged[0]["attributes"]["amount"]
    units = amount["units"]["low"] if isinstance(amount["units"], dict) else amount["units"]
    assert tags.get("demo.payment.amount") == f"{units + amount['nanos'] / 1e9:.2f}"
    # Two decimals, as a string.
    assert re.fullmatch(r"\d+\.\d{2}", tags["demo.payment.amount"])
    assert "app.payment.amount" not in tags


def test_payment_transactions_metric_is_renamed(pii_off_order):
    poll_until(
        lambda: prom_query('demo_payment_transactions_total{service_name="payment",demo_payment_currency="USD"}'),
        "demo_payment_transactions_total for USD from payment",
    )
    assert prom_series("app_payment_transactions_total") == []


# --- payment logs --------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def payment_stdout(pii_off_order):
    def lines():
        return [line for line in json_lines(docker_logs("payment", pii_off_order.started_at))
                if line.get("trace_id") == pii_off_order.trace_id]

    return poll_until(lines, "payment stdout lines for the order", timeout=30, interval=2)


def test_payment_writes_json_transaction_complete_line(payment_stdout):
    complete = [line for line in payment_stdout if line.get("msg") == "Transaction complete."]
    assert complete, payment_stdout
    assert complete[0]["service.name"] == "payment"


def test_transaction_complete_reaches_opensearch(pii_off_order):
    wait_for_logs([term("resource.service.name", "payment"), term("traceId", pii_off_order.trace_id),
                   phrase("body", "Transaction complete.")], "'Transaction complete.' in OpenSearch")


def test_one_transaction_complete_record_per_charge(pii_off_order, payment_stdout):
    tx_id = [line for line in payment_stdout if line.get("msg") == "Transaction complete."][0]["transactionId"]
    wait_for_logs([term("resource.service.name", "payment"), phrase("attributes.transactionId", tx_id)],
                  "transaction record in OpenSearch")
    records = search_logs([term("resource.service.name", "payment"), phrase("attributes.transactionId", tx_id),
                           phrase("body", "Transaction complete.")])
    assert len(records) == 1, records


def test_transaction_complete_line_has_only_last_four_digits(payment_stdout):
    line = [line for line in payment_stdout if line.get("msg") == "Transaction complete."][0]
    assert line.get("lastFourDigits") == "0454"
    text = str(line)
    assert "4432-8015-6152-0454" not in text and "4432801561520454" not in text


def test_payment_logs_come_from_pino_instrumentation(pii_off_order):
    records = wait_for_logs([term("resource.service.name", "payment"), term("traceId", pii_off_order.trace_id)],
                            "payment logs for the order")
    assert {r["instrumentationScope"]["name"] for r in records} == {"@opentelemetry/instrumentation-pino"}


# --- checkout order telemetry --------------------------------------------------------------------


def test_place_order_carries_order_and_tracking_ids(pii_off_order):
    tags = place_order_span(pii_off_order.trace_id)
    body = pii_off_order.json()
    assert tags.get("demo.order.id") == body["orderId"]
    assert tags.get("demo.shipping.tracking.id") == body["shippingTrackingId"]
    assert "app.order.id" not in tags and "app.shipping.tracking.id" not in tags


def test_place_order_charged_and_shipped_events(pii_off_order):
    _, span = wait_for_span(pii_off_order.trace_id, "checkout", PLACE_ORDER)
    events = dict(span_events(span))
    assert events["charged"].get("demo.payment.transaction.id")
    assert events["shipped"].get("demo.shipping.tracking.id") == pii_off_order.json()["shippingTrackingId"]
    for _, fields in span_events(span):
        assert "app.payment.transaction.id" not in fields and "app.shipping.tracking.id" not in fields


def test_place_order_shipping_amount_and_item_count(pii_off_order):
    tags = place_order_span(pii_off_order.trace_id)
    assert tags.get("demo.shipping.amount") == 8.99
    assert tags.get("demo.order.items.count") == 1
    assert "demo.order.amount" in tags
    assert "app.shipping.amount" not in tags and "app.order.amount" not in tags


def test_prepare_order_span_counts_items():
    result = checkout(product_id="LS4PSXUNUM", quantity=2)
    assert result.status == 200, result.response.text
    _, span = wait_for_span(result.trace_id, "checkout", "prepareOrderItemsAndShippingQuoteFromCart")
    tags = span_tags(span)
    assert tags.get("demo.cart.items.count") == 2
    assert tags.get("demo.order.items.count") == 1


def test_prepare_order_span_shipping_amount_for_one_item(pii_off_order):
    _, span = wait_for_span(pii_off_order.trace_id, "checkout", "prepareOrderItemsAndShippingQuoteFromCart")
    assert span_tags(span).get("demo.shipping.amount") == 8.99


def test_order_placed_log_record_carries_demo_attributes(pii_off_order):
    body = pii_off_order.json()
    record = checkout_order_logs(body["orderId"], "order placed")[0]["attributes"]
    assert record.get("demo.shipping.tracking.id") == body["shippingTrackingId"]
    assert record.get("demo.shipping.amount") == 8.99
    assert "app.order.id" not in record


def test_order_confirmation_sent_log_has_order_id(pii_off_order):
    order_id = pii_off_order.json()["orderId"]
    records = checkout_order_logs(order_id, "order confirmation email sent")
    assert records[0]["attributes"]["demo.order.id"] == order_id


def test_order_confirmation_sent_log_is_info(pii_off_order):
    records = checkout_order_logs(pii_off_order.json()["orderId"], "order confirmation email sent")
    assert records[0]["severity"]["text"] == "INFO"


# --- email ---------------------------------------------------------------------------------------


def test_email_spans_carry_order_id(pii_off_order):
    order_id = pii_off_order.json()["orderId"]
    _, server = wait_for_span(pii_off_order.trace_id, "email", "POST /send_order_confirmation")
    _, send = wait_for_span(pii_off_order.trace_id, "email", "send_email")
    for tags in (span_tags(server), span_tags(send)):
        assert tags.get("demo.order.id") == order_id
        assert "app.order.id" not in tags


def test_email_sent_log_record_carries_order_id(pii_off_order):
    order_id = pii_off_order.json()["orderId"]
    records = wait_for_logs([term("resource.service.name", "email"), term("traceId", pii_off_order.trace_id),
                             phrase("body", "Order confirmation email sent")], "email confirmation log")
    assert records[0]["attributes"].get("demo.order.id") == order_id
    assert "app.order.id" not in records[0]["attributes"]


def test_email_sent_log_record_event_name(pii_off_order):
    records = wait_for_logs([term("resource.service.name", "email"), term("traceId", pii_off_order.trace_id),
                             phrase("body", "Order confirmation email sent")], "email confirmation log")
    assert records[0].get("eventName") == "email.confirmation_sent"


def test_email_confirmations_metric_is_renamed(pii_off_order):
    poll_until(lambda: prom_query('demo_notification_confirmations_total{service_name="email"}'),
               "demo_notification_confirmations_total from email")
    assert prom_series("app_confirmation_counter_total") == []


# --- email service hangs -------------------------------------------------------------------------


@pytest.fixture(scope="module")
def email_hung():
    docker("pause", "email", check=True)
    try:
        result = checkout(timeout=60)
    finally:
        docker("unpause", "email")
    return result


def test_order_succeeds_when_email_hangs(email_hung):
    assert email_hung.status == 200, email_hung.response.text
    assert email_hung.json().get("orderId")


def test_email_hang_logs_warning_with_deadline(email_hung):
    records = wait_for_logs(
        [term("resource.service.name", "checkout"), phrase("body", "failed to send order confirmation"),
         {"range": {"observedTimestamp": {"gte": email_hung.started_at.isoformat()}}}],
        "checkout WARN 'failed to send order confirmation'",
    )
    warnings = [r for r in records if r["severity"]["text"] == "WARN"
                and r["body"].startswith("failed to send order confirmation")
                and "context deadline exceeded" in r["body"]]
    assert warnings, [(r["severity"], r["body"]) for r in records]


def test_next_order_after_email_recovers_logs_confirmation(email_hung):
    result = checkout()
    assert result.status == 200, result.response.text
    checkout_order_logs(result.json()["orderId"], "order confirmation email sent")


def test_order_answers_within_five_seconds_when_email_hangs(email_hung):
    assert email_hung.elapsed < 5, email_hung.elapsed


def test_no_confirmation_logged_for_order_while_email_hangs(email_hung):
    order_id = email_hung.json()["orderId"]
    # The order placed log shows the order's records have been indexed.
    checkout_order_logs(order_id, "order placed")
    records = search_logs([term("resource.service.name", "checkout"), phrase("attributes.demo.order.id", order_id),
                           phrase("body", "order confirmation email sent")])
    assert records == []


def test_shipping_error_names_shipping_service():
    docker("stop", "quote", check=True, timeout=60)
    try:
        started_at = datetime.now(timezone.utc)
        result = checkout()
        lines = frontend_log_lines(result.trace_id, started_at)
    finally:
        docker("start", "quote", timeout=60)
    assert result.status == 500, result.response.text
    failed = [line for line in lines if line.get("msg") == "Checkout failed to place order"]
    assert failed, lines
    details = failed[0]["err"].get("details", "") + failed[0]["err"].get("message", "")
    assert "failed POST to shipping service: expected 200, got 500" in details, details
    assert "email service" not in details
    wait_healthy("quote")


# --- containers ----------------------------------------------------------------------------------


def test_checkout_stops_cleanly_on_sigterm():
    started = datetime.now(timezone.utc)
    try:
        proc = docker("stop", "checkout", timeout=30)
        elapsed = (datetime.now(timezone.utc) - started).total_seconds()
        exit_code = inspect("checkout", "{{.State.ExitCode}}")
    finally:
        docker("start", "checkout", timeout=60)
        wait_healthy("checkout")
    assert proc.returncode == 0, proc.stderr
    assert exit_code == "0"
    assert elapsed < 8, elapsed
