# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""Grafana dashboards and datasources, read through the Grafana HTTP API."""

import re
from urllib.parse import parse_qs, urlparse

import pytest
import requests

from conftest import poll_until
from demo_client import GRAFANA_URL, prom_query

SELF_OBS = "self-observability"
EVENTS = "otel-demo-events-by-name"
DEMO = "W2gX2zHVk"
LINUX = "otel-demo-hostmetrics"


def grafana_get(path):
    def fetch():
        r = requests.get(f"{GRAFANA_URL}/api/{path}", timeout=15)
        return [r] if r.status_code < 500 else None

    resp = poll_until(fetch, f"Grafana /api/{path} to answer without a 5xx", timeout=30, interval=2)[0]
    assert resp.status_code == 200, f"GET /api/{path} answered {resp.status_code}: {resp.text[:200]}"
    return resp.json()


def dashboard(uid):
    return grafana_get(f"dashboards/uid/{uid}")["dashboard"]


def all_panels(dash):
    out = []
    for panel in dash.get("panels", []):
        out.append(panel)
        out.extend(panel.get("panels", []))
    return out


def panel(dash, title):
    matches = [p for p in all_panels(dash) if p.get("title") == title]
    assert matches, f"no panel titled {title!r} in {dash['title']}: {[p.get('title') for p in all_panels(dash)]}"
    return matches[0]


def variable(dash, name):
    matches = [v for v in dash.get("templating", {}).get("list", []) if v.get("name") == name]
    assert matches, f"no variable {name!r} in {dash['title']}"
    return matches[0]


def exprs(p):
    return [t.get("expr", "") for t in p.get("targets", [])]


def queries(p):
    return [t.get("query", "") for t in p.get("targets", [])]


def selector_labels(expr, metric):
    """Label matcher strings of every `metric{...}` selector in expr."""
    # metric name followed by its {label matchers} block.
    return re.findall(rf"\b{re.escape(metric)}\{{([^}}]*)\}}", expr)


def squash(text):
    # Drop all whitespace so formatting differences don't matter.
    return re.sub(r"\s+", "", text)


def organize(p):
    for t in p.get("transformations", []):
        if t["id"] == "organize":
            return t["options"]
    return {}


def displayed_columns(p):
    """Column names of a table panel after its organize transformation, in order."""
    opts = organize(p)
    order = sorted(opts.get("indexByName", {}).items(), key=lambda kv: kv[1])
    excluded = {k for k, v in opts.get("excludeByName", {}).items() if v}
    rename = opts.get("renameByName", {})
    return [rename.get(field) or field for field, _ in order if field not in excluded]


def substitute(expr, **variables):
    for name, value in variables.items():
        expr = expr.replace(f"${{{name}}}", value).replace(f"${name}", value)
    return expr.replace("$__rate_interval", "5m")


# --- Self-Observability --------------------------------------------------------------------------


@pytest.mark.parametrize("title", ["Spans processed successfully", "LogRecords processed successfully"])
def test_self_observability_has_processed_stat_panel(title):
    assert panel(dashboard(SELF_OBS), title)["type"] == "stat"


@pytest.mark.parametrize(
    "title,metric",
    [
        ("Spans processed successfully", "otel_sdk_processor_span_processed_total"),
        ("LogRecords processed successfully", "otel_sdk_processor_log_processed_total"),
        ("Spans exported", "otel_sdk_exporter_span_exported_total"),
    ],
)
def test_self_observability_stat_queries_success_counter(title, metric):
    p = panel(dashboard(SELF_OBS), title)
    assert p["type"] == "stat"
    selectors = [s for e in exprs(p) for s in selector_labels(e, metric)]
    assert selectors, f"{title} does not query {metric}: {exprs(p)}"
    for labels in selectors:
        assert 'error_type=""' in squash(labels), f"{title} selector {metric}{{{labels}}} lacks error_type=\"\""


@pytest.mark.parametrize("title", ["Spans processed successfully", "LogRecords processed successfully"])
def test_self_observability_processed_description_is_processor_throughput(title):
    description = panel(dashboard(SELF_OBS), title).get("description", "")
    assert "processor throughput" in description, description
    assert "not successful export" in description, description


def test_self_observability_spans_processed_query_returns_data():
    expr = exprs(panel(dashboard(SELF_OBS), "Spans processed successfully"))[0]
    query = substitute(expr, service_name=".*", service=".*")

    def check():
        result = prom_query(query)
        return result and float(result[0]["value"][1]) > 0

    poll_until(check, f"data for {query}", timeout=120, interval=10)


