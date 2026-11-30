"""scripts/audit/absence_probe.sh: IMPLEMENTED / STALE / NOT_IMPLEMENTED.

Shells out to the real script, inside a throwaway git repository in tmp_path
(never the Wren checkout). The test that matters most is the
self-created-evidence check: a term found only in an untracked file must not
count as evidence, so the verdict falls back to NOT_IMPLEMENTED.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid

import pytest

from conftest import REPO_ROOT

PROBE = REPO_ROOT / "scripts" / "audit" / "absence_probe.sh"

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not on PATH")


def _git(cwd, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    subprocess.run(["git", *args], cwd=cwd, env=env, check=True,
                   capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path):
    """A project-shaped git repo with one commit, so `git log` has history."""
    root = tmp_path / "my project"
    (root / "papers" / "example-paper" / "code").mkdir(parents=True)
    (root / "papers" / "example-paper" / "code" / "model.py").write_text(
        "def fit():\n    return 'ordinary least squares'\n", encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    return root


def _run(cwd, terms, corpus=None, run_start=None):
    cmd = ["bash", str(PROBE), "--claim-id", "TEST"]
    for t in terms:
        cmd += ["--term", t]
    for c in (corpus or []):
        cmd += ["--corpus", c]
    if run_start:
        cmd += ["--run-start", run_start]
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, env=env,
                          timeout=60)


def test_requires_five_terms(repo):
    r = _run(repo, ["a", "b", "c"])
    assert r.returncode == 2
    assert "requires >= 5" in r.stderr


def test_not_implemented_for_absent_terms(repo):
    # Random markers are genuinely absent from the corpus and from history.
    m = f"zqx_{uuid.uuid4().hex}"
    r = _run(repo, [f"{m}_one", f"{m}_two", f"{m}_three", f"{m}_four", f"{m}_five"],
             corpus=["papers/example-paper/code"])
    assert r.returncode == 0, r.stderr
    d = json.loads(r.stdout)
    assert d["verdict"] == "NOT_IMPLEMENTED", d["searched"]
    assert d["n_terms"] == 5


def test_self_created_evidence_is_rejected(repo):
    """A unique term present only in an UNTRACKED file must not count as
    evidence -> verdict falls back to NOT_IMPLEMENTED and the file is listed
    in rejected_evidence."""
    marker = f"zzmarker_{uuid.uuid4().hex[:10]}"
    scratch = repo / "scratch"
    scratch.mkdir()
    (scratch / f"junk_{marker}.py").write_text(
        f"# {marker} appears here\nX = '{marker}'\n", encoding="utf-8")
    r = _run(repo, [marker, marker + "_a", marker + "_b", marker + "_c", marker + "_d"],
             corpus=["scratch"])
    d = json.loads(r.stdout)
    # the term IS found in the file (current hit) ...
    assert d["n_current_hits"] >= 1
    # ... but the file is untracked, so it is rejected as evidence ...
    assert any(marker in rj["file"] for rj in d["rejected_evidence"]), d
    # ... and with no surviving evidence and no history, verdict is absence.
    assert d["verdict"] == "NOT_IMPLEMENTED"


def test_default_corpus_finds_committed_paper_code(repo):
    """With no --corpus, papers/*/code is searched; a committed hit is
    IMPLEMENTED evidence."""
    r = _run(repo, ["ordinary least squares", "ols_x1", "ols_x2", "ols_x3", "ols_x4"])
    assert r.returncode == 0, r.stderr
    d = json.loads(r.stdout)
    assert d["verdict"] == "IMPLEMENTED", d
    assert d["evidence"] == ["papers/example-paper/code/model.py"]


def test_empty_default_corpus_still_returns_a_verdict(tmp_path):
    """No --corpus and no default directories: the probe must still emit a
    verdict (and warn), not die on an empty array under `set -u` (bash 3.2)."""
    root = tmp_path / "empty project"
    root.mkdir()
    (root / "README.txt").write_text("nothing here\n", encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    m = f"zqy_{uuid.uuid4().hex}"
    r = _run(root, [f"{m}_{i}" for i in range(5)])
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["verdict"] == "NOT_IMPLEMENTED"
    assert "no corpus directory found" in r.stderr
