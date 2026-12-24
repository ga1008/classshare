"""Native-only sign-in. A code is scoped to a random Windows-profile secret and never a public account ID."""
import hashlib
import hmac
import re
import secrets
from datetime import datetime

from fastapi import HTTPException

from .. import dependencies as dep
from ..db.sessions import get_user_session
from . import classecho_activity as activity
from . import classecho_identity as auth
from .account_credentials_service import lock_actor_authorization_transition


def ensure():
    if not auth.enabled("STATION"):
        raise HTTPException(404, "请使用平台账号登录")


def _identity(body):
    secret = body.station.get_secret_value()
    if not re.fullmatch("[0-9a-f]{64}", secret):
        raise HTTPException(422, "设备标识无效")
    return auth.digest("station/v1/" + secret)


def _verifier(body, field="code"):
    raw = getattr(body, field).get_secret_value()
    if not re.fullmatch("[A-Za-z0-9]{6}", raw) or raw.isalpha() or raw.isdigit():
        raise HTTPException(422, "请输入六位字母和数字组合")
    message = "ce-code/v1/" + body.station.get_secret_value() + "/" + raw.upper()
    return hmac.new(dep.SECRET_KEY.encode(), message.encode(), hashlib.sha256).hexdigest()


def _station(c, station):
    c.execute("INSERT INTO ce_stations(station,failures,blocked) VALUES (?,0,0) ON CONFLICT(station) DO NOTHING",
              (station,))
    return c.execute("SELECT failures,blocked FROM ce_stations WHERE station=?" + auth.lock(c), (station,)).fetchone()


def lock_login(c, body, role, actor):
    # PIN and password sign-ins must take the profile lock before actor locks.
    # Sorting both old and new owners also orders simultaneous swaps across two rooms.
    owners = {int(actor)}
    if role == "teacher" and auth.split_teacher():
        station = _identity(body)
        _station(c, station)
        owners.update(int(row["actor"]) for row in c.execute(
            """SELECT DISTINCT l.actor FROM ce_station_links l JOIN ce_devices d ON d.device_id=l.device_id
               WHERE l.station=? AND l.role='teacher' AND d.revoked IS NULL AND l.expires>?""",
            (station, auth.now()),
        ).fetchall())
    for uid in sorted(owners):
        lock_actor_authorization_transition(c, role=role, user_id=uid)


def _pair(c, station, actor, network, password):
    user, stamp = auth.active_account(c, actor["role"], actor["actor"])
    if stamp != actor["stamp"]:
        raise HTTPException(401, "请重新使用账号登录")
    data = {k: user[k] for k in ("id", "name", "role", "student_id_number" if user["role"] == "student" else "email")}
    data["login_time"] = datetime.now().isoformat()
    split = user["role"] == "teacher" and auth.split_teacher()
    if split:
        # A second teacher may use the same shared Windows profile. Retire only
        # that station's previous teacher, never the ordinary browser or a student.
        for previous in c.execute("""SELECT l.role,l.actor,l.web_digest,l.device_id FROM ce_station_links l
            JOIN ce_devices d ON d.device_id=l.device_id WHERE l.station=? AND l.role='teacher'
            AND l.actor<>? AND d.revoked IS NULL AND l.expires>?""",(station,user["id"],auth.now())).fetchall():
            auth.revoke(c,previous,previous["device_id"])
    key = dep.classroom_session_key(user["id"]) if split else None
    generation = dep._begin_session_cache_write(str(user["id"]), user["role"], key=key)
    web = dep.create_access_token(data, network["ip"], conn=c, cache_generation=generation, station_teacher=split)
    web_digest = auth.digest(dep.decode_token_payload(web)["session_id"])
    issued = auth.issue(c, actor, "课声浏览器", True)
    auth.mark_shared_web(c, dict(issued, actor=actor["actor"]), web_digest)
    setup = secrets.token_hex(32) if password else None
    c.execute("""INSERT INTO ce_station_links(device_id,station,role,actor,web_digest,setup,setup_until,expires)
                 VALUES(?,?,?,?,?,?,?,?)""", (issued["device_id"], station, user["role"], user["id"], web_digest,
                                              auth.digest(setup) if setup else None, auth.now()+300, issued["expires"]))
    if secrets.randbelow(32) == 0:
        c.execute("DELETE FROM ce_station_links WHERE expires<?", (auth.now()-86400,))
        c.execute("DELETE FROM ce_station_keys WHERE expires<?", (auth.now(),))
    activity.login(c, issued, network, web=not password)
    return dict(issued, access=web, setup=setup), generation


def publish(pair):
    result, generation = pair
    dep._publish_committed_access_token(result["access"], generation)
    return result


def password_login(c, body, actor, network):
    return _pair(c, _identity(body), actor, network, True)


