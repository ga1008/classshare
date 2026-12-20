"""Sustained loopback JPEG fan-out with synthetic lease renewals and concurrent file transfers."""
import argparse
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import json
import time
import psutil
from _paths import report_path, scratch_root


def run(args, root, output):
    here = Path(__file__).parent.resolve()
    ce = args.ce.resolve(strict=True)
    os.environ.update(TEMP=str(root), TMP=str(root), CLASSECHO_HOME=str(root))
    helper = runpy.run_path(str(ce / 'tests/run_smoke.py'))
    binary = root / "soak.exe"
    helper["compile_cs"](binary, [*sorted((ce/'src').glob('*.cs')), here/'ClassroomProbe.cs', here/'LanProbe.cs'],
                         "/define:PHASE_D;SOAK", "/main:ClassEcho.SoakProbe", "/resource:src/Theme.xaml,Theme.xaml")
    procs = []
    rows = []
    failures = []
    try:
        for n in (2, 12, 40):
            box = root / str(n)
            box.mkdir()
            env = dict(os.environ, CLASSECHO_HOME=str(box), TEMP=str(box), TMP=str(box))
            p = subprocess.Popen([binary,str(n),str(args.seconds)], cwd=box, env=env,
                                 creationflags=subprocess.CREATE_NO_WINDOW)
            procs.append((n,p,box))
        started = time.monotonic()
        while any(p.poll() is None for _,p,_ in procs):
            if time.monotonic()-started>args.seconds+60:
                raise TimeoutError()
            for n,p,_ in procs:
                if p.poll() is not None:
                    continue
                try:
                    proc = psutil.Process(p.pid)
                    rows.append([n,round(time.monotonic()-started,2),proc.memory_info().private,
                                 round(sum(proc.cpu_times()[:2]),3),proc.num_handles()])
                except psutil.NoSuchProcess:
                    pass
            time.sleep(1)
    finally:
        for n,p,box in procs:
            if p.poll() is None:
                p.terminate()
            if p.wait():
                failures.append(n)
            if (box/'capacity.txt').is_file():
                (output/f'{n}.txt').write_bytes((box/'capacity.txt').read_bytes())
        (output/'samples.json').write_text(json.dumps({'seconds':args.seconds, 'failed':failures,
            'cpu_limit':len(psutil.Process().cpu_affinity()),'columns':['viewers','seconds','private','cpu','handles'],'rows':rows}))
    assert not failures, failures


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument("ce",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--seconds",type=int,default=600)
    args = parser.parse_args()
    assert 10 <= args.seconds <= 14400
    out = report_path(args.output)
    out.mkdir(parents=True,exist_ok=False)
    psutil.Process().cpu_affinity(psutil.Process().cpu_affinity()[-2:])
    with tempfile.TemporaryDirectory(dir=scratch_root(),prefix="soak-") as td:
        run(args,Path(td).resolve(),out)
