"""Windows offline ClassEcho classroom ASR soak. Synthetic Chinese speech only.

Run with a trusted, locally built installer as input. The harness does not install
anything. It reads only the bundled worker, FFmpeg and the existing small model.
It tests the actual binary framing, holding the same decoder open until EOF.
"""
import argparse
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import struct
import subprocess
import sys
import tempfile
import threading
from time import perf_counter
import zipfile

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import report_path, scratch_root


PHRASES = (
    ("同学们好，今天我们一起学习计算机网络，请看屏幕上的例子。", "计算机网络"),
    ("请大家想一想，路由器和交换机的工作方式有什么区别。", "交换机"),
    ("第一组同学负责记录实验结果，第二组负责检查网线。", "实验结果"),
    ("当我们打开网页的时候，浏览器首先需要知道服务器的地址。", "浏览器"),
    ("请用一分钟时间，和同桌讨论一下刚才的问题。", "一分钟"),
    ("同学们打开命令提示符，观察屏幕上显示的信息。", "屏幕"),
    ("如果主机不能访问互联网，我们应该从哪里开始检查。", "互联网"),
    ("请大家在下课以前提交今天的作业，注意检查文件名。", "作业"),
    ("刚才这位同学的回答非常准确，我们继续看下一张图。", "回答"),
    ("我们来看一个简单的例子，如何把两个不同的网络连接起来。", "例子"),
    ("现在请大家打开课本，找到第三章的第一道思考题。", "课本"),
    ("今天的内容先讲到这里，下一节课我们要做一个小实验。", "下一节课"),
)
RATE = 32000


def voices(temp):
    # Memory-only SAPI, mono PCM 16 kHz 16-bit. Encode the command to avoid locale loss.
    command = """
    $ErrorActionPreference='Stop'
    $v=New-Object -ComObject SAPI.SpVoice
    $v.Voice=$v.GetVoices('Language=804').Item(0)
    $v.Rate=1
    foreach ($line in @(%s)){
        $out=New-Object -ComObject SAPI.SpMemoryStream
        $out.Format.Type=18
        $v.AudioOutputStream=$out
        $null=$v.Speak($line)
        [Console]::WriteLine([Convert]::ToBase64String($out.GetData()))
    }
    """ % ",".join("'" + phrase + "'" for phrase, _ in PHRASES)
    encoded = base64.b64encode(command.encode("utf-16le")).decode("ascii")
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive",
                             "-EncodedCommand", encoded], cwd=temp, stdout=subprocess.PIPE,
                            timeout=60, check=True)
    blocks = [base64.b64decode(row, validate=True) for row in result.stdout.splitlines()]
    if len(blocks) != len(PHRASES) or any(not 2 * RATE <= len(b) <= 8 * RATE for b in blocks):
        raise RuntimeError("Check the installed Chinese SAPI voice and its speaking rate")
    return blocks


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def prepare(archive, temp):
    with zipfile.ZipFile(archive) as bundle:
        for name in bundle.namelist():
            if name == "ffmpeg.exe" or name.startswith("engine/"):
                if not (temp / name).resolve().is_relative_to(temp):
                    raise ValueError("Invalid bundle entry")
                bundle.extract(name, temp)
    ffmpeg = temp / "ffmpeg.exe"
    samples = voices(temp)
    # Reproduce the 16 kHz classroom pipe and ensure no sample was dropped.
    data = b"".join(samples)
    out = subprocess.run([ffmpeg, "-nostdin", "-loglevel", "error", "-f", "s16le",
                          "-ar", "16000", "-ac", "1", "-i", "pipe:0", "-vn", "-ac", "1",
                          "-ar", "16000", "-threads", "1", "-c:a", "pcm_s16le", "-f", "s16le",
                          "-flush_packets", "1", "pipe:1"], cwd=temp, input=data,
                         stdout=subprocess.PIPE, timeout=30, check=True)
    if out.stdout != data:
        raise RuntimeError("PCM changed on FFmpeg round trip")
    return samples


def line(process):
    raw = process.stdout.readline(32001)
    if not raw.endswith(b"\n") or len(raw) > 32000:
        raise RuntimeError("No valid reply from worker")
    message = json.loads(raw)
    if "error" in message:
        raise RuntimeError("Local ASR rejected synthetic input")
    return message


def missing_model(temp):
    """An empty model store must fail closed, without files or a fake ready signal."""
    empty = temp / "empty-model"
    empty.mkdir()
    started = perf_counter()
    attempt = subprocess.run([temp / "engine/worker.exe", "classroom", "--root", empty],
                             cwd=temp, env=dict(os.environ, TMP=str(temp), TEMP=str(temp)),
                             input=b"", stdout=subprocess.PIPE, timeout=30)
    reply = json.loads(attempt.stdout)
    if reply.get("error") != "model" or reply.get("ready") or any(empty.iterdir()):
        raise RuntimeError("Missing model not reported safely")
    return dict(error="model", elapsed_s=round(perf_counter() - started, 3),
                exit_code=attempt.returncode, generated_files=0)


