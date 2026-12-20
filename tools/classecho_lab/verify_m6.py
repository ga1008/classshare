"""Cross-check an M6 evidence folder. No account data, paths, receipts or raw frames in the summary."""
import argparse
import hashlib
import json
import math
import re
from pathlib import Path

from _paths import report_path


def verify(root):
    def read(name):
        return json.loads((root / (name+".json")).read_bytes())

    suites = {}
    for name in ("classroom","agent","ai","behavior","attendance","interaction","evidence",
                 "software","poll","submission","teaching","deploygate","deploytests"):
        result = read(name)
        assert result["status"]=="passed" and not result["business_data_used"] and result["worker_exit_confirmed"]
        assert not result["failures"] and not result["errors"]
        suites[name] = [result["tests"],len(result["skipped"])]
    pg = read("nativeFinal/races")
    assert all(x["tests"] and not (x["failed"] or x["errors"] or x["skipped"]) for x in pg.values())
    native = sum(x["tests"] for x in pg.values())
    skipped = sum(s[1] for s in suites.values())
    assert native==67 and skipped-native==2
    schema = read("nativeFinal/schema")
    assert schema["sqlite"] and schema["aborted"] and schema["restored"]
    assert hashlib.sha256((root/"nativeFinal/synthetic.dump").read_bytes()).hexdigest()==schema["sha256"]
    totals = sum(s[0] for s in suites.values())
    classes = {}
    for trial in ("room","grant1","grant2","grant3","small1","small2","small3"):
        result=read(trial)
        act=result["actions"]
        count=act["success"]
        assert result["removed"] and result["logical_students"]==count
        assert act["counts"]["ce_commands"]==count and act["counts"]["ce_handoffs"]==2*count
        classes[trial]=dict(pool=result["pool"], completed=count, join=act["ms"]["end_to_end"]["p95"],
                           grant=act["grants_excluding_password_verification_ms"]["end_to_end"]["p95"])
    steady=read("steady")
    assert steady["end_events"]==1 and not steady["join_against_end"]["left_active"]
    assert all(x["success"]==200 and not any(x["backlog"]) for x in steady["reconnect"]["rounds"])
    assert steady["reconnect"]["wire"]["private"]==200
    assert steady["delta"]["response_bytes"] < steady["legacy"]["response_bytes"]
    sizes = read("model")
    assert sizes["model_only"] and len(sizes["scenarios"])==8
    sizes.pop("scenarios")
    assert read("verified/counts")["active_grants"]==0
    assert sum(bool(x.get("lost_ack")) for x in read("verified/http"))==3
    assert 0<=read("verified/browser")["feedback"]<=100
    assert len(read("crashFinal/browser")["recovery"])==20
    assert (root/"missing/missing-host.png").exists()
    assert read("verified/registration")==dict(idempotent=True,other_path_rejected=True)
    assert read("ux2/visit")["replay"]==409 and read("ux2/agent")["writes"]==0
    assert len(read("ux2/page"))==8 and len(list((root/"ux2").glob("*-contrast-*.png")))==6
    wire=read("wire/browser")
    idle=read("idle/browser")["idle"]
    assert idle["seconds"]>=900 and not idle["hits"]
    assert len(wire["warm"])==500 and len(wire["cold"])==20
    assert wire["p95"]<=100 and wire["coldP95"]<=2000
    links={}
    for count in (2,12,40):
        s=(root/"soak"/f"{count}.txt").read_text()
        assert "seconds=600" in s and "verified transfers = 12" in s
        def numbers(key):
            values = sorted(map(int,re.search(key+r"=([0-9,]+)",s)[1].split(",")))
            assert len(values)==count and min(values)>0
            return values
        first=numbers("first_ms")
        links[count]=dict(first_p95=first[math.ceil(.95*count)-1],first_max=max(first),gap_max=max(numbers("max_gap_ms")))
    assert not read("soak/samples")["failed"]
    assert read("resources")["receipts"]==dict(lan=40,cache=40)
    assert read("weak")["receipts"]==dict(lan=5,cache=5) and read("weak")["ranges"][1].startswith("bytes=1048576-")
    assert "PASS:" in (root/"speech/evidence.txt").read_text(encoding="utf8")
    assert "First upload delay" in (root/"activityFinal.log").read_text(encoding="utf8")
    assert "First upload delay" in (root/"compact.log").read_text(encoding="utf8")
    assert "uninstall OK" in (root/"setup.log").read_text(encoding="utf8")
    release = root/"ClassEcho-M6"
    files={}
    for line in (release/"SHA256SUMS.txt").read_text(encoding="utf8").splitlines():
        digest, name = line.split("  ",1)
        assert Path(name).name==name
        with (release/name).open("rb") as src:
            assert digest == hashlib.file_digest(src,"sha256").hexdigest()
        files[name]=digest
    assert read("installer")["zip"]==files["ClassEcho-M6-win-x64.zip"]
    assert read("compact")["archive_sha256"]==files["ClassEcho-M6-win-x64.7z"]
    return dict(synthetic=True, production_accepted=False, suites_tests_skipped=suites,
                tests=totals, passed=totals-skipped+native, platform_skips=skipped-native,
                pg_retested=native, grants_p95_ms=classes, measured_lan_ms=links,
                bridge_ms=dict(cold_p95=wire["coldP95"],hot_p95=wire["p95"]),
                network=sizes, release_sha256=files, revision=read("ux2/manifest")["revision"])


if __name__=="__main__":
    if not __debug__:
        raise RuntimeError("Run with assertions enabled")
    p=argparse.ArgumentParser()
    p.add_argument("directory",type=Path)
    root=report_path(p.parse_args().directory)
    summary=verify(root)
    (root/"summary.json").write_text(json.dumps(summary,indent=2,ensure_ascii=False)+"\n",encoding="utf8")
    print(summary["passed"],"passed,",summary["platform_skips"],"platform skips, local evidence only")
