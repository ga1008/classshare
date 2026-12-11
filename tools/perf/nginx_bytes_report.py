"""Aggregate nginx access-log bytes and latency per path.

Production logs the ``lq_timing`` format declared in ``nginx.conf``::

    $remote_addr - [$time_iso8601] "$method $path $protocol" $status $body_bytes_sent
    rt=$request_time uct=$upstream_connect_time uht=$upstream_header_time
    urt=$upstream_response_time port=$server_port req=$request_id

``body_bytes_sent`` is the compressed body actually written to the socket. HTTP
response headers are not logged, so pass ``--header-bytes`` to add a flat
per-response estimate when you need an end-to-end figure — counting only the
body is exactly how the first LSC round under-reported traffic by roughly 200
bytes per response.

This is the only way to learn what the real traffic mix is: the experiment
report's baselines were modelled, not measured on this deployment.

Usage::

    python tools/perf/nginx_bytes_report.py --access-log access.log
    python tools/perf/nginx_bytes_report.py --access-log access.log --since 2026-12-11 --json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

LINE_PATTERN = re.compile(
    r'^(?P<remote>\S+) - \[(?P<time>[^\]]+)\] '
    r'"(?P<method>[A-Z]+) (?P<path>\S+) (?P<protocol>[^"]+)" '
    r'(?P<status>\d{3}) (?P<body_bytes>\d+) '
    r'rt=(?P<request_time>[\d.]+|-)'
)

DEFAULT_TOP = 30
DEFAULT_HEADER_BYTES = 0


def parse_line(line: str) -> dict | None:
    matched = LINE_PATTERN.match(line)
    if matched is None:
        return None
    try:
        body_bytes = int(matched.group("body_bytes"))
    except ValueError:
        return None
    request_time = matched.group("request_time")
    try:
        seconds = float(request_time) if request_time != "-" else 0.0
    except ValueError:
        seconds = 0.0
    return {
        "time": matched.group("time"),
        "method": matched.group("method"),
        "path": matched.group("path"),
        "protocol": matched.group("protocol"),
        "status": int(matched.group("status")),
        "body_bytes": body_bytes,
        "request_time": seconds,
    }


def _percentile(sorted_values: list[float], fraction: float) -> float:
    if not sorted_values:
        return 0.0
    index = int(round(fraction * (len(sorted_values) - 1)))
    return sorted_values[index]


def _category(path: str) -> str:
    if path.startswith("/static/dist/assets/") or re.match(r"^/static/assets/[a-f0-9]{64}/", path):
        return "static-immutable"
    if path.startswith("/static/"):
        return "static-legacy"
    if path.startswith("/ws/"):
        return "websocket"
    if path.startswith("/api/"):
        return "api"
    if path.startswith("/materials/") or path.startswith("/l/"):
        return "media"
    return "page"


def aggregate(records: list[dict], *, header_bytes: int = DEFAULT_HEADER_BYTES) -> dict:
    per_path: dict[str, dict] = {}
    categories: dict[str, dict] = {}
    total_bytes = 0
    total_requests = 0
    for record in records:
        path_key = f"{record['method']} {record['path']}"
        entry = per_path.setdefault(
            path_key,
            {"path": record["path"], "method": record["method"], "requests": 0,
             "body_bytes": 0, "times": [], "statuses": {}},
        )
        entry["requests"] += 1
        entry["body_bytes"] += record["body_bytes"]
        entry["times"].append(record["request_time"])
        status_key = str(record["status"])
        entry["statuses"][status_key] = entry["statuses"].get(status_key, 0) + 1

        category = _category(record["path"])
        bucket = categories.setdefault(category, {"requests": 0, "body_bytes": 0})
        bucket["requests"] += 1
        bucket["body_bytes"] += record["body_bytes"]

        total_requests += 1
        total_bytes += record["body_bytes"]

    rows = []
    for entry in per_path.values():
        times = sorted(entry.pop("times"))
        entry["avg_ms"] = round(sum(times) / len(times) * 1000, 2) if times else 0.0
        entry["p95_ms"] = round(_percentile(times, 0.95) * 1000, 2)
        entry["max_ms"] = round(times[-1] * 1000, 2) if times else 0.0
        entry["wire_bytes_including_headers"] = entry["body_bytes"] + header_bytes * entry["requests"]
        rows.append(entry)
    rows.sort(key=lambda item: item["body_bytes"], reverse=True)

    return {
        "totals": {
            "requests": total_requests,
            "body_bytes": total_bytes,
            "header_estimate_bytes": header_bytes * total_requests,
            "wire_bytes_including_headers": total_bytes + header_bytes * total_requests,
        },
        "categories": categories,
        "paths": rows,
    }


def read_log(path: Path, *, since: str | None = None) -> list[dict]:
    records = []
    with path.open("r", encoding="utf-8", errors="replace") as stream:
        for line in stream:
            record = parse_line(line)
            if record is None:
                continue
            if since and record["time"] < since:
                continue
            records.append(record)
    return records


def _human(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TiB"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--access-log", type=Path, required=True, help="nginx access log written with the lq_timing format")
    parser.add_argument("--since", default=None, help="Keep lines whose ISO timestamp sorts at or after this prefix, e.g. 2026-12-11")
    parser.add_argument("--top", type=int, default=DEFAULT_TOP, help="How many paths to list")
    parser.add_argument("--header-bytes", type=int, default=DEFAULT_HEADER_BYTES,
                        help="Flat per-response header estimate to add; use ~120 for HTTP/1.1, ~40 for HTTP/2")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    arguments = parser.parse_args(argv)

    if not arguments.access_log.is_file():
        print(f"access log not found: {arguments.access_log}", file=sys.stderr)
        return 2
    records = read_log(arguments.access_log, since=arguments.since)
    if not records:
        print("no parsable lq_timing lines matched", file=sys.stderr)
        return 1
    report = aggregate(records, header_bytes=max(0, arguments.header_bytes))

    if arguments.json:
        report["paths"] = report["paths"][: max(1, arguments.top)]
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    totals = report["totals"]
    print(f"requests : {totals['requests']}")
    print(f"body     : {_human(totals['body_bytes'])}")
    print(f"wire     : {_human(totals['wire_bytes_including_headers'])} (headers estimated at {arguments.header_bytes} B/response)")
    print("")
    print("by category:")
    for name, bucket in sorted(report["categories"].items(), key=lambda item: item[1]["body_bytes"], reverse=True):
        print(f"  {_human(bucket['body_bytes']):>12}  {bucket['requests']:>8} req  {name}")
    print("")
    print(f"top {min(arguments.top, len(report['paths']))} paths by bytes:")
    for entry in report["paths"][: arguments.top]:
        print(
            f"  {_human(entry['body_bytes']):>12}  {entry['requests']:>7} req  "
            f"avg {entry['avg_ms']:>8.1f} ms  p95 {entry['p95_ms']:>8.1f} ms  {entry['path']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
