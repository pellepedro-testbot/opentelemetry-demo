# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""Per-service pages of the generated telemetry schema documentation."""

import html
import re

import pytest
import requests

from conftest import FRONTEND_PROXY_URL

DOCS_URL = f"{FRONTEND_PROXY_URL}/telemetry"


class ServicePage:
    def __init__(self, body):
        # The rendered page content lives in the single <article> element.
        article = re.search(r"<article.*?</article>", body, re.S).group(0)
        # Split the article at the "Metrics" heading, if any.
        parts = re.split(r'<h2 id="metrics"', article, maxsplit=1)
        self.attributes = codes(parts[0])
        self.has_metrics = len(parts) == 2
        self.metrics_html = parts[1] if self.has_metrics else ""
        self.metrics = codes(self.metrics_table()) if self.has_metrics else set()
        self.all_names = codes(article)

    def metrics_table(self):
        # The first <table> after the Metrics heading lists the metrics.
        return re.search(r"<table>.*?</table>", self.metrics_html, re.S).group(0)

    def metric_attributes(self, metric):
        anchor = metric.replace(".", "").replace("_", "") + "-attributes"
        # Table following the "<metric> Attributes" heading.
        match = re.search(rf'<h3 id="{re.escape(anchor)}".*?(<table>.*?</table>)', self.metrics_html, re.S)
        return codes(match.group(1)) if match else set()


def codes(fragment):
    # Text of every <code> element.
    return {html.unescape(c) for c in re.findall(r"<code>([^<]*)</code>", fragment)}


def app_names(names):
    return sorted(n for n in names if n.startswith("app."))


def service_page(service):
    resp = requests.get(f"{DOCS_URL}/services/{service}.html", timeout=15)
    assert resp.status_code == 200, f"{service}.html answered {resp.status_code}"
    return ServicePage(resp.text)


@pytest.mark.parametrize(
    "service,attributes",
    [
        ("checkout", ["demo.order.id", "demo.payment.transaction.id", "demo.shipping.tracking.id"]),
        ("checkout", ["user.email", "user.hash", "demo.payment.card_number", "demo.payment.card_cvv",
                      "user_agent.synthetic.type"]),
        ("payment", ["demo.user_context.loyalty_level"]),
        ("currency", ["demo.exchange.from", "demo.exchange.to"]),
        ("recommendation", ["demo.feature_flag.recommendation_cache", "demo.recommendation.cache_hit"]),
        ("frontend", ["demo.synthetic_request", "enduser.id"]),
    ],
    ids=["checkout-ids", "checkout-sensitive", "payment", "currency", "recommendation", "frontend"],
)
def test_service_page_lists_attributes(service, attributes):
    page = service_page(service)
    missing = [a for a in attributes if a not in page.attributes]
    assert not missing, f"{service}.html attributes {sorted(page.attributes)} lack {missing}"


@pytest.mark.parametrize(
    "service,metrics",
    [
        ("payment", ["demo.payment.transactions"]),
        ("currency", ["demo.exchange.conversions"]),
        ("recommendation", ["demo.recommendation.requests"]),
        ("email", ["demo.notification.confirmations"]),
        ("cart", ["demo.cart.add_item.latency", "demo.cart.get_cart.latency"]),
    ],
    ids=["payment", "currency", "recommendation", "email", "cart"],
)
def test_service_page_lists_metrics(service, metrics):
    page = service_page(service)
    missing = [m for m in metrics if m not in page.metrics]
    assert not missing, f"{service}.html metrics {sorted(page.metrics)} lack {missing}"


def test_payment_transactions_metric_has_currency_attribute():
    page = service_page("payment")
    assert "demo.payment.currency" in page.metric_attributes("demo.payment.transactions")


@pytest.mark.parametrize(
    "service,forbidden",
    [
        ("checkout", None),
        ("payment", "app.loyalty.level"),
        ("currency", "app.currency"),
        ("email", "app.email.recipient"),
    ],
    ids=["checkout-any-app", "payment", "currency", "email"],
)
def test_service_page_has_no_legacy_app_attribute(service, forbidden):
    page = service_page(service)
    if forbidden is None:
        assert not app_names(page.all_names), f"{service}.html lists {app_names(page.all_names)}"
    else:
        assert not [n for n in page.all_names if n == forbidden or n.startswith(forbidden + ".")], (
            f"{service}.html lists {forbidden}"
        )


def test_frontend_page_has_no_metrics_section():
    assert not service_page("frontend").has_metrics


def test_product_reviews_page_is_gone():
    resp = requests.get(f"{DOCS_URL}/services/product_reviews.html", timeout=15)
    assert resp.status_code == 404