def test_self_observability_rows_and_service_variable():
    dash = dashboard(SELF_OBS)
    rows = [p["title"] for p in all_panels(dash) if p.get("type") == "row"]
    for row in ["Overview", "Span pipeline", "Log pipeline", "Metric pipeline"]:
        assert row in rows, f"row {row!r} missing from {rows}"
    services = [v for v in dash["templating"]["list"] if v.get("label") == "Service"]
    assert services, "no variable labelled Service"
    var = services[0]
    assert var.get("multi") is True
    query = var["query"]["query"] if isinstance(var["query"], dict) else var["query"]
    assert squash(query) == 'label_values({__name__=~"otel_sdk_.+"},service_name)', query


def test_self_observability_export_errors_sums_failed_exports():
    expr = squash(exprs(panel(dashboard(SELF_OBS), "Export errors"))[0])
    terms = expr.split("+")
    metrics = [
        "otel_sdk_exporter_span_exported_total",
        "otel_sdk_exporter_log_exported_total",
        "otel_sdk_exporter_metric_data_point_exported_total",
    ]
    for metric in metrics:
        matching = [t for t in terms if f"rate({metric}{{" in t]
        assert matching, f"Export errors does not add the rate of {metric}: {expr}"
        for t in matching:
            assert t.startswith("sum(rate("), t
            assert 'error_type!=""' in t, t


def test_self_observability_services_reporting_counts_distinct_services():
    p = panel(dashboard(SELF_OBS), "Services reporting")
    expr = squash(exprs(p)[0])
    # count( group by (service_name) ( {__name__=~"otel_sdk_.+" ...} ) )
    assert re.fullmatch(r'count\(groupby\(service_name\)\(\{__name__=~"otel_sdk_\.\+"[^}]*\}\)\)', expr), expr


def test_self_observability_sdk_components_table():
    p = panel(dashboard(SELF_OBS), "SDK components reporting")
    assert p["type"] == "table"
    expr = squash(exprs(p)[0])
    # group by (<labels>) ({<matchers>})
    match = re.fullmatch(r"groupby\(([^)]*)\)\(\{([^}]*)\}\)", expr)
    assert match, expr
    assert match.group(1).split(",") == ["service_name", "otel_component_type", "otel_component_name"]
    matchers = match.group(2).split(",")
    assert '__name__=~"otel_sdk_.+"' in matchers
    assert 'otel_component_type!=""' in matchers
    opts = organize(p)
    columns = [f for f, _ in sorted(opts["indexByName"].items(), key=lambda kv: kv[1])]
    assert columns == ["service_name", "otel_component_type", "otel_component_name"]


# --- Events by Name ------------------------------------------------------------------------------


def test_events_table_description():
    p = panel(dashboard(EVENTS), "Top Event Names by Volume")
    assert p.get("description") == "Events grouped by service and EventName, ordered by volume."


def test_events_table_column_order():
    p = panel(dashboard(EVENTS), "Top Event Names by Volume")
    assert displayed_columns(p)[:3] == ["Service", "Event Name", "Events"]


def test_events_query_groups_by_service_and_event_name():
    query = queries(panel(dashboard(EVENTS), "Top Event Names by Volume"))[0]
    # "stats <aggregation> by <group-by fields>" on one line.
    match = re.search(r"\|\s*stats\s+[^\n|]*\bby\s+([^\n|]+)", query)
    assert match, query
    assert [f.strip() for f in match.group(1).split(",")] == ["resource.service.name", "eventName"]


@pytest.mark.parametrize(
    "name,label,field",
    [
        ("service", "Service", "resource.service.name"),
        ("event_name", "Event Name", "eventName"),
        ("severity", "Severity", "severity.text"),
    ],
)
def test_events_variable(name, label, field):
    var = variable(dashboard(EVENTS), name)
    assert var.get("label") == label
    assert var.get("multi") is True
    assert var.get("includeAll") is True
    assert var["current"]["value"] in (["$__all"], "$__all"), var["current"]
    query = var["query"]["query"] if isinstance(var["query"], dict) else var["query"]
    # "field":"<name>" or "<name>.keyword" in the terms lookup.
    assert re.search(rf'"field"\s*:\s*"{re.escape(field)}(\.keyword)?"', query), query


def test_events_table_filters_by_variables_and_limits_rows():
    query = queries(panel(dashboard(EVENTS), "Top Event Names by Volume"))[0]
    for field, var in [("resource.service.name", "service"), ("eventName", "event_name"), ("severity.text", "severity")]:
        # "where <field> in (${<var>...})"
        assert re.search(rf"where\s+{re.escape(field)}\s+in\s+\(\$\{{{var}(:[a-z]+)?\}}\)", query), (field, query)
    # trailing "head N" clause
    head = re.search(r"\|\s*head\s+(\d+)\s*$", query.strip())
    assert head and int(head.group(1)) <= 20, query


