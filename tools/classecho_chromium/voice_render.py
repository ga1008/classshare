"""Offline, developer-only renderer for ClassEcho's approved fixed prompts.

Run with the ClassEcho build venv (sherpa-onnx 2.0.4, NumPy). No audio device,
service, personal data, or voice supplied by an end user is involved.
"""

import argparse
import hashlib
import os
from pathlib import Path
import struct
import time

import numpy as np
import sherpa_onnx


PHRASES = [
    ("Preview", "这是助教的声音。", "This is your teaching assistant."),
    ("Wait", "稍等，我查一下。", "One moment, please."),
    ("Repeat", "没听清，请再说一遍。", "Could you repeat that, please?"),
    ("Confirm", "请确认一下。", "Please confirm."),
    ("ChooseQuestion", "请选择题目。", "Please choose a question."),
    ("Ready", "请看一下结果。", "Please check the result."),
    ("Marked", "已经帮你标记好了。", "I have marked it."),
    ("Timer", "现在开始计时。", "The timer has started."),
    ("TimeUp", "计时结束。", "Your time is up."),
    ("Delivered", "请收到提示的同学回答。", "If you received a prompt, please answer."),
]
RATES = {"jade": 1.0, "pine": 1.0, "cloud": 1.1, "river": 1.04}


def pcm(samples):
    # Zero-stuff at 48 kHz, then low-pass before the /3 decimation. Keep the
    # native output in memory and retain a short fade at both cut points.
    assert np.isfinite(samples).all()
    high = np.zeros(2 * len(samples))
    high[::2] = samples
    x = np.arange(-48, 49)
    taps = np.sinc(x * .305) * np.kaiser(len(x), 8.0)
    y = np.convolve(high, taps * (2 / taps.sum()), mode="same")[::3]
    peak = float(np.abs(y).max())
    if peak < .02 or len(y) < 3200:
        raise RuntimeError("Empty or invalid synthesized phrase")
    y *= min(.84 / peak, .13 / np.sqrt(np.mean(y ** 2)))
    y[:64] *= np.linspace(0, 1, 64)
    y[-64:] *= np.linspace(1, 0, 64)
    return np.rint(y * 32767).astype("<i2").tobytes()


def render(root, name):
    start = time.monotonic()
    model = root / "kokoro-int8-multi-lang-v1_0"
    dest = root / name
    config = sherpa_onnx.OfflineTtsConfig(model=sherpa_onnx.OfflineTtsModelConfig(
        kokoro=sherpa_onnx.OfflineTtsKokoroModelConfig(
            model=str(model / "model.int8.onnx"), voices=str(dest / "voices.bin"),
            tokens=str(model / "tokens.txt"), lexicon=",".join(
                str(model / item) for item in ("lexicon-zh.txt", "lexicon-us-en.txt")
            )),
        num_threads=2, provider="cpu"), silence_scale=.4)
    if not config.validate():
        raise RuntimeError("Missing voice model")
    synth = sherpa_onnx.OfflineTts(config)
    if synth.num_speakers != 2 or synth.sample_rate != 24000:
        raise RuntimeError("Unexpected voice bank format")
    print(name, "ready", round(time.monotonic() - start, 3), flush=True)
    samples = {}
    for sid in (0, 1):
        for i, phrase in enumerate(PHRASES):
            audio = synth.generate(phrase[1 + sid], sid=sid, speed=RATES[name])
            samples[sid, i] = pcm(audio.samples)
    preview = samples[0, 0] + bytes(3200) + samples[1, 0]
    blocks = [preview] + [samples[sid, i] for sid in (0, 1) for i in range(1, len(PHRASES))]
    if any(not 6400 < len(block) <= 160000 for block in blocks):
        raise RuntimeError("Playback duration out of bounds")
    data = b"CEVOX001" + b"".join(struct.pack("<I", len(block)) + block for block in blocks)
    print(name, len(data), hashlib.sha256(data).hexdigest(), "durations_ms", [len(b) // 32 for b in blocks],
          "elapsed_s", round(time.monotonic() - start, 2), flush=True)
    out = dest / "prompts.bin"
    if out.exists():
        if out.read_bytes() != data:
            raise RuntimeError("Different render. Use a new empty build folder and review the audio digests.")
    else:
        with out.open("xb") as stream:
            stream.write(data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Prepared vendor/voice directory")
    parser.add_argument("--voice", choices=RATES)
    args = parser.parse_args()
    if sherpa_onnx.__version__ != "2.0.4" or os.name != "nt":
        raise RuntimeError("Use the Windows ClassEcho build venv")
    for voice in ([args.voice] if args.voice else RATES):
        render(args.root.resolve(strict=True), voice)
