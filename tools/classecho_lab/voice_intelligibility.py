"""Round-trip ClassEcho voice prompts through offline SenseVoice. No audio I/O."""

import argparse
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile

import numpy as np
import sherpa_onnx

from _paths import report_path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "classecho_chromium"))
from voice import MODEL, RUNTIME, stage_voices, verify
from voice_render import PHRASES


ASR = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
ASR_SHA = "7d1efa2138a65b0b488df37f8b89e3d91a60676e416f515b952358d83dfd347e"


def normalize(text):
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", text.lower())


def pitch(audio):
    # Approximate median fundamental for voiced frames. Descriptive only.
    values = []
    for i in range(0, len(audio) - 800, 320):
        frame = audio[i:i+800]
        if frame.std() < .03:
            continue
        frame = frame - frame.mean()
        cor = np.correlate(frame, frame, mode="full")[799:]
        cor = cor[43:225] / cor[0]
        if cor.max() < .5:
            continue
        peaks = np.where((cor[1:-1] >= max(.50, .86 * cor.max())) &
                         (cor[1:-1] > cor[:-2]) & (cor[1:-1] >= cor[2:]))[0]
        if len(peaks):
            values.append(16000 / (44 + peaks[0]))
    return int(np.median(values)) if values else 0


def fragments(path):
    voice, lang, name, speed = path.stem.split("-")
    pcm = np.fromfile(path, dtype="<i2").astype(np.float32) / 32768
    if name != "Preview":
        yield voice, lang, name, int(speed), pcm
        return
    # Preview contains two languages with a short silent boundary. Split the
    # actual WSOLA output at its quietest central window, without resynthesis.
    n = len(pcm)
    at = min(range(int(.36*n), int(.66*n), 80), key=lambda i: np.dot(pcm[i-320:i+320], pcm[i-320:i+320]))
    yield voice, "zh", name, int(speed), pcm[:at]
    yield voice, "en", name, int(speed), pcm[at:]


def run(client, box, archive, dest):
    verify(archive, ASR_SHA)
    subprocess.run(["tar.exe", "-xjf", archive, "-C", box], check=True)
    rt = Path("engine/_internal/sherpa_onnx/lib")
    (box / rt).mkdir(parents=True)
    for item in RUNTIME:
        shutil.copyfile(client / "dist" / rt / item, box / rt / item)
    stage_voices(client, box)
    build = runpy.run_path(str(client / "tests/run_smoke.py"))["compile_cs"]
    exe = box / "VoiceRead.exe"
    build(exe, [*sorted((client / "src").glob("*.cs")), Path(__file__).resolve().with_name("VoiceReadProbe.cs")],
          "/main:ClassEcho.VoiceReadProbe", "/optimize+", "/resource:src/Theme.xaml,Theme.xaml")
    subprocess.run([exe], cwd=box, env=dict(os.environ, CLASSECHO_HOME=str(box/"profile"), TMP=str(box),
                   TEMP=str(box)), timeout=90, check=True)
    expected = {x[0]: x[1:] for x in PHRASES}
    cases = []
    for lang in ("zh", "en"):
        asr = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(box / ASR / "model.int8.onnx"), tokens=str(box / ASR / "tokens.txt"),
            language=lang, num_threads=2, use_itn=False, provider="cpu")
        for path in sorted(box.glob("*.pcm")):
            for voice, language, name, speed, pcm in fragments(path):
                if language != lang:
                    continue
                stream = asr.create_stream()
                stream.accept_waveform(16000, pcm)
                asr.decode_stream(stream)
                heard = stream.result.text.strip()
                want = expected[name][lang == "en"]
                cases.append(dict(voice=voice, lang=lang, phrase=name, speed=speed, ms=len(pcm)//16,
                                  pitch_hz=pitch(pcm), target=want, heard=heard, exact=normalize(want)==normalize(heard)))
        del asr
    if len(cases) != 240:
        raise RuntimeError("Unexpected sample count")
    for speed in (75, 100, 150):
        for lang in ("zh", "en"):
            group = [r for r in cases if r["speed"]==speed and r["lang"]==lang]
            demo = [r for r in group if r["phrase"]=="Preview"]
            print(speed, lang, "match", sum(r["exact"] for r in group), "/", len(group),
                  "preview", sum(r["exact"] for r in demo), "/", len(demo))
    for voice in ("jade", "pine", "cloud", "river"):
        print(voice, "median pitch zh/en", *(round(np.median([r["pitch_hz"] for r in cases if
            r["voice"]==voice and r["lang"]==lang and r["speed"]==100])) for lang in ("zh","en")))
    data = {"model": MODEL, "asr": ASR, "asr_sha256": ASR_SHA, "cases": cases}
    (dest / "intelligibility.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", type=Path)
    parser.add_argument("--asr", type=Path)
    args = parser.parse_args()
    root = args.client.resolve(strict=True)
    archive = args.asr or root / "vendor/voice/verification" / (ASR + ".tar.bz2")
    target = report_path(".codex-temp/evidence/ce-voice")
    target.mkdir(parents=True, exist_ok=True)
    dest = Path(tempfile.mkdtemp(prefix="roundtrip-", dir=target))
    print("Evidence", dest, flush=True)
    scratch = (root / ".build").resolve(strict=True)
    if scratch.parent != root:
        raise RuntimeError("Invalid scratch location")
    with tempfile.TemporaryDirectory(dir=scratch, prefix="voice-read-") as tmp:
        run(root, Path(tmp), archive.resolve(strict=True), dest)
