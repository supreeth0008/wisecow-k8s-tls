#!/usr/bin/env python3
"""Application health checker: is this HTTP(S) endpoint up?

A check is UP when the request completes and the status code is inside the
expected range (2xx-3xx by default). Anything else - connection refused, DNS
failure, timeout, TLS error, 4xx, 5xx - is DOWN.

Usage:
    python3 health_checker.py --url https://wisecow.local/ --cacert /tmp/ca.crt
    python3 health_checker.py --url https://example.com --url https://example.org --json

Exit codes:
    0  every check in every round was UP
    1  at least one check was DOWN
    2  bad arguments
"""
from __future__ import annotations

import argparse
import json
import socket
import ssl
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPSHandler, Request, build_opener

USER_AGENT = "wisecow-health-checker/1.0"


@dataclass
class CheckResult:
    url: str
    up: bool
    status: int | None
    latency_ms: float
    detail: str
    tls_subject: str | None = None
    tls_issuer: str | None = None
    tls_expires: str | None = None
    tls_days_left: int | None = None


def build_ssl_context(args: argparse.Namespace) -> ssl.SSLContext:
    if args.insecure:
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        return context
    if args.cacert:
        return ssl.create_default_context(cafile=str(args.cacert))
    return ssl.create_default_context()


def _common_name(entries) -> str | None:
    for group in entries or ():
        for key, value in group:
            if key == "commonName":
                return value
    return None


def inspect_tls(host: str, port: int, context: ssl.SSLContext, timeout: float) -> dict:
    """Read the certificate the server presents (works with or without verification)."""
    with socket.create_connection((host, port), timeout=timeout) as raw:
        with context.wrap_socket(raw, server_hostname=host) as tls:
            cert = tls.getpeercert() or {}
    expires = cert.get("notAfter")
    days_left = None
    if expires:
        seconds = ssl.cert_time_to_seconds(expires) - time.time()
        days_left = int(seconds // 86400)
    return {
        "tls_subject": _common_name(cert.get("subject")),
        "tls_issuer": _common_name(cert.get("issuer")),
        "tls_expires": expires,
        "tls_days_left": days_left,
    }


def probe(url: str, timeout: float, context: ssl.SSLContext, expected: tuple[int, int]) -> CheckResult:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return CheckResult(url, False, None, 0.0, "unsupported or incomplete URL")

    handlers = [HTTPSHandler(context=context)] if parts.scheme == "https" else []
    opener = build_opener(*handlers)
    request = Request(url, headers={"User-Agent": USER_AGENT, "Cache-Control": "no-cache"})

    started = time.perf_counter()
    status: int | None = None
    detail = ""
    up = False
    try:
        with opener.open(request, timeout=timeout) as response:
            status = response.status
            response.read(2048)
    except HTTPError as exc:  # a real HTTP response, just not a successful one
        status = exc.code
        detail = f"HTTP {exc.code} {exc.reason}"
    except (URLError, HTTPException, socket.timeout, ssl.SSLError, OSError) as exc:
        latency = (time.perf_counter() - started) * 1000
        reason = getattr(exc, "reason", None) or exc
        return CheckResult(url, False, None, latency, f"request failed: {reason}")
    latency = (time.perf_counter() - started) * 1000

    if status is not None and expected[0] <= status <= expected[1]:
        up = True
        detail = f"HTTP {status}"
    elif not detail:
        detail = f"HTTP {status} outside expected {expected[0]}-{expected[1]}"

    result = CheckResult(url, up, status, latency, detail)

    if parts.scheme == "https":
        try:
            cert = inspect_tls(parts.hostname, parts.port or 443, context, timeout)
        except (ssl.SSLError, OSError, socket.timeout) as exc:
            result.detail += f"; TLS inspection failed: {exc}"
        else:
            for field_name, value in cert.items():
                setattr(result, field_name, value)

    return result


def format_line(result: CheckResult) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    state = "UP  " if result.up else "DOWN"
    status = str(result.status) if result.status is not None else "-"
    line = (
        f"[{stamp}] {state} {result.url}  status={status}"
        f"  latency={result.latency_ms:.1f}ms  {result.detail}"
    )
    if result.tls_subject:
        line += (
            f"  | TLS subject={result.tls_subject} issuer={result.tls_issuer}"
            f" expires={result.tls_expires} ({result.tls_days_left}d left)"
        )
    return line


def parse_expected(value: str) -> tuple[int, int]:
    text = value.strip()
    if "-" in text:
        low, high = text.split("-", 1)
        low_i, high_i = int(low), int(high)
    else:
        low_i = high_i = int(text)
    if not 100 <= low_i <= 599 or not 100 <= high_i <= 599 or low_i > high_i:
        raise ValueError(f"invalid status range: {value}")
    return low_i, high_i


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check whether HTTP(S) endpoints are up.")
    parser.add_argument(
        "--url",
        action="append",
        required=True,
        metavar="URL",
        help="endpoint to check; repeat the flag for several endpoints",
    )
    parser.add_argument("--timeout", type=float, default=10.0, help="per-request timeout, seconds (default: 10)")
    parser.add_argument(
        "--expect",
        default="200-399",
        metavar="LOW-HIGH",
        help="accepted status range (default: 200-399)",
    )
    parser.add_argument("--count", type=int, default=1, help="how many rounds to run (default: 1)")
    parser.add_argument("--interval", type=float, default=30.0, help="seconds between rounds (default: 30)")
    parser.add_argument("--cacert", type=Path, help="PEM bundle used to verify the server certificate")
    parser.add_argument("--insecure", action="store_true", help="skip certificate verification")
    parser.add_argument("--log-file", type=Path, help="append every result line to this file")
    parser.add_argument("--json", action="store_true", help="print the final round as JSON")
    args = parser.parse_args(argv)

    if args.count < 1:
        parser.error("--count must be at least 1")
    if args.timeout <= 0:
        parser.error("--timeout must be greater than 0")
    try:
        expected = parse_expected(args.expect)
    except ValueError as exc:
        parser.error(str(exc))
    if args.cacert and not args.cacert.is_file():
        parser.error(f"--cacert file not found: {args.cacert}")

    context = build_ssl_context(args)
    log_handle = None
    if args.log_file:
        args.log_file.parent.mkdir(parents=True, exist_ok=True)
        log_handle = args.log_file.open("a", encoding="utf-8")

    any_down = False
    final_round: list[CheckResult] = []
    try:
        for round_index in range(1, args.count + 1):
            if round_index > 1:
                time.sleep(args.interval)
            results = [probe(url, args.timeout, context, expected) for url in args.url]
            final_round = results
            for result in results:
                line = format_line(result)
                print(line, flush=True)
                if log_handle:
                    log_handle.write(line + "\n")
                any_down = any_down or not result.up
    finally:
        if log_handle:
            log_handle.close()

    up_count = sum(1 for result in final_round if result.up)
    down_count = len(final_round) - up_count
    summary = (
        f"\nChecked {len(final_round)} endpoint(s) x {args.count} round(s): "
        f"{up_count} up, {down_count} down in the final round -> "
        f"{'HEALTHY' if not any_down else 'UNHEALTHY'}"
    )
    print(summary if not args.json else json.dumps([asdict(r) for r in final_round], indent=2))
    return 0 if not any_down else 1


if __name__ == "__main__":
    sys.exit(main())
