"""Run only inside the owned phase B Postgres cluster, no live connections."""
import secrets
import os
import time
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch


def exercise(db, tokens):
    from starlette.requests import Request
    from classroom_app import dependencies as dep
    from classroom_app.db import sessions
    from classroom_app.schemas import classecho as m
    from classroom_app.services import classecho_identity as auth, classecho_companion as bridge
    from .fixture import web

    with db() as c:
        cookies = [web(c, i+1, "student") for i in range(len(tokens))]
    barrier = threading.Barrier(len(tokens))

    def locate(i):
        scope = dict(offering=11, lesson=51, channel=secrets.token_hex(16))
        proof = secrets.token_hex(32)
        request = Request(dict(type="http", scheme="https", path="/api/classecho/v1/companion/approve",
                            client=("192.0.2.100", 45678), headers=[
                                (b"host", b"guardianangel.net.cn"), (b"origin", bridge.ORIGIN.encode()),
                                (b"x-classecho-intent", b"locate-v1"), (b"cookie", ("access_token="+cookies[i]).encode())]))
        barrier.wait(timeout=20)
        start = time.monotonic()
        scope["ticket"] = bridge.prepare(tokens[i],m.Prepare(**scope, proof_digest=auth.digest(proof)))["ticket"]
        approved = bridge.approve(request,m.Approve(**scope))
        assert approved["role"]=="student"
        result = bridge.redeem(tokens[i],m.Redeem(**scope, proof=proof))
        assert result["lesson"]==51 and result["offering"]==11
        return round((time.monotonic()-start)*1000,2)

    with patch.dict(os.environ,CLASSECHO_COMPANION_READ="1",CLASSECHO_ENABLED="1"), \
            patch.object(auth,"get_db_connection",db), patch.object(sessions,"get_db_connection",db), \
            ThreadPoolExecutor(len(tokens)) as pool:
        times = sorted(pool.map(locate,range(len(tokens))))
    with db() as c:
        for table in ("ce_locators","ce_members","ce_runs","login_attendance_access"):
            assert c.execute("SELECT COUNT(*) AS n FROM "+table).fetchone()["n"]==0
    return {"success":len(times),"p95_ms":times[189],"p99_ms":times[197],"ms":times}


def exercise_actions(db, host, tokens, *, grants=False):
    from starlette.requests import Request
    from classroom_app.db import sessions
    from classroom_app.schemas import classecho as m
    from classroom_app.services import classecho_identity as auth, classecho_actions as act, classecho_runs as runs
    from .fixture import web

    with db() as c:
        cookies = [web(c, i+1, "student") for i in range(len(tokens))]
        created = runs.create(c, auth.bearer(c, host), m.Create(command_id=secrets.token_hex(16),
                              offering=11, lesson=51, deadline=auth.now()+60))
    gate = threading.Barrier(len(tokens))
    network = {"ip": "192.0.2.100", "source": "verified_login"}

    def perform(i, login=False):
        data = dict(offering=11, lesson=51, action="login" if login else "join")
        request = Request(dict(type="http", scheme="https", path="/api/classecho/v1/companion/actions/reserve",
                                client=(network["ip"], 45678), headers=[
                                    (b"host", b"guardianangel.net.cn"), (b"origin", act.bridge.ORIGIN.encode()),
                                    (b"x-classecho-intent", b"classroom-v1"),
                                    (b"cookie", ("access_token="+cookies[i]).encode())]))
        proof = secrets.token_hex(32)
        token = "" if login else tokens[i]
        gate.wait(timeout=30)
        marks = [time.monotonic()]
        if login:
            # Service test only. Actual password verification is exercised over HTTP in run.py.
            verified = act.password_hash(request)
            intent = act.reserve(request, m.ReserveAction(**data, password="fixture"), verified)["intent"]
        else:
            intent = act.reserve(request, m.ReserveAction(**data))["intent"]
        marks.append(time.monotonic())
        data.update(channel=secrets.token_hex(16), intent=intent)
        data["ticket"] = act.stage(token, m.StageAction(**data, proof_digest=auth.digest(proof)), network)["ticket"]
        marks.append(time.monotonic())
        assert act.approve(request, m.ConfirmAction(**data))["role"] == "student"
        marks.append(time.monotonic())
        body = m.ApplyAction(**data, proof=proof)
        result = act.apply(token, body, network)
        if login:
            token = tokens[i] = result["device"]["token"]
            assert act.acknowledge(token, body, network)["state"] == "done"
        else:
            assert result["run_id"] == created["run_id"]
        marks.append(time.monotonic())
        receipt = act.status(request, m.ActionRef(intent=intent))
        assert receipt["state"] == "done" and (login or receipt["current"]["status"] == "live")
        marks.append(time.monotonic())
        if login:
            assert act.acknowledge(token, body, network) == receipt
        else:
            assert act.apply(token, body, network) == receipt
        marks.append(time.monotonic())
        return [round((b-a)*1000, 2) for a,b in zip(marks, marks[1:])] + [round((marks[5]-marks[0])*1000, 2)]

    with patch.dict(os.environ, CLASSECHO_COMPANION_READ="1", CLASSECHO_ENABLED="1", CLASSECHO_COMPANION_ACTIONS="1"), \
            patch.object(auth,"get_db_connection",db), patch.object(sessions,"get_db_connection",db), \
            ThreadPoolExecutor(len(tokens)) as pool:
        login_samples = list(pool.map(lambda i:perform(i, True), range(len(tokens)))) if grants else []
        samples = list(pool.map(perform, range(len(tokens))))
    with db() as c:
        counts = {table:c.execute("SELECT COUNT(*) AS n FROM "+table).fetchone()["n"] for table in
                  ("ce_runs","ce_members","ce_participants","ce_handoffs","ce_commands","login_attendance_access")}
        total = len(tokens)
        writes = total*(1+int(grants))
        assert list(counts.values()) == [1,total+1,total+1,writes,total,writes], counts
        counts["web_logins"] = c.execute("SELECT COUNT(*) AS n FROM student_login_audit_logs WHERE login_method='classecho_web'").fetchone()["n"]
        assert counts["web_logins"] == (total if grants else 0)
    stages = ["reserve","stage","approve","apply","status","replay","end_to_end"]
    def percentiles(rows):
        from math import ceil
        return {name:dict(p95=sorted(values)[ceil(.95*total)-1], p99=sorted(values)[ceil(.99*total)-1], maximum=max(values))
                for name,values in zip(stages,zip(*rows))}
    return {"success":len(samples), "counts":counts, "ms":percentiles(samples),
            "grants_excluding_password_verification_ms":percentiles(login_samples)}

