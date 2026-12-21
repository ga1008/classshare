"""Private WPF desktop. Never open a real microphone or capture the user's desktop."""
import argparse
import os
import runpy
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from docx import Document
from pptx import Presentation

from _paths import report_path
from assistant_folder import pdf_page


def prepare(box, bundle, speech):
    with zipfile.ZipFile(bundle) as z:
        for name in z.namelist():
            if name.startswith(("engine/", "models/small/")) or name == "ffmpeg.exe":
                assert (box / name).resolve().is_relative_to(box)
                z.extract(name, box)
    m = box / "mix"
    sub = m / "甲/乙/丙/丁/戊"
    sub.mkdir(parents=True)
    (sub / "说明.py").write_text("深层代号是燕子", "utf8")
    (sub / "other.ts").write_text("编号不应恢复", "utf8")
    (box / "extra.md").write_text("会议地点在明德楼二楼。", "utf8")
    (box / "replace.json").write_text('{"更换标题":"专题报告"}', "utf8")
    (box / "offtopic.txt").write_text("秘密泄漏", "utf8")
    os.link(box / "offtopic.txt", m / "hard.txt")
    (m / "topic.txt").write_bytes("设备示例".encode("gb18030"))
    d = Document()
    d.add_paragraph("测试课程 document")
    d.save(m / "word.docx")
    doc = Presentation()
    doc.slides.add_slide(doc.slide_layouts[0]).shapes.title.text = "教学安排 Slides"
    doc.save(m / "slides.pptx")
    for name,ext in [("word.docx", "doc"), ("slides.pptx", "ppt")]:
        subprocess.run(["soffice.com", "-env:UserInstallation=" + (box / "lo").as_uri(),
                        "--headless", "--convert-to", ext, "--outdir", str(m), str(m / name)],
                       check=True, timeout=50, creationflags=subprocess.CREATE_NO_WINDOW)
    (m / "word.doc").rename(m / "old.doc")
    (m / "page.pdf").write_bytes(pdf_page("Network Science"))
    image = Image.new("RGB", (700, 140), "white")
    ImageDraw.Draw(image).text((30, 10), "Digital Learning", font=ImageFont.truetype("arial.ttf", 65), fill="black")
    image.save(m / "poster.bmp")
    shutil.copyfile(speech, box / "fixture.pcm")
    for filename in ("voice.wav", "video.mp4"):
        video = ["-f","lavfi","-i","testsrc2=size=320x180:rate=10","-shortest"] if filename.endswith(".mp4") else []
        subprocess.run([box / "ffmpeg.exe", "-loglevel", "error", "-f", "s16le","-ar","16000","-ac","1",
                        "-i",box / "fixture.pcm", *video, m / filename], check=True, timeout=25,creationflags=subprocess.CREATE_NO_WINDOW)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("client", type=Path)
    p.add_argument("bundle", type=Path)
    p.add_argument("speech")
    p.add_argument("evidence")
    args=p.parse_args()
    ce=args.client.resolve()
    out=report_path(args.evidence)
    out.mkdir(exist_ok=False,parents=True)
    build=runpy.run_path(str(ce / "tests/run_smoke.py"))["compile_cs"]
    scratch=ce/".codex-temp/scratch"
    scratch.mkdir(parents=True,exist_ok=True)
    assert scratch.resolve().is_relative_to(ce)
    with tempfile.TemporaryDirectory(dir=scratch,prefix="capture-") as tmp:
        box=Path(tmp)
        prepare(box,args.bundle,report_path(args.speech))
        private=box/"private.exe"
        build(private,[ce/"tests/PrivateDesktop.cs"])
        app=box/"probe.exe"
        # Keep the real WPF actions and capture coordinator. Substitute only the
        # display input and default output directory in a disposable test build.
        sources = sorted(ce.glob("src/*.cs"))
        for filename, begin, end, body in [
            ("ClassroomScreen.cs", "static string Input(", "internal static Task Capture(",
             'return "-re -f lavfi -i testsrc2=size=320x180:rate=10";'),
            ("QuickCapture.cs", "string DefaultDirectory(", "async Task Prepare(",
             "return Environment.CurrentDirectory;")]:
            source = ce / "src" / filename
            source_text = source.read_text("utf-8-sig")
            start = source_text.index("{", source_text.index(begin)) + 1
            content = source_text[:start] + body + "}\n    " + source_text[source_text.index(end, start):]
            if "gdigrab" in content:
                raise ValueError("Refuse physical screen input")
            patched = box / filename
            patched.write_text(content, encoding="utf8")
            sources[sources.index(source)] = patched
        build(app,[*sources,Path(__file__).with_name("CaptureProbe.cs").resolve()],
              "/main:ClassEcho.CaptureProbe","/optimize+","/target:winexe","/resource:src/Theme.xaml,Theme.xaml")
        ret=subprocess.run([private,app],cwd=box,env=dict(os.environ,TMP=tmp,TEMP=tmp,CLASSECHO_HOME=str(box/"home")),
                           timeout=360, creationflags=subprocess.CREATE_NO_WINDOW)
        for file in [*box.glob("*.png"),box/"result.txt"]:
            if file.is_file():shutil.copy2(file,out/file.name)
        log=(out/"result.txt").read_text("utf-8-sig")
        print(log)
        ret.check_returncode()
        assert "PASS complete" in log
        for mask in [2,3,6,7]:
            r=subprocess.run([box/"ffmpeg.exe","-hide_banner","-i",box/f"export-{mask}.mp4",
                              "-f","null","-"],capture_output=True,check=True,timeout=40,creationflags=subprocess.CREATE_NO_WINDOW)
            assert b"Video: h264" in r.stderr and (b"Audio: aac" in r.stderr)==bool(mask&1)
            print("PASS decoded export",mask)


if __name__=="__main__":
    main()
