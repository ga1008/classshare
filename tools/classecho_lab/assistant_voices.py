"""Exercise the ClassEcho voice UI and the actual HTTP/WebSocket clients in isolation.

Only a scratch copy knows the loopback endpoints. No microphone, playback
device, external network, user settings or provider credentials are used.
"""
import argparse
import asyncio
import base64
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
from aiohttp import web

from _paths import report_path, scratch_root
from assistant_synthesis import stage_bank
from room_fixture import desk_sources


async def run(client, out):
    out = report_path(out)
    out.mkdir(parents=True, exist_ok=False)
    calls = []
    # Opaque test frames. No synthesis service and no playback.
    frame = base64.b64encode(bytes(range(256)) * 24).decode("ascii")

    release = asyncio.Event()
    first, second = "先看看前缀的范围。", "哪条前缀更长？"

    async def lesson(request):
        assert request.headers["Accept"] == "application/x-ndjson"
        assert request.headers["Authorization"] == "Bearer example"
        release.clear()
        response = web.StreamResponse(headers={"Content-Type": "application/x-ndjson"})
        await response.prepare(request)

        def part(kind, text):
            return dict(kind=kind, text=text, next_action="none", evidence_refs=["E1"], clarification="")

        async def record(**data):
            raw = (json.dumps(data, ensure_ascii=False) + "\n").encode()
            await response.write(raw[:6])
            await response.write(raw[6:])

        await record(event="sentence", seq=1, part=part("guide", first))
        # The desktop must consume and play the first segment before receiving
        # either the next model sentence or an acknowledgement of completion.
        await asyncio.wait_for(release.wait(), 14)
        await record(event="sentence", seq=2, part=part("hint", second))
        await record(event="done", result=dict(state="complete", available=True, answer=part("guide", first+second)))
        await response.write_eof()
        return response

    async def resume(request):
        release.set()
        return web.json_response({"ok": True})

    async def seed(request):
        assert request.headers["X-Api-Key"] == "seed-fixture"
        assert request.headers["X-Api-Resource-Id"] == "seed-tts-2.0"
        assert "Authorization" not in request.headers and "Cookie" not in request.headers
        payload = await request.json()
        assert set(payload) == {"req_params"}
        params = payload["req_params"]
        assert params["speaker"].endswith("_uranus_bigtts")
        assert params["audio_params"] == {"format": "pcm", "sample_rate": 24000, "speech_rate": 25}
        extra = json.loads(params["additions"])
        assert extra["explicit_language"] == "zh-cn" and len(extra["context_texts"]) == 1
        if params["text"] in (first, second):
            calls.append("seed-answer")
        calls.append("seed")
        response = web.StreamResponse()
        await response.prepare(request)
        data = (json.dumps({"code": 0, "message": '中}"{', "data": frame}, ensure_ascii=False)
                + '\r\n{"code":0,"data":"' + frame + '"}{"code":20000000,"data":null}').encode()
        for part in [data[:25], data[25:59], data[59:]]:
            await response.write(part)
        await response.write_eof()
        return response

    async def gpt(request):
        assert request.headers["Authorization"] == "Bearer gpt-fixture"
        assert "X-Api-Key" not in request.headers and "Cookie" not in request.headers
        assert request.query["model"] == "gpt-realtime-2.1-mini"
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"type": "session.created"})
        msg = await ws.receive_json()
        assert msg["type"] == "response.create"
        body = msg["response"]
        assert body["conversation"] == "none" and body["output_modalities"] == ["audio"]
        assert body["audio"]["output"]["format"] == {"type": "audio/pcm", "rate": 24000}
        line = body["input"][0]["content"][0]["text"]
        assert line in ("大家好，我是 AI 助教。我们开始上课吧！", "请确认一下。", "计时十秒。", first, second)
        if line in (first, second):
            assert body["audio"]["output"]["voice"] == "cedar"
            calls.append("gpt-answer")
        calls.append("gpt")
        await ws.send_json({"type": "response.output_audio.delta", "delta": frame})
        await ws.send_json({"type": "response.output_audio.done"})
        await ws.send_json({"type": "response.output_audio_transcript.done", "transcript": line})
        await ws.send_json({"type": "response.done", "response": {"status": "completed"}})
        await ws.close()
        return ws

    app = web.Application()
    app.router.add_post("/api/v3/tts/unidirectional", seed)
    app.router.add_get("/v1/realtime", gpt)
    app.router.add_post("/api/classecho/v1/ask", lesson)
    app.router.add_post("/api/classecho/v1/resume", resume)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        host = "127.0.0.1:" + str(runner.addresses[0][1])
        with tempfile.TemporaryDirectory(dir=scratch_root(), prefix="voice-ui-") as temp:
            box = Path(temp)
            stage_bank(client, box)
            sources = desk_sources(client, box)
            for name, rules in {
                "VoiceTransport.cs": [("https://openspeech.bytedance.com", "http://" + host),
                                      ("wss://api.openai.com", "ws://" + host)],
                "AssistantSpeaker.cs": [("new SpeakerOutput(pcm)", "new NullSpeaker(pcm)"),
                                        ("new SpeakerOutput(new Samples(pcm,item),item.Endpoint)",
                                         "new NullSpeaker(new Samples(pcm,item))")],
                # Exercise native model/voice loading and real pipe framing. Substitute a
                # verified existing clip for vocoder output. Never synthesize lab audio.
                "AssistantSynthesis.cs": [("byte[] pcm=engine.Generate(language,text);",
                    'if(String.IsNullOrWhiteSpace(text))return 4; '
                    'byte[] pcm=NeuralVoice.Render("jade",language==1?"en":"zh","Ready");')],
                "NeuralVoicePrompts.cs": [("https://guardianangel.net.cn", "http://" + host)],
            }.items():
                source = client / "src" / name
                code = source.read_text(encoding="utf-8-sig")
                for before, after in rules:
                    if code.count(before) != 1:
                        raise ValueError("Review isolation for " + name)
                    code = code.replace(before, after)
                (box / name).write_text(code, encoding="utf8")
                sources[sources.index(source)] = box / name
            compile_cs = runpy.run_path(str(client / "tests/run_smoke.py"))["compile_cs"]
            private, probe = box / "private.exe", box / "probe.exe"
            compile_cs(private, [client / "tests/PrivateDesktop.cs"])
            compile_cs(probe, [*sources, Path(__file__).with_name("AssistantVoicesProbe.cs").resolve()],
                       "/target:winexe", "/main:ClassEcho.AssistantVoicesProbe", "/optimize+",
                       "/resource:src/Theme.xaml,Theme.xaml")
            child = await asyncio.to_thread(subprocess.run, [private, probe], cwd=box,
                                            creationflags=subprocess.CREATE_NO_WINDOW,
                                            env=dict(os.environ, TMP=temp, TEMP=temp, CLASSECHO_HOME=str(box/"home"), CE_FIXTURE="http://"+host))
            for file in box.iterdir():
                if file.suffix == ".png" or file.name == "result.txt":
                    shutil.copyfile(file, out / file.name)
            report = out / "result.txt"
            log = report.read_text(encoding="utf8") if report.exists() else ""
            print(log, "loopback", calls)
            child.check_returncode()
            if (not log.endswith("PASS voices\n") or calls.count("gpt-answer") != 3
                    or calls.count("seed-answer") != 2 or not {"seed", "gpt"}.issubset(calls)):
                raise RuntimeError("Incomplete test")
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    asyncio.run(run(args.client.resolve(strict=True), args.output))
