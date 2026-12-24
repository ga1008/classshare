"""Isolated encrypted audio + live caption integration. Use synthetic PCM only."""
import argparse
import base64
import hashlib
import io
import json
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

from _paths import report_path


class MockASR(BaseHTTPRequestHandler):
    """Echo a digest of the WAV payload, so the probe can detect misaligned subtitles."""
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_POST(self):
        try:
            assert self.path == "/compatible-mode/v1/chat/completions"
            assert self.headers["Authorization"] == "Bearer sk-FIXTURE_FOR_TESTS"
            length = int(self.headers["Content-Length"])
            assert 0 < length <= 400000
            body = json.loads(self.rfile.read(length))
            assert body["model"] == "qwen3-asr-flash" and body["stream"] is False
            data = body["messages"][0]["content"][0]["input_audio"]["data"]
            prefix, raw = data.split(",", 1)
            assert prefix == "data:audio/wav;base64"
            with wave.open(io.BytesIO(base64.b64decode(raw, validate=True))) as wav:
                assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, 16000)
                assert 0 < wav.getnframes() <= 128000
                pcm = wav.readframes(wav.getnframes())
            digest = hashlib.sha256(pcm).hexdigest()
            reply = json.dumps({"choices":[{"finish_reason":"stop","message":{"content":digest}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(reply)))
            if self.server.total + len(pcm) == self.server.expected:
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(reply)
            self.server.requests += 1
            self.server.total += len(pcm)
        except Exception:
            self.send_error(400)
            raise


def run(args):
    ce=args.ce.resolve(strict=True)
    if args.calls and (not args.bundle or args.paced_seconds < 5400):
        raise ValueError("PTT probe needs a full paced local class")
    if args.cores:
        import psutil
        available = psutil.Process().cpu_affinity()
        if not 1 <= args.cores <= len(available):
            raise ValueError("Unavailable core count")
        # This script's private process tree only. No system policy changes.
        psutil.Process().cpu_affinity(available[:args.cores])
        print("probe logical CPUs:", psutil.Process().cpu_affinity(), flush=True)
    spec=importlib.util.spec_from_file_location("ce_smoke",ce/"tests/run_smoke.py")
    helper=importlib.util.module_from_spec(spec)
    sys.dont_write_bytecode=True
    spec.loader.exec_module(helper)
    # ClassroomVault requires a fixed disk without cloud reparse points.
    with tempfile.TemporaryDirectory(dir=Path(os.environ["LOCALAPPDATA"])/"Temp",prefix="ce-live-lab-") as tmp:
        box=Path(tmp)
        helper.compile_cs(box/"lesson.exe",[*sorted((ce/"src").glob("*.cs")),
            Path(__file__).resolve().with_name("LongRecordingProbe.cs")],
            "/main:ClassEcho.LongRecordingProbe","/resource:src/Theme.xaml,Theme.xaml")
        shutil.copyfile(report_path(args.speech),box/"fixture.pcm")
        if not 0<=args.paced_seconds<=14400:
            raise ValueError("Duration outside the four-hour limit")
        cmd=[box/"lesson.exe",str(args.paced_seconds)]
        if args.fast_minutes and args.paced_seconds:
            raise ValueError("Choose accelerated or paced input")
        if args.bundle:
            with zipfile.ZipFile(args.bundle) as archive:
                for entry in archive.namelist():
                    if entry.startswith(("engine/","models/small/")) and (box/entry).resolve().is_relative_to(box):
                        archive.extract(entry,box)
            if not (box/"models/small").exists():
                source=Path(os.environ["LOCALAPPDATA"])/"ClassEcho/模型/small"
                (box/"models/small").mkdir(parents=True)
                for f in ("model.int8.onnx","tokens.txt"):
                    shutil.copyfile(source/f,box/"models/small"/f)
            cmd.append("model")
            if args.calls:
                cmd.append("calls")
        def execute():
            subprocess.run(cmd,cwd=box,check=True,timeout=max(950,args.paced_seconds+240),
                           env=dict(os.environ,CLASSECHO_HOME=str(box/"home"),TEMP=tmp,TMP=tmp,CE_LAB_FAST_MINUTES=str(args.fast_minutes or 90)))
        if not args.mock_cloud:
            execute()
            return
        with ThreadingHTTPServer(("127.0.0.1", 0), MockASR) as service:
            service.requests = service.total = 0
            service.expected = (args.paced_seconds * 1000 or args.fast_minutes * 60000 + 123) * 32 if args.fast_minutes or args.paced_seconds else 5400123 * 32
            cmd.extend(["loopback", str(service.server_port)])
            thread = threading.Thread(target=service.serve_forever)
            thread.start()
            try:
                execute()
                assert service.total == service.expected
                print(f"PASS mock ASR requests={service.requests} bytes={service.total} per-chunk SHA-256 matched")
            finally:
                service.shutdown()
                thread.join()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("ce",type=Path)
    parser.add_argument("speech",type=Path)
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument("--bundle",type=Path)
    mode.add_argument("--mock-cloud",action="store_true",help="Local HTTP stub only. No external ASR access.")
    parser.add_argument("--fast-minutes", type=int, choices=(90,120), help="Accelerated PCM clock, not elapsed minutes")
    parser.add_argument("--paced-seconds",type=int,default=0,help="Pace synthetic input in wall time, e.g. 5400")
    parser.add_argument("--calls",action="store_true",help="Shared-microphone press, release and cancel during a paced local lesson")
    parser.add_argument("--cores",type=int,default=0,help="Restrict only this probe and its children to N logical CPUs")
    run(parser.parse_args())
