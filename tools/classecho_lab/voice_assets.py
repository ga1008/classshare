"""Offline voice pack and loopback transport checks. Never starts playback."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "classecho_chromium"))
from voice import EXTRA, PACKS, RUNTIME, stage_voices


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        state = self.server
        state.calls.append((self.path, self.headers.get("Authorization"), self.headers.get("Cookie")))
        if state.mode == "redirect":
            self.send_response(302)
            self.send_header("Location", "/should-not-follow")
            self.end_headers()
            return
        data = state.pack
        if state.mode == "tamper":
            data = data[:-1] + bytes([data[-1] ^ 1])
        if state.mode == "oversize":
            data += b"-"
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if state.mode == "cancel":
            time.sleep(.75)
        try:
            self.wfile.write(data)
        except OSError:
            pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", type=Path)
    client = parser.parse_args().client.resolve(strict=True)
    fw = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319"
    scratch = (client / ".build").resolve(strict=True)
    if scratch.parent != client:
        raise RuntimeError("Invalid client build location")
    with tempfile.TemporaryDirectory(dir=scratch, prefix="voice-test-") as tmp:
        box = Path(tmp)
        root = Path("engine/_internal/sherpa_onnx/lib")
        (box / root).mkdir(parents=True)
        for name in RUNTIME:
            shutil.copyfile(client / "dist" / root / name, box / root / name)
        stage_voices(client, box)
        name = next(key for key in EXTRA if key.startswith("cloud-"))
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            server.pack = (PACKS / name).read_bytes()
            # No production code accepts a replacement host. Only the temporary
            # QA assembly points at this loopback-only HTTP fixture.
            origin = "https://guardianangel.net.cn/"
            prompts = (client / "src/NeuralVoicePrompts.cs").read_text(encoding="utf-8-sig")
            if prompts.count(origin) != 1:
                raise RuntimeError("Review transport fixture")
            fixture = box / "Prompts.cs"
            fixture.write_text(prompts.replace(origin, f"http://127.0.0.1:{server.server_port}/"), encoding="utf-8")
            exe = box / "Test.exe"
            subprocess.run([
                fw / "csc.exe", "/nologo", "/optimize+", "/codepage:65001", "/platform:x64", f"/out:{exe}",
                client / "src/NeuralVoice.cs", fixture, Path(__file__).resolve().with_name("VoiceAssetsProbe.cs"),
            ], cwd=box, check=True)
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                for mode in ("local", "redirect", "tamper", "oversize", "cancel", "valid"):
                    server.mode, server.calls = mode, []
                    subprocess.run([exe, mode], cwd=box, check=True, timeout=15,
                                   env=dict(os.environ, CLASSECHO_HOME=str(box / mode), TMP=tmp, TEMP=tmp))
                    if mode == "local":
                        if server.calls:
                            raise RuntimeError("Unexpected network on offline install")
                        (box / "voice/cache" / name).unlink()
                    elif server.calls != [("/static/classecho/voicepacks/" + name, None, None)]:
                        raise RuntimeError("Wrong host path or credentials transmitted")
                if list(box.rglob("*.part")):
                    raise RuntimeError("Incomplete file retained")
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    main()
