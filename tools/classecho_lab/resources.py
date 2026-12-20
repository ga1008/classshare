"""One teacher, N clients on loopback using the real CE HTTP and TLS stack."""

import argparse
import asyncio
import random
import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from _paths import report_path, scratch_root

from tools.capacity_poll_postgres_probe import _network_guard
from tools.classecho_lab import resource_fixture as lab
from tools.isolated_environment import guard_dotenv_loading, isolate_sqlite_environment


def run(ce, box, n, size, interrupt, weak=False):
    guard_dotenv_loading()
    isolate_sqlite_environment(box)
    _network_guard()
    os.environ.update(
        lab.FLAGS,
        SECRET_KEY="synthetic-resource-probe",
        CLASSECHO_HOME=str(box),
        TMP=str(box),
        TEMP=str(box),
        NO_PROXY="127.0.0.1",
    )
    sys.dont_write_bytecode = True
    import uvicorn
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from classroom_app import config, database
    from classroom_app.routers import classecho
    from classroom_app.services import file_service

    if (
        not Path(config.DB_PATH).resolve().is_relative_to(box)
        or config.DB_ENGINE != "sqlite"
    ):
        raise RuntimeError("Refusing non-lab DB")
    file_service.GLOBAL_FILES_DIR = box / "files"
    file_service.GLOBAL_FILES_LEGACY_DIRS = ()
    spec = importlib.util.spec_from_file_location("ce", ce / "tests/run_smoke.py")
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    helper.compile_cs(
        box / "probe.exe",
        [
            *sorted((ce / "src").glob("*.cs")),
            Path(__file__).resolve().with_name("ResourceProbe.cs"),
        ],
        "/define:PHASE_D",
        "/main:ClassEcho.ResourceProbe",
        "/optimize+",
        "/resource:src/Theme.xaml,Theme.xaml",
    )
    database.init_database()
    with database.get_db_connection() as c:
        devices = lab.seed(c, (bytes(range(256)) * (size // 256 + 1))[:size], n)
    router = FastAPI()
    router.include_router(classecho.router)
    stats = {"body": 0, "origin": 0, "requests": 0}
    ranges = []
    # Deterministic HTTP response shaper. A simulated lost MTU consumes an
    # additional RTT and a retransmission. TLS LAN traffic stays on loopback.
    rng = random.Random(614)
    shape = dict(rtt_ms=200, rate=2_000_000, loss=.02, segments=0, retried=0)
    available = 0.0

    async def app(scope, receive, send):
        if scope["type"] != "http":
            return await router(scope, receive, send)
        stats["requests"] += 1
        if weak:
            await asyncio.sleep(.2)
        stream = "/resource-stream/" in scope["path"]
        if stream:
            ranges.append(dict(scope["headers"])[b"range"].decode())

        async def count(m):
            payload = len(m.get("body", b""))
            nonlocal available
            if weak and payload:
                count = (payload+1459)//1460
                retries = sum(rng.random() < shape["loss"] for _ in range(count))
                shape["segments"] += count
                shape["retried"] += retries
                start = time.monotonic()
                available = max(start, available) + (payload+retries*1460)*8/shape["rate"]
                await asyncio.sleep(available-start+(.2 if retries else 0))
            stats["body"] += payload
            if stream:
                stats["origin"] += payload
                if interrupt and len(ranges) == 1 and stats["origin"] >= 1114112:
                    # Simulate a proxy abort after one full chunk and one partial chunk.
                    await send(m)
                    raise OSError("synthetic peer disconnected")
            await send(m)

        await router(scope, receive, count)

    with TestClient(app, base_url=lab.ORIGIN) as client:
        rid = lab.classroom(client, devices)
        intent = lab.intent(client, devices[0][1], "share").json()["intent"]
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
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
        thread = threading.Thread(target=server.run, kwargs={"sockets": [s]})
        thread.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                time.sleep(0.025)
            if not server.started:
                raise RuntimeError("No server")
            (box / "input.json").write_text(
                json.dumps(
                    {
                        "run": rid,
                        "intent": intent,
                        "tokens": [x[0] for x in devices],
                        "origin": f"http://127.0.0.1:{port}",
                    }
                )
            )
            subprocess.run([box / "probe.exe"], cwd=box, check=True, timeout=520)
            result = json.loads((box / "result.json").read_text())
        finally:
            server.should_exit = True
            thread.join()
    with database.get_db_connection() as c:
        receipts = dict(
            c.execute(
                "SELECT source,COUNT(*) FROM ce_resource_grants WHERE state='saved' GROUP BY source"
            ).fetchall()
        )
    assert receipts == {"cache": n, "lan": n} and stats["origin"] == size + (
        65536 if interrupt else 0
    )
    if interrupt:
        assert ranges[-1] == f"bytes=1048576-{size - 1}"
    assert result["bytes"] == size * n and result["peak"] <= 3
    assert not list(box.glob("ClassEcho-Resources-v1-*/*.sealed"))
    return dict(
        result,
        **stats,
        ranges=ranges,
        response_model=shape if weak else None,
        receipts=receipts,
        baseline_body=size * n,
        reduction=1 - stats["body"] / (size * n),
        unit="HTTP response payload bytes (control + resource), loopback",
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("ce", type=Path)
    p.add_argument("report", type=Path)
    p.add_argument("--students", type=int, default=40)
    p.add_argument("--size", type=int, default=round(55.81 * 1024**2))
    p.add_argument("--interrupt", action="store_true")
    p.add_argument("--weak", action="store_true")
    args = p.parse_args()
    report = report_path(args.report)
    with tempfile.TemporaryDirectory(
        dir=scratch_root(), prefix="ce-resources-"
    ) as home:
        result = run(
            args.ce.resolve(strict=True),
            Path(home),
            args.students,
            args.size,
            args.interrupt, args.weak,
        )
    print(result)
    report.write_text(json.dumps(result, indent=2))
