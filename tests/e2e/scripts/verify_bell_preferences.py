"""Run after npm run build. Creates only synthetic data and keeps the screenshots."""
from contextlib import closing
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen

REPO = Path(__file__).resolve().parents[3]
TEMP = REPO / ".codex-temp"


def seed(runtime):
    fixture = json.loads((runtime / "fixture.json").read_text(encoding="utf-8"))
    if not fixture.get("p03Synthetic") or Path(fixture["databasePath"]).resolve() != runtime / "db/classroom.db":
        raise RuntimeError("Expected a fresh synthetic P03 database")
    with closing(sqlite3.connect(fixture["databasePath"])) as db:
        for role in ("teacher", "student"):
            pk = fixture[role]["id"]
            work = "submission" if role == "teacher" else "assignment"
            grading = "ai_feedback" if role == "teacher" else "grading_result"
            cases = [
                ("approval_workflow", "submission_correction", "作业退回"),
                ("approval_workflow", "smart_attendance_appeal", "智慧考勤申诉"),
                ("approval_workflow", "login_attendance_appeal", "签到申诉"),
                ("private_message", "private_message", "关于实验报告的私信"),
                (grading, "grading", "批改结果已更新"),
                *[(work, "task", f"第 {n} 次实验作业") for n in range(1, 10)],
            ]
            for i, (category, ref, title) in enumerate(cases):
                db.execute("""
                    INSERT INTO message_center_notifications
                        (recipient_identity,recipient_role,recipient_user_pk,category,actor_identity,actor_role,
                         actor_display_name,title,body_preview,link_url,ref_type,ref_id,created_at,metadata_json,
                         read_at,severity)
                    VALUES (?,?,?,?,'system:p03','system','课程助教',?,?,'/dashboard',?,?,?,'{}',?,'normal')
                    """, (f"{role}:{pk}", role, pk, category, title, "计算机网络原理 · 课堂实验与学习记录，请查看详情。",
                          category, f"{ref}:{i}:created", f"2026-12-13T10:{i:02d}:00",
                          "2026-12-13T12:00:00" if i in (1, 2) else None))
        db.commit()
    return fixture


def run(scratch, evidence):
    runtime = scratch / "runtime"
    env = {**os.environ, "P03_RUNTIME_ROOT": str(runtime), "BELL_EVIDENCE_DIR": str(evidence),
           "PYTHONIOENCODING": "utf-8", "PYTHON_DOTENV_DISABLED": "1", "DB_ENGINE": "sqlite",
           "POSTGRES_BACKEND_READY": "false"}
    subprocess.run([sys.executable, "tests/e2e/scripts/prepare_p03_runtime.py", "--runtime-root", str(runtime),
                    "--synthetic"], env=env, cwd=REPO, check=True)
    fixture = seed(runtime)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    config = scratch / "bell.config.cjs"
    options = {"testDir": str(REPO / "tests/e2e/specs"), "workers": 1, "timeout": 90000,
               "use": {"baseURL": url, "channel": "chrome", "screenshot": "only-on-failure",
                       "viewport": {"width": 1366, "height": 800}}, "outputDir": str(evidence / "results")}
    config.write_text("module.exports=" + json.dumps(options), encoding="utf-8")
    with (evidence / "serve.log").open("w", encoding="utf-8") as log:
        server = subprocess.Popen([sys.executable, "tests/e2e/scripts/serve_ui_v3.py", "--runtime-root",
                                   str(runtime), "--port", str(port)], cwd=REPO, env=env,
                                  stdout=log, stderr=subprocess.STDOUT)
        try:
            for _ in range(100):
                if server.poll() is not None:
                    raise RuntimeError("Synthetic server exited")
                try:
                    with urlopen(url + "/api/internal/health", timeout=2) as response:
                        if json.load(response)["database_path"] != fixture["databasePath"]:
                            raise RuntimeError("Unexpected runtime database")
                    break
                except OSError:
                    time.sleep(0.5)
            else:
                raise TimeoutError("Synthetic server did not start")
            subprocess.run(["node", "node_modules/@playwright/test/cli.js", "test", "--config", str(config),
                            "bell-preferences.spec.ts"], cwd=REPO, env=env, check=True)
        finally:
            server.terminate()
            server.wait()


if __name__ == "__main__":
    for folder in ("scratch", "evidence"):
        (TEMP / folder).mkdir(parents=True, exist_ok=True)
    evidence = Path(tempfile.mkdtemp(prefix="bell-preferences-", dir=TEMP / "evidence"))
    print("Browser evidence:", evidence, flush=True)
    with tempfile.TemporaryDirectory(prefix="bell-e2e-", dir=TEMP / "scratch") as folder:
        run(Path(folder), evidence)
