"""Reproducible synthetic traffic for loopback and explicitly allowed sandbox origins."""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import os
import random
from collections import Counter, deque
from typing import Any
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid4, uuid5

import httpx

from target_app.faults import FaultKind

SERVICES = {"user": 8080, "product": 8081, "order": 8082, "payment": 8083}
SANDBOX_NETWORKS = tuple(
    ipaddress.ip_network(value)
    for value in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)


def origin(value: str) -> str:
    parsed = urlsplit(value)
    host = parsed.hostname
    if (
        parsed.scheme not in {"http", "https"}
        or not host
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Targets must be HTTP(S) origins without credentials, paths or queries.")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if host not in SERVICES and not host.endswith(".test"):
            raise ValueError("Use loopback or an explicitly allowed sandbox hostname.") from None
    else:
        if not (address.is_loopback or any(address in network for network in SANDBOX_NETWORKS)):
            raise ValueError("Public destinations are outside the sandbox.")
    port = parsed.port
    if ":" in host:
        host = f"[{host}]"
    return f"{parsed.scheme}://{host}" + (f":{port}" if port else "")


def configure_targets(overrides: list[str], allowed: list[str]) -> dict[str, str]:
    targets = {name: f"http://127.0.0.1:{port}" for name, port in SERVICES.items()}
    allowlist = {origin(item) for item in allowed}
    for override in overrides:
        name, separator, address = override.partition("=")
        if not separator or name not in targets:
            raise ValueError("Use --target SERVICE=ORIGIN with a known service.")
        address = origin(address)
        try:
            loopback = ipaddress.ip_address(urlsplit(address).hostname or "").is_loopback
        except ValueError:
            loopback = False
        if not loopback and address not in allowlist:
            raise ValueError("Non-loopback sandbox origins require an exact --allow-target entry.")
        targets[name] = address
    return targets


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--rate", type=float, default=15, help="Scheduled requests per second (1–50)."
    )
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--duration", type=float, default=30, help="Workload duration in seconds.")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--burst-multiplier",
        type=float,
        default=1,
        help="Multiplier for the first 2s of each 10s window.",
    )
    parser.add_argument("--target", action="append", default=[], metavar="SERVICE=ORIGIN")
    parser.add_argument("--allow-target", action="append", default=[], metavar="ORIGIN")
    parser.add_argument("--scenario", choices=list(FaultKind))
    parser.add_argument("--fault-service", choices=SERVICES, default="order")
    parser.add_argument("--fault-duration", type=int, default=10)
    parser.add_argument("--intensity", type=int)
    parser.add_argument("--latency-position", choices=("before", "after"))
    result = parser.parse_args()
    if (
        not 1 <= result.rate <= 50
        or not 1 <= result.concurrency <= 32
        or not 0.1 <= result.duration <= 3600
    ):
        parser.error("Use a rate of 1–50, concurrency of 1–32 and duration of 0.1–3600 seconds.")
    if not 1 <= result.burst_multiplier <= 3 or result.rate * result.burst_multiplier > 100:
        parser.error("Burst multiplier must be 1–3 with a peak rate at or below 100.")
    if result.scenario and not os.getenv("TARGET_FAULT_TOKEN"):
        parser.error("Set TARGET_FAULT_TOKEN when requesting a failure scenario.")
    try:
        result.targets = configure_targets(result.target, result.allow_target)
    except ValueError as exc:
        parser.error(str(exc))
    return result


