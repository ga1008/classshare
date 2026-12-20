"""USB/ISO lab only. No real database, external traffic or default credential. Runs inside the offline VM."""
from pathlib import Path
import os
import secrets
import sqlite3
import tempfile

from tools.isolated_environment import guard_dotenv_loading, isolate_sqlite_environment

runtime = tempfile.TemporaryDirectory(prefix="ce-qa-vm-")
root = Path(runtime.name)
guard_dotenv_loading()
isolate_sqlite_environment(root)
os.environ.update(CLASSECHO_ENABLED="1", CLASSECHO_STATION="1", CLASSECHO_COMPANION_READ="1",
                  SECRET_KEY=secrets.token_urlsafe(48))

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from classroom_app import dependencies as dep
from classroom_app.db.connection import LanShareSQLiteConnection
from classroom_app.db.repair import _USER_SESSIONS_TABLE_SQL
from classroom_app.db.sessions import get_user_session
from classroom_app.routers import classecho
from classroom_app.services import classecho_identity as auth
from tools.classecho_lab.phase_b_fixture import seed


def lab():
    c = sqlite3.connect(root/"test.db", factory=LanShareSQLiteConnection, timeout=8)
    c.row_factory = sqlite3.Row
    return c


auth.get_db_connection = dep.get_db_connection = lab
def lookup(key):
    with lab() as conn:
        return get_user_session(key, conn=conn)


dep.get_user_session = lookup
with lab() as conn:
    seed(conn, dep.get_password_hash(secrets.token_hex(32)))
    conn.execute(_USER_SESSIONS_TABLE_SQL)
    conn.execute("UPDATE students SET name=?,hashed_password=? WHERE id=1",
                 ("张三", Path(__file__).with_name("test.hash").read_text("utf8").strip()))
    conn.execute("UPDATE class_offering_sessions SET session_date=date('now','localtime') WHERE id=51")

app = FastAPI(docs_url=None, redoc_url=None)
app.include_router(classecho.router)


@app.get("/", response_class=HTMLResponse)
@app.get("/classroom/11", response_class=HTMLResponse)
def home(request: Request):
    user = dep.verify_token(request.cookies.get("access_token"))
    if not user or user["name"] != "张三":
        return HTMLResponse("Web session unavailable",401)
    return """<!doctype html><meta charset="utf-8"><title>ClassEcho QA</title>
<style>body{font:20px 'Microsoft YaHei';padding:9%;background:#f3f6f3;color:#182923}
small{color:#1f6b52}a{color:#1f6b52;margin-right:30px}article{padding:38px;background:white;border-radius:20px}</style>
<article><small>LanShare · Windows 10 离线验收</small><h1>张三 · 学生</h1>
<p>网页会话核验通过</p><p id="bridge"></p>
<a href="/classroom/11">测试课堂</a><a href="/logout">退出登录</a></article>
<script>
if(location.pathname==='/classroom/11'){
let p=window.classEchoBridge.connect('',{name:'ce.web.v1'});
p.onMessage.addListener(m=>{document.querySelector('#bridge').textContent='课声联动 · '+m.state;});
p.postMessage({v:1,id:'e'.repeat(32),op:'hello'});
}
</script>"""


if __name__=="__main__":
    import uvicorn
    uvicorn.run(app,host="127.0.0.1",port=17436,access_log=False,loop="asyncio",http="h11",ws="none")
