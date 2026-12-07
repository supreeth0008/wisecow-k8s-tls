#!/usr/bin/env python3
"""Summarise a web server access log.

Understands the nginx/Apache "combined" log format, including nginx-ingress
lines that carry extra upstream fields after the user agent (those trailing
fields are ignored).

Usage:
    python3 analyze_logs.py scripts/sample_data/nginx_access.log --top 5

Exit codes:
    0  report produced
    1  the file contained no parseable access-log lines
    2  bad arguments, or the file could not be read
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

LOG_PATTERN = re.compile(
    r'^(?P<ip>\S+)\s+\S+\s+\S+\s+\[(?P<timestamp>[^\]]+)\]\s+'
    r'"(?P<method>[A-Z]+)\s+(?P<target>\S+)(?:\s+HTTP/[\d.]+)?"\s+'
    r'(?P<status>\d{3})\s+(?P<size>\d+|-)'
    r'(?:\s+"(?P<referrer>[^"]*)"\s+"(?P<agent>[^"]*)")?'
)


def page_of(target: str) -> str:
    """Drop query strings and fragments so /x?a=1 and /x?b=2 count as one page."""
    for separator in ("?", "#"):
        target = target.split(separator, 1)[0]
    return target or "/"


@dataclass
class LogStats:
    total_requests: int = 0
    malformed_lines: int = 0
    bytes_sent: int = 0
    first_timestamp: str | None = None
    last_timestamp: str | None = None
    pages: Counter = field(default_factory=Counter)
    clients: Counter = field(default_factory=Counter)
    statuses: Counter = field(default_factory=Counter)
    not_found_pages: Counter = field(default_factory=Counter)
    client_errors: Counter = field(default_factory=Counter)

    @property
    def error_requests(self) -> int:
        return sum(count for status, count in self.statuses.items() if status >= 400)

    @property
    def server_errors(self) -> int:
        return sum(count for status, count in self.statuses.items() if status >= 500)

    @property
    def client_error_requests(self) -> int:
        return sum(count for status, count in self.statuses.items() if 400 <= status < 500)


def parse_log(path: Path) -> LogStats:
    """Read the log line by line; unparseable lines only bump malformed_lines."""
    stats = LogStats()
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            match = LOG_PATTERN.match(line.rstrip("\n"))
            if not match:
                if line.strip():
                    stats.malformed_lines += 1
                continue

            status = int(match.group("status"))
            size = match.group("size")
            page = page_of(match.group("target"))
            client = match.group("ip")

            stats.total_requests += 1
            stats.statuses[status] += 1
            stats.pages[page] += 1
            stats.clients[client] += 1
            if size.isdigit():
                stats.bytes_sent += int(size)
            if status == 404:
                stats.not_found_pages[page] += 1
            if status >= 400:
                stats.client_errors[client] += 1

            timestamp = match.group("timestamp")
            if stats.first_timestamp is None:
                stats.first_timestamp = timestamp
            stats.last_timestamp = timestamp
    return stats


def human_bytes(value: int) -> str:
    size = float(value)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024 or unit == "GiB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{value} B"


def percent(part: int, whole: int) -> str:
    return f"{(part / whole * 100):.1f}%" if whole else "0.0%"


def build_report(stats: LogStats, logfile: Path, top: int) -> dict:
    return {
        "log_file": str(logfile),
        "window": {"first": stats.first_timestamp, "last": stats.last_timestamp},
        "requests": {
            "total": stats.total_requests,
            "unique_clients": len(stats.clients),
            "bytes_sent": stats.bytes_sent,
            "bytes_sent_human": human_bytes(stats.bytes_sent),
            "malformed_lines": stats.malformed_lines,
        },
        "errors": {
            "total": stats.error_requests,
            "rate": percent(stats.error_requests, stats.total_requests),
            "client_4xx": stats.client_error_requests,
            "server_5xx": stats.server_errors,
            "not_found_404": stats.statuses.get(404, 0),
        },
        "status_codes": {str(code): count for code, count in sorted(stats.statuses.items())},
        "top_pages": [
            {"page": page, "requests": count, "share": percent(count, stats.total_requests)}
            for page, count in stats.pages.most_common(top)
        ],
        "top_not_found": [
            {"page": page, "requests": count}
            for page, count in stats.not_found_pages.most_common(top)
        ],
        "top_clients": [
            {"ip": ip, "requests": count, "errors": stats.client_errors.get(ip, 0)}
            for ip, count in stats.clients.most_common(top)
        ],
    }


def render_text(report: dict, top: int) -> str:
    requests = report["requests"]
    errors = report["errors"]
    rule = "-" * 66
    lines = [
        "Access log report",
        rule,
        f"Log file        {report['log_file']}",
        f"Window          {report['window']['first']} -> {report['window']['last']}",
        f"Requests        {requests['total']} ({requests['unique_clients']} unique clients)",
        f"Bandwidth       {requests['bytes_sent_human']}",
        f"Errors          {errors['total']} ({errors['rate']})"
        f" - 4xx: {errors['client_4xx']}, 5xx: {errors['server_5xx']}",
        f"404 Not Found   {errors['not_found_404']}",
        f"Malformed       {requests['malformed_lines']} line(s) skipped",
        "",
        f"Most requested pages (top {top})",
    ]
    for index, row in enumerate(report["top_pages"], start=1):
        lines.append(
            f"  {index:>2}. {row['page']:<40} {row['requests']:>6}  {row['share']:>6}"
        )
    if not report["top_pages"]:
        lines.append("  (none)")

    lines += ["", f"404 Not Found by page (top {top})"]
    for index, row in enumerate(report["top_not_found"], start=1):
        lines.append(f"  {index:>2}. {row['page']:<40} {row['requests']:>6}")
    if not report["top_not_found"]:
        lines.append("  (none)")

    lines += ["", f"Clients by request count (top {top})"]
    for index, row in enumerate(report["top_clients"], start=1):
        lines.append(
            f"  {index:>2}. {row['ip']:<20} {row['requests']:>6} requests,"
            f" {row['errors']:>3} error(s)"
        )
    if not report["top_clients"]:
        lines.append("  (none)")

    lines += ["", "Status codes"]
    for code, count in report["status_codes"].items():
        lines.append(f"  {code}  {count:>6}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Summarise an nginx/Apache combined-format access log.",
    )
    parser.add_argument("logfile", type=Path, help="path to the access log")
    parser.add_argument(
        "--top",
        type=int,
        default=5,
        metavar="N",
        help="how many rows to show per table (default: 5)",
    )
    parser.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="report format on stdout (default: text)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="also write the text report to this file",
    )
    args = parser.parse_args(argv)

    if args.top < 1:
        parser.error("--top must be at least 1")

    try:
        stats = parse_log(args.logfile)
    except OSError as exc:
        print(f"error: cannot read {args.logfile}: {exc}", file=sys.stderr)
        return 2

    if stats.total_requests == 0:
        print(
            f"error: no access-log lines parsed from {args.logfile}",
            file=sys.stderr,
        )
        return 1

    report = build_report(stats, args.logfile, args.top)
    text = render_text(report, args.top)

    if args.output:
        try:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(text + "\n", encoding="utf-8")
        except OSError as exc:
            print(f"error: cannot write {args.output}: {exc}", file=sys.stderr)
            return 2

    if args.format == "json":
        print(json.dumps(report, indent=2))
    else:
        print(text)
        if args.output:
            print(f"\nReport written to {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
