"""Run production navigation on a private desktop with a temporary WebView2 profile.

python -B tools/classecho_lab/menu_webview.py --client E:/Projects/ClassEcho
"""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from statistics import median

from _paths import REPO, report_path, scratch_root
from tools.classecho_chromium.build import FW, FWREF, HERE, SDK, digest


def render(target):
    fixture = json.loads(subprocess.check_output(
        [sys.executable, "-B", "tests/e2e/scripts/render_manage_lq_pilot.py"], cwd=REPO))
    if not fixture["isolated"]:
        raise RuntimeError("Expected a presentation-only fixture")
    page = fixture["headers"]["classes"].replace('data-lq-glass="off"', 'data-lq-glass="tinted"')
    page = page.replace('data-lq-tier="C"', 'data-lq-tier="A"')
    head = """
        <meta charset="utf-8">
        <meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; script-src 'self'; style-src 'self' 'unsafe-inline'">
        <link rel="stylesheet" href="menu.css"><script type="module" src="measure.js"></script>"""
    target.mkdir()
    for name in ("before", "compat", "current", "outside"):
        tags = head if name == "current" else head.replace("menu.css", "old.css")
        (target / (name + ".html")).write_text(page.replace("<head>", "<head>" + tags), encoding="utf8")
    css = (REPO / "static/css/tailwind-app.css").read_text("utf8")
    (target / "menu.css").write_text(css, encoding="utf8")
    # Restore just the old disclosure and compact navigation rules for A/B.
    rule = "[data-lq-manage-sidebar] #manageNav>details.lq-manage-domain:not([open])::details-content{transition:none}"
    if css.count(rule) != 1:
        raise RuntimeError("Build production CSS before running this check")
    shell = ":is(.lq-manage-pilot,.lq-manage-shell) "
    start = css.index("@media (min-width:1024px) and (max-width:1359px){" + shell)
    end = css.index("}}", start) + 2
    compact = css[start:end]
    legacy = (compact[:compact.index(shell + ".lq-manage-utility .ui-palette-control")]
              .replace("1359px", "1279px").replace("--ls-s-1)", "--ls-s-2)"))
    legacy += compact[compact.index(shell + ":is(.lq-manage-context-actions,"):].replace(
        "gap:calc(var(--ls-s-1)/2)", "gap:var(--ls-s-1)")
    (target / "old.css").write_text(css.replace(rule, "").replace(compact, legacy), encoding="utf8")
    shutil.copytree(REPO / "static/js/lq", target / "lq")
    for file in ["manage_lq_pilot.js", "ui_overlay_motion.js", "ui_popover_geometry.js"]:
        shutil.copyfile(REPO / "static/js" / file, target / file)
    shutil.copyfile(Path(__file__).with_name("menu_measure.js"), target / "measure.js")


def exercise(root, client, engine):
    render(root / "www")
    refs = [FW / (name + ".dll") for name in FWREF]
    for name in ("Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.Wpf.dll", "WebView2Loader.dll"):
        native = name.startswith("WebView2Loader")
        shutil.copyfile(SDK / ("runtimes/win-x64/native" if native else "lib/net462") / name, root / name)
        if not native:
            refs.append(root / name)
    probe = Path(__file__).with_name("MenuWebViewProbe.cs").resolve()
    # Compile the actual compatibility script against the local mapped host.
    source = (HERE / "Browser.cs").read_text("utf8")
    fragment = re.search(r'const string LegacySidebar=@".+?\}\)\(\);";', source, re.S)
    if not fragment:
        raise RuntimeError("Review Browser.cs injection")
    legacy = root / "legacy.cs"
    legacy.write_text('internal static partial class MenuWebViewProbe { '
                      'const string Platform="https://ce-probe.invalid";' + fragment[0] + '}', encoding="utf8")
    exe = root / "probe.exe"
    env = {k: v for k, v in os.environ.items() if not k.startswith("WEBVIEW2_") and k != "CE_PROBE_ENGINE"}
    if engine:
        engine = engine.resolve(strict=True)
        if digest(engine / "msedgewebview2.exe") != "79df5a7b98f96cffed636cbf088d0b7bbe02c643bafc94d5f839e5e0a9781f8e":
            raise RuntimeError("Expected the ClassEcho 159.0.4402.70 fixed browser runtime")
        env["CE_PROBE_ENGINE"] = str(engine)

    def run(command):
        result = subprocess.run(command, cwd=root, env=dict(env, TMP=str(root), TEMP=str(root)),
                                creationflags=subprocess.CREATE_NO_WINDOW, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT)
        if result.returncode:
            if (root / "error.txt").is_file():
                raise RuntimeError((root / "error.txt").read_text("utf8"))
            raise RuntimeError(result.stdout.decode("utf8", errors="replace"))
    run([FW / "csc.exe", "/nologo", "/langversion:5", "/platform:x64", "/codepage:65001",
         "/target:winexe", "/optimize+", "/warnaserror+", f"/out:{exe}", *["/r:" + str(x) for x in refs], probe, legacy])
    private = root / "private.exe"
    run([FW / "csc.exe", "/nologo", "/platform:x64", f"/out:{private}", client / "tests/PrivateDesktop.cs"])
    run([private, exe])
    report = {path.stem: json.loads(path.read_text("utf8")) for path in root.glob("*.json")}
    report.update(version=(root / "engine.txt").read_text("utf8"), fixed=bool(engine))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", type=Path, default=Path("E:/Projects/ClassEcho"))
    parser.add_argument("--engine", type=Path, help="Read-only installed ClassEcho Chromium directory")
    args = parser.parse_args()
    evidence = report_path(".codex-temp/evidence/ce-menu-webview")
    evidence.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ce-menu-", dir=scratch_root()) as work:
        root = Path(work)
        report = exercise(root, args.client.resolve(strict=True), args.engine)
        path = evidence / (root.name + ".json")
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    print(path)
    for name in ("before", "compat", "current", "outside"):
        data = report[name]
        if "error" in data:
            raise SystemExit(data)
        if data["injected"] != (name == "compat"):
            raise SystemExit("Incorrect compatibility activation")
        if name != "outside":
            rows = data["samples"]
            ms = median(row["oldHidden"] for row in rows)
            jumps = sum(row["jumps"] for row in rows)
            print(name, ms, "ms, late jumps", jumps)
            if name == "before" and not (ms >= 150 and jumps >= 4):
                raise SystemExit("Baseline not reproduced")
            if name != "before" and not (0 < ms < 65 and jumps == 0):
                raise SystemExit("Late collapse")
        if name in ("compat", "current"):
            sizes = report[name + "-resize"]
            # Windows DPI scaling may round a requested width to the nearest
            # two CSS pixels, so exercise both sides as well as the boundary.
            if not {1022, 1024, 1026}.issubset({row["width"] for row in sizes}):
                raise SystemExit("Breakpoint not exercised")
            for row in sizes:
                if row["drawer"] != (row["width"] < 1024) or row["overflow"] > row["client"]:
                    raise SystemExit(f"Overflow or stale sidebar: {row}")
                if 1024 <= row["width"] <= 1359 and (row["targets"] != 11 or row["top"] > 64):
                    raise SystemExit(f"Wrapped or inaccessible navigation: {row}")


if __name__ == "__main__":
    main()
