# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""Cart, accounting and fraud-detection: span attributes, metrics, log
events, health probes and Kafka consumer behaviour."""

import time
from datetime import datetime, timezone

import pytest

from demo_client import (
    checkout,
    docker,
    docker_logs,
    flag_variant,
    new_user_id,
    phrase,
    poll_until,
    prom_query,
    prom_series,
    search_logs,
    span_tags,
    term,
    traced_request,
    wait_for_logs,
    wait_for_span,
    wait_healthy,
    wait_running,
)

KAFKA_GROUPS = "/opt/kafka/bin/kafka-consumer-groups.sh"


def kafka_consumer_groups(*args):
    """Run kafka-consumer-groups from the broker's image in a throwaway container on the
    demo network: the broker container has no memory to spare for a second JVM."""
    image = docker("inspect", "--format", "{{.Config.Image}}", "kafka").stdout.strip()
    network = docker("inspect", "--format", "{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}",
                     "kafka").stdout.strip()
    return docker("run", "--rm", "--network", network, "-e", "KAFKA_OPTS=", "--entrypoint", KAFKA_GROUPS, image,
                  "--bootstrap-server", "kafka:9092", *args, timeout=180)


def cart_logs(event_name, user_id):
    return wait_for_logs(
        [term("resource.service.name", "cart"), term("eventName", event_name), phrase("attributes.userId", user_id)],
        f"cart {event_name} record for {user_id}",
    )


@pytest.fixture(scope="module")
def cart_calls():
    """Add an item, read the cart and empty it, each under its own trace."""
    user_id = new_user_id()
    add, add_trace = traced_request("POST", "/api/cart",
                                    json={"userId": user_id, "item": {"productId": "OLJCESPC7Z", "quantity": 3}})
    assert add.status_code == 200, add.text
    get, get_trace = traced_request("GET", "/api/cart", params={"sessionId": user_id})
    assert get.status_code == 200, get.text
    delete, delete_trace = traced_request("DELETE", "/api/cart", json={"userId": user_id})
    assert delete.status_code == 204, delete.text
    return {"user_id": user_id, "add": add_trace, "get": get_trace, "delete": delete_trace}


def cart_server_span(trace_id, method):
    return span_tags(wait_for_span(trace_id, "cart", f"POST /oteldemo.CartService/{method}")[1])


def test_add_item_span_carries_demo_attributes(cart_calls):
    tags = cart_server_span(cart_calls["add"], "AddItem")
    assert tags.get("user.id") == cart_calls["user_id"]
    assert tags.get("demo.product.id") == "OLJCESPC7Z"
    assert tags.get("demo.product.quantity") == 3
    for old in ("app.user.id", "app.product.id", "app.product.quantity"):
        assert old not in tags


def test_get_cart_span_counts_items(cart_calls):
    tags = cart_server_span(cart_calls["get"], "GetCart")
    assert tags.get("user.id") == cart_calls["user_id"]
    assert tags.get("demo.cart.items.count") == 3
    assert "app.user.id" not in tags and "app.cart.items.count" not in tags


def test_empty_cart_span_carries_user_id(cart_calls):
    tags = cart_server_span(cart_calls["delete"], "EmptyCart")
    assert tags.get("user.id") == cart_calls["user_id"]
    assert "app.user.id" not in tags


@pytest.mark.parametrize("metric", ["add_item", "get_cart"])
def test_cart_latency_histograms_are_renamed(cart_calls, metric):
    poll_until(lambda: prom_query(f'demo_cart_{metric}_latency_seconds_bucket{{service_name="cart"}}'),
               f"demo_cart_{metric}_latency_seconds_bucket from cart")
    assert prom_series(f'{{__name__=~"app_cart_{metric}_latency_seconds.*"}}') == []


def test_add_item_log_event_carries_request(cart_calls):
    attrs = cart_logs("cart.add_item", cart_calls["user_id"])[0]["attributes"]
    assert (attrs.get("productId"), attrs.get("quantity")) == ("OLJCESPC7Z", 3)


def test_get_cart_log_event(cart_calls):
    assert cart_logs("cart.get", cart_calls["user_id"])


def test_empty_cart_log_event(cart_calls):
    assert cart_logs("cart.empty", cart_calls["user_id"])


def test_cart_logs_redis_connected_at_startup():
    records = wait_for_logs([term("resource.service.name", "cart"), phrase("body", "Successfully connected to Redis")],
                            "cart 'Successfully connected to Redis'", timeout=30)
    assert records[0].get("eventName") == "cart.redis.connected"


def test_cart_logs_redis_connection_lost_and_restored():
    started_at = datetime.now(timezone.utc)
    since = {"range": {"observedTimestamp": {"gte": started_at.isoformat()}}}
    docker("stop", "valkey-cart", check=True, timeout=60)
    try:
        time.sleep(3)
        traced_request("GET", "/api/cart", params={"sessionId": new_user_id()})
        lost = wait_for_logs([term("resource.service.name", "cart"), phrase("body", "Connection failed. Disposing the object"),
                              since], "cart connection lost record")
    finally:
        docker("start", "valkey-cart", timeout=60)
        wait_healthy("valkey-cart")

    def restored():
        traced_request("GET", "/api/cart", params={"sessionId": new_user_id()})
        return search_logs([term("resource.service.name", "cart"),
                            phrase("body", "Connection to redis was restored successfully."), since])

    restored_records = poll_until(restored, "cart connection restored record", timeout=120, interval=5)
    assert lost[0].get("eventName") == "cart.redis.connection_lost"
    assert restored_records[0].get("eventName") == "cart.redis.connection_restored"


def test_cart_image_ships_grpc_health_probe():
    proc = docker("exec", "cart", "/bin/grpc_health_probe", "-addr=localhost:7070")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "status: SERVING" in proc.stdout + proc.stderr


def test_failed_readiness_probe_flag_makes_cart_not_serving():
    with flag_variant("failedReadinessProbe", "on"):
        def not_serving():
            proc = docker("exec", "cart", "/bin/grpc_health_probe", "-addr=localhost:7070")
            return proc if "NOT_SERVING" in proc.stdout + proc.stderr else None

        proc = poll_until(not_serving, "cart health probe to report NOT_SERVING", timeout=60, interval=3)
    assert proc.returncode != 0


def test_cart_health_check_request_is_logged():
    started_at = datetime.now(timezone.utc)
    docker("exec", "cart", "/bin/grpc_health_probe", "-addr=localhost:7070")
    records = wait_for_logs(
        [term("resource.service.name", "cart"), phrase("body", "Received health check request for service"),
         {"range": {"observedTimestamp": {"gte": started_at.isoformat()}}}],
        "cart health check record",
    )
    assert records[0]["body"].startswith("Received health check request for service: ")
    assert records[0].get("eventName") == "cart.health_check.request"


# --- accounting ----------------------------------------------------------------------------------


def accounting_order_records(order_id):
    return wait_for_logs(
        [term("resource.service.name", "accounting"), phrase("body", "Order details:"), phrase("attributes.@OrderResult", order_id)],
        f"accounting 'Order details:' for {order_id}",
    )


def test_accounting_logs_received_order():
    result = checkout()
    assert result.status == 200, result.response.text
    records = accounting_order_records(result.json()["orderId"])
    assert records[0].get("eventName") == "accounting.order.received"


def test_accounting_logs_kafka_connection_at_startup():
    records = wait_for_logs([term("resource.service.name", "accounting"), phrase("body", "Connecting to Kafka")],
                            "accounting 'Connecting to Kafka'", timeout=30)
    assert "Connecting to Kafka: kafka:9092" in docker("logs", "accounting").stdout
    assert records[0]["attributes"].get("servers") == "kafka:9092"
    assert records[0].get("eventName") == "accounting.kafka.connecting"


def test_accounting_stops_cleanly_and_skips_redelivered_orders():
    first = checkout()
    second = checkout()
    assert (first.status, second.status) == (200, 200)
    for order in (first, second):
        accounting_order_records(order.json()["orderId"])

    stop_started = datetime.now(timezone.utc)
    start = time.monotonic()
    docker("stop", "accounting", check=True, timeout=30)
    stop_seconds = time.monotonic() - start
    try:
        exit_code = docker("inspect", "--format", "{{.State.ExitCode}}", "accounting").stdout.strip()
        stop_output = docker_logs("accounting", stop_started)
        reset = kafka_consumer_groups("--group", "accounting", "--reset-offsets", "--to-earliest", "--all-topics",
                                      "--execute")
    finally:
        restart_at = datetime.now(timezone.utc)
        docker("start", "accounting", timeout=60)
        wait_running("accounting")

    assert "Closing consumer" in stop_output, stop_output[-2000:]
    assert exit_code == "0"
    assert stop_seconds < 10, stop_seconds
    assert reset.returncode == 0, reset.stdout + reset.stderr

    since = {"range": {"observedTimestamp": {"gte": restart_at.isoformat()}}}
    duplicates = wait_for_logs([term("resource.service.name", "accounting"),
                                phrase("body", "Duplicate order received, skipping."), since],
                               "accounting duplicate order records", timeout=180)
    assert duplicates[0].get("eventName") == "accounting.order.duplicate_skipped"
    assert search_logs([term("resource.service.name", "accounting"), phrase("body", "Order parsing failed:"), since]) == []


# --- fraud detection -----------------------------------------------------------------------------


def test_fraud_detection_rereads_orders_after_group_is_deleted():
    result = checkout()
    assert result.status == 200, result.response.text
    order_id = result.json()["orderId"]
    docker("stop", "fraud-detection", check=True, timeout=60)
    try:
        deleted = kafka_consumer_groups("--delete", "--group", "fraud-detection")
    finally:
        restart_at = datetime.now(timezone.utc)
        docker("start", "fraud-detection", timeout=60)
        wait_running("fraud-detection")
    assert deleted.returncode == 0, deleted.stdout + deleted.stderr

    poll_until(lambda: f"Consumed record with orderId: {order_id}" in docker_logs("fraud-detection", restart_at),
               f"fraud-detection to consume order {order_id} again", timeout=240, interval=5)
