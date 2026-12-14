"""Low-headroom codec stress. No live devices. Use the exact bundled ffmpeg."""

import argparse
import hashlib
import json
import subprocess
import time
from pathlib import Path

import psutil
from _paths import report_path


def run(binary, width, height, fps, seconds, decode):
    # New FFmpeg children inherit this lab process' single logical CPU affinity.
    args = [
        binary,
        "-nostdin",
        "-loglevel",
        "error",
        "-nostats",
        "-filter_threads",
        "1",
        "-f",
        "lavfi",
        "-i",
        f"testsrc2=size={width}x{height}:rate={fps}:duration={seconds}",
        "-f",
        "lavfi",
        "-i",
        f"anoisesrc=r=32000:d={seconds}:a=0.03:seed=22",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-threads",
        "2",
        "-crf",
        "29" if height == 720 else "24",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "48k" if height == 720 else "80k",
        "-f",
        "matroska",
        "pipe:1" if decode else "pipe:2",
    ]
    if not decode:
        args[1:1] = ["-progress", "pipe:1"]
    # For encoding alone, discard the muxed stream without sending bytes to the console.
    start = time.perf_counter()
    with subprocess.Popen(
        args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW
    ) as source:
        try:
            if decode:
                with subprocess.Popen(
                    [
                        binary,
                        "-nostdin",
                        "-loglevel",
                        "error",
                        "-threads",
                        "1",
                        "-xerror",
                        "-i",
                        "pipe:0",
                        "-progress",
                        "pipe:1",
                        "-f",
                        "null",
                        "-",
                    ],
                    stdin=source.stdout,
                    stdout=subprocess.PIPE,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                ) as sink:
                    source.stdout.close()
                    try:
                        progress = sink.communicate(timeout=180)[0]
                    except subprocess.TimeoutExpired:
                        sink.kill()
                        sink.wait()
                        raise
                    if sink.returncode:
                        raise ValueError("Decode failed")
                source.wait(timeout=10)
            else:
                progress = source.communicate(timeout=180)[0]
            if source.returncode:
                raise ValueError("Source failed")
        finally:
            if source.poll() is None:
                source.kill()
                source.wait()
    elapsed = time.perf_counter() - start
    fields = dict(line.split("=", 1) for line in progress.decode().splitlines() if "=" in line)
    if int(fields["frame"]) != fps * seconds or fields["progress"] != "end":
        raise ValueError(fields)
    return {
        "size": [width, height],
        "fps": fps,
        "decode": decode,
        "frames": int(fields["frame"]),
        "wall_seconds": round(elapsed, 3),
        "realtime_ratio": round(seconds / elapsed, 2),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    output = report_path(args.report)
    output.parent.mkdir(parents=True, exist_ok=True)
    path = args.root.resolve(strict=True) / "release/ClassEcho-1.16.0/ffmpeg.exe"
    with path.open("rb") as f:
        checksum = hashlib.file_digest(f, "sha256").hexdigest()
    process = psutil.Process()
    original = process.cpu_affinity()
    cases = []
    try:
        process.cpu_affinity(original[:1])
        for w, h, fps in [(1280, 720, 12), (1920, 1080, 20)]:
            for replay in [False, True]:
                case = run(path, w, h, fps, 30, replay)
                print(case, flush=True)
                cases.append(case)
    finally:
        process.cpu_affinity(original)
    output.write_text(
        json.dumps({"cpu_slots": 1, "seconds_per_stream": 30, "ffmpeg": checksum, "trials": cases}, indent=2)
    )
