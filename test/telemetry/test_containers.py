# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""Container healthchecks, hardening and the set of containers in the stack,
read with docker inspect only."""

import json

import pytest

from demo_client import docker, inspect, wait_healthy

HEALTHCHECKS = [
    ("ad", ["/dev/tcp", "9555"]),
    ("currency", ["nc -z", "7001"]),
    ("email", ["TCPSocket", "6060"]),
    ("frontend", ["net", "connect(8080"]),
    ("frontend-proxy", ["/dev/tcp", "8080"]),
    ("image-provider", ["wget", "http://localhost:8081/status"]),
    ("load-generator", ["python3", "socket", "8089"]),
    ("quote", ["php", "fsockopen", "8090"]),
    ("recommendation", ["nc -z", "9001"]),
    ("flagd-ui", ["/dev/tcp", "4000"]),
    ("telemetry-docs", ["wget", "http://localhost:8000/"]),
    ("astronomy-db", ["pg_isready"]),
    ("valkey-cart", ["valkey-cli ping"]),
    ("checkout", ["/bin/grpc_health_probe"]),
    ("shipping", ["/app/healthcheck"]),
    ("product-catalog", ["/bin/grpc_health_probe"]),
]

HEALTHY_ONLY = ["payment", "opamp-server"]

HARDENED = ["checkout", "product-catalog", "shipping"]


def healthcheck_command(container):
    test = json.loads(inspect(container, "{{json .Config.Healthcheck.Test}}") or "null")
    assert test, f"{container} has no healthcheck"
    return " ".join(test[1:])


@pytest.mark.parametrize("container,fragments", HEALTHCHECKS, ids=[c for c, _ in HEALTHCHECKS])
def test_healthcheck_probe(container, fragments):
    command = healthcheck_command(container)
    for fragment in fragments:
        assert fragment in command, f"{container} healthcheck {command!r} lacks {fragment!r}"
    wait_healthy(container, timeout=120)


@pytest.mark.parametrize("container", HEALTHY_ONLY)
def test_container_healthy(container):
    healthcheck_command(container)
    wait_healthy(container, timeout=120)


@pytest.mark.parametrize("container", HARDENED)
def test_read_only_root_with_tmp_tmpfs(container):
    assert inspect(container, "{{.HostConfig.ReadonlyRootfs}}") == "true"
    tmpfs = json.loads(inspect(container, "{{json .HostConfig.Tmpfs}}") or "null") or {}
    mounts = json.loads(inspect(container, "{{json .Mounts}}") or "null") or []
    tmpfs_mounts = [m["Destination"] for m in mounts if m.get("Type") == "tmpfs"]
    assert "/tmp" in tmpfs or "/tmp" in tmpfs_mounts, f"no tmpfs at /tmp: {tmpfs} {mounts}"
    assert inspect(container, "{{.State.Running}}") == "true"


@pytest.mark.parametrize("name", ["product-reviews", "llm"])
def test_removed_container_absent(name):
    names = docker("ps", "-a", "--format", "{{.Names}}", check=True).stdout.split()
    assert name not in names
