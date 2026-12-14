"""Keep all disposable lab data and evidence in the repository's own workspace."""

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
from tools.temp_path_safety import resolve_temp_child


def lab_path(candidate, kind):
    base = REPO / ".codex-temp" / kind
    return resolve_temp_child(candidate, repo_root=REPO, temp_root=base, default=base)


def scratch_root():
    scratch = lab_path(".codex-temp/scratch/classecho", "scratch")
    scratch.mkdir(exist_ok=True, parents=True)
    return scratch


def report_path(candidate):
    return lab_path(candidate, "evidence")
