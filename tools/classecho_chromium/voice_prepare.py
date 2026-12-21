"""Restore the pinned ClassEcho voice assets without putting a model in Git."""

import argparse
import gzip
import hashlib
from pathlib import Path
import tarfile

from voice import ARCHIVE_SHA, BUILTIN, EXTRA, LICENSE_SHA, MODEL, MODEL_FILES, PACKS, SPEAKERS, verify


def bank_model(raw):
    if hashlib.sha256(raw).hexdigest()!="75635ea3b85a32d00094dcdd61a258aba87c160f7c264c304a7b3ae9d734195e":
        raise ValueError("Not the pinned Kokoro v1.0 INT8 graph")
    # ONNX ModelProto metadata_props (field 14). Only replace the four
    # speaker labels, with one-byte lengths for the short new entries.
    first = raw.rindex(b"r\x10\n\nn_speakers\x12\x0254")
    last = raw.index(b"rQ\n\tmodel_url", first)
    entries = {"n_speakers":"2", "id2speaker":"0->zf_zh,1->af_en",
               "speaker2id":"zf_zh->0,af_en->1", "speaker_names":"zf_zh,af_en"}
    block = bytearray()
    for key, val in entries.items():
        if key.encode() not in raw[first:last]:
            raise ValueError("Review the Kokoro speaker layout")
        fields = bytes([10, len(key)]) + key.encode() + bytes([18, len(val)]) + val.encode()
        block += bytes([114, len(fields)]) + fields
    return raw[:first] + block + raw[last:]


def write(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    if path.exists():
        if path.read_bytes() != data:
            raise RuntimeError("Existing asset differs, use an empty preparation directory: " + path.name)
        return
    with path.open("xb") as stream:
        stream.write(data)


def prepare(archive, root):
    verify(archive, ARCHIVE_SHA)
    # Read allowlisted members only. Never extract tar-supplied paths or links.
    names = set(MODEL_FILES) | {"LICENSE", "voices.bin"}
    with tarfile.open(archive, mode="r|bz2") as bundle:
        for part in bundle:
            if part.name not in {MODEL + "/" + n for n in names}:
                continue
            if not part.isfile() or part.size > 120_000_000:
                raise ValueError("Unexpected Kokoro member")
            filename = part.name.split("/")[1]
            names.remove(filename)
            data = bundle.extractfile(part).read()
            if filename == "voices.bin":
                size = 510 * 256 * 4
                if len(data) != size * 54:
                    raise ValueError("Unexpected style table")
                for voice, ids in SPEAKERS.items():
                    write(root / voice / filename, b"".join(data[i*size:(i+1)*size] for i in ids))
            else:
                if filename == "model.int8.onnx":
                    data = bank_model(data)
                write(root / MODEL / filename, data)
                verify(root / MODEL / filename, LICENSE_SHA if filename == "LICENSE" else MODEL_FILES[filename])
    if names:
        raise RuntimeError("Missing model components")
    for voice in ("jade", "pine"):
        with gzip.open(Path(__file__).parent / "voice_prompts" / (voice + ".gz"), "rb") as prompts:
            write(root / voice / "prompts.bin", prompts.read(1_500_000))
    for filename, sha in BUILTIN.items():
        verify(root / filename, sha)
    for name, sha in EXTRA.items():
        verify(PACKS / name, sha)
        voice = name.split("-")[0]
        with gzip.open(PACKS / name, "rb") as pack:
            if pack.read(1_044_480) != (root / voice / "voices.bin").read_bytes():
                raise ValueError("Wrong optional speaker mapping")
            write(root / voice / "prompts.bin", pack.read(1_500_000))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("out", type=Path)
    options = parser.parse_args()
    prepare(options.archive.resolve(strict=True), options.out.resolve())
    print("Verified voice assets", options.out)
