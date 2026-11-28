# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""Helpers that drive the demo through the frontend proxy and read back the
telemetry the request produced from Jaeger, OpenSearch, Prometheus and the
container logs."""

import contextlib
import copy
import html
import json
import os
import re
import secrets
import shutil
import subprocess
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import requests

from conftest import (
    FRONTEND_PROXY_URL,
    JAEGER_URL,
    OPENSEARCH_URL,
    PROMETHEUS_URL,
    poll_until,
)

GRAFANA_URL = os.environ.get("GRAFANA_URL", f"{FRONTEND_PROXY_URL}/grafana")
FLAGS_URL = f"{FRONTEND_PROXY_URL}/feature"
FLAGSERVICE_URL = f"{FRONTEND_PROXY_URL}/flagservice"

VALID_CARD = "4432-8015-6152-0454"
VALID_EMAIL = "someone@example.com"

ADDRESS_US = {
    "streetAddress": "1600 Amphitheatre Parkway",
    "city": "Mountain View",
    "state": "CA",
    "country": "US",
    "zipCode": "94043",
}


def new_trace_context():
    """Return (trace_id, traceparent header value) for a new sampled trace."""
    trace_id = secrets.token_hex(16)
    return trace_id, f"00-{trace_id}-{secrets.token_hex(8)}-01"


def new_user_id():
    return f"telemetry-test-{uuid.uuid4()}"


def order_request(user_id, card_number=VALID_CARD, expiration_year=2030, address=None, email=VALID_EMAIL, currency="USD"):
    return {
        "userId": user_id,
        "userCurrency": currency,
        "email": email,
        "address": dict(address or ADDRESS_US),
        "creditCard": {
            "creditCardNumber": card_number,
            "creditCardCvv": 672,
            "creditCardExpirationYear": expiration_year,
            "creditCardExpirationMonth": 1,
        },
    }


def add_to_cart(user_id, product_id="LS4PSXUNUM", quantity=1, headers=None):
    resp = requests.post(
        f"{FRONTEND_PROXY_URL}/api/cart",
        json={"userId": user_id, "item": {"productId": product_id, "quantity": quantity}},
        headers=headers or {},
        timeout=15,
    )
    resp.raise_for_status()
    return resp


def get_cart(user_id, headers=None):
    return requests.get(
        f"{FRONTEND_PROXY_URL}/api/cart",
        params={"sessionId": user_id, "currencyCode": "USD"},
        headers=headers or {},
        timeout=15,
    )


def empty_cart(user_id, headers=None):
    return requests.delete(
        f"{FRONTEND_PROXY_URL}/api/cart",
        json={"userId": user_id},
        headers=headers or {},
        timeout=15,
    )


class Checkout:
    """One POST /api/checkout, with the trace id it was sent under."""

    def __init__(self, user_id, response, trace_id, elapsed, started_at):
        self.user_id = user_id
        self.response = response
        self.trace_id = trace_id
        self.elapsed = elapsed
        self.started_at = started_at

    @property
    def status(self):
        return self.response.status_code

    def json(self):
        return self.response.json()


def checkout(user_id=None, product_id="LS4PSXUNUM", quantity=1, seed=True, body=None, baggage=None,
             currency_code="USD", timeout=30, **order_kwargs):
    """Seed a cart (unless seed=False) and POST /api/checkout under a new trace."""
    user_id = user_id or new_user_id()
    if seed:
        add_to_cart(user_id, product_id, quantity)
    trace_id, traceparent = new_trace_context()
    headers = {"traceparent": traceparent}
    if baggage:
        headers["baggage"] = baggage
    payload = body if body is not None else order_request(user_id, **order_kwargs)
    started_at = datetime.now(timezone.utc)
    start = time.monotonic()
    resp = requests.post(
        f"{FRONTEND_PROXY_URL}/api/checkout",
        params={"currencyCode": currency_code},
        json=payload,
        headers=headers,
        timeout=timeout,
    )
    return Checkout(user_id, resp, trace_id, time.monotonic() - start, started_at)


def traced_get(path, params=None, headers=None, timeout=30):
    """GET a frontend-proxy path under a new trace; returns (response, trace_id)."""
    trace_id, traceparent = new_trace_context()
    all_headers = {"traceparent": traceparent}
    all_headers.update(headers or {})
    resp = requests.get(f"{FRONTEND_PROXY_URL}{path}", params=params, headers=all_headers, timeout=timeout)
    return resp, trace_id


def traced_request(method, path, headers=None, **kwargs):
    trace_id, traceparent = new_trace_context()
    all_headers = {"traceparent": traceparent}
    all_headers.update(headers or {})
    kwargs.setdefault("timeout", 30)
    resp = requests.request(method, f"{FRONTEND_PROXY_URL}{path}", headers=all_headers, **kwargs)
    return resp, trace_id


# --- feature flags -------------------------------------------------------------------------------


def read_flags():
    resp = requests.get(f"{FLAGS_URL}/api/read", timeout=10)
    resp.raise_for_status()
    return resp.json()


def write_flags(config):
    resp = requests.post(f"{FLAGS_URL}/api/write", json={"data": config}, timeout=10)
    resp.raise_for_status()


def resolve_flag(flag_key, kind="Boolean", context=None):
    return requests.post(
        f"{FLAGSERVICE_URL}/flagd.evaluation.v1.Service/Resolve{kind}",
        json={"flagKey": flag_key, "context": context or {}},
        timeout=10,
    )


@contextlib.contextmanager
def flags_changed(mutate, wait_for=None):
    """Apply mutate(flags_dict) to the flag config, wait until flagd serves it,
    and restore the original config afterwards."""
    original = read_flags()
    changed = copy.deepcopy(original)
    mutate(changed["flags"])
    write_flags(changed)
    try:
        if wait_for:
            poll_until(wait_for, "flagd to serve the changed flag", timeout=60, interval=1)
        yield changed
    finally:
        write_flags(original)
        time.sleep(3)


@contextlib.contextmanager
def flag_variant(flag_key, variant, kind="Boolean", context=None):
    """Set a flag's defaultVariant and wait until flagd resolves that variant."""

    def mutate(flags):
        flags[flag_key]["defaultVariant"] = variant

    def served():
        return resolve_flag(flag_key, kind, context).json().get("variant") == variant

    with flags_changed(mutate, served) as changed:
        yield changed


