"""Capacity estimates from measured HTTP frames. No socket, device or DB claims."""
import argparse
import heapq
import json
import math
import random
from pathlib import Path

from _paths import report_path


def p95(samples):
    return round(sorted(samples)[math.ceil(.95 * len(samples))-1], 3)


def run(sizes, n, seconds, *, weak=False, mixed=False):
    """Single FIFO bottleneck. Bulk resources travel on a separate LAN."""
    rng = random.Random(1226)
    rate, rtt, loss = (2_000_000, .2, .02) if weak else (7_000_000, .04, 0)
    outages = [(600,610), (1200,1230), (2400,2580), (3600,3900)] if weak else []
    events = []
    swaps = 50 if seconds == 14400 else 0
    for seat in range(n):
        web, native = sizes["V0" if mixed and seat % 4 == 0 else "M6"]
        for period, size in ((15, web), (30, native)):
            t = rng.random()*period
            while t < seconds:
                events.append((t, seat, size, False))
                t += period
        for turn in range(1, swaps+1):
            events.append((turn * seconds / (swaps+1), seat, sizes["cold"], False))
        # One acknowledged interaction per student per five minutes.
        for t in range(60, seconds, 300):
            events.append((t, seat, sizes["interaction"], True))
    heapq.heapify(events)
    available = 0
    seq = 0
    wire = 0
    pending = {}
    ack = set()
    dropped_reads = retried = 0
    interaction_ms, steady = [], []
    while events:
        t, seat, size, write = heapq.heappop(events)
        outage = next((end for start,end in outages if start<=t<end), None)
        if outage:
            if not write:
                dropped_reads += 1
                continue
            pending[seat] = t
            heapq.heappush(events,(outage+rng.uniform(3,7),seat,size,write))
            continue
        parts = math.ceil(size/1460)
        lost = sum(rng.random()<loss for _ in range(parts))
        retried += lost
        cost = size + lost * min(1460,size)
        wire += cost
        available = max(t,available) + 8*cost/rate
        done = available + rtt*(1+int(lost>0))
        if write:
            key = seat, int(pending.pop(seat,t))
            assert key not in ack
            ack.add(key)
            interaction_ms.append((done-key[1])*1000)
        else:
            steady.append((done-t)*1000)
        seq += 1
    expected = n * len(range(60, seconds, 300))
    assert len(ack)==expected and not pending
    return dict(seats=n, seconds=seconds, old_fraction=.25 if mixed else 0, rate=rate,
                rtt_ms=rtt*1000, loss=loss, outages=outages, swaps_per_seat=swaps,
                simulated_acks=len(ack), lost_segments=retried, suppressed_reads=dropped_reads,
                requests=seq, estimated_bytes=wire, read_p95_ms=p95(steady),
                interaction_p95_ms=p95(interaction_ms), max_interaction_ms=round(max(interaction_ms)),
                drain_s=round(max(available-seconds,0),3))


def calculate(src):
    def read(p):
        return json.loads((src / p).read_bytes())
    warm = {}
    sizes = {}
    for name in ("V0", "V1", "V2", "V2-actions", "V3", "V4", "M6"):
        rows = read("baselineFinal/"+name+".json")["rows"]
        hot = [r for r in rows if r["stage"]=="warm"]
        assert len(hot)==18
        sizes[name] = [sum(x["tx"]+x["rx"] for x in hot if x["source"]==k)/9 for k in ("web","ce")]
        warm[name] = dict(wire=sum(x["tx"]+x["rx"] for x in hot), p95_ms=p95([x["ms"] for x in hot]),
                          cold_bytes=sum(x["tx"]+x["rx"] for x in rows if x["stage"]=="cold")/3)
    # Conservative sizing proxy for an interaction. Only the in-memory ID,
    # not its value or payload, is represented in this discrete event model.
    sizes["interaction"] = max(sum(r[k] for k in ("up","down","request_headers","response_headers"))
                               for r in read("verified/http.json") if r["route"] in ("apply","approve"))
    sizes["cold"] = warm["M6"]["cold_bytes"]
    scenarios = [run(sizes,n,t,weak=w,mixed=True)
                 for n in (40,200) for t in (4800,14400) for w in (False,True)]
    base = run({**sizes,"M6":sizes["V0"]},200,4800)
    current = run(sizes,200,4800)
    return dict(model_only=True, seed=1226, warm=warm, sizes=sizes,
                steady_change=current["estimated_bytes"]/base["estimated_bytes"]-1, scenarios=scenarios)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("evidence",type=Path)
    root = report_path(p.parse_args().evidence)
    data = calculate(root)
    (root/"model.json").write_text(json.dumps(data,indent=2))
    print(data["steady_change"], len(data["scenarios"]))
