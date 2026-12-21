"""Publish verified ClassEcho binaries to the platform's immutable asset volume.

Run after verify.py and verify_recording_packages.py. Never overwrite an object.
The remote app only streams bytes and uses its existing publication lock.
"""
import argparse
import hashlib
from pathlib import Path
import re
import shlex
import subprocess

REMOTE = r"""
from tools.publish_static_assets import _publication_lock
from pathlib import Path
import hashlib, os, shutil, sys, tempfile
root = Path('/srv/lanshare-static')
filename, sha, size = sys.argv[1:]
size = int(size)
assets = root / 'assets'
target = assets / sha / filename
if not assets.is_dir() or assets.is_symlink():
    raise RuntimeError("static volume unavailable")
def verify():
    if target.is_symlink() or target.parent.is_symlink() or not target.is_file() or target.stat().st_size != size:
        raise RuntimeError("invalid asset")
    with target.open('rb') as f:
        if hashlib.file_digest(f, 'sha256').hexdigest() != sha:
            raise RuntimeError("asset checksum mismatch")
if shutil.disk_usage(root).free - size < (10 << 30):
    raise RuntimeError("insufficient disk reserve")
with tempfile.NamedTemporaryFile(dir=root, prefix='.ce-publish-') as tmp:
    dig = hashlib.sha256()
    while chunk := sys.stdin.buffer.read(512 * 1024):
        if tmp.tell() + len(chunk) > size:
            raise ValueError('oversized stream')
        dig.update(chunk)
        tmp.write(chunk)
    if tmp.tell() != size or dig.hexdigest() != sha:
        raise ValueError("truncated or corrupt transfer")
    tmp.flush()
    os.fsync(tmp.fileno())
    with _publication_lock(root):
        target.parent.mkdir(mode=0o755, exist_ok=True)
        if target.parent.is_symlink() or target.parent.resolve().parent != assets.resolve():
            raise RuntimeError("invalid asset path")
        if not target.exists():
            os.fchmod(tmp.fileno(), 0o644)
            os.link(tmp.name, target)
        verify()
print('/static/assets/' + sha + '/' + filename)
"""


def publish(host, identity, path):
    if not re.fullmatch(r'ClassEcho(?:-Teacher)?-\d+\.\d+\.\d+-x64\.(?:exe|zip)', path.name):
        raise ValueError("Use a versioned Windows package")
    with path.open("rb") as f:
        sha = hashlib.file_digest(f, "sha256").hexdigest()
        if path.with_suffix(".sha256").read_text("ascii").strip() != sha + "  " + path.name:
            raise ValueError("Unexpected package hash")
        f.seek(0)
        remote = shlex.join(["docker", "compose", "exec", "-T", "app", "python", "-c",
                             REMOTE, path.name, sha, str(path.stat().st_size)])
        subprocess.run(["ssh", "-T", "-o", "BatchMode=yes", "-o", "ServerAliveInterval=15",
                        "-o", "ConnectTimeout=12", "-o", "ConnectionAttempts=3",
                        "-i", str(identity), "--", host, "cd /lanshare && " + remote],
                       stdin=f, check=True, timeout=1800)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", required=True)
    parser.add_argument("--identity", type=Path, required=True)
    parser.add_argument("package", type=Path)
    args = parser.parse_args()
    publish(args.host, args.identity, args.package)
