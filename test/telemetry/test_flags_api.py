# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""Feature flag definitions served by flagd-ui and flagd, and which flags the
flagd-ui scheduler offers."""

import re
import time

import pytest
import requests

from demo_client import FLAGS_URL, flags_changed, poll_until, read_flags, resolve_flag


def scheduler_variants():
    """{flag: [variant, ...]} offered by the scheduler page, in page order."""
    resp = requests.get(f"{FLAGS_URL}/scheduler", timeout=15)
    assert resp.status_code == 200
    offered = {}
    # name="variants[<flag>][]" ... value="<variant>" of each scheduler checkbox.
    for flag, variant in re.findall(r'name="variants\[([^\]]+)\]\[\]"[^>]*value="([^"]*)"', resp.text):
        offered.setdefault(flag, []).append(variant)
    return offered


@pytest.fixture(scope="module")
def flags():
    return read_flags()["flags"]


@pytest.mark.parametrize("flag", ["aiRunawayAgent", "emitRawPii", "aiSlowResponse", "productCatalogLockContention"])
def test_flag_is_listed_enabled_and_off(flags, flag):
    assert flag in flags
    assert (flags[flag]["state"], flags[flag]["defaultVariant"]) == ("ENABLED", "off")


@pytest.mark.parametrize("flag,variants", [
    ("aiRunawayAgent", {"off": 0, "on": 20}),
    ("emitRawPii", {"off": False, "on": True}),
    ("aiSlowResponse", {"off": 0, "5sec": 5000, "10sec": 10000}),
    ("productCatalogLockContention", {"off": False, "on": True}),
])
def test_flag_variants(flags, flag, variants):
    assert flags[flag]["variants"] == variants


@pytest.mark.parametrize("flag", ["emitRawPii", "productCatalogLockContention"])
def test_boolean_flag_resolves_off_by_default(flag):
    body = resolve_flag(flag).json()
    assert (body.get("value"), body.get("variant")) == (False, "off")


def test_cart_failure_has_numeric_variants(flags):
    assert flags["cartFailure"]["variants"] == {
        "off": 0, "10%": 0.1, "25%": 0.25, "50%": 0.5, "75%": 0.75, "90%": 0.9, "100%": 1}
    assert flags["cartFailure"]["defaultVariant"] == "off"


def test_cart_failure_resolves_zero_by_default():
    body = resolve_flag("cartFailure", kind="Float").json()
    assert (body.get("value"), body.get("variant")) == (0, "off")


def test_intl_shipping_slowdown_flag(flags):
    flag = flags["intlShippingSlowdown"]
    assert (flag["state"], flag["defaultVariant"]) == ("ENABLED", "off")
    assert flag["variants"] == {"off": 0, "5sec": 5, "10sec": 10}


def test_llm_flags_are_gone(flags):
    assert "llmInaccurateResponse" not in flags
    assert "llmRateLimitError" not in flags


@pytest.mark.parametrize("flag", ["llmRateLimitError", "llmInaccurateResponse"])
def test_llm_flags_resolve_not_found(flag):
    resp = resolve_flag(flag)
    assert resp.status_code == 404
    assert resp.json().get("code") == "not_found"


def test_product_catalog_failure_targets_one_product(flags):
    assert flags["productCatalogFailure"]["targeting"] == {
        "if": [{"==": [{"var": "product_id"}, "OLJCESPC7Z"]}, "off", "off"]}


def test_product_catalog_failure_resolves_targeting_match():
    body = resolve_flag("productCatalogFailure", context={"product_id": "OLJCESPC7Z"}).json()
    assert (body.get("value"), body.get("variant"), body.get("reason")) == (False, "off", "TARGETING_MATCH")


def test_schedulable_false_removes_flag_from_scheduler():
    def mutate(flags):
        flags["adFailure"]["metadata"] = {"schedulable": False}

    with flags_changed(mutate):
        offered = scheduler_variants()
    assert "adFailure" not in offered
    assert "cartFailure" in offered


def test_scheduler_skips_flags_without_a_non_default_variant():
    def mutate(flags):
        flags["telemetryTestOnlyDefault"] = {
            "state": "ENABLED", "defaultVariant": "off", "variants": {"off": False}}
        flags["telemetryTestUnknownDefault"] = {
            "state": "ENABLED", "defaultVariant": "missing", "variants": {"off": False, "on": True}}

    with flags_changed(mutate):
        offered = scheduler_variants()
    assert "telemetryTestOnlyDefault" not in offered
    assert "telemetryTestUnknownDefault" not in offered
    assert offered["cartFailure"] == ["10%", "100%", "25%", "50%", "75%", "90%"]
    assert offered["adFailure"] == ["on"]


def test_scheduler_page_is_served():
    resp = requests.get(f"{FLAGS_URL}/scheduler", timeout=15)
    assert resp.status_code == 200
    assert "Scheduler" in resp.text
    assert 'name="variants[adFailure][]"' in resp.text


def start_presentation_schedule(flag):
    """Start the flagd-ui scheduler for one flag with the Presentation preset."""
    pytest.skip("starting the scheduler needs a Phoenix LiveView websocket client, which test/telemetry/requirements.txt "
                f"does not provide; cannot schedule {flag}")


def test_flagd_serves_flag_while_scheduler_holds_it():
    start_presentation_schedule("adFailure")
    deadline = time.time() + 70
    poll_until(lambda: read_flags()["flags"]["adFailure"]["defaultVariant"] == "on",
               "scheduler to hold adFailure on", timeout=max(1, int(deadline - time.time())), interval=1)
    assert resolve_flag("adFailure").json().get("value") is True
