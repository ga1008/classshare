"""Recompute lab acceptance independently of the producer. No release authorization."""

import argparse
import json
from math import ceil
from pathlib import Path

from _paths import report_path


def evaluate(trials, *, stall=False):
    expected = {(12, kbps, mode) for kbps in (500, 1000, 1500) for mode in ("shared", "split")}
    expected.add((2, 750, "shared"))
    if stall:
        expected = {(12, 1500, "split")}
    errors, rows = [], []
    for t in trials:
        key = (t["viewers"], t["requested_kbps"], t["mode"])
        if key not in expected:
            errors.append(f"unexpected or duplicate case {key}")
        expected.discard(key)
        if t["frames"] < 240 or (
            stall and (t["injected_source_stall_ms"] != 350 or t["max_capture_gap_ms"] < 350)
        ):
            errors.append(f"insufficient run or missing fault {key}")
        seen = t["detail"]
        if sorted(x["viewer"] for x in seen) != list(range(key[0])):
            errors.append(f"invalid audience {key}")
            continue
        delivered = min(x["decoded"] for x in seen) / t["frames"]
        worst = max(x["latency_p95_ms"] or float("inf") for x in seen)
        join = t.get("join_to_first_p95_ms") or float("inf")
        if delivered < 0.98 or worst > 800 or join > 3000 or t["effective_fps"] < 11.4 or not t["tcp_bytes"]:
            errors.append(f"timing, delivery or traffic budget {key}")
        rows.append(
            {
                "case": key,
                "min_delivery_pct": round(100 * delivered, 2),
                "join_ms": join,
                "worst_p95_ms": worst,
                "max_relay_mib": max(r[2] for r in t["series"]),
                "discarded": sum(x["discarded"] for x in seen),
            }
        )
    if expected:
        errors.append(f"missing {sorted(expected)}")
    return rows, errors


def review(root):
    def read(name):
        return json.loads((root / name).read_text(encoding="utf-8-sig"))

    trials = read("paced.json")["trials"]
    rows, errors = evaluate(trials)
    stall, failures = evaluate(read("stall.json")["trials"], stall=True)
    errors.extend(failures)
    tests = 0
    for file in ("wx.json", "asgi.json", "native.json", "contracts-final.json"):
        r = read(file)
        if (
            r["status"] != "passed"
            or r["business_data_used"]
            or r["skipped"]
            or not r["tests"]
            or r["cleanup"] != "removed"
            or not r["worker_exit_confirmed"]
            or r["runner_exit_code"]
        ):
            errors.append(file)
        tests += r["tests"]
    p = read("pool-final.json")
    if (
        p["status"] != "passed"
        or not p["schema_removed"]
        or not p["checks"].get("200_warm_pool_unique")
        or not all(p["checks"].values())
        or len(p["races"]) != 8
        or not all(r["observed_pg_lock_wait"] for r in p["races"].values())
        or p["logical_voters"] != 200
        or p["maximum_vote_connections"] != 12
    ):
        errors.append("postgres")
    cleanups = list(root.glob("poll-*/cleanup.json"))
    if not cleanups or any(read(path)["status"] != "removed" for path in cleanups):
        errors.append("postgres cleanup")
    w = read("window-live/window.json")
    if (
        w["private_magenta_pixels"]
        or w["simulated_lock_max"]
        or w["expected_teal"] != 18
        or w["expected_navy"] != 18
        or not w["audio_overlap"]
        or w["frames"] != 48
        or w["mic"]
        or w["transport"] != "live TCP loopback"
        or not 0 < w["frames_before_lock"] <= 36
        or not 0 <= w["lock_to_black_decode_ms"] <= 1000
    ):
        errors.append("synthetic capture")
    x = read("transfer-final.json")
    if (
        x["external_attempts"]
        or x["storage_canary_hits"]
        or len(x["cases"]) != 4
        or {c["fault"] for c in x["cases"]} != {"full", "changed", "damaged", "interrupted"}
        or not all(
            c["verified"] and c["retained_blocks"] == 2 and c["resumed_bytes"] == 6291479 for c in x["cases"]
        )
        or sorted(x["receipts"]) != [[i, "received"] for i in range(1, 5)]
    ):
        errors.append("transfer")
    baseline = read("baseline-final/baseline.json")
    low = read("low-cpu.json")
    modes = {(tuple(t["size"]), t["fps"], t["decode"]) for t in low["trials"]}
    if (
        low["ffmpeg"] != baseline["rebuilt"]["ffmpeg.exe"]
        or len(low["trials"]) != 4
        or low["cpu_slots"] != 1
        or low["seconds_per_stream"] < 30
        or modes
        != {
            (size, fps, decode)
            for size, fps in [((1280, 720), 12), ((1920, 1080), 20)]
            for decode in (True, False)
        }
        or any(t["frames"] != low["seconds_per_stream"] * t["fps"] for t in low["trials"])
    ):
        errors.append("codec")
    if read("room.json")["verdict"] != "inventory_only_no_admission":
        errors.append("inventory")
    for mode in ("Send", "Receive"):
        link = read(f"link-{mode.lower()}.json")
        if (
            link["mode"] != mode
            or link["status"] != "complete"
            or not link["loopback"]
            or link["bytes"] != 16 * 1024**2
        ):
            errors.append(f"loopback {mode}")
    # Compare against an explicitly assumed available aggregate, not negotiated link speed.
    limits = []
    for mbps in [20, 50, 80, 200, 500]:
        for n in [12, 40, 60, 100, 200]:
            eligible = [kbps for kbps in [500, 1000, 1500] if kbps * n * 1.25 / 1000 <= mbps * 0.8]
            rate = max(eligible, default=0)
            rem = mbps * 0.8 - rate * n * 1.25 / 1000
            limits.append(
                {
                    "aggregate_mbps": mbps,
                    "students": n,
                    "budget_only_kbps": rate,
                    "spare_mbps": round(rem, 2),
                    "file_100MB_each_floor_seconds": ceil(n * 800 / rem) if rem > 0 and rate else None,
                }
            )
    return {
        "automatic_checks": "failed" if errors else "passed",
        "errors": errors,
        "tests": tests,
        "scope": "synthetic+loopback only",
        "field_approved": False,
        "live_window": w,
        "media": rows,
        "encoder_stall": stall,
        "hypothetical_link_budgets": limits,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("evidence", type=Path)
    args = parser.parse_args()
    root = report_path(args.evidence)
    data = review(root)
    (root / "summary.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")
    print(data["automatic_checks"], data["tests"], data["errors"])
    raise SystemExit(bool(data["errors"]))
