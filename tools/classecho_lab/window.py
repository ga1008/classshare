"""A03: synthetic private desktop -> selected window -> H264 loopback viewer."""

import argparse
import json
import os
import socket
import struct
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import numpy as np
from _paths import report_path, scratch_root

FRAME_SIZE = 640 * 360 * 3


@contextmanager
def stream(args, **kwargs):
    with subprocess.Popen(args, stdin=subprocess.PIPE, **kwargs) as child:
        try:
            yield child
            child.stdin.close()
            if child.wait(timeout=10):
                raise RuntimeError("Media process failed")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()


def observe(reader):
    viewed, frames = [], []
    while pixels := reader.read(FRAME_SIZE):
        viewed.append(time.perf_counter())
        frames.append(pixels)
    return viewed, np.frombuffer(b"".join(frames), np.uint8).reshape(-1, 360, 640, 3)


def receive(listener, dest, ff, kwargs):
    decoder = [
        ff,
        "-v",
        "error",
        "-probesize",
        "32",
        "-analyzeduration",
        "0",
        "-threads",
        "1",
        "-flags",
        "low_delay",
        "-f",
        "matroska",
        "-i",
        "pipe:0",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-flush_packets",
        "1",
        "pipe:1",
    ]
    with (
        listener.accept()[0] as peer,
        dest.open("xb") as out,
        ThreadPoolExecutor(1) as pool,
    ):
        peer.settimeout(10)
        with stream(decoder, stdout=subprocess.PIPE, **kwargs) as child:
            observed = pool.submit(observe, child.stdout)
            while data := peer.recv(65536):
                out.write(data)
                child.stdin.write(data)
                child.stdin.flush()
            child.stdin.close()
            return observed.result(timeout=10)


def send_live(box, ff, port, kwargs):
    # Tail a private, synthetic source while the desktop probe is running.
    raw = Path(box) / "frames.bgr"
    stamps = []
    deadline = time.monotonic() + 12
    encoder = [
        ff,
        "-v",
        "error",
        "-f",
        "rawvideo",
        "-pixel_format",
        "bgr24",
        "-video_size",
        "640x360",
        "-framerate",
        "12",
        "-i",
        "pipe:0",
        "-an",
        "-c:v",
        "libx264",
        "-threads",
        "2",
        "-preset",
        "ultrafast",
        "-tune",
        "zerolatency",
        "-pix_fmt",
        "yuv420p",
        "-f",
        "matroska",
        "-cluster_time_limit",
        "1",
        "-flush_packets",
        "1",
        f"tcp://127.0.0.1:{port}",
    ]
    with stream(encoder, **kwargs) as child:
        while not raw.exists():
            if time.monotonic() > deadline:
                raise TimeoutError("Lesson window did not start")
            time.sleep(0.005)
        with raw.open("rb") as source:
            for index in range(48):
                while raw.stat().st_size < (index + 1) * (8 + FRAME_SIZE):
                    if time.monotonic() > deadline:
                        raise TimeoutError("Missing lesson frames")
                    time.sleep(0.003)
                stamps.append(struct.unpack("<d", source.read(8))[0])
                child.stdin.write(source.read(FRAME_SIZE))
                child.stdin.flush()
    return stamps


def run(root, output):
    root, output = root.resolve(strict=True), report_path(output)
    output.mkdir(parents=True, exist_ok=True)
    here = Path(__file__).resolve().parent
    csc = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    ff = root / "release/ClassEcho-1.16.0/ffmpeg.exe"
    with tempfile.TemporaryDirectory(dir=scratch_root(), prefix="ce-windows-") as box:
        kwargs = {
            "cwd": box,
            "creationflags": subprocess.CREATE_NO_WINDOW,
            "env": dict(os.environ, TMP=box, TEMP=box),
        }
        for build in [
            ["/out:private.exe", root / "tests" / "PrivateDesktop.cs"],
            [
                "/out:probe.exe",
                "/target:winexe",
                "/r:System.Windows.Forms.dll",
                "/r:System.Drawing.dll",
                here / "WindowProbe.cs",
            ],
        ]:
            result = subprocess.run([csc, "/nologo", *build], capture_output=True, check=False, **kwargs)
            if result.returncode:
                raise RuntimeError(result.stdout + result.stderr)
        # Only synthetic noise; no OS audio devices.
        with subprocess.Popen(
            [
                ff,
                "-v",
                "error",
                "-re",
                "-f",
                "lavfi",
                "-i",
                "anoisesrc=d=6:c=pink:r=16000:a=0.02:seed=8",
                "-c:a",
                "aac",
                "audio.m4a",
            ],
            **kwargs,
        ) as audio:
            start = time.monotonic()
            with socket.socket() as listener, ThreadPoolExecutor(max_workers=2) as pool:
                listener.bind(("127.0.0.1", 0))
                listener.listen()
                listener.settimeout(12)
                transfer = pool.submit(receive, listener, output / "viewer.mkv", ff, kwargs)
                capture = pool.submit(
                    subprocess.run,
                    [Path(box) / "private.exe", Path(box) / "probe.exe"],
                    check=True,
                    **kwargs,
                )
                stamps = send_live(box, ff, listener.getsockname()[1], kwargs)
                capture.result()
                elapsed = time.monotonic() - start
                viewed, frames = transfer.result()
            concurrent = audio.poll() is None
            audio.wait(timeout=10)
            if audio.returncode or not concurrent:
                raise RuntimeError("No concurrent fixture audio")
        if len(viewed) != 48 or len(frames) != 48:
            raise RuntimeError("Stream frame count mismatch")
        delays = np.subtract(viewed, stamps) * 1000
        if min(delays) < 0 or viewed[0] >= stamps[36]:
            raise RuntimeError("No live observation before source revocation")
        stats = {
            "frames": len(frames),
            "capture_seconds": round(elapsed, 3),
            "audio_overlap": concurrent,
            "private_magenta_pixels": int(((frames[:, :, :, 0] > 180) & (frames[:, :, :, 2] > 180)).sum()),
            "expected_teal": int(np.sum(frames[:18, :, :, 1].mean(axis=(1, 2)) > 100)),
            "expected_navy": int(np.sum(frames[18:36, :, :, 2].mean(axis=(1, 2)) > 100)),
            "simulated_lock_max": int(frames[36:].max()),
            "mic": False,
            "transport": "live TCP loopback",
            "first_decode_ms": round(float(delays[0]), 2),
            "decode_p95_ms": round(float(np.percentile(delays, 95)), 2),
            "lock_to_black_decode_ms": round(float(delays[36]), 2),
            "frames_before_lock": sum(t < stamps[36] for t in viewed),
        }
        print(stats)
        (output / "window.json").write_text(json.dumps(stats, indent=2))
        if (
            len(frames) != 48
            or stats["private_magenta_pixels"]
            or stats["expected_teal"] != 18
            or stats["expected_navy"] != 18
            or stats["simulated_lock_max"] > 0
            or stats["lock_to_black_decode_ms"] > 1000
        ):
            raise RuntimeError("Viewer output failed privacy or availability checks")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    run(args.root, args.output)
