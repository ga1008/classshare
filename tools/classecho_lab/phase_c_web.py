"""Render the teacher archive against isolated synthetic data, then test the built UI in Chromium."""

import argparse
import hashlib
import os
import subprocess
import tempfile
from pathlib import Path
from uuid import uuid4

from _paths import REPO, report_path, scratch_root

from tools.isolated_environment import guard_dotenv_loading, isolate_sqlite_environment


def render(box):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from classroom_app import config
    from classroom_app.db.connection import get_db_connection
    from classroom_app.db.schema_user_ui_preferences import (
        ensure_user_ui_preferences_schema,
    )
    from classroom_app.dependencies import get_current_user
    from classroom_app.routers.ui_parts import classroom_archive
    from classroom_app.schemas import classecho as schema
    from classroom_app.services import classecho_evidence as ev
    from classroom_app.services import classecho_identity as auth
    from classroom_app.services import classecho_runs as rooms
    from tools.classecho_lab.phase_b_fixture import device, seed

    assert config.DB_ENGINE == "sqlite" and Path(
        config.DB_PATH
    ).resolve().is_relative_to(box)

    def key():
        return uuid4().hex

    with get_db_connection() as c:
        seed(c, "fixture")
        ensure_user_ui_preferences_schema(c)
        c.execute("ALTER TABLE teachers ADD COLUMN is_super_admin INTEGER DEFAULT 0")
        c.execute("UPDATE courses SET name='计算机网络'")
        c.execute("UPDATE classes SET name='课堂示范班' WHERE id=1")
        d = auth.bearer(c, device(c)["token"])
        r = rooms.create(
            c,
            d,
            schema.Create(
                command_id=key(), offering=11, lesson=51, deadline=auth.now() + 60
            ),
        )
        rec = key()
        ev.mutate(
            c,
            d,
            rec,
            "register",
            schema.Registration(
                run_id=r["run_id"], base_rev=0, storage_confirmed=True, request_id=key()
            ),
        )
        rows = [
            schema.Segment(
                seq=i + 1,
                start_ms=i * 10000,
                end_ms=i * 10000 + 9000,
                body=t,
                origin="teacher",
                uncertain=False,
            )
            for i, t in enumerate(
                [
                    "请看屏幕上的例子。",
                    "先观察地址，再判断是否属于同一网络。",
                    "<script>window.injected=true</script>",
                    "x" * 1500,
                ]
            )
        ]
        ev.mutate(
            c, d, rec, "batches", schema.Batch(rev=1, request_id=key(), segments=rows)
        )
        digest = hashlib.sha256(
            "".join(auth.canonical(x.model_dump()) + "\n" for x in rows).encode()
        ).hexdigest()
        ev.mutate(
            c,
            d,
            rec,
            "seal",
            schema.Seal(
                rev=1,
                request_id=key(),
                total=len(rows),
                digest=digest,
                duration_ms=40000,
            ),
        )
    app = FastAPI()
    app.include_router(classroom_archive.router)
    app.dependency_overrides[get_current_user] = lambda: {
        "role": "teacher",
        "id": 1,
        "name": "示范教师",
        "email": "demo@example.invalid",
    }
    with TestClient(app) as http:
        for name, q in [("archive", ""), ("detail", f"?rec={rec}&rev=1")]:
            response = http.get("/manage/archive/classroom-recordings" + q)
            assert (
                response.status_code == 200
                and "no-store" in response.headers["cache-control"]
            )
            (box / (name + ".html")).write_bytes(response.content)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    out = report_path(parser.parse_args().output)
    guard_dotenv_loading()
    with tempfile.TemporaryDirectory(dir=scratch_root(), prefix="ce-web-") as root:
        box = Path(root)
        isolate_sqlite_environment(box)
        os.environ.update(
            CLASSECHO_ENABLED="1", CLASSECHO_EVIDENCE="1", TMP=root, TEMP=root
        )
        render(box)
        out.mkdir(parents=True, exist_ok=False)
        subprocess.run(
            ["node", Path(__file__).with_suffix(".cjs"), box, out], cwd=REPO, check=True
        )
