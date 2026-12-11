"""Read-only inventory of aged blobs missing from a supplied reference export.

An export cannot establish the absence of concurrent bindings, immutable
snapshots, embedded media or historical Git references. Treat the result as a
review queue. See docs/global-file-reference-protocol.md for the collection
protocol. Generated JPEG and WebP submission previews can also appear here.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

CONTENT_ADDRESSED_NAME_LENGTH = 64
HEX_DIGITS = frozenset("0123456789abcdef")


def is_content_addressed_name(name: str) -> bool:
    return len(name) == CONTENT_ADDRESSED_NAME_LENGTH and all(character in HEX_DIGITS for character in name)


def load_referenced_hashes(path: Path) -> set[str]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, dict):
        payload = payload.get("hashes", [])
    if not isinstance(payload, list) or not payload:
        raise ValueError("Reference file must hold a non-empty JSON array of hashes")
    referenced = {str(value).strip().lower() for value in payload if str(value).strip()}
    if not referenced:
        raise ValueError("Reference file contains no usable hashes")
    malformed = sorted(value for value in referenced if not is_content_addressed_name(value))
    if malformed:
        # A malformed export matches no blob, so an unchecked run would report
        # every aged blob as an orphan and delete it.
        raise ValueError(
            f"Reference file has {len(malformed)} entries that are not 64-character "
            f"lowercase hex digests (first: {malformed[0][:32]!r}); refusing to use it"
        )
    return referenced


def find_orphans(
    root: Path,
    referenced: set[str],
    *,
    min_age_days: float,
    now: float | None = None,
) -> list[Path]:
    if not root.is_dir():
        raise FileNotFoundError(f"Content-addressed root does not exist: {root}")
    if min_age_days < 0:
        raise ValueError("min_age_days must not be negative")
    current = time.time() if now is None else now
    cutoff = current - min_age_days * 86400
    orphans: list[Path] = []
    for path in root.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        if not is_content_addressed_name(path.name):
            continue
        if path.name in referenced:
            continue
        try:
            if path.stat().st_mtime > cutoff:
                continue
        except OSError:
            continue
        orphans.append(path)
    orphans.sort()
    return orphans


def _human(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TiB"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", type=Path, required=True, help="Content-addressed root, e.g. DATA_ROOT/media/blobs/sha256")
    parser.add_argument("--referenced-json", type=Path, required=True, help="Non-empty JSON array of hashes still referenced")
    parser.add_argument("--min-age-days", type=float, default=7.0, help="Skip files modified more recently than this")
    parser.add_argument("--dry-run", action="store_true", help="Report candidates (the default and only mode)")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    arguments = parser.parse_args(argv)

    try:
        referenced = load_referenced_hashes(arguments.referenced_json)
        orphans = find_orphans(
            arguments.data_dir, referenced, min_age_days=arguments.min_age_days
        )
    except (FileNotFoundError, ValueError, json.JSONDecodeError) as error:
        print(error, file=sys.stderr)
        return 2

    total_bytes = 0
    report = []
    for path in orphans:
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        total_bytes += size
        report.append({"path": str(path), "bytes": size})

    summary = {
        "mode": "dry-run",
        "scope": "Candidates missing from the supplied export; liveness is unverified.",
        "referenced_hashes": len(referenced),
        "orphans": len(report),
        "orphan_bytes": total_bytes,
        "deleted": 0,
        "min_age_days": arguments.min_age_days,
        "entries": report,
    }
    if arguments.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(f"mode      : {summary['mode']}")
        print(f"referenced: {summary['referenced_hashes']} hashes")
        print(f"candidates: {summary['orphans']} files, {_human(total_bytes)}")
        for entry in report[:50]:
            print(f"  {_human(entry['bytes']):>10}  {entry['path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