def surface_race(db, token):
    """One teacher, one page, competing copies of a single v2 reference."""
    from fastapi import HTTPException
    from starlette.requests import Request
    from classroom_app import dependencies as dep
    from classroom_app.db import sessions
    from classroom_app.schemas import classecho as m
    from classroom_app.services import classecho_identity as auth, classecho_surface as surface
    from .fixture import web

    with db() as c:
        cookie = web(c)
    request = Request(dict(type="http", scheme="https", path="/api/classecho/v1/companion/surface/reserve",
                           client=("192.0.2.100", 45678), headers=[
                               (b"host", b"guardianangel.net.cn"), (b"origin", b"https://guardianangel.net.cn"),
                               (b"x-classecho-intent", b"surface-v2"), (b"cookie", ("access_token="+cookie).encode())]))
    barrier = threading.Barrier(12)
    def redeem(i):
        barrier.wait(timeout=20)
        try:
            return surface.redeem(token, ticket)["state"]
        except HTTPException as error:
            return error.status_code

    with patch.dict(os.environ, CLASSECHO_COMPANION_READ="1", CLASSECHO_ENABLED="1", CLASSECHO_CLASSROOM_SURFACE="1"), \
            patch.object(auth,"get_db_connection",db), patch.object(sessions,"get_db_connection",db):
        scope = dict(offering=11, lesson=51, channel=secrets.token_hex(16),page=surface.page_binding(dep.verify_token(cookie),11))
        hello = m.SurfaceHello(**scope)
        prepared = surface.prepare(token,hello)
        assert prepared["state"] == "ready"
        projection = surface.web_features(request,hello)
        assert projection["features"]["focusInteraction"] and projection["run_id"] == prepared["run_id"]
        reserve = m.SurfaceReserve(**scope,intent="focusInteraction")
        ticket = m.SurfaceRedeem(**reserve.model_dump(), **surface.reserve(request,reserve))
        with ThreadPoolExecutor(12) as pool:
            states = list(pool.map(redeem,range(12)))
        assert states.count("redeemed")==1 and states.count(410)==11, states
        receipt = m.SurfaceReceipt(**scope,ticket=ticket.ticket)
        assert surface.receipt(request,receipt,cancel=False)["state"]=="redeemed"
        return {"redeemed":1,"stale":11,"receipt":"redeemed"}
