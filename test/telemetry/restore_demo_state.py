# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""Put the running demo back the way the telemetry tests found it, for when a
test stops before its own teardown: every flag back to its "off" default and
any demo container a test paused or stopped running again. Safe to run when
nothing needs restoring."""

import json
import os
import shutil
import subprocess
import urllib.request

FRONTEND_PROXY_URL = os.environ.get("FRONTEND_PROXY_URL", "http://localhost:8080")
FLAGS_FILE = os.path.join(os.path.dirname(__file__), "..", "..", "src", "flagd", "demo.flagd.json")
CONTAINERS = (
    "email",
    "quote",
    "checkout",
    "currency",
    "product-catalog",
    "accounting",
    "fraud-detection",
    "valkey-cart",
    "load-generator",
)


def restore_flags():
    # flagd-ui writes its state into the same file, so reset what the tests change
    # rather than trusting its current content.
    with open(FLAGS_FILE, encoding="utf-8") as f:
        config = json.load(f)
    flags = config["flags"]
    for name in [n for n in flags if n.startswith("telemetryTest")]:
        del flags[name]
    for flag in flags.values():
        flag["defaultVariant"] = "off"
    flags["productCatalogFailure"]["targeting"]["if"][1] = "off"
    flags["adFailure"].pop("metadata", None)
    request = urllib.request.Request(
        f"{FRONTEND_PROXY_URL}/feature/api/write",
        data=json.dumps({"data": config}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=15) as resp:
        print(f"flags restored: HTTP {resp.status}")


def restore_containers():
    if not shutil.which("docker"):
        return
    for name in CONTAINERS:
        state = subprocess.run(
            ["docker", "inspect", "--format", "{{.State.Status}}", name], capture_output=True, text=True
        ).stdout.strip()
        if state == "paused":
            subprocess.run(["docker", "unpause", name], check=False)
        elif state in ("exited", "created"):
            subprocess.run(["docker", "start", name], check=False)


if __name__ == "__main__":
    restore_containers()
    restore_flags()
