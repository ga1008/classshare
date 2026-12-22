"""Drive the unmodified teacher ZIP against a local synthetic lab or a loopback tunnel to an isolated replica.

The optional --live protocol is UTF-8 JSON lines. On ready, provide a dedicated non-public teacher device
session over stdin only. On archived, verify the web report independently and send the line "delete".
A closed pipe, 300 s timeout or failed assertion also triggers scoped cleanup. No production database.
"""
import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import zipfile
from pathlib import Path

from _paths import report_path

CE = Path("E:/Projects/ClassEcho")
PACKAGES = {
    "1.26.2": ("944069bbbae39a73f240b24a34cfcaa1f0ef8aec7003b3ba42c98909a3e1f095",
               "88281a3c01efd0fd5a0d7bb39cbee10070d74b7381632306acf184bac70555ca"),
    "1.27.0": ("8bc4c100f9d528d44f8e31f10b66cac172db3d6fddf829092fe8df8d117e3992",
               "54507e7f22b44db9637a797906e36fd83e7995c704a4e876c3b9be0a732c944c"),
    "1.29.0": ("c494a3d6a09debc40186083aef878715eec515585cc43465a02a7c8b7e16e0ea",
               "fc9fc83b350d4f1ea4234f03549edc14c8916e4fb5d67dab17947003d0135c07"),
}
PCM_HASH = "e4c109ea7f2e6f5824e7a09606fcd38ec35f6a794b3eb43e79318df34ccd4aa0"


@contextlib.contextmanager
def synthetic_server(box):
    from tools.capacity_poll_postgres_probe import _network_guard
    from tools.isolated_environment import guard_dotenv_loading, isolate_sqlite_environment

    guard_dotenv_loading()
    isolate_sqlite_environment(box)
    _network_guard()
    os.environ.update(
        CLASSECHO_ENABLED="1",
        CLASSECHO_INSTANT="1",
        CLASSECHO_ASSISTANT="1",
        CLASSECHO_COMPACT="1",
        CLASSECHO_EVIDENCE="1",
        SECRET_KEY="synthetic-ce-release-probe",
        NO_PROXY="127.0.0.1",
    )
    import uvicorn
    from fastapi import FastAPI

    from classroom_app import config

    if config.DB_ENGINE != "sqlite" or not Path(config.DB_PATH).resolve().is_relative_to(box):
        raise RuntimeError("Refusing non-lab database")
    from classroom_app import database
    from classroom_app.routers import classecho
    from tools.classecho_lab.phase_b_fixture import device

    database.init_database()
    with database.get_db_connection() as c:
        c.execute(
            "INSERT INTO teachers(id,name,email,hashed_password) VALUES(101,'合成验收','probe@example.invalid','fixture')"
        )
        session = device(c, actor=101)
    app = FastAPI()
    app.include_router(classecho.router)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        settings = uvicorn.Config(
            app, host="127.0.0.1", port=port, lifespan="off", access_log=False, log_level="error",
            ws="none", proxy_headers=False,
        )
        server = uvicorn.Server(settings)
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]})
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(.05)
            else:
                raise TimeoutError("Synthetic loopback server did not start")
            yield f"http://127.0.0.1:{port}", session
        finally:
            server.should_exit = True
            thread.join()
    with database.get_db_connection() as c:
        if c.execute("SELECT COUNT(*) FROM ce_instant_runs WHERE deleted_at IS NULL").fetchone()[0]:
            raise RuntimeError("Test run was not deleted")


def prepare(box, fixture, version):
    zip_hash, exe_hash = PACKAGES[version]
    package_path = CE / f"release/ClassEcho-{version}/ClassEcho-Teacher-{version}-x64.zip"
    with package_path.open("rb") as bundle:
        if hashlib.file_digest(bundle, "sha256").hexdigest() != zip_hash:
            raise ValueError("Unrecognized ClassEcho teacher ZIP")
        bundle.seek(0)
        with zipfile.ZipFile(bundle) as package:
            package.extractall(box)
    if hashlib.sha256((box / "ClassEcho.exe").read_bytes()).hexdigest() != exe_hash:
        raise ValueError("Unexpected ClassEcho executable")
    pcm = fixture.read_bytes()
    if hashlib.sha256(pcm).hexdigest() != PCM_HASH:
        raise ValueError("Use the known synthetic speech fixture only")
    (box / "fixture.pcm").write_bytes(pcm)
    (box / "docs").mkdir()
    (box / "docs/meeting.md").write_text("# 议程\n会议地点在明德楼二楼。\n", encoding="utf8")
    fw = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319"
    refs = ["System.Web.Extensions", "System.Xaml", "System.Core", "System"]
    wpf = ["PresentationCore", "PresentationFramework", "WindowsBase"]
    command = [
        str(fw / "csc.exe"), "/nologo", "/codepage:65001", "/target:winexe", "/platform:x64",
        "/out:ReleaseInstant.exe", *[f"/r:{name}.dll" for name in refs],
        *[f"/r:{fw / 'WPF' / name}.dll" for name in wpf], str(Path(__file__).with_name("ReleaseInstant.cs").resolve()),
    ]
    subprocess.run(command, cwd=box, check=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)


def run(options):
    output = report_path(options.output)
    output.mkdir(parents=True, exist_ok=True)
    build = (CE / ".build").resolve(strict=True)
    if build.parent != CE.resolve(strict=True):
        raise RuntimeError("Unexpected scratch location")
    with tempfile.TemporaryDirectory(prefix="ce-r125-", dir=build) as root:
        box = Path(root)
        prepare(box, report_path(options.fixture), options.version)
        context = contextlib.nullcontext((options.origin, None)) if options.live else synthetic_server(box)
        with context as (origin, session):
            env = dict(os.environ, CE_PROBE_VERSION=options.version, CLASSECHO_HOME=str(box / "home"), TMP=root, TEMP=root, NO_PROXY="127.0.0.1")
            feed = (json.dumps(session) + "\ndelete\n").encode("utf8") if session else None
            config = dict(cwd=box, env=env, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                # In live mode pass the caller's pipe handles directly, never the credentials on a command line.
                proc = subprocess.run([str(box / "ReleaseInstant.exe"), origin], input=feed, timeout=700, **config)
            finally:
                for name in ("probe.jsonl", "assistant.png", "review.png"):
                    if (box / name).is_file():
                        shutil.copyfile(box / name, report_path(output / name))
            return proc.returncode


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    parser.add_argument("--version", choices=tuple(PACKAGES), default="1.29.0")
    parser.add_argument("--fixture", default=".codex-temp/evidence/ce-instant-20261221/fixture.pcm")
    parser.add_argument("--live", action="store_true", help="Only for an isolated replica with a synthetic teacher")
    parser.add_argument("--origin")
    args = parser.parse_args()
    if args.live != bool(args.origin) or args.live and not re.fullmatch(r"http://127\.0\.0\.1:[1-9]\d{0,4}", args.origin):
        parser.error("--live requires an explicit loopback --origin, otherwise omit both")
    raise SystemExit(run(args))