@contextlib.contextmanager
def product_catalog_failure_on():
    def mutate(flags):
        flags["productCatalogFailure"]["targeting"]["if"][1] = "on"

    def served():
        body = resolve_flag("productCatalogFailure", context={"product_id": "OLJCESPC7Z"}).json()
        return body.get("value") is True

    with flags_changed(mutate, served) as changed:
        yield changed


# --- Jaeger --------------------------------------------------------------------------------------


def get_trace(trace_id):
    resp = requests.get(f"{JAEGER_URL}/jaeger/ui/api/traces/{trace_id}", timeout=10)
    if resp.status_code != 200:
        return None
    data = resp.json().get("data") or []
    return data[0] if data else None


def span_tags(span):
    return {t["key"]: t["value"] for t in span.get("tags", [])}


def span_service(trace, span):
    return trace["processes"][span["processID"]]["serviceName"]


def process_tags(trace, span):
    return {t["key"]: t["value"] for t in trace["processes"][span["processID"]].get("tags", [])}


def find_spans(trace, service=None, operation=None, predicate=None):
    out = []
    for span in trace["spans"]:
        if service and span_service(trace, span) != service:
            continue
        if operation and span["operationName"] != operation:
            continue
        if predicate and not predicate(span):
            continue
        out.append(span)
    return out


def wait_for_span(trace_id, service, operation=None, predicate=None, timeout=90, settle=5):
    """Poll Jaeger until the trace holds a matching span; return (trace, span)."""

    def check():
        trace = get_trace(trace_id)
        if not trace:
            return None
        spans = find_spans(trace, service, operation, predicate)
        return (trace, spans[0]) if spans else None

    poll_until(check, f"span {service}/{operation} in trace {trace_id}", timeout=timeout, interval=3)
    # Spans of one trace reach Jaeger in separate batches; give the rest a moment.
    time.sleep(settle)
    trace = get_trace(trace_id)
    return trace, find_spans(trace, service, operation, predicate)[0]


def span_events(span):
    """Events of a span as [(name, {attrs})]."""
    out = []
    for log in span.get("logs", []):
        fields = {f["key"]: f["value"] for f in log.get("fields", [])}
        out.append((fields.get("event", ""), fields))
    return out


def is_error_span(span):
    tags = span_tags(span)
    return tags.get("error") is True or tags.get("otel.status_code") == "ERROR"


def find_recent_traces(service, operation=None, tags=None, limit=20, lookback="1h"):
    params = {"service": service, "limit": limit, "lookback": lookback}
    if operation:
        params["operation"] = operation
    if tags:
        params["tags"] = json.dumps(tags)
    resp = requests.get(f"{JAEGER_URL}/jaeger/ui/api/traces", params=params, timeout=20)
    resp.raise_for_status()
    return resp.json().get("data") or []


# --- OpenSearch ----------------------------------------------------------------------------------


def search_logs(must, size=50):
    """Search the otel-logs-* index; `must` is a list of OpenSearch query clauses."""
    resp = requests.post(
        f"{OPENSEARCH_URL}/otel-logs-*/_search",
        json={"size": size, "query": {"bool": {"must": must}}, "sort": [{"observedTimestamp": {"order": "desc"}}]},
        timeout=15,
    )
    resp.raise_for_status()
    return [hit["_source"] for hit in resp.json()["hits"]["hits"]]


