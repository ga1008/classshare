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
from room_fixture import desk_sources

from tools.capacity_poll_postgres_probe import _network_guard
from tools.isolated_environment import guard_dotenv_loading, isolate_sqlite_environment


def run(ce, output, box, *, phase_c=False, phase_d=False, draw=False, instant=False, bundle=None, activity_exe=None):
    guard_dotenv_loading()
    isolate_sqlite_environment(box)
    _network_guard()
    os.environ.update(
        TMP=str(box),
        TEMP=str(box),
        CLASSECHO_LAN="1" if phase_d else "0",
        CLASSECHO_COMPACT="1" if phase_d or instant or draw else "0",
        CLASSECHO_LAN_HINTS="1" if phase_d else "0",
        CLASSECHO_LAN_CIDRS="127.0.0.0/24",
        CLASSECHO_ENABLED="1",
        CLASSECHO_MP="1",
        CLASSECHO_EVIDENCE="1",
        CLASSECHO_ASSISTANT="1" if phase_c or draw or instant else "0",
        CLASSECHO_DRAW="1" if draw else "0",
        CLASSECHO_TEACHER_REMOTE="1" if phase_c else "0",
        SECRET_KEY="synthetic-classroom-probe",
        NO_PROXY="127.0.0.1",
    )
    if draw:
        os.environ.update(CLASSECHO_ASSISTANT_PILOT="1", CLASSECHO_ASSISTANT_PROFILES="11=core")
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
    if instant:
        extras = ["/define:INSTANT_LAB"]
        extra_sources = [str(Path(__file__).with_name("InstantProbe.cs").resolve())]
    if draw:
        # Only on the isolated loopback fixture. Commit the real stop command,
        # then make the client see a transient failure instead of its receipt.
        from starlette.responses import JSONResponse
        lost = False

        @app.middleware("http")
        async def lose_first_response(request, call_next):
            nonlocal lost
            response = await call_next(request)
            if not lost and request.url.path.endswith("/assistant/stop") and response.status_code == 200:
                lost = True
                return JSONResponse({"detail": "simulated response loss"}, status_code=503)
            return response

        extras = ["/define:PHASE_DRAW"]
        extra_sources = [str(Path(__file__).with_name("DrawProbe.cs").resolve())]
    if phase_c:
        from classroom_app.services import classecho_reasoning
        from remote_station import install
        install(app)
        import httpx
        async def lesson_gateway(*args, **kw):
            print("Lesson gateway invoked", kw["priority"],flush=True)
            payload = kw["json_payload"]
            assert payload["task_type"]=="fast_text_response" and kw["priority"]=="P0"
            assert "前缀" in payload["new_message"] and not payload["base64_urls"]
            return httpx.Response(200, request=httpx.Request("POST","https://test.invalid"),
                 json=dict(status="success", response_json=dict(kind="hint",text="哪条路由覆盖的范围更小？",
                    clarification="",evidence_refs=["E1"],next_action="none")))
        classecho_reasoning.ai_gateway_post=lesson_gateway
        os.environ.update(CLASSECHO_ASSISTANT_LESSON_OFFERINGS="11",CLASSECHO_QUIZ_DRAFTS="1",CLASSECHO_LESSON_REVIEW="1",CLASSECHO_ASSISTANT_REASONING="1",CLASSECHO_ASSISTANT_SUGGEST="1")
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
        extra_sources = [str(Path(__file__).with_name(name).resolve())
                         for name in ("EvidenceProbe.cs","AssistantDeskProbe.cs","AssistantTeachingProbe.cs")]
        if bundle:
            import zipfile

            with zipfile.ZipFile(bundle) as z:
                for name in z.namelist():
                    if name.startswith(("engine/", "models/small/")) and (
                        box / name
                    ).resolve().is_relative_to(box):
                        z.extract(name, box)
            if not (box/"models/small").exists():
                (box/"models/small").mkdir(parents=True)
                for name in ("model.int8.onnx", "tokens.txt"):
                    shutil.copyfile(models/"small"/name, box/"models/small"/name)
    desktop = ce / "tests/PrivateDesktop.cs"
    if phase_c and bundle:
        # The full suite also runs 60 key timing checks, real on-device ASR,
        # a crash child and 450 encrypted blocks. Only extend the outer process
        # watchdog. The individual response deadlines and assertions stay intact.
        source = desktop.read_text(encoding="utf-8-sig")
        wait = "WaitForSingleObject(p.process, 150000)"
        if source.count(wait) == 1:
            desktop = box / "RecordingDesktop.cs"
            desktop.write_text(source.replace(wait, "WaitForSingleObject(p.process, 420000)"), encoding="utf8")
    helper.compile_cs(box / "private.exe", [desktop])
    if activity_exe:
        from tools.classecho_lab.activity_fixture import setup_activity, verify_activity
        helper.compile_cs(box / "probe.exe", [Path(__file__).resolve().with_name("ActivityProbe.cs")], "/target:winexe")
        # Run the packaged bytes from the same private fixture as the probe.
        import hashlib
        package = activity_exe.resolve(strict=True)
        for name in (package.name, "NAudio.dll", "BouncyCastle.Cryptography.dll"):
            original = package.with_name(name)
            if original.is_file():
                dest = box / name
                shutil.copyfile(original, dest)
                assert hashlib.sha256(dest.read_bytes()).digest() == hashlib.sha256(original.read_bytes()).digest()
        os.environ["CE_ACTIVITY_EXE"] = str((box / package.name).resolve(strict=True))
        deliveries = setup_activity(app)
    else:
        helper.compile_cs(
            box / "probe.exe",
            [
                *(desk_sources(ce, box) if phase_c or draw else sorted((ce / "src").glob("*.cs"))),
                Path(__file__).resolve().with_name("ClassroomProbe.cs"),
                *extra_sources,
            ],
            *extras,
            "/main:ClassEcho.ClassroomProbe",
            "/resource:src/Theme.xaml,Theme.xaml",
            "/target:winexe",
        )
        if instant:
            from classroom_app import database
            database.init_database()
        with get_db_connection() as c:
            if instant:
                c.execute("INSERT INTO teachers(id,name,email,hashed_password) VALUES(101,'示例教师','t1@example.invalid',?)",
                          (get_password_hash("Lab-only-credential-93"),))
            else:
                seed(c, get_password_hash("Lab-only-credential-93"))
            from classroom_app.db.schema_behavior_inbox import ensure_behavior_inbox_schema
            ensure_behavior_inbox_schema(c)
            if phase_c or draw:
                for field in ("starts_at TEXT","auto_close INTEGER","late_submission_enabled INTEGER","late_submission_until TEXT"):
                    c.execute("ALTER TABLE assignments ADD COLUMN " + field)
                c.execute("ALTER TABLE class_offering_sessions ADD COLUMN learning_material_id INTEGER")
                c.execute("UPDATE class_offering_sessions SET learning_material_id=17 WHERE id=51")
                c.execute("""CREATE TABLE course_materials(id INTEGER PRIMARY KEY,teacher_id INTEGER,root_id INTEGER,
                             parent_id INTEGER,material_path TEXT,name TEXT,node_type TEXT,file_ext TEXT,file_hash TEXT,
                             preview_type TEXT,updated_at TEXT,file_size INTEGER)""")
                c.execute("""INSERT INTO course_materials VALUES
                             (17,1,17,NULL,'前缀匹配.md','前缀匹配.md','file','.md','fixture','markdown','2026-12-20',100)""")
                c.execute("""CREATE TABLE course_material_assignments(class_offering_id INTEGER,material_id INTEGER,
                             created_at TEXT,assigned_by_teacher_id INTEGER)""")
            if phase_d:
                seed_groups(c)
                from tools.classecho_lab.phase_b_fixture import seed_invitations
                seed_invitations(c)
    from contextlib import nullcontext
    from unittest.mock import patch
    # Exercise the real LAN controls without advertising a native browser pipe
    # on the regular desktop. The companion harness separately verifies both gates.
    gate = patch("classroom_app.services.classecho_learning.available", return_value=True) if phase_d else nullcontext()
    with gate, socket.socket() as sock:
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
                ws="auto" if phase_d or draw or phase_c else "none",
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
            if phase_d:
                (box / "empty").mkdir(exist_ok=True)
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
            if instant:
                keep.extend(["history.png","history-small.png","resume.png","instant-studio.png","instant-sealed.png"])
                with get_db_connection() as c:
                    assert c.execute("SELECT COUNT(*) FROM ce_instant_minutes").fetchone()[0] == 0
                    assert c.execute("SELECT COUNT(*) FROM ce_instant_runs WHERE deleted_at IS NOT NULL").fetchone()[0] == 1
            if activity_exe:
                verify_activity(deliveries)
                keep = ["ok.txt"]
            if phase_c:
                keep.extend("r4-"+key+".png" for key in ("example","mask","ocr","todo","insights","narrow"))
                with get_db_connection() as c:
                    from classroom_app.services import classecho_quiz_store
                    records=c.execute("SELECT kind,revision,state,content,draft_id,teacher FROM ce_assistant_drafts ORDER BY kind").fetchall()
                    assert [(r[0],r[1],r[2]) for r in records]==[("quiz",2,"discarded"),("review",1,"draft")], [tuple(r)[:3] for r in records]
                    assert records[0][3]=="" and "先比较" not in str(classecho_quiz_store.read(records[1]))
                keep.extend(["station-connected.png","station-protected.png","station-phone.png","quiz-oral.png","quiz-review.png","quiz-save.png","quiz-edit.png","lesson-suggest.png","lesson-lost.png","lesson-follow.png","lesson-offline.png","lesson-review.png","assistant-mini.png","assistant.png","assistant-public.png","assistant-setup.png","assistant-small.png","assistant.txt"])
                if bundle:
                    keep.extend(["assistant-call.txt","live.png","live-small.png","live-cloud.png","live-repair.png"])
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
            if draw:
                if not lost:
                    raise AssertionError("Expected one simulated lost receipt")
                keep.extend(["pilot-confirm.png", "pilot-pending.png", "draw-voice.png","draw-student.png","draw-private.png","draw-confirm.png","draw-record.png","pilot-closed.png","draw.txt"])
            if phase_d:
                keep.extend(["bookmarks.txt","reminders.png","lan.png", "invite.png", "narrow.png", "student.png", "student-invite.png", "resource-invite.png", "capacity.txt"])
            for name in keep:
                shutil.copyfile(box / name, output / name)
            print((output / "ok.txt").read_text())
        finally:
            server.should_exit = True
            thread.join()
            from classroom_app.services.behavior_tracking_service import stop_behavior_write_pipeline
            stop_behavior_write_pipeline()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("ce", type=Path)
    p.add_argument("output", type=Path)
    phase = p.add_mutually_exclusive_group()
    phase.add_argument("--instant", action="store_true")
    phase.add_argument("--draw", action="store_true")
    phase.add_argument("--phase-d", action="store_true")
    phase.add_argument("--phase-c", action="store_true")
    phase.add_argument("--activity-exe", type=Path)
    p.add_argument("--bundle", type=Path)
    a = p.parse_args()
    # The CLR rejects Assembly.LoadFrom under a cloud reparse point. Exercise the packaged EXE locally.
    scratch = Path(os.environ["LOCALAPPDATA"]) / "Temp" if a.activity_exe else scratch_root()
    if a.instant:
        scratch = a.ce.resolve(strict=True) / ".codex-temp/scratch"
        scratch.mkdir(exist_ok=True, parents=True)
        if not scratch.resolve().is_relative_to(a.ce.resolve(strict=True)):
            raise ValueError("Unsafe client scratch")
    with tempfile.TemporaryDirectory(dir=scratch, prefix="ce-desktop-") as box:
        run(
            a.ce.resolve(strict=True),
            report_path(a.output),
            Path(box),
            phase_c=a.phase_c, phase_d=a.phase_d, draw=a.draw, instant=a.instant,
            bundle=a.bundle, activity_exe=a.activity_exe,
        )
