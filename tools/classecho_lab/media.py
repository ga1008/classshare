# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["aiortc==1.14.0","av==16.1.0","psutil==7.1.3","pyopenssl==25.3.0","cryptography==46.0.5"]
# ///
"""A04, closed loopback only. 3 processes: one encoder, fanout, N real WebRTC sinks.
Run with uv run --isolated --python 3.12 tools/classecho_lab/media.py OUTPUT.
The sender forwards compressed access units; this is not a production SFU.
"""

import argparse
import asyncio
import json
import multiprocessing as mp
import random
import sys
from fractions import Fraction
from importlib.metadata import version
from math import ceil
from pathlib import Path
from time import perf_counter as now
from time import sleep
from unittest.mock import patch

import aioice.ice
import aiortc
import av
import psutil
from _paths import report_path
from aiortc import RTCConfiguration, RTCPeerConnection, RTCRtpSender, VideoStreamTrack
from aiortc.codecs.h264 import H264Decoder
from aiortc.mediastreams import MediaStreamError

FPS = 12
TIME = Fraction(1, FPS)
CFG = RTCConfiguration(iceServers=[])
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


def p95(data):
    return round(sorted(data)[ceil(len(data) * 0.95) - 1], 2) if data else None


def encode(pipe, kbps, total, cpus, stall_ms):
    proc = psutil.Process()
    proc.cpu_affinity(cpus)
    codec = av.CodecContext.create("libx264", "w")
    codec.width, codec.height, codec.pix_fmt = 1280, 720, "yuv420p"
    codec.time_base, codec.framerate = TIME, FPS
    codec.thread_count, codec.bit_rate = 2, kbps * 1000
    codec.options = {
        "preset": "ultrafast",
        "tune": "zerolatency",
        "profile": "baseline",
        "x264-params": f"keyint=12:scenecut=0:nal-hrd=cbr:vbv-maxrate={kbps}:vbv-bufsize={kbps}",
    }
    # Synthetic changing rows and 16-bit frame counter; no desktop or microphone.
    rand = random.Random(17)
    raw = bytearray(rand.randbytes(1280 * 720))
    due = now()
    proc.cpu_percent()
    # Extra frames flush the receiver jitter buffer; not part of the measured interval.
    for i in range(total + 3):
        sleep(max(0, due - now()))
        if stall_ms and i == total // 2:
            sleep(stall_ms / 1000)
        captured = now()
        # Do not turn a scheduler stall into a burst of obsolete frames.
        due = max(due + 1 / FPS, captured + 0.75 / FPS)
        offset = (i * 7936) % (len(raw) - 12288)
        raw[offset : offset + 12288] = rand.randbytes(12288)
        row = b"".join(bytes([235 if i & (1 << j) else 16]) * 16 for j in range(16))
        for y in range(16):
            raw[y * 1280 : y * 1280 + 256] = row
        frame = av.VideoFrame(1280, 720, "yuv420p")
        frame.planes[0].update(raw)
        for c in frame.planes[1:]:
            c.update(bytes([128]) * c.buffer_size)
        frame.pts, frame.time_base = i, TIME
        (packet,) = codec.encode(frame)
        pipe.send((i, captured, bytes(packet)))
    pipe.send({"cpu_pct_one_core": proc.cpu_percent(), "rss_mib": round(proc.memory_info().rss / 1048576, 1)})
    pipe.close()


class EncodedTrack(VideoStreamTrack):
    def __init__(self):
        super().__init__()
        self.queue = asyncio.Queue(maxsize=6)
        self.wait_key = False
        self.discarded = 0

    def push(self, index, stamp, data):
        if self.queue.full():
            self.wait_key = True
            while not self.queue.empty():
                self.queue.get_nowait()
                self.discarded += 1
        if self.wait_key and index % FPS:
            self.discarded += 1
            return
        self.wait_key = False
        self.queue.put_nowait((index, stamp, data))

    async def recv(self):
        i, stamp, data = await self.queue.get()
        # One lagging receiver never blocks a send to others.
        await asyncio.sleep(max(0, stamp - now()))
        packet = av.Packet(data)
        packet.pts, packet.time_base = i, TIME
        return packet


class SingleThreadDecode(H264Decoder):
    def __init__(self):
        super().__init__()
        self.codec.thread_count = 1


async def consume(track, samples):
    try:
        while True:
            frame = await track.recv()
            raw = memoryview(frame.planes[0])
            line = frame.planes[0].line_size
            i = sum(1 << j for j in range(16) if raw[8 * line + j * 16 + 8] > 128)
            samples.append((i, now()))
    except MediaStreamError:
        return


