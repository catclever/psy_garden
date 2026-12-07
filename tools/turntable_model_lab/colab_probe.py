#!/usr/bin/env python3
"""Fast zero-waste Colab GPU availability probe for Task #065 (session: psy-orbit)."""

import os
import sys
import time
import uuid

os.environ["COLAB_CLI_ASSIGN_RETRIES"] = "0"

from colab_cli.client import Accelerator, PostAssignmentResponse, Shape, Variant
from colab_cli.common import state
from colab_cli.state import SessionState


def _disable_interactive_stdin() -> None:
    devnull = open(os.devnull, "r", encoding="utf-8")
    os.dup2(devnull.fileno(), 0)
    sys.stdin = devnull


def main() -> int:
    _disable_interactive_stdin()

    session_name = "psy-orbit"
    active = state.client.list_assignments()
    active_endpoints = {a.endpoint for a in active}

    try:
        existing = state.store.get(session_name)
    except Exception:
        existing = None
    if existing is not None and getattr(existing, "endpoint", None) in active_endpoints:
        print(f"PROVISIONED REUSED-{existing.accelerator} endpoint={existing.endpoint}")
        return 0

    probes = [
        ("A100-HighRAM", Variant.GPU, Accelerator.A100, Shape.HIGH_RAM),
        ("A100-Std", Variant.GPU, Accelerator.A100, None),
        ("L4", Variant.GPU, Accelerator.L4, None),
    ]
    failures = []
    for label, var, acc, shp in probes:
        t0 = time.perf_counter()
        try:
            res = state.client.assign(uuid.uuid4(), variant=var, accelerator=acc, shape=shp)
            dt = time.perf_counter() - t0
            token = (
                res.runtime_proxy_info.token
                if isinstance(res, PostAssignmentResponse)
                else res.runtime_proxy_info.token
            )
            url = res.runtime_proxy_info.url
            s = SessionState(
                name=session_name,
                token=token,
                url=url,
                endpoint=res.endpoint,
                token_expires_at=res.runtime_proxy_info.expires_at(),
                variant=var.value,
                accelerator=acc.value,
                machine_shape=Shape.HIGH_RAM.name if shp == Shape.HIGH_RAM else Shape.STANDARD.name,
            )
            state.store.add(s)
            print(f"PROVISIONED {label} in {dt:.1f}s endpoint={res.endpoint}")
            return 0
        except Exception as exc:
            dt = time.perf_counter() - t0
            failures.append(f"{label} ({dt:.1f}s): {type(exc).__name__}({str(exc)[:160]})")

    print("ALL_503_OR_UNAVAILABLE: " + "; ".join(failures))
    return 75


if __name__ == "__main__":
    raise SystemExit(main())
