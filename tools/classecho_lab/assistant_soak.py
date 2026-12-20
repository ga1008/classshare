"""Join long_capture logs with process-tree cost. Only attaches to explicit local lab PIDs."""
import argparse
import json
import math
from pathlib import Path
import re
import time

from _paths import report_path


def attach(output, labels):
    import psutil

    active = {}
    for spec in labels:
        label, raw = spec.split("=")
        if not re.fullmatch(r"[a-z0-9-]{1,40}", label) or label in active:
            raise ValueError("Invalid label")
        task = psutil.Process(int(raw))
        exe = Path(task.exe())
        if exe.name != "lesson.exe" or not exe.parent.name.startswith("ce-live-lab-"):
            raise ValueError("Expected the temporary synthetic recorder")
        active[label] = task
    deadline = time.monotonic() + 14500
    with output.open("x", encoding="utf8") as rows:
        while active and time.monotonic() < deadline:
            for name, task in list(active.items()):
                if not task.is_running():
                    active.pop(name)
                    continue
                try:
                    children = [p for p in task.children() if p.name() == "worker.exe"]
                    tree = [task, *children]
                    row = dict(name=name, elapsed=round(time.time()-task.create_time(), 2),
                               cores=len(task.cpu_affinity()), models=len(children),
                               cpu_seconds=round(sum(sum(p.cpu_times()[:2]) for p in tree), 3),
                               rss=sum(p.memory_info().rss for p in tree),
                               private=sum(p.memory_info().private for p in tree))
                    print(json.dumps(row), file=rows, flush=True)
                except psutil.NoSuchProcess:
                    continue
            if active:
                time.sleep(30)
    if active:
        raise TimeoutError("Recorder still active at four hours")


def summarize(path):
    trees = {}
    for line in path.read_text(encoding="utf8").splitlines():
        row = json.loads(line)
        trees.setdefault(row["name"], []).append(row)
    result = {}
    for name, tree in sorted(trees.items()):
        log = (path.parent / (name + ".log")).read_text(encoding="utf-8-sig")
        samples = [dict((k, int(v)) for k, v in re.findall(r"(\w+)=(\d+)", line))
                   for line in log.splitlines() if line.startswith("minute=")]
        at = re.search(r"PASS continuous_ms=(\d+) chunks=(\d+) words_present=(\d+) bytes=(\d+) wall_ms=(\d+)", log)
        if not at:
            raise ValueError(name+" incomplete")
        duration, count, nonempty, total, wall = map(int, at.groups())
        if ([s["minute"] for s in samples] != list(range(1, 1+duration//60000))
                or any(s["lost"] for s in samples) or total != 32*duration
                or not duration-150 < wall < duration+60000):
            raise ValueError(name+" continuity")
        if "mock" in name and "per-chunk SHA-256 matched" not in log:
            raise ValueError(name+" mock verification missing")
        if name.startswith(("r1-", "shipping-", "ptt")):
            protected = re.search(r"PTT nonempty=2 canceled=1 protected=(\d+)", log)
            if "ptt" in name and not protected:
                raise ValueError(name+" missing press and release")
            captions = count - (int(protected.group(1)) if protected else 0)
            if f"R1 tap captions={captions} recognized={captions}" not in log:
                raise ValueError(name+" missing feed")
            if name.startswith("shipping-") and " dropped=0 refused=0 peak=" not in log.split("R1 tap captions=")[-1]:
                raise ValueError(name+" caption drop")
        # Elapsed starts before the recorder (setup, preheat). Include late
        # calls, but don't treat a worker's exit at teardown as memory freed
        # during the lesson. Use the last sample with the full model count.
        workers = max(p["models"] for p in tree)
        last = max(p["elapsed"] for p in tree if p["models"] == workers)
        stable = [p for p in tree if last-1800 <= p["elapsed"] <= last and p["models"] == workers]
        lag = sorted(s["lag_ms"] for s in samples)
        result[name] = dict(minutes=len(lag), chunks=count, nonempty=nonempty, bytes=total,
                            wall_ms=wall, max_queue=max(s["pending"] for s in samples),
                            lag_p95_ms=lag[math.ceil(.95*len(lag))-1], lag_max_ms=lag[-1],
                            recorder_peak_mib=round(max(s["memory"] for s in samples)/1048576, 1),
                            monitored_from_sec=tree[0]["elapsed"], logical_cpus=tree[0]["cores"],
                            tree_peak_rss_mib=round(max(p["rss"] for p in tree)/1048576,1),
                            tree_peak_private_mib=round(max(p["private"] for p in tree)/1048576,1),
                            stable_samples=len(stable), sampled_until_sec=last)
        if len(stable)>2 and stable[-1]["elapsed"] > stable[0]["elapsed"]:
            start, end = stable[0], stable[-1]
            result[name].update(last30_private_change_mib=round((end["private"]-start["private"])/1048576,1),
                                last30_cpu_per_core_pct=round(100*(end["cpu_seconds"]-start["cpu_seconds"])/
                                                             (end["elapsed"]-start["elapsed"]),2))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--attach", nargs="+", metavar="label=PID")
    args=parser.parse_args()
    path=report_path(args.evidence)
    if args.attach:
        attach(path,args.attach)
    else:
        summarize(path)
