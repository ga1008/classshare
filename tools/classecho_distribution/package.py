"""Build privately, sign inside-out, verify, then export. Does not install or set policy."""
import argparse
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import zipfile
from pathlib import Path

from installer import BROWSERS, HOST, build, digest, upgrade

HERE = Path(__file__).resolve().parent
BASE = "ECBEB8D3D85A254DF4140D2B2D3F74A8B4FC5E19140D82091D9FFF85C9B15552"
POLICIES = {"edge": "https://edge.microsoft.com/extensionwebstorebase/v1/crx",
            "chrome": "https://clients2.google.com/service/update2/crx"}


def save(path, obj):
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf8")


def store_zip(client, output):
    ext = HERE.parents[1] / "extensions" / "classecho"
    manifest = json.loads((ext / "manifest.json").read_text(encoding="utf8"))
    del manifest["key"]  # The store assigns its own identity. Never submit the lab identity.
    if (manifest["permissions"] != ["nativeMessaging"] or
            manifest["externally_connectable"] != {"matches": ["https://guardianangel.net.cn/*"]}):
        raise ValueError("Review extension permissions")
    ico = (client / "src/ClassEcho.ico").read_bytes()
    manifest["icons"] = {}
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as z:
        for i in range(struct.unpack_from("<H", ico, 4)[0]):
            size, length, offset = struct.unpack_from("<B7xII", ico, 6 + 16*i)
            if size not in (16, 32, 48, 128):
                continue
            png = ico[offset:offset+length]
            if not png.startswith(b"\x89PNG"):
                raise ValueError("Expected PNG icon")
            name = "icon%d.png" % size
            manifest["icons"][str(size)] = name
            z.writestr(name, png)
        if "128" not in manifest["icons"]:
            raise ValueError("Missing store icon")
        for source in ("validation.js", "worker.js"):
            z.write(ext / source, source)
        z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))


def validate(args):
    if not re.fullmatch(r"(?:0|[1-9]\d{0,2})\.(?:0|[1-9]\d{0,2})\.(?:0|[1-9]\d{0,4})", args.version, re.ASCII):
        raise ValueError("Use major.minor.patch")
    if args.version == "0.0.0" or any(n > limit for n, limit in zip(map(int, args.version.split(".")), [255, 255, 65535])):
        raise ValueError("MSI version exceeds allowed range")
    ids = {b: getattr(args, b) for b in BROWSERS if getattr(args, b) is not None}
    if any(not re.fullmatch("[a-p]{32}", v) for v in ids.values()):
        raise ValueError("Invalid store ID")
    if args.publisher is None:
        if ids or args.feed or args.timestamp:
            raise ValueError("Uncertified builds must stay offline and standalone")
    elif not re.fullmatch("[A-F0-9]{40}", args.publisher):
        raise ValueError("Specify the code signing certificate thumbprint")
    for url in (args.feed, args.timestamp):
        if url is not None and not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?(?:/[\w-]+)*/?", url, re.ASCII):
            raise ValueError("Use an HTTPS origin with simple, fixed path components")
    if args.publisher and not args.timestamp:
        raise ValueError("Specify a trusted RFC3161 timestamp service")
    return ids


def sign(args, path, cms=False):
    cmd = ["pwsh", "-NoProfile", "-NonInteractive", "-File", str(HERE / "sign.ps1"),
           "-Path", str(path), "-Thumbprint", args.publisher, "-Timestamp", args.timestamp]
    if cms:
        cmd.append("-Catalog")
    subprocess.run(cmd, check=True)


