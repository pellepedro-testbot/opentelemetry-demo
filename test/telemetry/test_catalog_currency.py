# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""Product-catalog and currency services: the lock-contention scenario,
database grants, span and log attributes, metrics, OpAMP registration and
shutdown on signals."""

import time
from datetime import datetime, timezone

import pytest
import requests

from conftest import FRONTEND_PROXY_URL
from demo_client import (
    agent_page_for,
    docker,
    docker_logs,
    flag_variant,
    new_user_id,
    opamp_log_lines,
    phrase,
    poll_until,
    prom_query,
    prom_series,
    span_events,
    span_tags,
    term,
    traced_get,
    wait_for_logs,
    wait_for_span,
    wait_healthy,
)

LOCK_QUERY = (
    "select r.rolname from pg_locks l join pg_stat_activity a on a.pid = l.pid "
    "join pg_roles r on r.oid = a.usesysid "
    "where l.relation = 'catalog.products'::regclass and l.mode = 'AccessExclusiveLock' and l.granted"
)


def psql(sql):
    proc = docker("exec", "astronomy-db", "psql", "-U", "postgres", "-d", "astronomy_db", "-Atc", sql)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def lock_holders():
    return [line for line in psql(LOCK_QUERY).splitlines() if line]


def timed_get(path, params=None, timeout=30):
    start = time.monotonic()
    resp = requests.get(f"{FRONTEND_PROXY_URL}{path}", params=params, timeout=timeout)
    return resp, time.monotonic() - start


# --- database ------------------------------------------------------------------------------------


def test_astronomy_user_can_update_products():
    assert psql("select has_table_privilege('astronomy_user', 'catalog.products', 'UPDATE')") == "t"


def test_astronomy_user_cannot_delete_products():
    assert psql("select has_table_privilege('astronomy_user', 'catalog.products', 'DELETE')") == "f"


def test_reviews_schema_is_gone():
    assert psql("select to_regclass('reviews.productreviews')") == ""
    assert psql("select to_regclass('catalog.products')") == "catalog.products"


def test_no_exclusive_lock_while_scenario_is_off():
    assert lock_holders() == []


# --- lock contention scenario --------------------------------------------------------------------


@pytest.fixture(scope="module")
def lock_scenario():
    """Turn productCatalogLockContention on, observe the stack while the lock is held, turn it off."""
    started_at = datetime.now(timezone.utc)
    seen = {}
    with flag_variant("productCatalogLockContention", "on"):
        start = time.monotonic()
        try:
            seen["holders"] = poll_until(lock_holders, "ACCESS EXCLUSIVE lock on catalog.products", timeout=40, interval=1)
        except AssertionError:
            seen["holders"] = []
        seen["lock_after"] = time.monotonic() - start
        if seen["holders"]:
            seen["currency"] = timed_get("/api/currency")
            seen["cart"] = timed_get("/api/cart", params={"sessionId": new_user_id()})
            seen["product"] = timed_get("/api/products/OLJCESPC7Z", timeout=40)
    off_at = time.monotonic()

    def released():
        if lock_holders():
            return None
        resp, elapsed = timed_get("/api/products/OLJCESPC7Z")
        return (resp, elapsed) if resp.status_code == 200 and elapsed < 1 else None

    try:
        seen["after_off"] = poll_until(released, "lock released and product served", timeout=60, interval=2)
    except AssertionError:
        seen["after_off"] = None
    seen["release_seconds"] = time.monotonic() - off_at
    seen["started_at"] = started_at
    return seen


def test_lock_is_granted_within_25_seconds(lock_scenario):
    assert lock_scenario["holders"], "no ACCESS EXCLUSIVE lock on catalog.products appeared"
    assert lock_scenario["lock_after"] <= 25, lock_scenario["lock_after"]


def test_lock_is_held_by_astronomy_user(lock_scenario):
    assert lock_scenario["holders"], "no ACCESS EXCLUSIVE lock on catalog.products appeared"
    assert set(lock_scenario["holders"]) == {"astronomy_user"}


def test_currency_answers_while_lock_is_held(lock_scenario):
    resp, elapsed = lock_scenario["currency"]
    assert resp.status_code == 200 and elapsed < 1, (resp.status_code, elapsed)


def test_empty_cart_answers_while_lock_is_held(lock_scenario):
    resp, elapsed = lock_scenario["cart"]
    assert resp.status_code == 200 and elapsed < 1, (resp.status_code, elapsed)


def test_product_stalls_while_lock_is_held(lock_scenario):
    resp, elapsed = lock_scenario["product"]
    assert (resp.status_code == 504 and elapsed >= 10) or elapsed >= 15, (resp.status_code, elapsed)


def test_lock_ends_within_60_seconds_of_flag_off(lock_scenario):
    assert lock_scenario["after_off"], "lock still held or product not served within 60s of turning the flag off"
    assert lock_scenario["release_seconds"] <= 60


def test_lock_scenario_is_logged(lock_scenario):
    message = "lock contention scenario active: holding ACCESS EXCLUSIVE lock on catalog.products"
    wait_for_logs([term("resource.service.name", "product-catalog"), phrase("body", message),
                   {"range": {"observedTimestamp": {"gte": lock_scenario["started_at"].isoformat()}}}],
                  "lock contention record in OpenSearch")


# --- product-catalog telemetry -------------------------------------------------------------------


def test_get_product_span_carries_demo_attributes():
    resp, trace_id = traced_get("/api/products/66VCHSJNUP")
    assert resp.status_code == 200
    tags = span_tags(wait_for_span(trace_id, "product-catalog", "oteldemo.ProductCatalogService/GetProduct")[1])
    assert tags.get("demo.product.id") == "66VCHSJNUP"
    assert tags.get("demo.product.name") == resp.json()["name"]
    assert "app.product.id" not in tags and "app.product.name" not in tags


def test_list_products_span_counts_products():
    resp, trace_id = traced_get("/api/products")
    assert resp.status_code == 200
    tags = span_tags(wait_for_span(trace_id, "product-catalog", "oteldemo.ProductCatalogService/ListProducts")[1])
    assert tags.get("demo.product.count") == len(resp.json())
    assert "app.products.count" not in tags


def test_product_found_log_carries_demo_attributes():
    resp, trace_id = traced_get("/api/products/66VCHSJNUP")
    assert resp.status_code == 200
    records = wait_for_logs([term("resource.service.name", "product-catalog"), term("traceId", trace_id),
                             phrase("body", "Product Found")], "product-catalog 'Product Found' record")
    attrs = records[0]["attributes"]
    assert attrs.get("demo.product.id") == "66VCHSJNUP" and attrs.get("demo.product.name")
    assert "app.product.id" not in attrs and "app.product.name" not in attrs


def test_get_product_span_records_flag_evaluation():
    resp, trace_id = traced_get("/api/products/66VCHSJNUP")
    assert resp.status_code == 200
    span = wait_for_span(trace_id, "product-catalog", "oteldemo.ProductCatalogService/GetProduct")[1]
    evaluations = [fields for name, fields in span_events(span) if name == "feature_flag.evaluation"]
    matching = [f for f in evaluations if f.get("feature_flag.key") == "productCatalogFailure"]
    assert matching, span_events(span)
    assert str(matching[0].get("feature_flag.result.value")).lower() == "false"


def test_catalog_query_carries_traceparent_comment():
    # pg_stat_activity keeps each connection's last query, which other traffic soon replaces,
    # so look right after each request and retry a few times.
    seen = []
    for _ in range(20):
        resp, trace_id = traced_get("/api/products/66VCHSJNUP")
        assert resp.status_code == 200
        queries = psql(
            "select query from pg_stat_activity where usename = 'astronomy_user' and query like '%catalog.products%'")
        seen.append(queries)
        if f"traceparent='00-{trace_id}-" in queries:
            break
    else:
        pytest.fail(f"no catalog.products query carried this request's traceparent; last seen: {seen[-1]}")
    wait_for_span(trace_id, "product-catalog", "oteldemo.ProductCatalogService/GetProduct")


def test_product_catalog_stops_cleanly_and_registers_with_opamp_again():
    old_instance, _ = agent_page_for("product-catalog")
    start = time.monotonic()
    proc = docker("stop", "product-catalog", timeout=30)
    elapsed = time.monotonic() - start
    exit_code = docker("inspect", "--format", "{{.State.ExitCode}}", "product-catalog").stdout.strip()
    restarted_at = datetime.now(timezone.utc)
    docker("start", "product-catalog", timeout=60)
    wait_healthy("product-catalog")
    assert proc.returncode == 0, proc.stderr
    assert exit_code == "0"
    assert elapsed < 8, elapsed

    def registered():
        instance, _ = agent_page_for("product-catalog")
        return opamp_log_lines(instance, restarted_at)

    assert poll_until(registered, "product-catalog to register with OpAMP after restart", timeout=90, interval=5)
    assert old_instance


# --- currency ------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def currency_spans():
    resp, supported = traced_get("/api/currency")
    assert resp.status_code == 200
    resp, convert = traced_get("/api/products", params={"currencyCode": "EUR"})
    assert resp.status_code == 200
    return {
        "GetSupportedCurrencies": span_tags(wait_for_span(supported, "currency", "oteldemo.CurrencyService/GetSupportedCurrencies")[1]),
        "Convert": span_tags(wait_for_span(convert, "currency", "oteldemo.CurrencyService/Convert")[1]),
        "convert_trace": convert,
        "supported_trace": supported,
    }


@pytest.mark.parametrize("method", ["GetSupportedCurrencies", "Convert"])
def test_currency_span_uses_new_rpc_attributes(currency_spans, method):
    tags = currency_spans[method]
    assert tags.get("rpc.system.name") == "grpc"
    assert tags.get("rpc.response.status_code") == "OK"
    assert tags.get("rpc.method") == f"oteldemo.CurrencyService/{method}"


@pytest.mark.parametrize("method", ["GetSupportedCurrencies", "Convert"])
@pytest.mark.parametrize("old", ["rpc.service", "rpc.system", "rpc.grpc.status_code"])
def test_currency_span_drops_old_rpc_attributes(currency_spans, method, old):
    assert old not in currency_spans[method]


def test_convert_span_carries_exchange_attributes(currency_spans):
    tags = currency_spans["Convert"]
    assert (tags.get("demo.exchange.from"), tags.get("demo.exchange.to")) == ("USD", "EUR")
    assert "app.currency.conversion.from" not in tags and "app.currency.conversion.to" not in tags


def test_conversion_counter_is_renamed(currency_spans):
    poll_until(lambda: prom_query('demo_exchange_conversions_counter_total{demo_exchange_to="EUR"}'),
               "demo_exchange_conversions_counter_total for EUR")
    assert prom_series('{__name__=~"app_currency_counter.*"}') == []


def test_conversion_log_event_carries_currencies(currency_spans):
    records = wait_for_logs([term("resource.service.name", "currency"), term("traceId", currency_spans["convert_trace"]),
                             term("eventName", "currency.conversion")], "currency.conversion record")
    record = records[0]
    assert record["body"] == "conversion successful"
    assert (record["attributes"].get("currency.from"), record["attributes"].get("currency.to")) == ("USD", "EUR")


def test_supported_currencies_log_event(currency_spans):
    records = wait_for_logs([term("resource.service.name", "currency"), term("traceId", currency_spans["supported_trace"]),
                             phrase("body", "GetSupportedCurrencies successful")], "GetSupportedCurrencies record")
    assert records[0].get("eventName") == "currency.get_supported_currencies"


def server_started_records():
    return wait_for_logs([term("resource.service.name", "currency"), phrase("body", "Currency Server started")],
                         "currency start-up record", timeout=30)


def test_currency_logs_server_started():
    assert server_started_records()[0].get("eventName") == "currency.server.started"


def test_currency_server_started_carries_address():
    assert server_started_records()[0]["attributes"].get("server.address") == "0.0.0.0:7001"


@pytest.mark.parametrize("signal", ["SIGTERM", "SIGINT"])
def test_currency_shuts_down_on_signal(signal):
    started_at = datetime.now(timezone.utc)
    start = time.monotonic()
    if signal == "SIGTERM":
        proc = docker("stop", "currency", timeout=30)
    else:
        proc = docker("kill", "--signal", "SIGINT", "currency", timeout=30)
        poll_until(lambda: docker("inspect", "--format", "{{.State.Running}}", "currency").stdout.strip() == "false",
                   "currency to exit on SIGINT", timeout=15, interval=0.5)
    elapsed = time.monotonic() - start
    exit_code = docker("inspect", "--format", "{{.State.ExitCode}}", "currency").stdout.strip()
    output = docker_logs("currency", started_at)
    docker("start", "currency", timeout=60)
    wait_healthy("currency")
    assert proc.returncode == 0, proc.stderr
    assert f"Received {signal}, shutting down Currency Server" in output, output
    assert exit_code == "0"
    if signal == "SIGTERM":
        assert elapsed < 9, elapsed
    records = wait_for_logs(
        [term("resource.service.name", "currency"), phrase("body", f"Received {signal}, shutting down Currency Server"),
         {"range": {"observedTimestamp": {"gte": started_at.isoformat()}}}],
        "currency shutdown record in OpenSearch",
    )
    assert records[0].get("eventName") == "currency.server.stopping"