def test(temp, blocks, model, seconds, out, *, check_missing):
    worker = temp / "engine/worker.exe"
    report = dict(protocol="classroom", source="SAPI zh-CN", cpu=platform.processor(),
                  worker_sha256=digest(worker), model_sha256=digest(model / "small/model.int8.onnx"),
                  tts_seconds_per_phrase=[len(b) / RATE for b in blocks], logical_cpus=2,
                  mode="accelerated serial input, no microphone", seconds=seconds)
    command = [worker, "classroom", "--root", model]
    started = perf_counter()
    observations = []
    last_activity = [started]
    done = threading.Event()
    with subprocess.Popen(command, cwd=temp, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          env=dict(os.environ, TMP=str(temp), TEMP=str(temp))) as process:
        def watchdog():
            while not done.wait(1):
                if perf_counter() - last_activity[0] > 65:
                    process.kill()
                    return
        monitor = threading.Thread(target=watchdog, daemon=True)
        monitor.start()
        try:
            handle = psutil.Process(process.pid)
            if line(process).get("ready") is not True:
                raise RuntimeError("Worker did not initialize")
            report["startup_s"] = round(perf_counter() - started, 4)
            print("Worker ready", report["startup_s"], flush=True)
            decoded = voiced = 0
            case = 0
            durations = (8, 12, 10, 9, 11)
            while decoded < seconds:
                length = min(durations[case % 5], seconds - decoded)
                silent = case % 20 == 19
                index = voiced % len(blocks)
                audio = b"" if silent else blocks[index]
                offset = min((case * 107 % 620) * 32, RATE * length - len(audio))
                packet = bytes(offset) + audio + bytes(RATE * length - len(audio) - offset)
                tick = perf_counter()
                last_activity[0] = tick
                process.stdin.write(struct.pack("<I", len(packet)))
                process.stdin.write(packet)
                process.stdin.flush()
                result = line(process)["text"]
                latency = perf_counter() - tick
                if not isinstance(result, str) or len(result) > 1500:
                    raise RuntimeError("Invalid recognition")
                target = "" if silent else PHRASES[index][1]
                memory = handle.memory_info()
                observations.append(dict(seq=case, start=decoded, end=decoded + length,
                                         prompt=None if silent else index, text=result,
                                         keyword=target, hit=(target in re.sub(r"\s", "", result)
                                         if not silent else not result.strip()),
                                         rss=memory.rss, private=memory.private,
                                         handles=handle.num_handles(), latency_ms=round(latency*1000, 3)))
                decoded += length
                case += 1
                voiced += not silent
                if case == 10 or case % 60 == 0:
                    print("Elapsed", round(perf_counter() - started, 2), "s. Decoded", decoded,
                          "s.", case, "blocks.", memory.rss // 1048576, "MiB.", flush=True)
            report["worker_cpu_s"] = round(sum(handle.cpu_times()[:2]), 3)
            report["peak_working_set_bytes"] = handle.memory_info().peak_wset
            process.stdin.close()
            if process.wait(timeout=10) or process.stdout.read(1):
                raise RuntimeError("Worker did not finish cleanly")
        finally:
            done.set()
            monitor.join()
            if process.poll() is None:
                process.kill()
            process.wait(timeout=10)
    wall = perf_counter() - started
    speech = [r for r in observations if r["prompt"] is not None]
    silence = [r for r in observations if r["prompt"] is None]
    timings = sorted(r["latency_ms"] for r in speech)
    report.update(wall_s=round(wall, 3), real_time_factor=round(wall / seconds, 5),
                  blocks=len(observations), speech_blocks=len(speech), silent_blocks=len(silence),
                  first_block_ms=observations[0]["latency_ms"],
                  nonempty=sum(bool(r["text"].strip()) for r in speech),
                  speech_keyword_hits=sum(r["hit"] for r in speech),
                  silent_errors=sum(not r["hit"] for r in silence),
                  speech_p95_ms=timings[math.ceil(0.95 * len(timings))-1], max_ms=max(timings),
                  handle_range=[min(r["handles"] for r in observations), max(r["handles"] for r in observations)],
                  private_growth_after_warmup=observations[-1]["private"] - observations[9]["private"])
    if check_missing:
        report["missing_model"] = missing_model(temp)
    report["pass"] = (report["nonempty"] == len(speech) and report["silent_errors"] == 0
                      and report["real_time_factor"] < 1 and report["speech_keyword_hits"] >= .8 * len(speech)
                      and all(r["latency_ms"] < (r["end"] - r["start"]) * 1000 for r in observations))
    out.write_text(json.dumps(dict(summary=report, phrases=PHRASES, rows=observations),
                              ensure_ascii=False, indent=2), encoding="utf8")
    print(json.dumps(report, ensure_ascii=False), flush=True)
    if not report["pass"]:
        raise RuntimeError("See the synthetic ASR measurements in the report")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("installer", type=Path)
    parser.add_argument("output", type=Path, help="New JSON report below .codex-temp/evidence")
    parser.add_argument("--model", type=Path, default=Path(os.environ["LOCALAPPDATA"])/"ClassEcho/模型")
    parser.add_argument("--seconds", type=int, choices=range(100, 14401, 50), metavar="N", default=5400)
    parser.add_argument("--check-missing", action="store_true", help="Also run a separate empty-model check")
    args = parser.parse_args()
    target = report_path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise FileExistsError(target)
    proc = psutil.Process()
    cpus = proc.cpu_affinity()[-2:]
    if len(cpus) < 2:
        raise RuntimeError("Two logical CPUs are required for this test profile")
    proc.cpu_affinity(cpus)
    with tempfile.TemporaryDirectory(prefix="long-asr-", dir=scratch_root()) as work:
        temp = Path(work).resolve()
        blocks = prepare(args.installer.resolve(), temp)
        test(temp, blocks, args.model.resolve(), args.seconds, target, check_missing=args.check_missing)
