# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""SDK self-observability metrics and the recommendation request counter in
Prometheus."""

import pytest
import requests

from conftest import FRONTEND_PROXY_URL, poll_until
from demo_client import prom_query, prom_series, prom_value

SDK_METRICS = [
    ("checkout", "otel_sdk_span_started_total"),
    ("checkout", "otel_sdk_processor_span_processed_total"),
    ("checkout", "otel_sdk_exporter_span_exported_total"),
    ("product-catalog", "otel_sdk_span_started_total"),
    ("product-catalog", "otel_sdk_processor_span_processed_total"),
    ("product-catalog", "otel_sdk_exporter_span_exported_total"),
    ("recommendation", "otel_sdk_span_started_total"),
    ("recommendation", "otel_sdk_processor_span_processed_total"),
    ("load-generator", "otel_sdk_processor_span_processed_total"),
    ("load-generator", "otel_sdk_log_created_total"),
    ("ad", "otel_sdk_span_started_total"),
    ("fraud-detection", "otel_sdk_span_started_total"),
]


@pytest.mark.parametrize("service,metric", SDK_METRICS, ids=[f"{s}-{m}" for s, m in SDK_METRICS])
def test_service_reports_sdk_metric(service, metric):
    query = f'{metric}{{service_name="{service}"}}'
    poll_until(lambda: prom_query(query), f"{query} in Prometheus", timeout=120, interval=5)


def test_legacy_recommendations_counter_absent():
    assert prom_series("demo_recommendation_requests_recommendations_total") == []


def test_recommendation_requests_counter_exists():
    poll_until(lambda: prom_query("demo_recommendation_requests_total"), "demo_recommendation_requests_total",
               timeout=120, interval=5)


def test_recommendation_requests_counter_grows():
    before = prom_value("sum(demo_recommendation_requests_total)")
    for _ in range(5):
        resp = requests.get(f"{FRONTEND_PROXY_URL}/api/recommendations", params={"productIds": "OLJCESPC7Z"},
                            timeout=15)
        assert resp.status_code == 200, resp.text
    poll_until(lambda: prom_value("sum(demo_recommendation_requests_total)") > before,
               f"demo_recommendation_requests_total to grow past {before}", timeout=120, interval=5)