async def audience(pipe, count):
    clients = [RTCPeerConnection(CFG) for _ in range(count)]
    samples = [[] for _ in clients]
    tasks = []
    try:
        for pc, rows in zip(clients, samples):
            pc.on("track", lambda track, rows=rows: tasks.append(asyncio.create_task(consume(track, rows))))
            await pc.setRemoteDescription(await asyncio.to_thread(pipe.recv))
            await pc.setLocalDescription(await pc.createAnswer())
            pipe.send(pc.localDescription)
        await asyncio.to_thread(pipe.recv)
        pipe.send(samples)
    finally:
        await asyncio.gather(*(pc.close() for pc in clients))
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        pipe.close()


def receivers(pipe, n, cores):
    psutil.Process().cpu_affinity(cores)
    with (
        patch.object(aioice.ice, "get_host_addresses", return_value=["127.0.0.1"]),
        patch("aiortc.codecs.H264Decoder", SingleThreadDecode),
    ):
        asyncio.run(audience(pipe, n))


async def bulk_client(reader, writer):
    try:
        while await reader.read(65536):
            pass
    finally:
        writer.close()
        await writer.wait_closed()


async def competing_file(stop, tracks):
    # Simultaneous paced TCP traffic, not a LAN throughput estimate.
    server = await asyncio.start_server(bulk_client, "127.0.0.1", 0)
    sent = 0
    async with server:
        _, writer = await asyncio.open_connection(*server.sockets[0].getsockname())
        try:
            while not stop.is_set():
                if any(track.queue.qsize() >= 2 for track in tracks):
                    await asyncio.sleep(0.1)
                    continue
                writer.write(bytes(65536))
                await writer.drain()
                sent += 65536
                await asyncio.sleep(0.025)
        finally:
            writer.close()
            await writer.wait_closed()
    return sent


