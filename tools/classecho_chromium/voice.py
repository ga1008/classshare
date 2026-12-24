"""Stage ClassEcho's compact offline bilingual voice bank. No network at build time."""

import hashlib
from pathlib import Path
import shutil

MODEL = "kokoro-int8-multi-lang-v1_0"
ARCHIVE_SHA = "72c347230107ef8a31098ec4d468a605244beef5f1ed00db97efa13518800653"
MODEL_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/" + MODEL + ".tar.bz2"
SPEAKERS = {"jade": (47, 3), "pine": (50, 16), "cloud": (45, 2), "river": (49, 14),
            "willow": (46, 9), "peak": (51, 12), "dawn": (48, 7), "ocean": (52, 17)}
RUNTIME = {
    "onnxruntime.dll": "7f66f939a881baf4f46a2216496798edf4a1429878b646d12674aa62f27d8a25",
    "sherpa-onnx-c-api.dll": "ed3560d8abd22766f97c873c00e51701fa92be2a2b9a20646e21a8cde681fb6a",
}
MODEL_FILES = {
    "model.int8.onnx": "0c98716959348f15a188c91d1b2f11bcbf7c186907e016c8c0664959c0a443de",
    "tokens.txt": "6ebb6bb288f20f3ae8d004d3c2ca27697da27c037d75e81a60e2a6a663f95425",
    "lexicon-zh.txt": "902bc2d20ac7c449c5ecbbbb23c89d12119c03ed5b8ed27f114f0260c9e35229",
    "lexicon-us-en.txt": "7daaab53a181be9885b853a8582bf1838186317e5dadacbcef9c426d6fa0da14",
    "date-zh.fst": "eb8aa079ae3cb81d8f4404992f39d61a0cb990947512b5b8d1e54d1f6980e718",
    "number-zh.fst": "743f402181fcfebf76cc2f0546b71fa26476e626fbe4e460fb7b4c3a7a8bd5bd",
    "phone-zh.fst": "1ac2b6fa56b1442320c4de7db08353bab8963a2b57f365eebcdd3a2d3562f8d7",
}
LICENSE_SHA = "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"
BUILTIN = {
    "willow/voices.bin": "b7b118a6ead9ac3124567c605e7262dc5a14584fadfde658566d22afcb0905d2",
    "peak/voices.bin": "a71e1eaebe2e7c9c1e25c5d585fa15255623e26de011a3ef6ffd8e74b29b5238",
    "dawn/voices.bin": "5caf0650fae1623f9c1a706ecd4914743d094a35ed387ea4301e92fd87161fb3",
    "ocean/voices.bin": "f84028248e1038750c528e46fa9bd465c48a766511c7dddf7b5c3399ce0d2732",
    "jade/voices.bin": "af4d6e7caeb0bf6850be93e7ae4cafe7ad7fd93c7f685689c25506f1d29bdca8",
    "jade/prompts.bin": "a87af66a899c61b6d549be40c5df1a5a1bef0bda3baf9369a06faf8512d13ea7",
    "pine/voices.bin": "82c3b8473c294c99b3cb86b0a5513406365a33eb63a96613d2826b9788f9af5a",
    "pine/prompts.bin": "205eb01bc3922c969d2b396c6b4b1f25d95840b8e05d2f7a708300a303d45190",
}
EXTRA = {
    "cloud-24a547171915.bin": "24a5471719159ec69e696ef13e54d192e77ba3bac86f95ab14cd3c04180d94f3",
    "river-d9d1cb142a0b.bin": "d9d1cb142a0b1a08efc7e7e0bad2f553316f5353895441ed2d066139b72b225e",
}
PACKS = Path(__file__).resolve().parents[2] / "static/classecho/voicepacks"


def verify(path, expected):
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError("Unexpected voice resource: " + path.name)


def copy_verified(source, target, expected):
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    verify(target, expected)


def stage_voices(client, stage):
    vendor = Path(client) / "vendor/voice"
    voice = Path(stage) / "voice"
    notices = Path(stage) / "notices"
    for name, sha in RUNTIME.items():
        verify(Path(stage) / "engine/_internal/sherpa_onnx/lib" / name, sha)
    for name, sha in MODEL_FILES.items():
        copy_verified(vendor / MODEL / name, voice / MODEL / name, sha)
    for name, sha in BUILTIN.items():
        copy_verified(vendor / name, voice / name, sha)
    for name, sha in EXTRA.items():
        copy_verified(PACKS / name, voice / "cache" / name, sha)
    copy_verified(vendor / MODEL / "LICENSE", notices / "Kokoro-Apache-2.0.txt", LICENSE_SHA)
    (notices / "Kokoro-source.txt").write_text(
        "合成语音由 Kokoro-82M 生成。The voices in ClassEcho are synthesized.\n"
        "Kokoro-82M v1.0 (hexgrad, Apache-2.0) https://huggingface.co/hexgrad/Kokoro-82M\n"
        "Model distributed by k2-fsa/sherpa-onnx. Source archive and SHA-256:\n"
        f"{MODEL_URL}\n{ARCHIVE_SHA}\n"
        "ClassEcho changes: paired Chinese and US English voice tables. ONNX speaker metadata\n"
        "was replaced to address one pair per bank. Graph, weights, tokens and lexicons unchanged.\n"
        "Original speaker IDs (Chinese / English): jade 47/3, pine 50/16, cloud 45/2, river 49/14.\n"
        "On-device prompt synthesis: willow 46/9, peak 51/12, dawn 48/7, ocean 52/17.\n"
        "Fixed prompts synthesized offline and resampled to 16 kHz. No eSpeak data bundled.\n",
        encoding="utf-8")
