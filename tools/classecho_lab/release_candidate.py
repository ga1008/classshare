"""Verify the local candidate and assemble a per-user Windows setup kit. No publishing."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import zipfile

from _paths import REPO, report_path

EXTENSION = "ccioefcgkmdfnmjnnldgfkbichmmpacd"
NAME = "ClassEcho-M6-win-x64"


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def assemble(ce, folder):
    info = json.loads((folder/(NAME+".lossless.json")).read_bytes())
    desktop = folder/(NAME+".zip")
    compact = folder/(NAME+".7z")
    mv3 = folder/"ClassEcho-MV3-v1.3.zip"
    if sha(desktop) != info["original_sha256"] or sha(compact) != info["sha256"]:
        raise ValueError("Archive changed after lossless verification")
    with zipfile.ZipFile(desktop) as z:
        if len(z.namelist()) != len(info["files"]):
            raise ValueError("Unexpected ZIP members")
        for item in z.namelist():
            if hashlib.sha256(z.read(item)).hexdigest() != info["files"][item]:
                raise ValueError("File mismatch")
        if z.read("Register-Companion.ps1") != (ce/"bridge/Register-Companion.ps1").read_bytes():
            raise ValueError("Unexpected registry policy")
    with zipfile.ZipFile(mv3) as z:
        manifest = json.loads(z.read("manifest.json"))
        key = base64.b64decode(manifest["key"], validate=True)
        identity = hashlib.sha256(key).hexdigest()[:32].translate(
            str.maketrans("0123456789abcdef","abcdefghijklmnop"))
        if (identity != EXTENSION or manifest["permissions"] != ["nativeMessaging"]
                or manifest["manifest_version"] != 3 or manifest.get("host_permissions")
                or manifest["externally_connectable"]["matches"] != ["https://guardianangel.net.cn/*"]):
            raise ValueError("Unexpected extension identity or policy")
        expected = {p.name:p.read_bytes() for p in (REPO/"extensions/classecho").iterdir() if p.is_file()}
        if len(z.namelist())!=len(expected) or any(z.read(n)!=expected[n] for n in z.namelist()):
            raise ValueError("Unexpected extension content")
    # Separate from the runtime archive so that the bootstrap can pin the entire ZIP.
    manager = folder/"Manage-ClassEcho.ps1"
    shutil.copyfile(ce/"bridge"/manager.name,manager)
    shutil.copyfile(ce/"install_compact.py",folder/"install_compact.py")
    install = folder/"Install-ClassEcho.ps1"
    install.write_text(
        "param([switch]$Compact,[string]$Parent=(Join-Path $env:LOCALAPPDATA 'Programs\\LanShare'))\n"
        "$ErrorActionPreference='Stop'\n"
        "$manager=Join-Path $PSScriptRoot 'Manage-ClassEcho.ps1'\n"
        "$alg=[Security.Cryptography.SHA256]::Create()\n"
        "try {$hash=[BitConverter]::ToString($alg.ComputeHash([IO.File]::ReadAllBytes($manager))).Replace('-','')}\n"
        "finally {$alg.Dispose()}\n"
        f"if ($hash -ne '{sha(manager)}') {{throw 'Installer changed'}}\n"
        f"& $manager -Action Install -Package (Join-Path $PSScriptRoot '{desktop.name}') "
        f"-Sha256 '{sha(desktop)}' -Parent $Parent -Compact:$Compact\n",encoding="ascii")
    readme = folder/"安装说明.txt"
    readme.write_text(f"""课声 M6 · Windows x64 预览
请先核对发布方提供的安装包摘要，再将整个安装包解压到本机。学校策略禁用脚本时请使用便携版或联系管理员。

在解压目录打开 64 位 Windows PowerShell，逐条执行。可在第一行末尾加 -Compact 使用 NTFS 压缩。
.\\Install-ClassEcho.ps1
.\\Manage-ClassEcho.ps1 -Action Verify
.\\Manage-ClassEcho.ps1 -Action Launch

也可在校验通过后直接打开输出目录的 ClassEcho.exe。程序装在当前用户的本机应用目录，数据和密钥请按学校要求另行保管。课堂结束后退出客户端与网页。切换版本前请先保存录音、结束传输、完成同步，关闭客户端和宿主。安装升级时沿用默认目录，旧版会保留供回退。多次升级会额外占用磁盘。

回到上一版
.\\Manage-ClassEcho.ps1 -Action Rollback
卸载全部受管版本
.\\Manage-ClassEcho.ps1 -Action Uninstall

检测到修改或额外文件时，先保留现场和个人资料。中断留下 staging 目录时请由管理员核对，安装器不会自行删除未知文件。回滚只切换受管程序，不能撤销服务器操作。

当前预览包未正式签名，不能注册网页宿主。免扩展路径可用。正式试点前需核验学校发行者、宿主注册、扩展来源和版本。不要修改签名检查，不要把机房账号、个人原声、实录密钥放进程序目录。
便携 ZIP SHA256  {sha(desktop)}
""",encoding="utf-8-sig")
    kit = folder/"ClassEcho-M6-Setup.zip"
    with zipfile.ZipFile(kit,"w",zipfile.ZIP_STORED) as z:
        for f in [install,manager,readme,desktop]:
            z.write(f,f.name)
    with zipfile.ZipFile(kit) as z:
        if z.testzip() is not None:
            raise ValueError("Invalid setup kit")
    signatures = {}
    for exe in ("ClassEcho.exe","ClassEchoHost.exe"):
        path=folder/NAME/exe
        if sha(path)!=info["files"][exe]:
            raise ValueError("Unexpected executable")
        signatures[exe]=subprocess.check_output([
            "pwsh","-NoProfile","-NonInteractive","-Command",
            "$f=Get-AuthenticodeSignature -LiteralPath '"+str(path).replace("'","''")+"'; "
            "@{status=[string]$f.Status;thumbprint=$f.SignerCertificate.Thumbprint}|ConvertTo-Json -Compress"
        ],text=True).strip()
        signatures[exe]=json.loads(signatures[exe])
    release = folder/"release.json"
    release.write_text(json.dumps(dict(channel="local-preview", registration=False, signed_status=signatures,
        extension=identity, extension_version=manifest["version"], scripts=[manager.name,install.name],
        archive_sha256=sha(desktop), files=len(info["files"]), source_base_sha256="e674218127318b8a92123e7e8ae75138d6782a1f67336b462af67d363823ccb3"),indent=2))
    files = [kit, install, manager, readme, release, desktop, compact, mv3,
             folder/(NAME+".lossless.json"),folder/"install_compact.py"]
    (folder/"SHA256SUMS.txt").write_text("".join(f"{sha(p)}  {p.name}\n" for p in files),encoding="utf8")
    print(sha(kit),signatures)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("ce",type=Path)
    p.add_argument("out",type=Path)
    a = p.parse_args()
    assemble(a.ce.resolve(strict=True),report_path(a.out))