def _link(c, token, station):
    device = auth.bearer(c, token, write=True)
    link = c.execute("SELECT * FROM ce_station_links WHERE device_id=? AND station=?" + auth.lock(c),
                     (device["device_id"], station)).fetchone()
    if not link or link["expires"] <= auth.now():
        raise HTTPException(401, "请重新登录")
    return link, device


def configure(body, token):
    ensure()
    station, verifier = _identity(body), _verifier(body)
    if not hmac.compare_digest(verifier, _verifier(body, "repeat")):
        raise HTTPException(422, "两次输入不一致")
    with auth.transaction() as c:
        _station(c, station)
        link, device = _link(c, token, station)
        if (not link["setup"] or link["setup_until"] <= auth.now() or
                not hmac.compare_digest(link["setup"], auth.digest(body.setup.get_secret_value()))):
            raise HTTPException(401, "请重新使用账号密码登录")
        args = (station, device["role"], device["actor"])
        c.execute("DELETE FROM ce_station_keys WHERE station=? AND expires<=?", (station, auth.now()))
        if c.execute("SELECT 1 FROM ce_station_keys WHERE station=? AND verifier=? AND NOT(role=? AND actor=?)",
                     (station, verifier, *args[1:])).fetchone():
            raise HTTPException(409, "请换一个验证码")
        c.execute("""INSERT INTO ce_station_keys(station,role,actor,verifier,stamp,expires) VALUES(?,?,?,?,?,?)
                     ON CONFLICT(station,role,actor) DO UPDATE SET verifier=excluded.verifier, stamp=excluded.stamp,
                     expires=excluded.expires""", (*args, verifier, device["stamp"], auth.now()+90*86400))
        c.execute("UPDATE ce_station_links SET setup=NULL WHERE device_id=?", (device["device_id"],))
        c.execute("UPDATE ce_stations SET failures=0,blocked=0 WHERE station=?", (station,))
    return {"saved": True}


def authenticate(body, network, bearer=None):
    ensure()
    station, verifier = _identity(body), _verifier(body)
    with auth.transaction() as c:
        auth.limit(c, "station_ip", network["ip"], 400)
        auth.limit(c, "station_pin", station, 12)
    pair = None
    with auth.transaction() as c:
        state = c.execute("SELECT failures,blocked FROM ce_stations WHERE station=?" + auth.lock(c),
                          (station,)).fetchone()
        if not state or state["blocked"] > auth.now():
            raise HTTPException(403, "请使用账号密码登录")
        row = c.execute("SELECT * FROM ce_station_keys WHERE station=? AND verifier=? AND expires>?",
                        (station, verifier, auth.now())).fetchone()
        link = _link(c, bearer, station)[0] if bearer is not None else None
        if not row or (link and (row["role"], row["actor"]) != (link["role"], link["actor"])):
            count = (0 if state["blocked"] else state["failures"]) + 1
            c.execute("UPDATE ce_stations SET failures=?,blocked=? WHERE station=?",
                      (count, auth.now()+900 if count >= 5 else 0, station))
        else:
            c.execute("UPDATE ce_stations SET failures=0,blocked=0 WHERE station=?", (station,))
            if link:
                return {"unlocked": True}
            lock_login(c, body, row["role"], row["actor"])
            actor = dict(role=row["role"], actor=row["actor"], stamp=row["stamp"], binding_id=None, bound_at=None)
            pair = _pair(c, station, actor, network, False)
    if pair is not None:
        return publish(pair)
    raise HTTPException(403 if count >= 5 else 401, "请使用账号密码登录" if count >= 5 else "验证码不正确")


def lock_web_link(c, token):
    # Use issuance lock order (actor before device), even if class end already revoked the device.
    link = c.execute("""SELECT l.role,l.actor,l.web_digest FROM ce_station_links l
                        JOIN ce_devices d ON d.device_id=l.device_id WHERE d.digest=?""",
                     (auth.digest(token),)).fetchone()
    if link:
        lock_actor_authorization_transition(c, role=link["role"], user_id=link["actor"])
    return link


def end_web(c, link):
    if not link:
        return
    role, actor = link["role"], link["actor"]
    if role == "teacher" and auth.split_teacher():
        for key in (dep.classroom_session_key(actor), dep.build_session_user_key(actor, role)):
            live = get_user_session(key, conn=c)
            if live and auth.digest(live["session_id"]) == link["web_digest"]:
                dep.logout_web_session(c, dict(live, id=actor))
        return
    live = get_user_session(dep.build_session_user_key(actor, role), conn=c)
    if live and auth.digest(live["session_id"]) == link["web_digest"]:
        dep.invalidate_session_for_user(str(actor), role, conn=c, revoke_remembered=False)
