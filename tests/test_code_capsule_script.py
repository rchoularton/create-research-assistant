"""scripts/capsule/code_capsule.py and capsule_verify.py. Offline; real git and bash."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import capsule_helpers as H

sys.path.insert(0, str(H.CAPSULE_DIR))
import code_capsule as CC  # noqa: E402

GOLD = "papers/my-paper/gold_standard"
TAG = "my-paper-gold-v1"


@pytest.fixture
def frozen(tmp_path):
    root = H.make_project(tmp_path)
    H.freeze(root)
    return root


def capsule(root, *args):
    return H.run(H.CAPSULE, root, *args)


def bin_env(tmp_path):
    b = tmp_path / "bin"
    b.mkdir(exist_ok=True)
    if not (b / "python3").exists():
        (b / "python3").symlink_to(sys.executable)
    return {"PATH": f"{b}{os.pathsep}{os.environ['PATH']}"}


def run_capsule(cap, tmp_path):
    p = subprocess.run(["bash", str(cap / "code" / "run")], cwd=str(tmp_path), env=H.env(bin_env(tmp_path)),
                       capture_output=True, text=True)
    assert "Traceback" not in p.stderr
    return p


def tree_listing(root):
    return sorted(str(p.relative_to(root)) for p in Path(root).rglob("*") if ".git" not in p.parts)


# ------------------------------------------------------------ exit codes --

def test_unfrozen_paper_exits_2(tmp_path):
    root = H.make_project(tmp_path)
    for cmd in ("audit", "build"):
        p = capsule(root, cmd, "my-paper")
        assert p.returncode == 2 and "not frozen" in p.stderr
    H.git(root, "add", "-A")
    H.git(root, "commit", "-q", "-m", "x")
    H.git(root, "tag", "my-paper-gold-vX")
    H.git(root, "tag", "other-gold-v3")
    assert capsule(root, "audit", "my-paper").returncode == 2
    assert capsule(root, "audit", "my-paper", "--version", "2").returncode == 2
    assert capsule(root, "audit", "../x").returncode == 2
    assert capsule(root, "audit", "my-paper", "--version", "0").returncode == 2


def test_freeze_without_a_manifest_exits_3(tmp_path):
    root = H.make_project(tmp_path)
    H.git(root, "add", "-A")
    H.git(root, "commit", "-q", "-m", "x")
    H.git(root, "tag", TAG)
    for cmd in ("audit", "build"):
        p = capsule(root, cmd, "my-paper")
        assert p.returncode == 3 and "has no manifest" in p.stderr and "never edited" in p.stderr
    assert not (root / "outputs/code_capsule").exists()


def test_highest_version_is_chosen_and_version_flag_selects(tmp_path):
    root = H.make_project(tmp_path)
    H.freeze(root, version=1)
    H.write(root, "scripts/analysis/helpers.py", H.HELPERS_PY + "# v2\n")
    H.freeze(root, version=2)
    H.git(root, "tag", "my-paper-gold-v10")
    assert "my-paper-gold-v10" in capsule(root, "audit", "my-paper").stderr  # v10 has no manifest of its own
    p = capsule(root, "audit", "my-paper", "--version", "2")
    assert p.returncode == 0 and "my-paper-gold-v2" in p.stdout
    assert capsule(root, "audit", "my-paper", "--version", "1").returncode == 0


def test_a_mismatch_between_manifest_and_tag_exits_1_and_builds_nothing(tmp_path):
    root = H.make_project(tmp_path)
    H.save_spec(root, H.good_spec(), "s.json")
    assert H.run(H.FREEZE, root, "build", "my-paper", "--version", "1", "--spec", "s.json").returncode == 0
    H.write(root, f"{GOLD}/results.csv", "total\n99\n")
    H.write(root, "outputs/results.csv", "total\n99\n")
    H.git(root, "add", "-A")
    H.git(root, "commit", "-q", "-m", "x")
    H.git(root, "tag", TAG)
    for cmd in ("audit", "build"):
        p = capsule(root, cmd, "my-paper")
        assert p.returncode == 1 and "sha256 differs" in p.stdout and "nothing is built" in p.stderr
    assert not (root / "outputs/code_capsule").exists()


# ------------------------------------------------------------------ audit --

def test_audit_prints_everything_and_writes_nothing(frozen):
    before = tree_listing(frozen)
    p = capsule(frozen, "audit", "my-paper")
    assert p.returncode == 0, p.stderr
    for want in ("Frozen files (2)", "1. scripts/analysis/01_build.py", "scripts/analysis/helpers.py",
                 "data/survey.csv  12 bytes", "External inputs (0)", "Portability findings (0)", "Gaps (0)",
                 "Total size", "Python-only"):
        assert want in p.stdout, want
    assert tree_listing(frozen) == before


# ------------------------------------------------------------------ build --

def test_build_layout_and_byte_for_byte_copies(frozen):
    H.write(frozen, "scripts/analysis/helpers.py", "# working tree edit, not in the tag\n")
    p = capsule(frozen, "build", "my-paper")
    assert p.returncode == 0, p.stderr
    cap = frozen / "outputs/code_capsule" / TAG
    for rel in ("REPRODUCING.md", "capsule.json", "MANIFEST.json", "MANIFEST.md", "code/run", "code/verify.py",
                "code/project/scripts/analysis/01_build.py", "code/project/scripts/analysis/helpers.py",
                "code/project/data/survey.csv", "data/README.md", "environment/requirements.txt",
                "environment/README.md", "expected/results.csv", "expected/FREEZE_NOTES.md"):
        assert (cap / rel).is_file(), rel
    assert (cap / "results").is_dir() and not any((cap / "results").iterdir())
    assert (cap / "code/project/scripts/analysis/helpers.py").read_text() == H.HELPERS_PY  # from the tag
    assert (cap / "code/project/scripts/analysis/01_build.py").read_text() == H.BUILD_PY
    assert (cap / "code/verify.py").read_bytes() == H.VERIFY.read_bytes()
    assert (cap / "MANIFEST.json").read_bytes() == (frozen / GOLD / "MANIFEST.json").read_bytes()
    assert os.access(cap / "code/run", os.X_OK)
    info = json.loads((cap / "capsule.json").read_text())
    assert info["assembled_not_run"] is True and info["tag"] == TAG
    for f in info["files"]:
        assert hashlib.sha256((cap / f["path"]).read_bytes()).hexdigest() == f["sha256"]
    assert "assembled, not run" in (cap / "REPRODUCING.md").read_text()
    assert "not claimed to be Code Ocean compatible" in (cap / "REPRODUCING.md").read_text()
    assert not (cap / "Dockerfile").exists() and not (cap / "metadata.yml").exists()
    assert "assembled, not run" in p.stdout


def test_build_never_overwrites_it_suffixes(frozen):
    for expect in (TAG, TAG + "-2", TAG + "-3"):
        assert capsule(frozen, "build", "my-paper").returncode == 0
        assert (frozen / "outputs/code_capsule" / expect / "capsule.json").is_file()
    first = (frozen / "outputs/code_capsule" / TAG / "capsule.json").read_bytes()
    assert first == (frozen / "outputs/code_capsule" / TAG / "capsule.json").read_bytes()
    # an existing empty folder is reused
    (frozen / "outputs/code_capsule" / (TAG + "-4")).mkdir()
    assert capsule(frozen, "build", "my-paper").returncode == 0
    assert (frozen / "outputs/code_capsule" / (TAG + "-4") / "capsule.json").is_file()


def test_symlinked_capsule_base_is_refused(frozen, tmp_path):
    (frozen / "outputs/code_capsule").symlink_to(tmp_path)
    p = capsule(frozen, "build", "my-paper")
    assert p.returncode == 2 and "symlink" in p.stderr
    assert not list(tmp_path.glob(f"{TAG}*"))


def test_end_to_end_match_then_different(frozen, tmp_path):
    assert capsule(frozen, "build", "my-paper").returncode == 0
    cap = frozen / "outputs/code_capsule" / TAG
    p = run_capsule(cap, tmp_path)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "Step 1 of 1: scripts/analysis/01_build.py" in p.stdout
    assert "MATCH" in (cap / "results/verification.md").read_text()
    ver = json.loads((cap / "results/verification.json").read_text())
    assert ver["summary"]["match"] == 1 and ver["outputs"][0]["status"] == "MATCH"
    # the capsule's own copy of the script now writes something else
    script = cap / "code/project/scripts/analysis/01_build.py"
    script.write_text(H.BUILD_PY.replace("sum(rows)", "(sum(rows) + 1)"))
    p = run_capsule(cap, tmp_path)
    assert p.returncode == 1
    text = (cap / "results/verification.md").read_text()
    assert "DIFFERENT" in text and "does not judge why" in text
    assert not list(cap.rglob("__pycache__"))


def test_manifest_mode_after_freeze(tmp_path):
    root = H.make_project(tmp_path)
    H.git(root, "add", "-A")
    H.git(root, "commit", "-q", "-m", "x")
    H.git(root, "tag", TAG)
    H.save_spec(root, H.good_spec(), "s.json")
    out = "outputs/code_capsule/m"
    p = H.run(H.FREEZE, root, "build", "my-paper", "--version", "1", "--spec", "s.json", "--ref", TAG, "--out-dir", out)
    assert p.returncode == 0, p.stderr
    p = capsule(root, "audit", "my-paper", "--manifest", f"{out}/MANIFEST.json")
    assert p.returncode == 0 and "manifest_after_freeze" in p.stdout and "built after the freeze" in p.stdout
    p = capsule(root, "build", "my-paper", "--manifest", f"{out}/MANIFEST.json")
    assert p.returncode == 0
    cap = root / "outputs/code_capsule" / TAG
    assert run_capsule(cap, tmp_path).returncode == 0
    info = json.loads((cap / "capsule.json").read_text())
    assert info["manifest_source"] == "external"
    assert any(g["kind"] == "manifest_after_freeze" for g in info["gaps"])
    assert "manifest_after_freeze" in (cap / "REPRODUCING.md").read_text()
    # the freeze itself was not edited
    assert not (root / GOLD / "MANIFEST.json").exists()
    assert H.git(root, "status", "--porcelain", "--", GOLD).strip() == ""


def test_manifest_flag_refusals(tmp_path):
    root = H.make_project(tmp_path)
    H.freeze(root)
    m = root / GOLD / "MANIFEST.json"
    p = capsule(root, "audit", "my-paper", "--manifest", str(m.relative_to(root)))
    assert p.returncode == 2 and "has its own manifest" in p.stderr
    # a manifest for another version or built at the freeze is refused on a freeze without one
    (tmp_path / "two").mkdir()
    root2 = H.make_project(tmp_path / "two")
    H.git(root2, "add", "-A")
    H.git(root2, "commit", "-q", "-m", "x")
    H.git(root2, "tag", TAG)
    H.git(root2, "tag", "my-paper-gold-v2")
    H.save_spec(root2, H.good_spec(), "s.json")
    H.run(H.FREEZE, root2, "build", "my-paper", "--version", "1", "--spec", "s.json", "--ref", TAG, "--out-dir", "m1")
    data = json.loads((root2 / "m1/MANIFEST.json").read_text())
    for name, change in (("wrongver", {"version": 2, "tag": "my-paper-gold-v2"}),
                         ("atfreeze", {"built": dict(data["built"], when="at_freeze")}),
                         ("otherpaper", {"paper_id": "x"})):
        (root2 / f"{name}.json").write_text(json.dumps(dict(data, **change)))
        p = capsule(root2, "audit", "my-paper", "--version", "1", "--manifest", f"{name}.json")
        assert p.returncode == 2, name
    (root2 / "junk.json").write_text("[1,")
    assert capsule(root2, "audit", "my-paper", "--manifest", "junk.json").returncode == 2
    assert capsule(root2, "audit", "my-paper", "--manifest", "nope.json").returncode == 2


# ---------------------------------------------------------- gaps and findings --

def multi_spec():
    spec = H.good_spec()
    spec["outputs"].append({"file": "orphan.csv", "source_script": None, "produced_at": None, "note": "typed by hand"})
    spec["outputs"].append({"file": "nopath.csv", "source_script": "scripts/analysis/01_build.py",
                            "produced_at": None, "note": "not written to a fixed path"})
    return spec


def test_gaps_findings_and_unresolved_imports(tmp_path):
    root = H.make_project(tmp_path)
    H.write(root, f"{GOLD}/orphan.csv", "x\n")
    H.write(root, f"{GOLD}/nopath.csv", "x\n")
    H.write(root, "scripts/analysis/01_build.py", H.BUILD_PY + (
        "import os, requests\nimport no_such_pkg_xyz\nHOME = '/mnt/archive/data'\nT = '~/x'\nD = 'C:\\\\data'\n"
        "key = os.environ['KEY']\nfrom os import getenv\nimport urllib.request\nfrom socket import socket\n"
        "OK = 'relative/path'\n"))
    H.write(root, "scripts/step.pl", "print 1;\n")
    H.write(root, "scripts/bad.py", "def (:\n")
    spec = multi_spec()
    spec["scripts"] += [{"path": "scripts/step.pl"}, {"path": "scripts/bad.py"}]
    H.freeze(root, spec=spec)
    # the included input is now left out: deleted from the working tree
    (root / "data/survey.csv").unlink()
    p = capsule(root, "audit", "my-paper")
    assert p.returncode == 0, p.stderr
    out = p.stdout
    for kind in ("output_without_source_script", "output_without_produced_at", "unresolved_import",
                 "script_not_analysed", "non_python_script", "step_without_runner"):
        assert f"[{kind}]" in out, kind
    assert "no_such_pkg_xyz" in out
    assert "absolute_path" in out and "environment" in out and "network_import" in out
    assert "absolute_path  /mnt/archive/data" in out
    assert "relative/path" not in out
    # data/survey.csv is committed in the tag (freeze commit added everything), so it is not a gap here
    assert "[input_left_out]" not in out
    assert capsule(root, "build", "my-paper").returncode == 0
    cap = root / "outputs/code_capsule" / TAG
    info = json.loads((cap / "capsule.json").read_text())
    kinds = {g["kind"] for g in info["gaps"]}
    assert {"output_without_source_script", "step_without_runner", "unresolved_import"} <= kinds
    finds = {(f["kind"], f["text"]) for f in info["portability_findings"]}
    assert ("absolute_path", "/mnt/archive/data") in finds and ("environment", "os.environ") in finds
    assert ("environment", "from os import getenv") in finds
    assert ("network_import", "import requests") in finds and ("network_import", "import urllib.request") in finds
    assert any(k == "network_import" and "socket" in t for k, t in finds)
    assert all({"path", "line", "kind", "text"} <= set(f) for f in info["portability_findings"])
    run = (cap / "code/run").read_text()
    assert "exit 3" in run


def test_step_without_runner_exits_3_before_verify(tmp_path):
    root = H.make_project(tmp_path)
    H.write(root, "scripts/step.pl", "print 1;\n")
    spec = H.good_spec()
    spec["scripts"].insert(0, {"path": "scripts/step.pl"})
    H.freeze(root, spec=spec)
    assert capsule(root, "build", "my-paper").returncode == 0
    cap = root / "outputs/code_capsule" / TAG
    r = run_capsule(cap, tmp_path)
    assert r.returncode == 3 and "Step 1 of 2: scripts/step.pl" in r.stdout and "No runner" in r.stderr
    assert not (cap / "results/verification.md").exists()


def test_included_input_left_out_when_missing_or_changed(tmp_path):
    root = H.make_project(tmp_path)
    H.git(root, "add", "-A")
    H.git(root, "commit", "-q", "-m", "x")
    H.git(root, "tag", TAG)
    H.write(root, "data/local.csv", "a\n")
    H.write(root, "data/survey2.csv", "b\n")
    spec = H.good_spec()
    spec["inputs"] += [{"path": "data/local.csv", "access": "included"},
                       {"path": "data/survey2.csv", "access": "included"},
                       {"path": "data/big.csv", "access": "external", "how_to_obtain": "download from the archive, `<b>`"}]
    H.save_spec(root, spec, "s.json")
    assert H.run(H.FREEZE, root, "build", "my-paper", "--version", "1", "--spec", "s.json", "--ref", TAG,
                 "--out-dir", "mm").returncode == 0
    (root / "data/local.csv").unlink()
    H.write(root, "data/survey2.csv", "changed\n")
    p = capsule(root, "audit", "my-paper", "--manifest", "mm/MANIFEST.json")
    assert p.returncode == 0
    assert "data/local.csv: left out: missing from the tag and the working tree" in p.stdout
    assert "data/survey2.csv: left out: the working-tree copy differs" in p.stdout
    assert "data/big.csv  how to obtain" in p.stdout
    assert capsule(root, "build", "my-paper", "--manifest", "mm/MANIFEST.json").returncode == 0
    cap = root / "outputs/code_capsule" / TAG
    assert not (cap / "code/project/data/local.csv").exists()
    assert not (cap / "code/project/data/survey2.csv").exists()
    assert (cap / "code/project/data/survey.csv").is_file()
    readme = (cap / "data/README.md").read_text()
    assert "code/project/data/local.csv" in readme and "download from the archive" in readme
    assert "&lt;b>" in readme and "<b>" not in readme


# ------------------------------------------------------------- run script --

def test_run_script_quotes_every_path_and_argument(tmp_path):
    root = H.make_project(tmp_path)
    H.write(root, "scripts/my dir/step $x.py",
            "import sys\nfrom pathlib import Path\nPath('../../outputs').mkdir(exist_ok=True)\n"
            "Path('../../outputs/args.txt').write_text('|'.join(sys.argv[1:]) + '\\n')\n")
    args = ["a b", "$(touch PWNED)", "; touch PWNED2", "'q'", "--flag=x y"]
    H.write(root, f"{GOLD}/args.txt", "|".join(args) + "\n")
    H.write(root, "outputs/args.txt", "|".join(args) + "\n")
    spec = H.good_spec()
    spec["outputs"].append({"file": "args.txt", "source_script": "scripts/my dir/step $x.py",
                            "produced_at": "outputs/args.txt"})
    spec["scripts"].append({"path": "scripts/my dir/step $x.py", "args": args, "cwd": "scripts/my dir"})
    spec["environment"]["python_path"] = ["scripts"]
    H.freeze(root, spec=spec)
    assert capsule(root, "build", "my-paper").returncode == 0
    cap = root / "outputs/code_capsule" / TAG
    run = (cap / "code/run").read_text()
    assert "set -euo pipefail" in run and "PYTHONPATH" in run and "'scripts/my dir/step $x.py'" in run
    assert run.index("PP=\"$PP:$PROJECT\"/scripts") < run.index("export PYTHONPATH")
    assert "${PYTHONPATH:+:$PYTHONPATH}" in run
    assert run.rstrip().endswith('python3 "$HERE/verify.py"')
    r = run_capsule(cap, tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert not list(cap.rglob("PWNED*")) and not list(tmp_path.rglob("PWNED*"))
    assert (cap / "code/project/outputs/args.txt").read_text() == "|".join(args) + "\n"
    assert "MATCH" in (cap / "results/verification.md").read_text()


# -------------------------------------------------------- capsule_verify --

def make_cap(tmp_path, outputs, files):
    cap = tmp_path / "cap"
    (cap / "code").mkdir(parents=True)
    for rel, text in files.items():
        H.write(cap / "code/project", rel, text)
    (cap / "capsule.json").write_text(json.dumps({"outputs": outputs}))
    return cap


def verify(cap, *extra):
    return subprocess.run([sys.executable, str(H.VERIFY), "--capsule", str(cap), *extra], capture_output=True, text=True)


def sha(t):
    return hashlib.sha256(t.encode()).hexdigest()


def test_verify_match_different_missing_and_not_reproduced(tmp_path):
    outs = [{"file": "a.csv", "sha256": sha("a"), "produced_at": "out/a.csv"},
            {"file": "b.csv", "sha256": sha("b"), "produced_at": "out/b.csv"},
            {"file": "c.csv", "sha256": sha("c"), "produced_at": "out/c.csv"},
            {"file": "d|<x>.csv", "sha256": sha("d"), "produced_at": None}]
    cap = make_cap(tmp_path, outs, {"out/a.csv": "a", "out/b.csv": "WRONG"})
    p = verify(cap)
    assert p.returncode == 1 and "Traceback" not in p.stderr
    res = json.loads((cap / "results/verification.json").read_text())
    assert [r["status"] for r in res["outputs"]] == ["MATCH", "DIFFERENT", "MISSING"]
    assert res["not_reproduced"] == ["d|<x>.csv"] and res["summary"]["not_reproduced"] == 1
    md = (cap / "results/verification.md").read_text()
    assert "does not judge why" in md and "&lt;x>" in md and "d\\|" in md
    (cap / "code/project/out/b.csv").write_text("b")
    (cap / "code/project/out/c.csv").write_text("c")
    assert verify(cap).returncode == 0


def test_verify_exits_1_when_nothing_was_checked(tmp_path):
    cap = make_cap(tmp_path, [{"file": "a", "sha256": sha("a"), "produced_at": None}], {})
    p = verify(cap)
    assert p.returncode == 1
    assert "Nothing was checked" in (cap / "results/verification.md").read_text()


@pytest.mark.parametrize("payload", ['{"outputs": 5}', '{"outputs": [1]}', '{"outputs": [{"file": 1, "sha256": "x"}]}',
                                     "[1", "{}", '{"outputs": [{"file": "a"}]}'])
def test_verify_unusable_capsule_json_exits_2(tmp_path, payload):
    cap = tmp_path / "cap"
    cap.mkdir()
    (cap / "capsule.json").write_text(payload)
    p = verify(cap)
    assert p.returncode == 2 and "Traceback" not in p.stderr
    assert verify(tmp_path / "nowhere").returncode == 2


@pytest.mark.parametrize("pa", ["../../secret", "/etc/passwd", "a\\b", "x/../y", "", "-x", "C:/x", "a\x01"])
def test_verify_hostile_produced_at_is_missing_not_read(tmp_path, pa):
    (tmp_path / "secret").write_text("a")
    cap = make_cap(tmp_path, [{"file": "a", "sha256": sha("a"), "produced_at": pa}], {})
    p = verify(cap)
    assert p.returncode == 1 and "Traceback" not in p.stderr
    assert json.loads((cap / "results/verification.json").read_text())["outputs"][0]["status"] == "MISSING"


def test_verify_does_not_follow_a_symlink(tmp_path):
    cap = make_cap(tmp_path, [{"file": "a", "sha256": sha("a"), "produced_at": "out/a"}], {})
    (tmp_path / "real").write_text("a")
    (cap / "code/project/out").mkdir(parents=True)
    (cap / "code/project/out/a").symlink_to(tmp_path / "real")
    verify(cap)
    assert json.loads((cap / "results/verification.json").read_text())["outputs"][0]["status"] == "MISSING"


# ---------------------------------------------------------------- misc --

def test_scan_portability_is_text_only_and_survives_bad_source():
    assert CC.scan_portability("x.py", b"def (:\n") == []
    assert CC.scan_portability("x.py", b"\x00\x01") == []
    f = CC.scan_portability("x.py", b"a = '/tmp/x'\nb = '/tmpx'\nc = 'D:\\\\x'\nd = '/var/log'\n")
    assert [(x["line"], x["text"]) for x in f] == [(1, "/tmp/x"), (3, "D:\\x"), (4, "/var/log")]


def test_build_writes_only_under_the_capsule_folder(frozen):
    before = set(tree_listing(frozen))
    assert capsule(frozen, "build", "my-paper").returncode == 0
    new = set(tree_listing(frozen)) - before
    assert all(n.startswith("outputs/code_capsule") for n in new), sorted(new)[:5]


# ------------------------------------------------------- fix round 1 --

def test_item2_outputs_that_are_files_give_a_plain_error(frozen):
    import shutil
    shutil.rmtree(frozen / "outputs")
    (frozen / "outputs").write_text("x")
    p = capsule(frozen, "build", "my-paper")
    assert p.returncode == 2 and p.stderr.startswith("error:")
    (frozen / "outputs").unlink()
    (frozen / "outputs").mkdir()
    (frozen / "outputs/code_capsule").write_text("x")
    p = capsule(frozen, "build", "my-paper")
    assert p.returncode == 2 and p.stderr.startswith("error:")


def freeze_with_edited_manifest(root, edit):
    H.save_spec(root, H.good_spec(), "s.json")
    assert H.run(H.FREEZE, root, "build", "my-paper", "--version", "1", "--spec", "s.json").returncode == 0
    (root / "s.json").unlink()
    mp = root / GOLD / "MANIFEST.json"
    m = json.loads(mp.read_text())
    edit(m)
    mp.write_text(json.dumps(m))
    H.git(root, "add", "-A")
    H.git(root, "commit", "-q", "-m", "freeze")
    H.git(root, "tag", TAG)


def test_item3_a_failed_build_leaves_no_partial_capsule(tmp_path):
    root = H.make_project(tmp_path)
    freeze_with_edited_manifest(root, lambda m: m["scripts"][0].update(cwd="data/survey.csv"))
    base = root / "outputs/code_capsule"
    base.mkdir(parents=True)
    (base / "other-capsule").mkdir()
    (base / "other-capsule/keep.txt").write_text("keep")
    p = capsule(root, "build", "my-paper")
    assert p.returncode == 2 and p.stderr.startswith("error:")
    assert sorted(x.name for x in base.iterdir()) == ["other-capsule"]
    assert (base / "other-capsule/keep.txt").read_text() == "keep"


def test_item3_a_failure_while_writing_removes_the_temporary_folder(frozen, monkeypatch):
    for k, v in H.GIT_ENV.items():
        monkeypatch.setenv(k, v)
    real = CC.FM.hash_chunks
    calls = {"n": 0}

    def flaky(chunks):
        calls["n"] += 1
        if calls["n"] > 6:
            raise OSError("disk full")
        return real(chunks)
    seen = {}
    orig = CC.build_into

    def spy(*a, **k):
        seen["cap"] = a[2]
        return orig(*a, **k)
    monkeypatch.setattr(CC, "build_into", spy)
    monkeypatch.setattr(CC.FM, "hash_chunks", flaky)
    import argparse
    ns = argparse.Namespace(paper_id="my-paper", version=None, manifest=None)
    with pytest.raises(OSError):
        CC.cmd_build(ns, frozen)
    assert not seen["cap"].exists()
    assert list((frozen / "outputs/code_capsule").iterdir()) == []


def test_item3_a_successful_build_leaves_no_temporary_folder(frozen):
    assert capsule(frozen, "build", "my-paper").returncode == 0
    assert sorted(x.name for x in (frozen / "outputs/code_capsule").iterdir()) == [TAG]


def test_item4_run_clears_declared_outputs_so_a_stale_file_cannot_match(frozen, tmp_path):
    assert capsule(frozen, "build", "my-paper").returncode == 0
    cap = frozen / "outputs/code_capsule" / TAG
    run = (cap / "code/run").read_text()
    assert run.index("rm -f -- \"$PROJECT\"/outputs/results.csv") < run.index("printf 'Step %s")
    assert run_capsule(cap, tmp_path).returncode == 0
    assert (cap / "code/project/outputs/results.csv").is_file()
    (cap / "code/project/scripts/analysis/01_build.py").write_text("pass\n")
    r = run_capsule(cap, tmp_path)
    assert r.returncode == 1
    assert json.loads((cap / "results/verification.json").read_text())["outputs"][0]["status"] == "MISSING"


def test_item5_verify_rejects_non_object_capsule_json_and_surrogates_before_writing(tmp_path):
    for payload in ("[]", "null", "5", '"x"', "true"):
        cap = tmp_path / "c"
        cap.mkdir(exist_ok=True)
        (cap / "capsule.json").write_text(payload)
        p = verify(cap)
        assert p.returncode == 2 and p.stderr.startswith("error:") and "Traceback" not in p.stderr
        assert not (cap / "results").exists()
    for field in ("file", "produced_at"):
        entry = {"file": "a", "sha256": sha("a"), "produced_at": "out/a"}
        entry[field] = "\ud800"
        cap = tmp_path / f"s{field}"
        cap.mkdir()
        (cap / "capsule.json").write_text(json.dumps({"outputs": [entry]}))
        p = verify(cap)
        assert p.returncode == 2 and "Traceback" not in p.stderr
        assert not (cap / "results").exists()
    cap = tmp_path / "ok"
    cap.mkdir()
    (cap / "capsule.json").write_text(json.dumps({"outputs": [{"file": "a", "sha256": sha("a"), "produced_at": 5}]}))
    assert verify(cap).returncode == 2


def test_nits_external_input_text_is_separated_in_the_capsule_readme(tmp_path):
    root = H.make_project(tmp_path)
    spec = H.good_spec()
    spec["inputs"].append({"path": "data/big.csv", "access": "external", "how_to_obtain": "download it",
                           "description": "the large file"})
    H.freeze(root, spec=spec)
    assert capsule(root, "build", "my-paper").returncode == 0
    readme = (root / "outputs/code_capsule" / TAG / "data/README.md").read_text()
    assert "download it. Place it at" in readme and "Description: the large file" in readme


def test_item10_audit_lists_skipped_files(tmp_path):
    root = H.make_project(tmp_path)
    H.write(root, f"{GOLD}/.hidden.csv", "x")
    spec = H.good_spec()
    H.save_spec(root, spec, "s.json")
    assert H.run(H.FREEZE, root, "build", "my-paper", "--version", "1", "--spec", "s.json").returncode == 0
    (root / "s.json").unlink()
    H.git(root, "add", "-A", "-f")
    H.git(root, "commit", "-q", "-m", "x")
    H.git(root, "tag", TAG)
    p = capsule(root, "audit", "my-paper")
    assert p.returncode == 0 and "Skipped files, not frozen files (1): .hidden.csv" in p.stdout
