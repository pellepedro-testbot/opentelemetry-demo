# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""OpAMP status reporting of the cart and product-catalog services, as shown
by the OpAMP server UI and logs and matched against their spans in Jaeger."""

import re

import requests

from demo_client import (
    OPAMP_URL,
    agent_page_for,
    find_recent_traces,
    logged_non_identifying_attributes,
    opamp_log_lines,
    page_attributes,
    process_tags,
    span_service,
)


def jaeger_resource(service):
    traces = find_recent_traces(service, limit=1, lookback="15m")
    assert traces, f"no recent {service} traces in Jaeger"
    trace = traces[0]
    span = next(s for s in trace["spans"] if span_service(trace, s) == service)
    return process_tags(trace, span)


def test_cart_agent_instance_id_matches_span_resource():
    _, page = agent_page_for("cart")
    attributes = page_attributes(page)
    assert attributes.get("service.name") == "cart"
    assert attributes.get("service.instance.id")
    assert attributes["service.instance.id"] == jaeger_resource("cart").get("service.instance.id")


def test_cart_agent_reports_service_criticality_high():
    instance_id, page = agent_page_for("cart")
    assert page_attributes(page).get("service.criticality") == "high"
    assert logged_non_identifying_attributes(instance_id).get("service.criticality") == "high"


def test_product_catalog_instance_id_matches_opamp_instance_id():
    instance_id, _ = agent_page_for("product-catalog")
    assert jaeger_resource("product-catalog").get("service.instance.id") == instance_id.replace("-", "")


def test_product_catalog_reports_health_capability():
    instance_id, _ = agent_page_for("product-catalog")
    reported = set()
    for line in opamp_log_lines(instance_id):
        # Capabilities=[A|B] reported by the agent.
        match = re.search(r"Capabilities=\[([^\]]*)\]", line)
        if match:
            reported.update(match.group(1).split("|"))
    assert "ReportsHealth" in reported, reported


def test_agents_list_names_product_catalog():
    resp = requests.get(f"{OPAMP_URL}/", timeout=15)
    assert resp.status_code == 200
    # Text of each table cell on the agents list.
    cells = [cell.strip() for cell in re.findall(r"<td[^>]*>(?:<a[^>]*>)?([^<]*)", resp.text)]
    assert "product-catalog" in cells, cells
