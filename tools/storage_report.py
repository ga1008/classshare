"""Inventory the LanShare data volume: what grows, how big, where the space went.

Read-only. This tool never deletes, moves or rewrites anything, so it is safe to
point at a copied data directory or at the live volume during a maintenance
window. The companion reference-export comparison is also read-only.

Usage::

    python tools/storage_report.py --data-dir /lanshare/data
    python tools/storage_report.py --data-dir /lanshare/data --json
"""
from __future__ import annotations

import argparse
import heapq
import json
import shutil
import sys
from pathlib import Path

CONTENT_ADDRESSED_NAME_LENGTH = 64
DEFAULT_TOP_FILES = 20
DEFAULT_TOP_DIRECTORIES = 25


def _is_content_addressed(name: str) -> bool:
    if len(name) != CONTENT_ADDRESSED_NAME_LENGTH:
        return False
    return all(character in "0123456789abcdef" for character in name)


def collect_report(data_dir: Path, *, top_files: int = DEFAULT_TOP_FILES) -> dict:
    if not data_dir.is_dir():
        raise FileNotFoundError(f"Data directory does not exist: {data_dir}")

    by_directory = {}
    total_files = total_bytes = 0
    content_addressed = {"files": 0, "bytes": 0}
    largest = []

    for path in data_dir.rglob("*"):
        try:
            if not path.is_file() or path.is_symlink():
                continue
            size = path.stat().st_size
        except OSError:
            continue
        relative = path.relative_to(data_dir)
        total_files += 1
        total_bytes += size
        if len(relative.parts) > 1:
            name = relative.parts[0]
            directory = by_directory.setdefault(name, {"path": name, "files": 0, "bytes": 0})
            directory["files"] += 1
            directory["bytes"] += size
        if _is_content_addressed(path.name):
            content_addressed["files"] += 1
            content_addressed["bytes"] += size
        heapq.heappush(largest, (size, str(relative)))
        if len(largest) > top_files:
            heapq.heappop(largest)

    directories = sorted(by_directory.values(), key=lambda item: (-item["bytes"], item["path"]))

    usage = shutil.disk_usage(data_dir)
    return {
        "data_dir": str(data_dir),
        "disk": {
            "total_bytes": usage.total,
            "used_bytes": usage.used,
            "free_bytes": usage.free,
            "used_percent": round(usage.used / usage.total * 100, 1) if usage.total else 0.0,
        },
        "totals": {"files": total_files, "bytes": total_bytes},
        "directories": directories[:DEFAULT_TOP_DIRECTORIES],
        "content_addressed": content_addressed,
        "largest_files": [{"path": name, "bytes": size} for size, name in sorted(largest, reverse=True)],
    }


def _human(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TiB"


def render_text(report: dict) -> str:
    lines = [f"data dir : {report['data_dir']}"]
    disk = report["disk"]
    lines.append(
        f"disk     : {_human(disk['used_bytes'])} / {_human(disk['total_bytes'])} used "
        f"({disk['used_percent']}%), {_human(disk['free_bytes'])} free"
    )
    totals = report["totals"]
    lines.append(f"tracked  : {totals['files']} files, {_human(totals['bytes'])}")
    addressed = report["content_addressed"]
    lines.append(
        f"blobs    : {addressed['files']} content-addressed files, {_human(addressed['bytes'])}"
    )
    lines.append("")
    lines.append("top directories:")
    for entry in report["directories"]:
        lines.append(f"  {_human(entry['bytes']):>12}  {entry['files']:>8} files  {entry['path']}")
    lines.append("")
    lines.append("largest files:")
    for entry in report["largest_files"]:
        lines.append(f"  {_human(entry['bytes']):>12}  {entry['path']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", type=Path, required=True, help="LanShare DATA_ROOT to inspect (read-only)")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON instead of a table")
    parser.add_argument("--top-files", type=int, default=DEFAULT_TOP_FILES, help="How many largest files to list")
    arguments = parser.parse_args(argv)
    try:
        report = collect_report(arguments.data_dir, top_files=max(1, arguments.top_files))
    except FileNotFoundError as error:
        print(error, file=sys.stderr)
        return 2
    if arguments.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(render_text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