def wait_for_logs(must, description, timeout=120, size=50):
    return poll_until(lambda: search_logs(must, size), description, timeout=timeout, interval=5)


def term(field, value):
    """Exact match on a field's keyword sub-field (the log fields are analyzed text)."""
    return {"term": {f"{field}.keyword": value}}


def phrase(field, value):
    return {"match_phrase": {field: value}}


def since(ts):
    return {"range": {"observedTimestamp": {"gte": ts.isoformat()}}}


# --- Prometheus ----------------------------------------------------------------------------------


def prom_query(query):
    resp = requests.get(f"{PROMETHEUS_URL}/api/v1/query", params={"query": query}, timeout=15)
    resp.raise_for_status()
    return resp.json()["data"]["result"]


def prom_series(match, lookback_seconds=3600):
    resp = requests.get(
        f"{PROMETHEUS_URL}/api/v1/series",
        params={"match[]": match, "start": time.time() - lookback_seconds},
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json()["data"]


def prom_value(query):
    result = prom_query(query)
    return float(result[0]["value"][1]) if result else 0.0


# --- Docker --------------------------------------------------------------------------------------


def require_docker():
    if not shutil.which("docker"):
        pytest.skip("needs the docker CLI and socket of the host running the demo")


def docker(*args, timeout=60, check=False):
    require_docker()
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout, check=check)


def docker_logs(container, since_ts):
    """Container stdout+stderr since since_ts (an aware datetime)."""
    proc = docker("logs", "--since", since_ts.strftime("%Y-%m-%dT%H:%M:%S.%fZ"), container, timeout=60)
    return proc.stdout + proc.stderr


def json_lines(text):
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def frontend_log_lines(trace_id, since_ts, wait=True):
    """JSON log lines frontend wrote to stdout for one trace."""

    def check():
        lines = [line for line in json_lines(docker_logs("frontend", since_ts)) if line.get("trace_id") == trace_id]
        return lines

    if not wait:
        return check()
    try:
        return poll_until(check, f"frontend log lines for trace {trace_id}", timeout=20, interval=2)
    except AssertionError:
        return []


def messages(lines, msg):
    """The log lines whose pino "msg" is msg."""
    return [line for line in lines if line.get("msg") == msg]


def inspect(container, fmt):
    return docker("inspect", "--format", fmt, container).stdout.strip()


def wait_healthy(container, timeout=180):
    def check():
        return inspect(container, "{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}") in (
            "healthy",
        )

    return poll_until(check, f"{container} to be healthy", timeout=timeout, interval=3)


def wait_running(container, timeout=120):
    return poll_until(lambda: inspect(container, "{{.State.Running}}") == "true", f"{container} running", timeout=timeout,
                      interval=2)


# --- OpAMP server --------------------------------------------------------------------------------

OPAMP_URL = f"{FRONTEND_PROXY_URL}/opamp"


def page_attributes(page):
    # <td>key</td><td>string_value:"value"</td> rows of an agent page's Attributes table.
    return dict(re.findall(r'<td>([^<]+)</td><td>string_value:"([^"]*)"</td>', page))


def agent_page(instance_id):
    resp = requests.get(f"{OPAMP_URL}/agent", params={"instanceid": instance_id}, timeout=15)
    assert resp.status_code == 200
    return html.unescape(resp.text)


def agent_pages():
    """{instance id: unescaped agent page} for every agent the OpAMP server lists."""
    index = requests.get(f"{OPAMP_URL}/", timeout=15)
    assert index.status_code == 200
    # instanceid=<id> query parameter of each agent link.
    ids = sorted(set(re.findall(r"instanceid=([0-9a-fA-F-]+)", index.text)))
    return {instance_id: agent_page(instance_id) for instance_id in ids}


def agent_page_for(service):
    matches = {i: p for i, p in agent_pages().items() if page_attributes(p).get("service.name") == service}
    assert matches, f"no OpAMP agent page with service.name {service}"
    return next(iter(matches.items()))


def opamp_log_lines(instance_id, since_ts=None):
    """AgentToServer lines the OpAMP server logged for one agent."""
    since_ts = since_ts or datetime.now(timezone.utc) - timedelta(days=1)
    compact_id = instance_id.replace("-", "")
    return [line for line in docker_logs("opamp-server", since_ts).splitlines()
            if "AgentToServer" in line and f"InstanceUid={compact_id}" in line]


def logged_non_identifying_attributes(instance_id):
    descriptions = [line for line in opamp_log_lines(instance_id) if "AgentDescription=" in line]
    assert descriptions, f"opamp-server never logged an AgentDescription for {instance_id}"
    # non_identifying_attributes:{key:"k"  value:{string_value:"v"}}
    pattern = r'non_identifying_attributes:\{key:"([^"]+)"\s+value:\{string_value:"([^"]*)"\}'
    return dict(re.findall(pattern, descriptions[-1]))