def package(args, box):
    ids = validate(args)
    scope, version = args.scope, args.version
    base = "ClassEcho-" + scope + "-" + version
    signed = bool(args.publisher)
    out = box / "release"
    out.mkdir()
    stage = box / "app"
    if digest(args.base) != args.base_sha256:
        raise ValueError("Unapproved runtime archive")
    with zipfile.ZipFile(args.base) as z:
        for name in z.namelist():
            if not (stage / name).resolve().is_relative_to(stage) or ":" in name:
                raise ValueError(name)
        z.extractall(stage)
    (stage / "Register-Companion.ps1").unlink()
    (stage / "预览版说明.txt").unlink(missing_ok=True)
    for old, new in [("使用说明.md", "Manual.md"), ("在线转录平台对照.md", "Providers.md"),
                     ("新手指引.md", "Guide.md")]:
        (stage / old).rename(stage / new)
    if any(p.suffix.lower() in {".ps1", ".cmd", ".bat"} for p in stage.rglob("*")):
        raise ValueError("Review runtime archive scripts")
    update_hash = ""
    if args.feed:
        script = (HERE / "update.ps1").read_text(encoding="utf8")
        for field, val in {"FEED": args.feed.rstrip("/"), "SCOPE": scope, "PIN": args.publisher,
                           "UPGRADE": upgrade(scope)}.items():
            script = script.replace("@" + field + "@", val)
        update = out / ("Deploy-" + scope + ".ps1")
        update.write_text(script, encoding="utf-8-sig")
        sign(args, update)
        if scope == "personal":
            shutil.copyfile(update, stage / "ClassEchoUpdate.ps1")
            update_hash = digest(update)
    origins = sorted({"chrome-extension://" + key + "/" for key in ids.values()})
    profile = box / "Distribution.cs"
    profile.write_text('using System.Reflection;\n[assembly: AssemblyVersion("' + version + '.0")]\n'
                       'namespace ClassEcho { internal static class Distribution {\n'
                       'internal static readonly string[] Origins = new string[] {'
                       + ", ".join(map(json.dumps, origins)) + '};\n'
                       'internal static readonly string UpdateHash="' + update_hash + '";\n} }\n',
                       encoding="ascii")
    manifest = (args.client / "src/app.manifest").read_text(encoding="utf8")
    manifest, count = re.subn(r'<assemblyIdentity version="[^"]+"', '<assemblyIdentity version="' + version + '.0"', manifest)
    if count != 1:
        raise ValueError("Unexpected desktop manifest")
    (box / "packaged.manifest").write_text(manifest, encoding="utf8")
    cmd = ["pwsh", "-NoProfile", "-File", str(args.client.resolve() / "build.ps1"),
           "-UIOnly", "-OutDir", str(stage), "-DistributionProfile", str(profile)]
    if scope == "campus":
        cmd.append("-Campus")
    subprocess.run(cmd, check=True)
    (stage / "Register-Companion.ps1").unlink()
    if signed:
        for name in ("ClassEcho.exe", "ClassEchoHost.exe"):
            sign(args, stage / name)
    if ids:
        save(stage / (HOST + ".json"), dict(name=HOST, description="ClassEcho", path="ClassEchoHost.exe",
                                            type="stdio", allowed_origins=origins))
        save(out / "browser-policy.json", {key: value + ";" + POLICIES[key] for key, value in ids.items()})
        (out / "server.env.example").write_text("".join(
            "CLASSECHO_" + k.upper() + "_EXTENSION_ID=" + v + "\n" for k, v in ids.items()), encoding="ascii")
    filename = base + ("" if signed else "-UNSIGNED") + ".msi"
    msi = out / filename
    contents = build(stage, msi, scope, version, ids, args.publisher)
    if signed:
        sign(args, msi)
    save(out / "contents.json", contents)
    catalog = dict(scope=scope, version=version, sha256=digest(msi), size=msi.stat().st_size,
                   file=filename, upgrade=upgrade(scope), publisher=args.publisher, browsers=ids)
    save(out / "release.json", catalog)
    if args.feed:
        sign(args, out / "release.json", cms=True)
    store_zip(args.client, out / "ClassEcho-store.zip")
    from verify import verify
    verify(out, box / "verify")
    (out / "SHA256SUMS").write_text("".join(digest(p) + "  " + p.name + "\n" for p in sorted(out.iterdir())),
                                   encoding="ascii")
    shutil.copytree(out, args.out)
    print(json.dumps(catalog))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--client", type=Path, required=True)
    p.add_argument("--base", type=Path, required=True)
    p.add_argument("--base-sha256", type=str.upper, default=BASE)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--version", required=True)
    p.add_argument("--scope", choices=["campus", "personal"], required=True)
    p.add_argument("--publisher", type=str.upper)
    for name in ("edge", "chrome", "feed", "timestamp"):
        p.add_argument("--" + name)
    opts = p.parse_args()
    if opts.out.exists():
        p.error("Choose a new output directory")
    with tempfile.TemporaryDirectory(prefix="ce-build-", dir=Path(os.environ["LOCALAPPDATA"]) / "Temp") as tmp:
        package(opts, Path(tmp))
