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


# --------------------------------------------------------------------------- #
# Fix round 1: hit parsing, argument errors, timezone-aware run start
# --------------------------------------------------------------------------- #

def _commit_file(repo, rel, content, date=None):
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    env_date = ["-c", "core.quotepath=off"]
    cmd_env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    cmd_env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    if date:
        cmd_env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    subprocess.run(["git", *env_date, "commit", "-q", "-m", f"add {rel}"], cwd=repo,
                   env=cmd_env, check=True, capture_output=True, text=True)
    return path


def _terms(first, tag):
    return [first] + [f"{tag}_{uuid.uuid4().hex[:8]}_{i}" for i in range(4)]


def test_tab_indented_hit_is_implemented(repo):
    """A matched line indented with a tab must count as a current hit (the
    source dropped it and returned STALE)."""
    term = f"tabbed_{uuid.uuid4().hex[:8]}"
    _commit_file(repo, "papers/example-paper/code/tabbed.py",
                 f"def f():\n\treturn '{term}'\n")
    r = _run(repo, _terms(term, "tab"), corpus=["papers/example-paper/code"])
    assert r.returncode == 0, r.stderr
    d = json.loads(r.stdout)
    assert d["verdict"] == "IMPLEMENTED", d
    assert d["current_hits"] == [{"term": term,
                                  "file": "papers/example-paper/code/tabbed.py",
                                  "line": 2, "text": f"\treturn '{term}'"}]


def test_hit_text_with_several_tabs_is_kept_whole(repo):
    term = f"multitab_{uuid.uuid4().hex[:8]}"
    line = f"x\t=\t'{term}'\t# a:b\tc"
    _commit_file(repo, "papers/example-paper/code/multi.py", line + "\n")
    r = _run(repo, _terms(term, "mt"), corpus=["papers/example-paper/code"])
    d = json.loads(r.stdout)
    assert d["verdict"] == "IMPLEMENTED", d
    assert d["current_hits"][0]["text"] == line
    assert d["searched"][0]["current_count"] == 1


def test_colon_in_file_name(repo):
    term = f"colon_{uuid.uuid4().hex[:8]}"
    _commit_file(repo, "papers/example-paper/code/run:2:final.py", f"X = '{term}'\n")
    r = _run(repo, _terms(term, "col"), corpus=["papers/example-paper/code"])
    assert r.returncode == 0, r.stderr
    d = json.loads(r.stdout)
    assert d["verdict"] == "IMPLEMENTED", d
    assert d["evidence"] == ["papers/example-paper/code/run:2:final.py"]
    assert d["current_hits"][0]["line"] == 1


def test_tab_in_search_term(repo):
    term = f"a\tb_{uuid.uuid4().hex[:8]}"
    _commit_file(repo, "papers/example-paper/code/tabterm.py", f"X = '{term}'\n")
    r = _run(repo, _terms(term, "tt"), corpus=["papers/example-paper/code"])
    assert r.returncode == 0, r.stderr
    d = json.loads(r.stdout)
    assert d["verdict"] == "IMPLEMENTED", d
    assert d["searched"][0]["term"] == term
    assert d["searched"][0]["current_count"] == 1


def test_empty_term_is_a_usage_error(repo):
    r = _run(repo, ["", "b", "c", "d", "e"])
    assert r.returncode == 2
    assert "--term must not be empty" in r.stderr


@pytest.mark.parametrize("flag", ["--term", "--corpus", "--claim-id", "--run-start"])
def test_flag_without_value_is_a_usage_error(repo, flag):
    cmd = ["bash", str(PROBE)] + sum((["--term", f"t{i}"] for i in range(5)), []) + [flag]
    r = subprocess.run(cmd, cwd=repo, capture_output=True, text=True, timeout=30)
    assert r.returncode == 2, (r.returncode, r.stderr)
    assert f"{flag} needs a value" in r.stderr


@pytest.mark.parametrize("bad", ["yesterday", "2026-01-01T00:00:00"])
def test_bad_run_start_is_a_usage_error(repo, bad):
    r = _run(repo, _terms("x", "rs"), run_start=bad)
    assert r.returncode == 2
    assert "--run-start" in r.stderr
    assert r.stdout == ""


@pytest.mark.parametrize("run_start,verdict", [
    # The file is first committed at 2026-01-01T10:00:00+13:00, which is
    # 2025-12-31T21:00:00Z. As strings, "2026-01-01..." sorts after both run
    # starts, so the source rejected it either way.
    ("2025-12-31T22:00:00Z", "IMPLEMENTED"),   # committed before the run
    ("2025-12-31T20:00:00Z", "STALE"),         # committed after: rejected
])
def test_run_start_is_compared_as_an_instant(repo, run_start, verdict):
    term = f"tz_{uuid.uuid4().hex[:8]}"
    _commit_file(repo, "papers/example-paper/code/tz.py", f"X = '{term}'\n",
                 date="2026-01-01T10:00:00+13:00")
    r = _run(repo, _terms(term, "tz"), corpus=["papers/example-paper/code"],
             run_start=run_start)
    assert r.returncode == 0, r.stderr
    d = json.loads(r.stdout)
    assert d["verdict"] == verdict, d
