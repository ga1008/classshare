"""Real fixed WebView2 and WPF in an isolated Windows desktop, synthetic local site and mock model."""
import argparse
import asyncio
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

from _paths import REPO, report_path
from tools.isolated_environment import guard_dotenv_loading, isolate_sqlite_environment

PAGE = """<!doctype html><meta charset="utf-8"><title>{}</title>
<h1>合成证据</h1><article>讲稿以这一行作对照，数据为合成内容。</article>
<p hidden>DO_NOT_SEND</p><script>window.test='DO_NOT_SEND';fetch('/sample?marker=DO_NOT_SEND')</script>"""


def trial(box, ce, installed, out):
    guard_dotenv_loading()
    isolate_sqlite_environment(box)
    os.environ.update(CLASSECHO_ENABLED="1", CLASSECHO_ASSISTANT="1", CLASSECHO_BROWSER_AI="1", CLASSECHO_CLASSROOM_SURFACE="1", CLASSECHO_COMPANION_READ="1",
                      SECRET_KEY="synthetic-lab-only", CLASSECHO_HOME=str(box/"home"),
                      NO_PROXY="127.0.0.1", CE_TRIAL_BASE=str(installed))
    import uvicorn
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.responses import HTMLResponse, Response
    from classroom_app import config, database
    from classroom_app.routers import classecho
    from classroom_app.services import classecho_browser as service
    from tools.classecho_lab.phase_b_fixture import device
    if config.DB_ENGINE!="sqlite" or not Path(config.DB_PATH).resolve().is_relative_to(box):
        raise ValueError("Not a temporary lab")
    spec=importlib.util.spec_from_file_location("ce_builder", REPO/"tools/classecho_chromium/build.py")
    builder=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    builder.compile_app(ce,box,box,True,browser_trial=True)
    private=box/"private.exe"
    subprocess.run([builder.FW/"csc.exe","/nologo","/platform:x64",f"/out:{private}",ce/"tests/PrivateDesktop.cs"],check=True)
    database.init_database()
    with database.get_db_connection() as c:
        c.execute("INSERT INTO teachers(id,name,email,hashed_password) VALUES(101,'合成教师','t@example.invalid','fixture')")
        session = device(c,"teacher",101,public=True)
        c.execute("INSERT INTO teachers(id,name,email,hashed_password) VALUES(102,'接班教师','next@example.invalid','fixture2')")
        second = device(c,"teacher",102,public=True)
    session["access"]="local-only"
    (box/"session.json").write_text(json.dumps(session),encoding="utf8")
    second["access"]="local-only"
    (box/"second.json").write_text(json.dumps(second),encoding="utf8")
    calls=[]
    app=FastAPI()

    @app.post("/api/classecho/v1/runs/browser-fixture/end")
    async def finish():
        return {"handoff":{"unsealed":0}}

    @app.post("/api/classecho/v1/station/unlock")
    async def unlock(request: Request):
        if (await request.json()).get("code") != "LAB123":
            raise HTTPException(401,"验证码不正确")
        return {"ok":True}

    app.include_router(classecho.router)

    @app.get("/materials/render-view/42",response_class=HTMLResponse)
    def deck():
        return """<title>课件窗口</title><style>body{margin:0}iframe{border:0;width:100%;height:180px}</style>
        <iframe id="render-shell-frame" sandbox="allow-scripts allow-popups allow-downloads" src="/materials/render-content/private-grant/slide.html"></iframe>
        <div id="controls"><button onclick="document.title='平台按钮正常'">AI 画板 通知</button></div>"""

    @app.get("/materials/render-content/private-grant/slide.html",response_class=HTMLResponse)
    def slide():
        return """<title>课堂课件</title><style>body{margin:0}a{display:block;height:42px}</style>
        <a href="/linked">点开课堂资料</a><a href="#local">本页锚点</a><h2 id="local">课堂示意图</h2>"""

    @app.get("/linked",response_class=HTMLResponse)
    def linked():
        return """<title>资料链接</title><style>body{margin:0}a{display:block;height:42px}</style>
        <a href="/lesson">本页跳转</a><a href="/lesson" target="_blank">新窗口</a><input id="value"><a download="handout.txt" href="/handout" style="position:absolute;top:110px;width:160px">下载</a>"""

    @app.get("/handout")
    def handout():
        return Response(b"course handout",media_type="text/plain")

    @app.get("/course.pdf")
    def pdf():
        from assistant_folder import pdf_page
        return Response(pdf_page("Course"),media_type="application/pdf")

    @app.get("/",response_class=HTMLResponse)
    @app.get("/lesson",response_class=HTMLResponse)
    @app.get("/classroom/11",response_class=HTMLResponse)
    @app.get("/secret",response_class=HTMLResponse)
    def home(request: Request):
        if request.cookies.get("access_token")!="local-only":
            return HTMLResponse("missing",401)
        if request.url.path=="/secret":
            return '<title>密码测试</title><input type="password" value="DO_NOT_SEND">'
        if request.url.path=="/classroom/11":
            return """<title>等待联动</title><script>
            let p=window.classEchoBridge.connect('',{name:'ce.web.v1'});
            p.onMessage.addListener(m=>{document.title='已联动'+m.state;});
            p.postMessage({v:1,id:'e'.repeat(32),op:'hello'});
            window.addEventListener('classecho:return',e=>window.returned=e.detail);
            window.probeSurface=()=>{
                const port=window.classEchoBridge.connect('',{name:'ce.web.v2'});
                port.onMessage.addListener(m=>{window.ack=m.state;port.disconnect()});
                port.postMessage({v:2,id:'a'.repeat(32),op:'hello',offering:11,lesson:51,page:'b'.repeat(64)});
            };
            </script><div id="ce-surface" data-lesson="51"></div>
            <div data-interaction-content><textarea id="draft"></textarea></div>"""
        return PAGE.format("合成课堂" if request.url.path=="/" else "对照长标题"*60)

    @app.get("/sample")
    def sample():
        return {"private":"DO_NOT_SEND"}

    async def respond(url,json=None,**kwargs):
        import json as codec
        data=codec.loads(json["new_message"])
        assert "DO_NOT_SEND" not in str(data) and "local-only" not in str(data)
        q=data["question"]
        n=len(data["steps"])
        calls.append([q,n,json["model_capability"]])
        if q=="对照合成证据":
            assert bool(json["base64_urls"])==(n==0)
            if n:
                assert data["steps"][0]["plan"]["visual_facts"]=="图中有讲稿"
                assert "<article>" in data["steps"][0]["result"]
            if n>=2:
                assert "fetch" in data["steps"][1]["result"]
            reply={"plan":{"action":["source","network","refresh"][n],"visual_facts":"图中有讲稿"}} if n<3 else "三轮已核对"
        elif q=="检查缓存":
            assert "三轮已核对" in data["history"]
            if n:
                assert "筛选后合计" in data["steps"][0]["result"]
            reply={"plan":{"action":"cache","verify":"sizes"}} if not n else {"answer":"缓存已核对"}
        elif q=="拒绝刷新":
            reply={"plan":{"action":"refresh"}} if not n else "按已有资料回答"
        elif q=="浮窗提问":
            assert "资料链接" in data["visible"] and "三轮已核对" not in data["history"]
            reply={"answer":"只读浮窗"}
        else:
            assert q=="延迟"
            await asyncio.sleep(1)
            reply={"answer":"迟到的回答"}
        class Result:
            def raise_for_status(self):pass
            def json(self):
                key="response_text" if json["response_format"]=="text" else "response_json"
                return {"status":"success",key:reply}
        return Result()

    with socket.socket() as sock, patch.object(service.ai_client,"post",respond):
        sock.bind(("127.0.0.1",17436))
        server=uvicorn.Server(uvicorn.Config(app,lifespan="off",access_log=False,log_level="error",ws="none"))
        thread=threading.Thread(target=server.run,kwargs={"sockets":[sock]})
        thread.start()
        try:
            for _ in range(100):
                if server.started:break
                time.sleep(.03)
            if not server.started:raise TimeoutError()
            run=subprocess.run([private,box/"ClassEcho.exe"],cwd=box,timeout=175,creationflags=subprocess.CREATE_NO_WINDOW,
                env=dict(os.environ,TEMP=str(box),TMP=str(box),
                    WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS="--disable-background-networking --no-proxy-server --host-resolver-rules=\"MAP * ~NOTFOUND, EXCLUDE 127.0.0.1\""))
        finally:
            server.should_exit=True
            thread.join()
            (out/"calls.json").write_text(json.dumps(calls,ensure_ascii=False),encoding="utf8")
            for path in [*box.glob("*.png"),box/"trial.log"]:
                if path.is_file():
                    shutil.copyfile(path,out/path.name)
            # The WebView browser process outlives the last WPF controller briefly.
            for _ in range(80):
                try:
                    shutil.rmtree(box/"station")
                    break
                except FileNotFoundError:
                    break
                except PermissionError:
                    time.sleep(.15)
        if run.returncode or len(calls)<8:
            raise RuntimeError(f"Desktop trial failed {run.returncode}, see {out}")
        print("PASS isolated WebView2 desktop",len(calls),"model calls")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output")
    parser.add_argument("--ce",type=Path,default=Path("E:/Projects/ClassEcho"))
    parser.add_argument("--installed",type=Path,default=Path(os.environ["LOCALAPPDATA"])/"Programs/ClassEchoStudy/current")
    args=parser.parse_args()
    out=report_path(args.output)
    out.mkdir(parents=True,exist_ok=False)
    with tempfile.TemporaryDirectory(dir=args.ce/".build",prefix="ce-tabs-") as wd:
        trial(Path(wd),args.ce,args.installed,out)
