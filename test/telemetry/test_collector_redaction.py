# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""Collector gateway behaviour: attribute redaction, CORS on the OTLP HTTP
receiver, resource detection, docker_stats metrics, collector log hygiene,
OpAMP status reporting and the Jaeger UI configuration."""

import hashlib
import re
import secrets
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import requests

from conftest import FRONTEND_PROXY_URL, poll_until
from demo_client import (
    agent_page,
    logged_non_identifying_attributes,
    page_attributes,
    docker_logs,
    find_recent_traces,
    get_trace,
    process_tags,
    prom_query,
    prom_series,
    search_logs,
    span_service,
    span_tags,
    term,
)

OTLP_TRACES_URL = f"{FRONTEND_PROXY_URL}/otlp-http/v1/traces"
COLLECTOR_INSTANCE_ID = "00000000-0000-7000-8000-000000000001"
EMAIL = "redaction-test@example.com"


def otlp_value(value):
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    return {"stringValue": value}


def send_span(attributes):
    """Export one span over OTLP/HTTP JSON and return the span as Jaeger stores it."""
    trace_id = secrets.token_hex(16)
    now = time.time_ns()
    body = {
        "resourceSpans": [{
            "resource": {"attributes": [
                {"key": "service.name", "value": {"stringValue": f"test-redaction-{uuid.uuid4()}"}},
            ]},
            "scopeSpans": [{
                "scope": {"name": "telemetry-tests"},
                "spans": [{
                    "traceId": trace_id,
                    "spanId": secrets.token_hex(8),
                    "name": "redaction-probe",
                    "kind": 1,
                    "startTimeUnixNano": str(now - 1_000_000),
                    "endTimeUnixNano": str(now),
                    "attributes": [{"key": k, "value": otlp_value(v)} for k, v in attributes.items()],
                }],
            }],
        }],
    }
    resp = requests.post(OTLP_TRACES_URL, json=body, timeout=15)
    assert resp.status_code == 200, resp.text
    trace = poll_until(lambda: get_trace(trace_id), f"trace {trace_id} in Jaeger", timeout=90, interval=3)
    return span_tags(trace["spans"][0])


@pytest.fixture(scope="module")
def sensitive_span():
    return send_span({
        "password": "hunter2",
        "db.secret.key": "s3cr3t-value",
        "user_password": "letmein",
        "demo.payment.card_pin": "1234",
        "demo.payment.card_number": "4432-8015-6152-0454",
        "demo.order.id": "1234567812345678",
        "note": "4111 1111 1111 1111",
        "user.email": EMAIL,
        "demo.keep": "keep-me",
    })


@pytest.fixture(scope="module")
def plain_span():
    return send_span({"demo.keep": "keep-me", "demo.order.id": "1234567812345678"})


@pytest.mark.parametrize("key", ["password", "db.secret.key", "demo.payment.card_pin", "user_password"])
def test_sensitive_key_is_masked(sensitive_span, key):
    assert sensitive_span.get(key) == "****", sensitive_span


@pytest.mark.parametrize("key,value", [
    ("demo.order.id", "1234567812345678"),
    ("note", "4111 1111 1111 1111"),
    ("demo.keep", "keep-me"),
])
def test_non_sensitive_attribute_passes_through(sensitive_span, key, value):
    assert sensitive_span.get(key) == value, sensitive_span


def test_user_email_replaced_by_sha256_hash(sensitive_span):
    assert "user.email" not in sensitive_span, sensitive_span
    assert sensitive_span.get("user.hash") == hashlib.sha256(EMAIL.encode()).hexdigest(), sensitive_span


def test_card_number_keeps_last_four_digits(sensitive_span):
    assert sensitive_span.get("demo.payment.card_number") == "****-****-****-0454", sensitive_span


def test_card_number_counted_as_ignored(sensitive_span):
    assert sensitive_span.get("redaction.ignored.count") == 1, sensitive_span


def test_masked_count_equals_masked_attributes(sensitive_span):
    masked = [k for k, v in sensitive_span.items() if v == "****"]
    assert len(masked) == 4, sensitive_span
    assert sensitive_span.get("redaction.masked.count") == len(masked), sensitive_span


def test_redaction_key_lists_not_exported(sensitive_span):
    assert "redaction.masked.keys" not in sensitive_span, sensitive_span
    assert "redaction.ignored.keys" not in sensitive_span, sensitive_span


def test_span_without_sensitive_attributes_has_no_masked_count(plain_span):
    assert "redaction.masked.count" not in plain_span, plain_span


def test_otlp_http_cors_preflight_allows_traceparent():
    resp = requests.options(
        OTLP_TRACES_URL,
        headers={
            "Origin": "http://example.com",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "traceparent",
        },
        timeout=10,
    )
    allowed = [h.strip().lower() for h in resp.headers.get("Access-Control-Allow-Headers", "").split(",")]
    assert "traceparent" in allowed, dict(resp.headers)


@pytest.mark.parametrize("service", ["frontend", "cart", "product-catalog"])
def test_spans_carry_host_arch_and_os_description(service):
    traces = find_recent_traces(service, limit=1, lookback="15m")
    assert traces, f"no recent {service} traces"
    trace = traces[0]
    span = next(s for s in trace["spans"] if span_service(trace, s) == service)
    tags = process_tags(trace, span)
    assert tags.get("host.arch"), tags
    assert tags.get("os.description"), tags


def test_collector_target_info_has_host_labels():
    result = prom_query('target_info{service_name="otelcol-contrib"}')
    assert result, "no target_info for otelcol-contrib"
    labels = result[0]["metric"]
    assert labels.get("host_arch"), labels
    assert labels.get("os_description"), labels


@pytest.mark.parametrize("metric", ["container_uptime_seconds", "container_memory_rss_bytes"])
def test_docker_stats_container_metric_present(metric):
    assert prom_series(f'{metric}{{container_name="checkout"}}', lookback_seconds=900), \
        f'no {metric}{{container_name="checkout"}} series in the last 15 minutes'


def test_collector_logs_have_no_flat_otelcol_signal_scope_attribute():
    logs = search_logs([term("resource.service.name", "otelcol-contrib")], size=1000)
    assert logs, "no otelcol-contrib logs in OpenSearch"
    flat = [log for log in logs if "otelcol.signal" in log.get("instrumentationScope", {}).get("attributes", {})]
    assert not flat, flat[0]
    renamed = [log for log in logs if "otelcol_signal" in log.get("instrumentationScope", {}).get("attributes", {})]
    assert renamed, "no collector log carries the renamed otelcol_signal scope attribute"


def test_opamp_server_logs_collector_capabilities():
    since_ts = datetime.now(timezone.utc) - timedelta(days=1)
    compact_id = COLLECTOR_INSTANCE_ID.replace("-", "")
    lines = [
        line for line in docker_logs("opamp-server", since_ts).splitlines()
        if f"InstanceUid={compact_id}" in line or f"InstanceUid={COLLECTOR_INSTANCE_ID}" in line
    ]
    assert lines, "opamp-server never logged the collector instance"
    # Capabilities=[A|B|C] reported by the agent (AgentToServer lines only).
    reported = set()
    for line in lines:
        if "AgentToServer" in line:
            match = re.search(r"Capabilities=\[([^\]]*)\]", line)
            if match:
                reported.update(match.group(1).split("|"))
    for capability in ("ReportsEffectiveConfig", "ReportsHealth", "ReportsAvailableComponents"):
        assert capability in reported, reported


def test_jaeger_ui_uses_opentelemetry_terms():
    resp = requests.get(f"{FRONTEND_PROXY_URL}/jaeger/ui/", timeout=15)
    assert resp.status_code == 200
    # JAEGER_CONFIG = {...}; assignment in the embedded UI config script.
    match = re.search(r"JAEGER_CONFIG\s*=\s*(\{.*?\});", resp.text)
    assert match, "JAEGER_CONFIG object not found on /jaeger/ui/"
    assert re.search(r'"useOpenTelemetryTerms"\s*:\s*true', match.group(1)), match.group(1)


@pytest.fixture(scope="module")
def collector_agent_page():
    return agent_page(COLLECTOR_INSTANCE_ID)


@pytest.mark.parametrize("key,value", [
    ("deployment.environment.name", "demo"),
    ("demo.collector.role", "gateway"),
])
def test_collector_agent_page_shows_non_identifying_attribute(collector_agent_page, key, value):
    assert page_attributes(collector_agent_page).get(key) == value
    assert logged_non_identifying_attributes(COLLECTOR_INSTANCE_ID).get(key) == value


@pytest.mark.parametrize("fragment", ["otlp_grpc/jaeger:", "redaction:"])
def test_collector_agent_page_shows_effective_config(collector_agent_page, fragment):
    match = re.search(r"Current Effective Configuration:.*?<code[^>]*>(.*?)</code>", collector_agent_page, re.S)
    assert match, "effective configuration block missing"
    assert fragment in match.group(1)
