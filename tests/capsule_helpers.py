"""Shared fixtures for the capsule tests: a tiny git project and runners for the scripts."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from conftest import REPO_ROOT

CAPSULE_DIR = REPO_ROOT / "scripts" / "capsule"
FREEZE = CAPSULE_DIR / "freeze_manifest.py"
CAPSULE = CAPSULE_DIR / "code_capsule.py"
VERIFY = CAPSULE_DIR / "capsule_verify.py"

GIT_ENV = {
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com",
}


def env(extra=None):
    e = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    e.update(GIT_ENV)
    e.update(extra or {})
    return e


def git(root, *args):
    p = subprocess.run(["git", *args], cwd=str(root), env=env(), capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    return p.stdout


def run(script, root, *args, extra_env=None):
    p = subprocess.run([sys.executable, str(script), "--root", str(root), *args], cwd=str(root),
                       env=env(extra_env), capture_output=True, text=True)
    assert "Traceback" not in p.stderr + p.stdout, p.stderr + p.stdout
    return p


def write(root, rel, text, mode="w"):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        p.write_bytes(text)
    else:
        p.write_text(text, encoding="utf-8")
    return p


HELPERS_PY = "def load(path):\n    return [int(x) for x in path.read_text().split()[1:]]\n"
BUILD_PY = (
    "from pathlib import Path\n"
    "import helpers\n"
    "rows = helpers.load(Path('data/survey.csv'))\n"
    "Path('outputs').mkdir(exist_ok=True)\n"
    "Path('outputs/results.csv').write_text('total\\n%d\\n' % sum(rows))\n"
)
RESULTS = "total\n6\n"


def make_project(tmp_path, paper="my-paper"):
    """A git repo with one paper, one script, one module, one input and an uncommitted freeze."""
    root = tmp_path / "proj"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    write(root, "scripts/analysis/01_build.py", BUILD_PY)
    write(root, "scripts/analysis/helpers.py", HELPERS_PY)
    write(root, "data/survey.csv", "value\n1\n2\n3\n")
    write(root, f"papers/{paper}/gold_standard/results.csv", RESULTS)
    write(root, f"papers/{paper}/gold_standard/FREEZE_NOTES.md", "# Notes\n")
    write(root, "outputs/results.csv", RESULTS)
    return root


def good_spec(paper="my-paper"):
    return {
        "schema": 1,
        "outputs": [{"file": "results.csv", "source_script": "scripts/analysis/01_build.py",
                     "produced_at": "outputs/results.csv", "description": "totals", "note": ""}],
        "scripts": [{"path": "scripts/analysis/01_build.py", "args": [], "cwd": ".", "description": "build"}],
        "inputs": [{"path": "data/survey.csv", "access": "included", "how_to_obtain": "", "description": "survey"}],
        "environment": {"packages": [], "python_path": [], "system": ["bash"]},
    }


def save_spec(root, spec, name="spec.json"):
    p = Path(root) / name
    p.write_text(json.dumps(spec), encoding="utf-8")
    return name


def freeze(root, paper="my-paper", version=1, spec=None, tag=True):
    """Build the manifest at freeze, commit everything and tag. Returns the tag."""
    name = save_spec(root, spec or good_spec(paper), "spec_tmp.json")
    p = run(FREEZE, root, "build", paper, "--version", str(version), "--spec", name)
    assert p.returncode == 0, p.stderr + p.stdout
    (Path(root) / name).unlink()
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", f"freeze {version}")
    t = f"{paper}-gold-v{version}"
    if tag:
        git(root, "tag", t)
    return t