async def run(n, rate, seconds, dedicated, cores, stall_ms):
    joining = now()
    control, target = mp.Pipe()
    receive, source = mp.Pipe(duplex=False)
    audience_proc = mp.Process(target=receivers, args=(target, n, cores[4:]))
    audience_proc.start()
    target.close()
    peers = [RTCPeerConnection(CFG) for _ in range(n)]
    tracks = [EncodedTrack() for _ in peers]
    proc = psutil.Process()
    proc.cpu_affinity(cores[:2])
    total = seconds * FPS
    cpu = []
    workers = [audience_proc]
    done = asyncio.Event()
    file_task = None
    try:
        for pc, track in zip(peers, tracks):
            tx = pc.addTransceiver(track, direction="sendonly")
            tx.setCodecPreferences(
                [c for c in RTCRtpSender.getCapabilities("video").codecs if c.mimeType == "video/H264"]
            )
            await pc.setLocalDescription(await pc.createOffer())
            candidates = [x for x in pc.localDescription.sdp.splitlines() if x.startswith("a=candidate")]
            if not candidates or any(" 127.0.0.1 " not in x for x in candidates):
                raise RuntimeError("non-loopback candidate")
            control.send(pc.localDescription)
            await pc.setRemoteDescription(await asyncio.to_thread(control.recv))
        async with asyncio.timeout(15):
            while any(p.connectionState != "connected" for p in peers):
                await asyncio.sleep(0.025)
        encoder = mp.Process(
            target=encode, args=(source, rate, total, cores[2:4] if dedicated else cores[:2], stall_ms)
        )
        encoder.start()
        source.close()
        workers.append(encoder)
        frames, size = {}, 0
        for k in range(total + 3):
            i, t, data = await asyncio.to_thread(receive.recv)
            if k == 0:
                proc.cpu_percent()
                file_task = asyncio.create_task(competing_file(done, tracks))
            if i != k:
                raise RuntimeError("encoder sequence")
            frames[k] = t
            if k < total:
                size += len(data)
            for j, track in enumerate(tracks):
                # One receiver stalls periodically, the others see small jitter.
                ms = 165 if j == n - 1 and k % 18 == 7 else (k * 13 + j * 23) % 32
                track.push(i, now() + ms / 1000, data)
            # Drain IPC without flooding an audience after a blocked relay.
            if now() - t > 1 / FPS:
                await asyncio.sleep(0.020)
            if k % FPS == FPS - 1:
                cpu.append(
                    [
                        k // FPS + 1,
                        proc.cpu_percent(),
                        round(proc.memory_info().rss / 1048576, 1),
                        round((now() - t) * 1000),
                        sum(x.discarded for x in tracks),
                    ]
                )
        enc = await asyncio.to_thread(receive.recv)
        done.set()
        await asyncio.sleep(0.8)
        control.send("finish")
        samples = await asyncio.to_thread(control.recv)
        payload = 0
        for pc in peers:
            stats = await pc.getStats()
            payload += sum(s.bytesSent for s in stats.values() if s.type == "transport")
        delays, first, outcomes = [], [], []
        for j, rows in enumerate(samples):
            if any(i not in frames for i, _ in rows):
                raise RuntimeError("corrupt frame marker")
            rows = [(i, t) for i, t in rows if i < total]
            ms = [(t - frames[i]) * 1000 for i, t in rows]
            first_ms = round((rows[0][1] - frames[0]) * 1000) if rows else None
            if rows:
                first.append(first_ms)
            delays.extend(ms)
            outcomes.append(
                {
                    "viewer": j,
                    "decoded": len({i for i, _ in rows}),
                    "first_ms": first_ms,
                    "latency_p95_ms": p95(ms),
                    "discarded": tracks[j].discarded,
                }
            )
        duration = frames[total - 1] - frames[0] + 1 / FPS
        return {
            "viewers": n,
            "requested_kbps": rate,
            "mode": "split" if dedicated else "shared",
            "frames": total,
            "injected_source_stall_ms": stall_ms,
            "source_seconds": round(duration, 3),
            "encoder": enc,
            "encoded_kbps": round(size * 8 / duration / 1000),
            "transport_mbps": round(payload * 8 / (duration + 3 / FPS) / 1e6, 2),
            "tcp_bytes": await file_task,
            "first_after_capture_p95_ms": p95(first),
            "join_to_first_p95_ms": round((frames[0] - joining) * 1000 + p95(first), 2) if first else None,
            "effective_fps": round(total / duration, 2),
            "max_capture_gap_ms": round(max(frames[i] - frames[i - 1] for i in range(1, total)) * 1000),
            "decode_p95_ms": p95(delays),
            "worst_viewer_p95_ms": max(x["latency_p95_ms"] or 0 for x in outcomes),
            "relay_cpu_pct_p95": p95([x[1] for x in cpu]),
            "series": cpu,
            "detail": outcomes,
        }
    finally:
        done.set()
        if file_task:
            await file_task
        await asyncio.gather(*(p.close() for p in peers))
        for c in [control, target, source, receive]:
            c.close()
        for p in workers:
            p.join(timeout=5)
            if p.is_alive():
                p.terminate()
                p.join()
            p.close()
        proc.cpu_affinity(cores)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("report", type=Path)
    parser.add_argument("--seconds", type=int, choices=range(5, 121), default=12, metavar="5..120")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--quick", action="store_true")
    mode.add_argument("--stall", action="store_true", help="12 viewers, 1500 kbps, 350 ms encoder pause")
    args = parser.parse_args()
    cores = psutil.Process().cpu_affinity()
    if len(cores) < 6:
        raise SystemExit("Requires >=6 logical CPUs to separate the lab's receiver processes")
    report = {
        "aiortc": aiortc.__version__,
        "av": av.__version__,
        "pyopenssl": version("pyopenssl"),
        "cryptography": version("cryptography"),
        "columns": ["second", "cpu_one_core_pct", "rss_mib", "capture_to_relay_ms", "discarded_total"],
        "trials": [],
    }
    args.report = report_path(args.report)
    args.report.parent.mkdir(exist_ok=True, parents=True)
    matrix = [(2, 750, False)]
    if args.stall:
        matrix = [(12, 1500, True)]
    elif not args.quick:
        matrix += [(12, rate, split) for rate in [500, 1000, 1500] for split in [False, True]]
    with patch.object(aioice.ice, "get_host_addresses", return_value=["127.0.0.1"]):
        for n, rate, split in matrix:
            result = asyncio.run(run(n, rate, args.seconds, split, cores, 350 if args.stall else 0))
            report["trials"].append(result)
            args.report.write_text(json.dumps(report, indent=2), encoding="utf8")
            print({k: v for k, v in result.items() if k not in ("series", "detail")}, flush=True)
            if (
                not result["join_to_first_p95_ms"]
                or result["join_to_first_p95_ms"] > 3000
                or result["effective_fps"] < 11.4
                or len(result["detail"]) != n
                or any(
                    x["decoded"] < 0.98 * result["frames"]
                    or x["first_ms"] > 3000
                    or x["latency_p95_ms"] > 800
                    for x in result["detail"]
                )
            ):
                raise RuntimeError("Viewer timing or frame budget missed; inspect report")
