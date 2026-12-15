"""Private Windows desktop and isolated local app. No real account, LAN, provider or startup scheduler."""

import argparse
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from _paths import report_path, scratch_root

from tools.capacity_poll_postgres_probe import _network_guard
from tools.isolated_environment import guard_dotenv_loading, isolate_sqlite_environment


def run(ce, output, box, *, phase_c=False, phase_d=False, bundle=None, activity_exe=None):
    guard_dotenv_loading()
    isolate_sqlite_environment(box)
    _network_guard()
    os.environ.update(
        TMP=str(box),
        TEMP=str(box),
        CLASSECHO_LAN="1" if phase_d else "0",
        CLASSECHO_LAN_CIDRS="127.0.0.0/24",
        CLASSECHO_ENABLED="1",
        CLASSECHO_MP="1",
        CLASSECHO_EVIDENCE="1",
        SECRET_KEY="synthetic-classroom-probe",
        NO_PROXY="127.0.0.1",
    )
    import uvicorn

    from classroom_app import config

    if (
        not Path(config.DB_PATH).resolve().is_relative_to(box)
        or config.DB_ENGINE != "sqlite"
    ):
        raise RuntimeError("Refusing non-lab database")
    from importlib.util import spec_from_file_location
    from types import ModuleType

    from classroom_app.app import app
    from classroom_app.db.connection import get_db_connection
    from classroom_app.dependencies import get_password_hash
    from tools.classecho_lab.phase_b_fixture import seed, seed_groups

    spec = spec_from_file_location("ce_smoke", ce / "tests/run_smoke.py")
    helper = ModuleType("ce_smoke")
    helper.__file__ = str(ce / "tests/run_smoke.py")
    sys.dont_write_bytecode = True
    spec.loader.exec_module(helper)
    extra_sources = []
    extras = []
    if phase_d:
        extras = ["/define:PHASE_D"]
        extra_sources = [str(Path(__file__).with_name("LanProbe.cs").resolve())]
    if phase_c:
        models = Path(os.environ["LOCALAPPDATA"]) / "ClassEcho/模型"
        if not (models / "small/model.int8.onnx").exists():
            raise RuntimeError("Please provision the offline small model")
        os.environ.update(
            CE_LAB_ROOT=str(ce), CE_LAB_MODELS=str(models), PYTHONDONTWRITEBYTECODE="1"
        )
        # The shell prepares an isolated synthetic PCM input before the private desktop starts.
        speech = report_path(output.parent / "fixture.pcm")
        if not 32000 < speech.stat().st_size < 384000:
            raise ValueError("Run phase_c_speech.ps1 in the evidence directory first")
        shutil.copyfile(speech, box / "fixture.pcm")
        helper.compile_cs(
            box / "ffmpeg.exe", [Path(__file__).with_name("PhaseCMic.cs").resolve()]
        )
        extras = ["/define:PHASE_C"]
        extra_sources = [str(Path(__file__).with_name("EvidenceProbe.cs").resolve())]
        if bundle:
            import zipfile

            with zipfile.ZipFile(bundle) as z:
                for name in z.namelist():
                    if name.startswith("engine/") and (
                        box / name
                    ).resolve().is_relative_to(box):
                        z.extract(name, box)
    helper.compile_cs(box / "private.exe", [ce / "tests/PrivateDesktop.cs"])
    if activity_exe:
        from tools.classecho_lab.activity_fixture import setup_activity, verify_activity
        helper.compile_cs(box / "probe.exe", [Path(__file__).resolve().with_name("ActivityProbe.cs")], "/target:winexe")
        os.environ["CE_ACTIVITY_EXE"] = str(activity_exe.resolve(strict=True))
        deliveries = setup_activity(app)
    else:
        helper.compile_cs(
            box / "probe.exe",
            [
                *sorted((ce / "src").glob("*.cs")),
                Path(__file__).resolve().with_name("ClassroomProbe.cs"),
                *extra_sources,
            ],
            *extras,
            "/main:ClassEcho.ClassroomProbe",
            "/resource:src/Theme.xaml,Theme.xaml",
            "/target:winexe",
        )
        with get_db_connection() as c:
            seed(c, get_password_hash("Lab-only-credential-93"))
            if phase_d:
                seed_groups(c)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=port,
                lifespan="off",
                access_log=False,
                log_level="error",
                ws="none",
                proxy_headers=False,
            )
        )
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]})
        thread.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                time.sleep(0.025)
            if not server.started:
                raise RuntimeError("Isolated server unavailable")
            env = dict(
                os.environ,
                CE_TEST_ORIGIN=f"http://127.0.0.1:{port}",
                CLASSECHO_HOME=str(box / "empty"),
                TMP=str(box),
                TEMP=str(box),
            )
            result = subprocess.run(
                [box / "private.exe", box / "probe.exe"],
                cwd=box,
                env=env,
                creationflags=subprocess.CREATE_NO_WINDOW,
                check=False,
            )
            if result.returncode:
                reason = box / "failed.txt"
                raise RuntimeError(
                    reason.read_text(encoding="utf8")
                    if reason.exists()
                    else result.returncode
                )
            output.mkdir(parents=True, exist_ok=False)
            keep = ["login.png", "catalog.png", "host.png", "ok.txt"]
            if activity_exe:
                verify_activity(deliveries)
                keep = ["ok.txt"]
            if phase_c:
                keep.extend(
                    [
                        "setup.png",
                        "microphone.png",
                        "review.png",
                        "compact.png",
                        "reader.png",
                        "sealed.png",
                        "evidence.txt",
                    ]
                )
            if phase_d:
                keep.extend(["lan.png", "invite.png", "narrow.png", "student.png", "student-invite.png", "capacity.txt"])
            for name in keep:
                shutil.copyfile(box / name, output / name)
            print((output / "ok.txt").read_text())
        finally:
            server.should_exit = True
            thread.join()
            if activity_exe:
                from classroom_app.services.behavior_tracking_service import stop_behavior_write_pipeline
                stop_behavior_write_pipeline()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("ce", type=Path)
    p.add_argument("output", type=Path)
    phase = p.add_mutually_exclusive_group()
    phase.add_argument("--phase-d", action="store_true")
    phase.add_argument("--phase-c", action="store_true")
    phase.add_argument("--activity-exe", type=Path)
    p.add_argument("--bundle", type=Path)
    a = p.parse_args()
    with tempfile.TemporaryDirectory(dir=scratch_root(), prefix="ce-desktop-") as box:
        run(
            a.ce.resolve(strict=True),
            report_path(a.output),
            Path(box),
            phase_c=a.phase_c, phase_d=a.phase_d,
            bundle=a.bundle, activity_exe=a.activity_exe,
        )
