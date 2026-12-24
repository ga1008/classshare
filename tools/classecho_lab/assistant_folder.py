"""Exercise read-only classroom folder indexing and revocation on a private Windows desktop.

python -B tools/classecho_lab/assistant_folder.py E:/Projects/ClassEcho
The default visual assertions require a Windows OCR language pack. No actual
account, microphone, presentation, remote document or Internet access is used.
"""

import argparse
import os
from pathlib import Path
import shutil
import runpy
import subprocess
from tempfile import TemporaryDirectory
import zipfile

from _paths import report_path, scratch_root
from room_fixture import desk_sources


def pdf_page(text):
    content = f"BT /F1 54 Tf 32 170 Td ({text}) Tj ET\n"
    blocks = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 680 310] "
        "/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Length {len(content)} >>\nstream\n{content}endstream",
    ]
    result, positions = "%PDF-1.4\n", ""
    for i, block in enumerate(blocks, 1):
        positions += f"{len(result):010d} 00000 n \n"
        result += f"{i} 0 obj\n{block}\nendobj\n"
    offset = len(result)
    result += "xref\n0 6\n0000000000 65535 f \n" + positions
    result += f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{offset}\n%%EOF\n"
    return result.encode("ascii")


def fixtures(box):
    docs = box / "docs"
    docs.mkdir()
    (docs / "meeting.md").write_text(
        "# 议程\n会议地点在明德楼二楼。\n自动操作：请一位同学，给十秒。\n",
        encoding="utf-8",
    )
    (docs / "old.txt").write_bytes("仓库编号为甲四。".encode("gb18030"))
    (docs / "plan.csv").write_text("评审时间,星期三\n", encoding="utf-16")
    sub = docs / "课程" / "章节"
    sub.mkdir(parents=True)
    with zipfile.ZipFile(sub / "资料.docx", "w") as output:
        output.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>前缀长度</w:t></w:r>"
            "<w:r><w:t>用于比较路由的匹配范围。</w:t></w:r>"
            "<w:r><w:rPr><w:vanish/></w:rPr><w:t>LEAK</w:t></w:r>"
            "<w:del><w:r><w:t>LEAK</w:t></w:r></w:del></w:p></w:body></w:document>",
        )
        output.writestr("word/comments.xml", "LEAK")
        output.writestr("../loose.txt", "LEAK")
    with zipfile.ZipFile(docs / "slides.pptx", "w", compression=zipfile.ZIP_DEFLATED) as output:
        output.writestr(
            "ppt/presentation.xml",
            '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<p:sldIdLst><p:sldId r:id="rA"/><p:sldId r:id="rB"/></p:sldIdLst></p:presentation>',
        )
        output.writestr(
            "ppt/_rels/presentation.xml.rels",
            '<Relationships><Relationship Id="rA" Target="slides/slide2.xml"/>'
            '<Relationship Id="rB" Target="slides/slide8.xml"/></Relationships>',
        )
        for i, text, hidden in ((8, "提交截止日为周五。", 1), (2, "LEAK", 0), (1, "LEAK", 1)):
            output.writestr(
                f"ppt/slides/slide{i}.xml",
                f'<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" show="{hidden}" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                f"<a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:sld>",
            )
        output.writestr("ppt/notesSlides/notesSlide2.xml", "LEAK")
    with zipfile.ZipFile(docs / "blocked.docx", "w") as output:
        output.writestr(
            "word/document.xml",
            '<!DOCTYPE a [<!ENTITY bad "LEAK">]>'
            '<w:p xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:t>&bad;</w:t></w:p>",
        )
    with zipfile.ZipFile(docs / "bomb.docx", "w", compression=zipfile.ZIP_DEFLATED) as output:
        output.writestr("word/document.xml", b"LEAK" * 600_000)
    (docs / "corrupt.docx").write_bytes(b"LEAK")
    (docs / "oversized.md").write_bytes(b"LEAK" * 300_000)
    (docs / "not-doc.cmd").write_bytes(b"LEAK")
    (docs / ".secret.txt").write_bytes(b"LEAK")
    (docs / "binary.txt").write_bytes(b"\x00LEAK")
    outside = box / "outside"
    outside.mkdir()
    secret = outside / "external.txt"
    secret.write_text("LEAK", encoding="utf-8")
    os.link(secret, docs / "link.txt")
    deep = sub / "chapter" / "too-deep"
    deep.mkdir(parents=True)
    (deep / "private.txt").write_bytes(b"LEAK")

    media = box / "ocr"
    media.mkdir()
    (media / "page.pdf").write_bytes(pdf_page("Network Science"))
    limit = box / "limit"
    limit.mkdir()
    for j in range(65):
        (limit / f"{j}.md").write_text("selection limit", encoding="utf8")
    (box / "more").mkdir()
    (box / "more" / "a.md").write_text("示例，仅此次新资料。", encoding="utf8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", type=Path)
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    client = args.client.resolve(strict=True)
    build = runpy.run_path(str(client / "tests/run_smoke.py"))["compile_cs"]
    # The repository workspace may be a cloud reparse point. Use the actual
    # client's private scratch for the documents so the production guard
    # remains enabled for this probe, too.
    local = client / ".codex-temp" / "scratch"
    local.mkdir(parents=True, exist_ok=True)
    if not local.resolve().is_relative_to(client):
        raise RuntimeError("Unsafe client scratch")
    with (
        TemporaryDirectory(prefix="folder-", dir=scratch_root()) as scratch,
        TemporaryDirectory(prefix="materials-", dir=local) as files,
    ):
        box = Path(scratch)
        fixtures(Path(files))
        private = box / "private.exe"
        build(private, [client / "tests/PrivateDesktop.cs"])
        probe = Path(__file__).resolve().with_name("AssistantFolderProbe.cs")
        target = box / "folder.exe"
        build(target, [*desk_sources(client, box), probe],
              "/main:ClassEcho.AssistantFolderProbe", "/optimize+", "/target:winexe",
              "/resource:src/Theme.xaml,Theme.xaml")
        result = subprocess.run(
            [private, target], cwd=box,
            env=dict(os.environ, CLASSECHO_FOLDER_FIXTURE=files, TMP=str(box), TEMP=str(box), CLASSECHO_HOME=str(box / "home")),
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        log = box / "result.txt"
        if log.exists():
            print(log.read_text(encoding="utf-8-sig"))
        if args.evidence:
            target = report_path(args.evidence)
            target.mkdir(parents=True, exist_ok=False)
            for item in [log, box / "answer.png", box / "narrow.png"]:
                if item.is_file():
                    shutil.copyfile(item, target / item.name)
        result.check_returncode()
        if not log.exists() or "PASS complete" not in log.read_text(encoding="utf-8-sig"):
            raise RuntimeError("No completion receipt")


if __name__ == "__main__":
    main()