class Traffic:
    def __init__(self, options: argparse.Namespace) -> None:
        self.options = options
        self.counts: Counter[str] = Counter()
        self.recent_orders: deque[str] = deque(maxlen=250)
        self.run_id = uuid4()

    async def workload(self, client: httpx.AsyncClient, sequence: int) -> None:
        rng = random.Random(f"{self.options.seed}:{sequence}")
        choice = rng.randrange(100)
        service, method, path, action = "product", "GET", "/products", "browse"
        headers: dict[str, str] = {}
        payload: dict[str, Any] | None = None
        if choice < 14:
            service, method, path, action = "user", "POST", "/customers", "register"
            payload = self.customer_payload(sequence)
        elif choice < 38 and self.stock:
            service, method, path, action = "order", "POST", "/orders", "checkout"
            key = str(uuid5(NAMESPACE_URL, f"{self.run_id}/{sequence}"))
            headers["Idempotency-Key"] = key
            candidates = self.stock.copy()
            items = []
            for _ in range(rng.randint(1, min(3, len(candidates)))):
                sku = rng.choices(tuple(candidates), weights=tuple(candidates.values()))[0]
                items.append({"sku": sku, "quantity": min(rng.randint(1, 2), candidates.pop(sku))})
            payment = "demo-declined" if rng.randrange(20) == 0 else "demo-approved"
            payload = {
                "customer_id": self.customer_id,
                "items": items,
                "payment_method": payment,
            }
            action = "checkout_decline" if payment == "demo-declined" else "checkout"
        elif choice < 58:
            path = f"/products/{rng.choice(self.catalogue)}"
        elif choice < 73 and self.recent_orders:
            service, action = "order", "order_status"
            path = f"/orders/{rng.choice(tuple(self.recent_orders))}"
        try:
            response = await client.request(
                method, self.options.targets[service] + path, json=payload, headers=headers
            )
        except httpx.RequestError:
            self.counts[f"{action}:transport_error"] += 1
            return
        self.counts[f"{action}:{response.status_code}"] += 1
        if method == "POST" and service == "order" and response.is_success:
            self.recent_orders.append(headers["Idempotency-Key"])
        elif action == "order_status" and response.is_success:
            self.counts[f"order_state:{response.json()['state']}"] += 1

    def customer_payload(self, sequence: int) -> dict[str, str]:
        return {
            "email": f"synthetic-{self.run_id.hex}-{sequence}@example.test",
            "display_name": f"Synthetic Shopper {sequence}",
        }

    async def run(self) -> dict[str, int]:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(2.0, connect=0.5),
            trust_env=False,
            follow_redirects=False,
            limits=httpx.Limits(max_connections=self.options.concurrency),
        ) as client:
            user = await client.post(
                self.options.targets["user"] + "/customers", json=self.customer_payload(-1)
            )
            self.customer_id = user.raise_for_status().json()["id"]
            catalogue = await client.get(self.options.targets["product"] + "/products")
            products = catalogue.raise_for_status().json()
            self.catalogue = [item["sku"] for item in products]
            self.stock = {
                item["sku"]: item["available"] for item in products if item["available"] > 0
            }
            if not self.catalogue:
                raise RuntimeError("Seed at least one product before starting traffic.")
            stop_url = None
            control_headers = {}
            if self.options.scenario:
                url = self.options.targets[self.options.fault_service] + "/_control/scenarios"
                control_headers = {"Authorization": "Bearer " + os.environ["TARGET_FAULT_TOKEN"]}
                started = await client.post(
                    url,
                    headers=control_headers,
                    json={
                        "kind": self.options.scenario,
                        "duration_seconds": self.options.fault_duration,
                        "intensity": self.options.intensity,
                        "latency_position": self.options.latency_position,
                    },
                )
                stop_url = f"{url}/{started.raise_for_status().json()['id']}"
            try:
                await self.schedule(client)
            finally:
                if stop_url is not None:
                    stopped = await client.delete(stop_url, headers=control_headers)
                    stopped.raise_for_status()
        return dict(sorted(self.counts.items()))

    async def schedule(self, client: httpx.AsyncClient) -> None:
        clock = asyncio.get_running_loop().time
        start = next_request = clock()
        sequence = 0
        pending: set[asyncio.Task[None]] = set()
        try:
            while next_request - start < self.options.duration:
                await asyncio.sleep(max(0, next_request - clock()))
                completed = {task for task in pending if task.done()}
                for task in completed:
                    task.result()
                pending.difference_update(completed)
                if len(pending) < self.options.concurrency:
                    pending.add(asyncio.create_task(self.workload(client, sequence)))
                else:
                    self.counts["skipped_at_concurrency_limit"] += 1
                sequence += 1
                burst = (next_request - start) % 10 < 2
                rate = self.options.rate * (self.options.burst_multiplier if burst else 1)
                next_request = max(clock(), next_request + 1 / rate)
            await asyncio.gather(*pending)
        finally:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)


if __name__ == "__main__":
    try:
        print(json.dumps(asyncio.run(Traffic(arguments()).run()), indent=2))
    except (httpx.HTTPError, RuntimeError) as exc:
        # Do not emit URLs, credential headers, request bodies or response bodies.
        raise SystemExit(f"Traffic run failed: {type(exc).__name__}") from None
