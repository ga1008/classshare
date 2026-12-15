"""Private-desktop integration with one acknowledgement lost after commit."""
from datetime import datetime, timedelta
from pathlib import Path
import json
from uuid import uuid4


def setup_activity(app):
    from fastapi.responses import JSONResponse
    from classroom_app import database, config
    from classroom_app.dependencies import get_password_hash
    from classroom_app.schemas.classecho import Create
    from classroom_app.services import classecho_identity as auth, classecho_runs as runs
    from tools.classecho_lab.phase_b_fixture import device, seed_activity

    if config.DB_ENGINE != "sqlite" or Path(config.DB_PATH).exists():
        raise RuntimeError("Expected a fresh desktop lab")
    database.init_database()
    with database.get_db_connection() as c:
        seed_activity(c, get_password_hash("Lab-only-credential-93"))
        owner = auth.bearer(c, device(c, actor=101)["token"])
        runs.create(c, owner, Create(command_id=uuid4().hex, offering=410, lesson=510, deadline=auth.now()+60))
    delivered = []

    @app.middleware("http")
    async def drop_first_ack(request, call_next):
        response = await call_next(request)
        if request.url.path.endswith("/activity"):
            delivered.append(response.status_code)
            if len(delivered) == 1 and response.status_code == 200:
                return JSONResponse({}, status_code=503)
        return response

    return delivered


def verify_activity(deliveries):
    from classroom_app import database
    from classroom_app.services.behavior_tracking_service import flush_behavior_write_pipeline
    from classroom_app.services.classroom_activity_evidence_service import build_classroom_activity_evidence

    flush_behavior_write_pipeline()
    with database.get_db_connection() as c:
        batches = list(c.execute("SELECT state FROM behavior_write_inbox WHERE user_pk=501"))
        if deliveries != [200] * len(deliveries) or len(batches) != len(deliveries)-1 or len(batches)<2:
            raise AssertionError((deliveries, len(batches)))
        assert all(row["state"] == "applied" for row in batches)
        actions = [json.loads(row["payload_json"])["operation"] for row in c.execute(
            "SELECT payload_json FROM classroom_behavior_events WHERE user_pk=501 ORDER BY id")]
        assert actions == ["enter", "refresh"], actions
        assert not c.execute("SELECT 1 FROM classroom_behavior_events WHERE user_pk=502").fetchone()
        evidence = build_classroom_activity_evidence(c, 410, datetime.now()-timedelta(minutes=5),
                                                     datetime.now()+timedelta(seconds=1))
        for row in evidence["students"]:
            assert row["login"]["successful_count"] == 1
            assert row["classroom_access"]["operation_record_count"] == (1 if row["id"]==501 else 0)
        print("Acknowledgements", deliveries, "durable batches", len(batches), "actions", actions)