def test_events_timeseries_splits_by_top_five_event_names():
    p = panel(dashboard(EVENTS), "Event Volume Over Time (Top Event Names)")
    assert p["type"] == "timeseries"
    target = p["targets"][0]
    terms = [b for b in target.get("bucketAggs", []) if b["type"] == "terms"]
    assert len(terms) == 1, target.get("bucketAggs")
    assert terms[0]["field"] in ("eventName", "eventName.keyword")
    settings = terms[0]["settings"]
    assert str(settings.get("size")) == "5"
    assert settings.get("order") == "desc" and settings.get("orderBy") == "_count"
    assert [m["type"] for m in target["metrics"]] == ["count"]


# --- Demo Dashboard ------------------------------------------------------------------------------


def test_demo_trace_id_textbox_variable():
    var = variable(dashboard(DEMO), "traceId")
    assert var["type"] == "textbox"
    assert var.get("label") == "Trace ID"
    assert var.get("query", "") == ""
    assert var.get("current", {}).get("value", "") == ""


def test_demo_service_variable_is_multi_with_all():
    var = variable(dashboard(DEMO), "service")
    assert var.get("multi") is True
    assert var.get("includeAll") is True


@pytest.mark.parametrize("title", ["Requests Rate by Span Name", "Error Rate by Span Name", "Average Duration by Span Name"])
def test_demo_span_metrics_panel_filters_by_service_regex(title):
    for expr in exprs(panel(dashboard(DEMO), title)):
        assert 'service_name=~"(${service:regex})"' in expr, expr


@pytest.mark.parametrize("title", ["Log Records by Severity", "Log Records (100 recent entries)"])
def test_demo_log_panel_filters_by_service_and_trace_id(title):
    query = queries(panel(dashboard(DEMO), title))[0]
    assert "resource.service.name in (${service:singlequote})" in query, query
    assert squash('where (traceId="${traceId}" or "${traceId}" = "")') in squash(query), query


def test_demo_recommendations_rate_uses_demo_metric():
    expr = " ".join(exprs(panel(dashboard(DEMO), "Recommendations Rate")))
    assert selector_labels(expr, "demo_recommendation_requests_total") == ['recommendation_type="catalog"'], expr
    assert "app_recommendations_counter_total" not in expr


def test_prometheus_exemplar_link_opens_demo_dashboard_logs():
    ds = grafana_get("datasources/uid/webstore-metrics")
    links = [d for d in ds["jsonData"].get("exemplarTraceIdDestinations", [])
             if d.get("urlDisplayLabel") == "View in Logs (OpenSearch)"]
    assert links, ds["jsonData"].get("exemplarTraceIdDestinations")
    link = links[0]
    assert link["name"] == "trace_id"
    url = urlparse(link["url"])
    assert f"/d/{DEMO}/" in url.path, link["url"]
    params = parse_qs(url.query)
    assert params.get("var-service") == ["All"], link["url"]
    assert params.get("var-traceId") == ["${__value.raw}"], link["url"]


def test_cart_exemplars_dashboard_uses_demo_cart_metrics():
    found = [d for d in grafana_get("search?query=Cart%20Service%20Exemplars") if d["title"] == "Cart Service Exemplars"]
    assert found, "no Cart Service Exemplars dashboard"
    all_exprs = " ".join(e for p in all_panels(dashboard(found[0]["uid"])) for e in exprs(p))
    assert "demo_cart_get_cart_latency_seconds_bucket" in all_exprs
    assert "demo_cart_add_item_latency_seconds_bucket" in all_exprs
    assert "app_cart_" not in all_exprs


# --- Linux ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title,columns",
    [
        ("Host Metadata", ["Hostname", "Architecture", "OS Type", "OS Description"]),
        ("CPU Metadata", ["CPU Vendor", "CPU Family", "Model ID", "Model Name", "L2 Cache", "Stepping"]),
    ],
)
def test_linux_metadata_table(title, columns):
    p = panel(dashboard(LINUX), title)
    assert p["type"] == "table"
    expr = exprs(p)[0]
    labels = selector_labels(expr, "target_info")
    assert labels and 'service_name="otelcol-contrib"' in labels[0], expr
    fields = []
    for t in p.get("transformations", []):
        if t["id"] == "filterFieldsByName":
            fields = t["options"]["include"]["pattern"].split("|")
    rename = organize(p).get("renameByName", {})
    shown = [rename.get(f, f) for f in fields]
    assert sorted(shown) == sorted(columns), shown
