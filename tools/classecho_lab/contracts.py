"""Executable A06-A08 contract models. No real credentials, user data, or AI writes."""

import hmac
import os
import secrets
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from threading import Lock

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


@dataclass
class Challenge:
    channel: str
    target: str
    binding_revision: int
    expires: int
    private: bytes = field(default_factory=lambda: secrets.token_bytes(32), repr=False)
    state: str = "pending"
    lock: Lock = field(default_factory=Lock, repr=False)

    def advance(self, action, now, channel, target, revision, proof=b""):
        with self.lock:
            if now >= self.expires or revision != self.binding_revision:
                self.state = "invalid"
                return False
            if (channel, target) != (self.channel, self.target):
                return False
            if action == "cancel" and self.state in {"pending", "confirmed"}:
                self.state = "cancelled"
            elif action == "confirm" and self.state == "pending":
                self.state = "confirmed"
            elif (
                action == "redeem" and self.state == "confirmed" and hmac.compare_digest(self.private, proof)
            ):
                self.state = "consumed"
            else:
                return False
            return True


def namespace(folder: Path, key, run):
    return folder / hmac.digest(key, run.encode(), sha256).hex()


def seal(folder: Path, key, run, index, body):
    # The key exists only in the synthetic owner's process. No OS key storage claims.
    folder = namespace(folder, key, run)
    folder.mkdir(exist_ok=True)
    nonce = os.urandom(12)
    blob = nonce + AESGCM(key).encrypt(nonce, body, f"{run}/{index}".encode())
    part = folder / f"{index}.part"
    with part.open("xb") as out:
        out.write(blob)
        out.flush()
        os.fsync(out.fileno())
    final = folder / f"{index}.sealed"
    if final.exists():
        part.unlink()
        raise FileExistsError("Existing sealed segment")
    part.rename(final)


def recover(folder, key, run, expected):
    folder = namespace(folder, key, run)
    restored, missing = {}, []
    for index in range(expected):
        file = folder / f"{index}.sealed"
        if not file.exists():
            missing.append(index)
            continue
        blob = file.read_bytes()
        restored[index] = AESGCM(key).decrypt(blob[:12], blob[12:], f"{run}/{index}".encode())
    return restored, missing


def examples(fixture, owner, withdrawn):
    """Oracle for traceable quotations, not a style classifier or LLM."""
    return {
        (lesson["lesson"], ms): text
        for lesson in fixture["sessions"]
        if lesson["owner"] == owner
        for ms, speaker, origin, text in lesson["rows"]
        if speaker == "teacher"
        and origin == "human"
        and text != fixture["ai"]
        and (lesson["lesson"], ms) not in withdrawn
    }
