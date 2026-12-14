"""A05: disposable, synthetic transfer fault lab. No user-selected files or remote hosts."""

import argparse
import errno
import ipaddress
import json
import os
import socket
import sqlite3
import ssl
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from hashlib import file_digest, sha256
from pathlib import Path

from _paths import report_path, scratch_root
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

LOOP = "127.0.0.1"
BLOCK = 1024 * 1024


def tls_contexts(box):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ce-fixture")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(LOOP))]), False)
        .sign(key, hashes.SHA256())
    )
    bundle = box / "lab.pem"
    bundle.write_bytes(
        cert.public_bytes(serialization.Encoding.PEM)
        + key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    contexts = [ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER), ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)]
    for ctx in contexts:
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.load_cert_chain(bundle)
        ctx.load_verify_locations(cadata=cert.public_bytes(serialization.Encoding.PEM).decode())
        ctx.verify_mode = ssl.CERT_REQUIRED
    bundle.unlink()
    return contexts


def save_receipt(db, task, state):
    if type(task) is not int or state not in ("interrupted", "changed", "damaged", "full", "received"):
        raise ValueError("Not a protocol enum")
    db.execute(
        "INSERT INTO receipts VALUES(?,?) ON CONFLICT(task) DO UPDATE SET state=excluded.state "
        "WHERE receipts.state!='received'",
        (task, state),
    )
    db.commit()


def verify_channel(folder, report):
    sender, receiver = tls_contexts(folder)
    marker = b"PRIVATE-SYNTHETIC-CE-77"
    source = folder / "fixture"
    with source.open("wb") as f:
        for _ in range(8):
            f.write(marker + os.urandom(BLOCK - len(marker)))
        f.write(marker)
    with source.open("rb") as f:
        checks = [sha256(chunk).digest() for chunk in iter(lambda: f.read(BLOCK), b"")]
    with source.open("rb") as f:
        expected = file_digest(f, "sha256").digest()
    stats = {"plaintext_bytes_sent": 0, "connections": 0, "external_attempts": 0, "cases": []}

    def guard(event, args):
        if event == "socket.connect":
            if args[1][0] != LOOP:
                stats["external_attempts"] += 1
                raise PermissionError("No other routes allowed")
            stats["connections"] += 1

    sys.addaudithook(guard)
    with closing(sqlite3.connect(folder / "receipts.db")) as db, ThreadPoolExecutor(max_workers=1) as pool:
        db.execute("CREATE TABLE receipts(task INTEGER PRIMARY KEY, state TEXT NOT NULL)")
        for task, fault in enumerate(["interrupted", "changed", "damaged", "full"], 1):
            part = folder / f"{task}.part"
            dest = folder / f"{task}.done"

            def send(listener, start, fail):
                with listener.accept()[0] as conn:
                    conn.settimeout(10)
                    with sender.wrap_socket(conn, server_side=True) as channel, source.open("rb") as data:
                        data.seek(start * BLOCK)
                        for i in range(start, len(checks)):
                            block = data.read(BLOCK)
                            if i == 2 and fail == "interrupted":
                                channel.sendall(block[:128])
                                stats["plaintext_bytes_sent"] += 128
                                return
                            if i == 2 and fail == "damaged":
                                block = bytes(len(block))
                            channel.sendall(block)
                            stats["plaintext_bytes_sent"] += len(block)
                            if channel.recv(1) != b"+":
                                return

            def attempt(fail, part=part, dest=dest):
                if dest.exists():
                    with dest.open("rb") as data:
                        if file_digest(data, "sha256").digest() != expected:
                            raise ValueError("destination changed")
                    return "received"
                start = part.stat().st_size // BLOCK if part.exists() else 0
                with socket.socket() as listener:
                    listener.bind((LOOP, 0))
                    listener.listen()
                    listener.settimeout(10)
                    work = pool.submit(send, listener, start, fail)
                    result = "received"
                    with (
                        socket.create_connection(listener.getsockname(), timeout=10) as raw,
                        receiver.wrap_socket(raw, server_hostname=LOOP) as channel,
                        part.open("ab") as out,
                    ):
                        for i in range(start, len(checks)):
                            buf = bytearray()
                            length = min(BLOCK, source.stat().st_size - i * BLOCK)
                            while len(buf) < length:
                                piece = channel.recv(length - len(buf))
                                if not piece:
                                    break
                                buf.extend(piece)
                            if len(buf) != length:
                                result = "interrupted"
                                break
                            # Inject a policy generation change. Never migrate an
                            # accepted transfer to an unapproved route.
                            route_generation = 2 if i >= 2 and fail == "changed" else 1
                            if route_generation != 1:
                                result = "changed"
                            if sha256(buf).digest() != checks[i]:
                                result = "damaged"
                            if result == "received":
                                try:
                                    if i == 2 and fail == "full":
                                        raise OSError(errno.ENOSPC, "synthetic")
                                    out.write(buf)
                                    out.flush()
                                    os.fsync(out.fileno())
                                except OSError as exc:
                                    if exc.errno != errno.ENOSPC:
                                        raise
                                    out.truncate(i * BLOCK)
                                    result = "full"
                            channel.sendall(b"+" if result == "received" else b"-")
                            if result != "received":
                                break
                    work.result(timeout=15)
                if result == "received":
                    with part.open("rb") as data:
                        if file_digest(data, "sha256").digest() != expected:
                            raise ValueError("final digest")
                    part.rename(dest)
                return result

            result = attempt(fault)
            if result != fault or part.stat().st_size != 2 * BLOCK or dest.exists():
                raise RuntimeError("unsafe partial")
            save_receipt(db, task, result)
            before = stats["plaintext_bytes_sent"]
            for _ in range(2):
                save_receipt(db, task, attempt(None))
            resent = stats["plaintext_bytes_sent"] - before
            if resent != source.stat().st_size - 2 * BLOCK or not dest.exists():
                raise RuntimeError("resume duplicated bytes")
            stats["cases"].append(
                {"fault": fault, "retained_blocks": 2, "resumed_bytes": resent, "verified": True}
            )
        stats["receipts"] = db.execute("SELECT * FROM receipts").fetchall()
        if stats["receipts"] != [(n, "received") for n in range(1, 5)]:
            raise RuntimeError("receipt mismatch")
    storage = (folder / "receipts.db").read_bytes()
    if (
        marker in storage
        or expected in storage
        or expected.hex().encode() in storage
        or stats["external_attempts"]
    ):
        raise RuntimeError("unexpected content")
    stats.update(
        storage_canary_hits=0,
        isolation="loopback TLS 1.3, shared disposable test certificate, mock receipt DB",
    )
    report.write_text(json.dumps(stats, indent=2))
    print(stats)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    args.report = report_path(args.report)
    args.report.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=scratch_root(), prefix="ce-transfer-") as root:
        verify_channel(Path(root), args.report)
