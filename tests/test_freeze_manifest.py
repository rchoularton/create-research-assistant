"""scripts/capsule/freeze_manifest.py: init, build (both modes) and check. Offline; real git."""
from __future__ import annotations

import argparse
import copy
import json
import os
import sys

import pytest
import capsule_helpers as H

sys.path.insert(0, str(H.CAPSULE_DIR))
import freeze_manifest as FM  # noqa: E402

GOLD = "papers/my-paper/gold_standard"


def build(root, spec, *extra, version="1", name="spec.json"):
    H.save_spec(root, spec, name)
    return H.run(H.FREEZE, root, "build", "my-paper", "--version", version, "--spec", name, *extra)


def manifest(root):
    return json.loads((root / GOLD / "MANIFEST.json").read_text())


@pytest.fixture
def proj(tmp_path):
    return H.make_project(tmp_path)


# ------------------------------------------------------------------ init --

def test_init_lists_every_frozen_file_and_never_overwrites(proj):
    H.write(proj, f"{GOLD}/.hidden", "x")
    H.write(proj, f"{GOLD}/sub/__pycache__/a.pyc", "x")
    H.write(proj, f"{GOLD}/MANIFEST.md", "old")
    p = H.run(H.FREEZE, proj, "init", "my-paper", "--out", "spec.json")
    assert p.returncode == 0, p.stderr
    spec = json.loads((proj / "spec.json").read_text())
    assert [o["file"] for o in spec["outputs"]] == ["results.csv"]
    assert spec["schema"] == 1 and spec["scripts"] == [] and spec["inputs"] == []
    before = (proj / "spec.json").read_text()
    p = H.run(H.FREEZE, proj, "init", "my-paper", "--out", "spec.json")
    assert p.returncode == 2 and "never overwrites" in p.stderr
    assert (proj / "spec.json").read_text() == before


def test_init_refuses_gold_standard_out_and_bad_ids(proj):
    p = H.run(H.FREEZE, proj, "init", "my-paper", "--out", f"{GOLD}/spec.json")
    assert p.returncode == 2 and "gold_standard" in p.stderr
    assert not (proj / GOLD / "spec.json").exists()
    for bad in ("../x", "a/b", "-x", ""):
        assert H.run(H.FREEZE, proj, "init", bad, "--out", "s2.json").returncode in (2,)
    assert H.run(H.FREEZE, proj, "init", "no-such", "--out", "s3.json").returncode == 2


def test_init_with_ref_reads_the_tag_not_the_working_tree(proj):
    t = H.freeze(proj)
    H.write(proj, f"{GOLD}/later.csv", "x")
    p = H.run(H.FREEZE, proj, "init", "my-paper", "--ref", t, "--out", "spec.json")
    assert p.returncode == 0
    assert [o["file"] for o in json.loads((proj / "spec.json").read_text())["outputs"]] == ["results.csv"]


# ----------------------------------------------------------- spec rules --

def mut(fn):
    def apply(spec):
        s = copy.deepcopy(spec)
        fn(s)
        return s
    return apply


RULES = [
    ("frozen file with no entry", mut(lambda s: s["outputs"].clear()), "frozen file 'results.csv' has no entry"),
    ("entry for a file not there", mut(lambda s: s["outputs"].append({"file": "nope.csv", "note": "n"})),
     "not a frozen file"),
    ("duplicate file", mut(lambda s: s["outputs"].append(dict(s["outputs"][0]))), "listed more than once"),
    ("null source needs note", mut(lambda s: s["outputs"][0].update(source_script=None, produced_at=None)),
     "note: required when source_script is null"),
    ("null source with produced_at", mut(lambda s: s["outputs"][0].update(source_script=None, note="n")),
     "produced_at: must be null when source_script is null"),
    ("null produced_at needs note", mut(lambda s: s["outputs"][0].update(produced_at=None)),
     "note: required when produced_at is null"),
    ("source not a script", mut(lambda s: s["outputs"][0].update(source_script="scripts/analysis/helpers.py")),
     "not listed in scripts"),
    ("duplicate script", mut(lambda s: s["scripts"].append(dict(s["scripts"][0]))), "listed more than once"),
    ("missing script", mut(lambda s: s["scripts"][0].update(path="scripts/none.py")), "not a regular file"),
    ("script is a directory", mut(lambda s: s["scripts"][0].update(path="scripts")), "not a regular file"),
    ("cwd not a directory", mut(lambda s: s["scripts"][0].update(cwd="data/survey.csv")), "not a directory"),
    ("included input missing", mut(lambda s: s["inputs"][0].update(path="data/none.csv")), "does not exist"),
    ("external needs how", mut(lambda s: s["inputs"][0].update(access="external", how_to_obtain=" ")),
     "how_to_obtain: required"),
    ("bad package", mut(lambda s: s["environment"]["packages"].append("numpy")), "name==version"),
    ("python_path not a dir", mut(lambda s: s["environment"]["python_path"].append("nolib")), "not a directory"),
    ("python_path colon", mut(lambda s: s["environment"]["python_path"].append("a:b")), "must not contain ':'"),
    ("unknown top field", mut(lambda s: s.update(extra=1)), "unknown field 'extra'"),
    ("unknown nested field", mut(lambda s: s["outputs"][0].update(extra=1)), "unknown field 'extra'"),
    ("schema 2", mut(lambda s: s.update(schema=2)), "spec.schema"),
    ("outputs not a list", mut(lambda s: s.update(outputs={})), "outputs: must be a list"),
    ("args a string", mut(lambda s: s["scripts"][0].update(args="a b")), "args: must be a list"),
    ("args not strings", mut(lambda s: s["scripts"][0].update(args=[1])), "is not a string"),
    ("args control char", mut(lambda s: s["scripts"][0].update(args=["a\nb"])), "control character"),
    ("access not a string", mut(lambda s: s["inputs"][0].update(access=3)), "access"),
    ("access unknown", mut(lambda s: s["inputs"][0].update(access="maybe")), "access"),
    ("description not text", mut(lambda s: s["outputs"][0].update(description=[1])), "is not a string"),
    ("environment not object", mut(lambda s: s.update(environment=[])), "environment: must be an object"),
    ("source_script number", mut(lambda s: s["outputs"][0].update(source_script=5)), "source_script"),
    ("absolute path", mut(lambda s: s["scripts"][0].update(path="/etc/passwd")), "absolute"),
    ("drive letter", mut(lambda s: s["scripts"][0].update(path="C:/x.py")), "absolute"),
    ("dotdot", mut(lambda s: s["scripts"][0].update(path="scripts/../x.py")), "'..'"),
    ("backslash", mut(lambda s: s["scripts"][0].update(path="scripts\\x.py")), "backslash"),
    ("control char path", mut(lambda s: s["scripts"][0].update(path="scripts/a\x01.py")), "control character"),
    ("leading dash", mut(lambda s: s["scripts"][0].update(path="-x.py")), "starts with '-'"),
    ("inside .git", mut(lambda s: s["inputs"][0].update(path=".git/config")), "inside .git"),
    ("empty component", mut(lambda s: s["scripts"][0].update(path="scripts//x.py")), "empty path component"),
    ("lone surrogate", mut(lambda s: s["outputs"][0].update(description="\ud800")), "lone surrogate"),
    ("dot component", mut(lambda s: s["scripts"][0].update(path="./x.py")), "contains '.'"),
]


@pytest.mark.parametrize("label,fn,msg", RULES, ids=[r[0] for r in RULES])
def test_spec_rule_rejects_the_whole_spec(proj, label, fn, msg):
    spec = fn(H.good_spec())
    if "surrogate" in label:
        (proj / "spec.json").write_text(json.dumps(spec, ensure_ascii=True), encoding="ascii")
        p = H.run(H.FREEZE, proj, "build", "my-paper", "--version", "1", "--spec", "spec.json")
    else:
        p = build(proj, spec)
    assert p.returncode == 2, p.stdout + p.stderr
    assert msg in p.stderr, p.stderr
    assert not (proj / GOLD / "MANIFEST.json").exists() and not (proj / GOLD / "MANIFEST.md").exists()


def test_duplicate_produced_at_and_all_problems_listed(proj):
    H.write(proj, f"{GOLD}/second.csv", "x")
    spec = H.good_spec()
    spec["outputs"].append(dict(spec["outputs"][0], file="second.csv"))
    spec["scripts"][0]["path"] = "scripts/missing.py"
    p = build(proj, spec)
    assert p.returncode == 2
    assert "already used by outputs[0]" in p.stderr or "not listed in scripts" in p.stderr
    assert p.stderr.count("error:") >= 2


def test_symlinked_script_input_directory_and_frozen_file_are_refused(proj):
    os.symlink(proj / "scripts/analysis/helpers.py", proj / "scripts/link.py")
    spec = H.good_spec()
    spec["scripts"].append({"path": "scripts/link.py"})
    assert "not a regular file" in build(proj, spec).stderr
    os.symlink(proj / "data", proj / "datalink")
    spec = H.good_spec()
    spec["inputs"][0]["path"] = "datalink"
    assert build(proj, spec).returncode == 2
    (proj / "data/inner.csv").symlink_to(proj / "data/survey.csv")
    spec = H.good_spec()
    spec["inputs"][0]["path"] = "data"
    p = build(proj, spec)
    assert p.returncode == 2 and "symlink" in p.stderr
    (proj / "data/inner.csv").unlink()
    (proj / GOLD / "link.csv").symlink_to(proj / GOLD / "results.csv")
    p = build(proj, H.good_spec())
    assert p.returncode == 2 and "symlink" in p.stderr


@pytest.mark.parametrize("payload", [b"[" * 200000, b"\xff\xfe", b'{"schema": NaN}', b"", b"[]", b'"x"',
                                     b'{"schema": 1, "outputs": [], "x": ' + b"[" * 100000])
def test_hostile_spec_files_give_exit_2_without_traceback(proj, payload):
    (proj / "spec.json").write_bytes(payload)
    p = H.run(H.FREEZE, proj, "build", "my-paper", "--version", "1", "--spec", "spec.json")
    assert p.returncode == 2 and "error:" in p.stderr


def test_missing_and_oversized_spec_and_bad_version(proj):
    assert H.run(H.FREEZE, proj, "build", "my-paper", "--version", "1", "--spec", "none.json").returncode == 2
    H.save_spec(proj, H.good_spec())
    assert H.run(H.FREEZE, proj, "build", "my-paper", "--version", "0", "--spec", "spec.json").returncode == 2
    assert H.run(H.FREEZE, proj, "build", "my-paper", "--version", "x", "--spec", "spec.json").returncode == 2


# ---------------------------------------------------------- build modes --

def test_build_at_freeze_records_files_scripts_modules_inputs(proj):
    p = build(proj, H.good_spec())
    assert p.returncode == 0, p.stderr
    m = manifest(proj)
    assert (m["paper_id"], m["version"], m["tag"]) == ("my-paper", 1, "my-paper-gold-v1")
    assert m["built"]["when"] == "at_freeze" and m["built"]["head_commit"] is None
    import hashlib
    ff = {f["file"]: f for f in m["frozen_files"]}
    assert ff["results.csv"]["sha256"] == hashlib.sha256(H.RESULTS.encode()).hexdigest()
    assert ff["results.csv"]["role"] == "output" and ff["FREEZE_NOTES.md"]["role"] == "notes"
    assert m["scripts"][0]["runner"] == "python3" and m["scripts"][0]["bytes"] == len(H.BUILD_PY)
    assert [x["path"] for x in m["modules"]] == ["scripts/analysis/helpers.py"]
    assert m["modules"][0]["imported_by"] == ["scripts/analysis/01_build.py"]
    assert m["inputs"][0]["from"] == "working_tree" and m["inputs"][0]["access"] == "included"
    text = (proj / GOLD / "MANIFEST.md").read_text()
    assert "# Freeze manifest: my-paper v1" in text and "Dynamic imports" in text
    assert "untracked" not in p.stdout
    assert "not committed: scripts/analysis/01_build.py" in p.stdout
    assert "not committed: scripts/analysis/helpers.py" in p.stdout


def test_build_may_overwrite_before_the_tag_but_not_after(proj):
    assert build(proj, H.good_spec()).returncode == 0
    spec = H.good_spec()
    spec["outputs"][0]["description"] = "second attempt"
    assert build(proj, spec).returncode == 0
    assert manifest(proj)["frozen_files"][1]["description"] == "second attempt"
    H.git(proj, "add", "-A")
    H.git(proj, "commit", "-q", "-m", "x")
    H.git(proj, "tag", "my-paper-gold-v1")
    before = (proj / GOLD / "MANIFEST.json").read_bytes()
    p = build(proj, spec)
    assert p.returncode == 2 and "--ref my-paper-gold-v1" in p.stderr
    assert (proj / GOLD / "MANIFEST.json").read_bytes() == before


def test_produced_at_that_differs_from_the_frozen_copy_is_an_error(proj):
    H.write(proj, "outputs/results.csv", "total\n7\n")
    p = build(proj, H.good_spec())
    assert p.returncode == 2 and "differs from the frozen copy" in p.stderr
    assert not (proj / GOLD / "MANIFEST.json").exists()
    (proj / "outputs/results.csv").unlink()
    assert build(proj, H.good_spec()).returncode == 0


def test_untracked_and_modified_scripts_are_listed_committed_ones_are_not(proj):
    H.git(proj, "add", "-A")
    H.git(proj, "commit", "-q", "-m", "base")
    H.write(proj, "scripts/analysis/helpers.py", HELPERS_CHANGED)
    p = build(proj, H.good_spec())
    assert "not committed: scripts/analysis/helpers.py" in p.stdout
    assert "01_build.py" not in p.stdout


HELPERS_CHANGED = H.HELPERS_PY + "# changed\n"


def freeze_without_manifest(root):
    H.git(root, "add", "-A")
    H.git(root, "commit", "-q", "-m", "freeze")
    H.git(root, "tag", "my-paper-gold-v1")
    return "my-paper-gold-v1"


def test_after_freeze_reads_the_tag_and_writes_outside_the_freeze(proj):
    t = freeze_without_manifest(proj)
    H.write(proj, "scripts/analysis/helpers.py", HELPERS_CHANGED)
    H.write(proj, "data/survey.csv", "value\n9\n")
    H.write(proj, "data/extra.csv", "x\n")
    spec = H.good_spec()
    spec["inputs"].append({"path": "data/extra.csv", "access": "included"})
    p = build(proj, spec, "--ref", t, "--out-dir", "outputs/code_capsule/m")
    assert p.returncode == 0, p.stderr
    m = json.loads((proj / "outputs/code_capsule/m/MANIFEST.json").read_text())
    import hashlib
    old = hashlib.sha256(H.HELPERS_PY.encode()).hexdigest()
    assert m["modules"][0]["sha256"] == old
    ins = {x["path"]: x for x in m["inputs"]}
    assert ins["data/survey.csv"]["from"] == "tag"
    assert ins["data/survey.csv"]["sha256"] == hashlib.sha256(b"value\n1\n2\n3\n").hexdigest()
    assert ins["data/extra.csv"]["from"] == "working_tree"
    assert m["built"]["when"] == "after_freeze" and m["built"]["head_commit"]
    assert not (proj / GOLD / "MANIFEST.json").exists()
    assert (proj / "outputs/code_capsule/m/MANIFEST.md").is_file()
    # may overwrite
    assert build(proj, spec, "--ref", t, "--out-dir", "outputs/code_capsule/m").returncode == 0


def test_after_freeze_refusals(proj):
    t = freeze_without_manifest(proj)
    for out in (f"{GOLD}/m", "x/gold_standard/m", "../gold_standard"):
        p = build(proj, H.good_spec(), "--ref", t, "--out-dir", out)
        assert p.returncode == 2 and ("gold_standard" in p.stderr or "project root" in p.stderr)
    assert not (proj / GOLD / "m").exists()
    assert build(proj, H.good_spec(), "--ref", t).returncode == 2
    assert build(proj, H.good_spec(), "--out-dir", "o").returncode == 2
    assert build(proj, H.good_spec(), "--ref", "HEAD", "--out-dir", "o").returncode == 2
    assert build(proj, H.good_spec(), "--ref", "my-paper-gold-v2", "--out-dir", "o").returncode == 2


def test_after_freeze_spec_is_checked_against_the_tag(proj):
    t = freeze_without_manifest(proj)
    H.write(proj, "scripts/analysis/new.py", "x = 1\n")
    spec = H.good_spec()
    spec["scripts"].append({"path": "scripts/analysis/new.py"})
    p = build(proj, spec, "--ref", t, "--out-dir", "o")
    assert p.returncode == 2 and "not a regular file" in p.stderr


# ---------------------------------------------------------------- deps --

class Fake:
    def __init__(self, stdlib=(), dists=None):
        self.stdlib, self.dists = set(stdlib), dists or {}

    def is_stdlib(self, top):
        return top in self.stdlib

    def distributions(self, top):
        return self.dists.get(top, [])


def build_with(root, spec, resolver, monkeypatch, name="spec.json"):
    for k, v in H.GIT_ENV.items():
        monkeypatch.setenv(k, v)
    H.save_spec(root, spec, name)
    ns = argparse.Namespace(paper_id="my-paper", version=1, spec=name, ref=None, out_dir=None)
    assert FM.cmd_build(ns, root, resolver) == 0
    return manifest(root)


def test_dependency_graph_follows_local_imports_and_resolves_packages(proj, monkeypatch):
    H.write(proj, "scripts/analysis/01_build.py",
            "import os\nimport numpy as np\nimport yaml\nimport sklearn.linear_model\nimport ambig\nimport helpers\n"
            "import pkg.sub\nfrom pkg import other\n")
    H.write(proj, "lib/pkg/__init__.py", "")
    H.write(proj, "lib/pkg/sub.py", "from . import rel\nfrom .rel2 import g\nimport requests\n")
    H.write(proj, "lib/pkg/rel.py", "")
    H.write(proj, "lib/pkg/rel2.py", "g = 1\n")
    H.write(proj, "lib/pkg/other.py", "from .gone import x\n")
    H.write(proj, "scripts/analysis/bad.py", "def (:\n")
    H.write(proj, "scripts/run.sh", "echo hi\n")
    spec = H.good_spec()
    spec["scripts"] += [{"path": "scripts/analysis/bad.py"}, {"path": "scripts/run.sh"}]
    spec["environment"]["python_path"] = ["lib"]
    spec["environment"]["packages"] = ["numpy==9.9.9", "extra_pkg==1.0"]
    res = Fake(stdlib=["os"], dists={"numpy": [("numpy", "1.26.0")], "yaml": [("PyYAML", "6.0")],
                                     "ambig": [("a1", "1"), ("a2", "2")], "requests": [("requests", "2.31.0")]})
    m = build_with(proj, spec, res, monkeypatch)
    mods = {x["path"]: x["imported_by"] for x in m["modules"]}
    assert set(mods) == {"scripts/analysis/helpers.py", "lib/pkg/__init__.py", "lib/pkg/sub.py",
                         "lib/pkg/rel.py", "lib/pkg/rel2.py", "lib/pkg/other.py"}
    assert mods["lib/pkg/rel.py"] == ["lib/pkg/sub.py"]
    pk = {p["name"]: p for p in m["environment"]["packages"]}
    assert pk["numpy"]["origin"] == "declared" and pk["numpy"]["version"] == "9.9.9"
    assert pk["PyYAML"]["origin"] == "installed" and pk["PyYAML"]["imports"] == ["yaml"]
    assert pk["requests"]["origin"] == "installed" and pk["extra_pkg"]["origin"] == "declared"
    un = {u["import"]: u for u in m["environment"]["unresolved_imports"]}
    assert un["sklearn"]["candidates"] == [] and "no installed" in un["sklearn"]["reason"]
    assert un["ambig"]["candidates"] == ["a1==1", "a2==2"] and "several" in un["ambig"]["reason"]
    assert ".gone" in un and "os" not in un and "numpy" not in un
    assert [x["path"] for x in m["analysis"]["not_analysed"]] == ["scripts/analysis/bad.py"]
    assert m["analysis"]["non_python_scripts"] == ["scripts/run.sh"]
    assert [s["runner"] for s in m["scripts"]] == ["python3", "python3", "bash"]


def test_dynamic_imports_are_not_detected(proj, monkeypatch):
    H.write(proj, "scripts/analysis/01_build.py", "import importlib\nm = importlib.import_module('helpers')\n")
    m = build_with(proj, H.good_spec(), Fake(stdlib=["importlib"]), monkeypatch)
    assert m["modules"] == [] and m["environment"]["unresolved_imports"] == []


def test_runner_by_extension():
    assert [FM.runner_for(p) for p in ("a.py", "a.R", "a.r", "a.sh", "a.pl", "a")] == \
        ["python3", "Rscript", "Rscript", "bash", None, None]


def test_system_resolver_on_the_running_interpreter():
    r = FM.SystemResolver()
    assert r.is_stdlib("json") and r.is_stdlib("sys") and not r.is_stdlib("pytest")
    assert not r.is_stdlib("") and not r.is_stdlib("no_such_module_xyz")
    d = r.distributions("pytest")
    assert len(d) == 1 and d[0][0].lower() == "pytest"
    assert r.distributions("no_such_module_xyz") == []


def test_stdlib_fallback_without_stdlib_module_names(monkeypatch):
    monkeypatch.delattr(sys, "stdlib_module_names", raising=False)
    r = FM.SystemResolver()
    assert r.is_stdlib("json") and r.is_stdlib("os") and not r.is_stdlib("pytest")


# ------------------------------------------------------------------ md --

def test_free_text_is_escaped_in_the_markdown(proj):
    spec = H.good_spec()
    spec["outputs"][0]["description"] = "<script>alert(1)</script> [x](http://e.com) | a # heading `c` *b*"
    spec["inputs"][0]["description"] = "![img](http://e.com/a.png)"
    spec["environment"]["system"] = ["line\u2028# H2"]
    assert build(proj, spec).returncode == 0
    text = (proj / GOLD / "MANIFEST.md").read_text()
    assert "<script>" not in text and "&lt;script>" in text
    assert "[x](" not in text and "\\[x\\]" in text
    assert "\u2028" not in text and "![img]" not in text
    assert "a\\|" not in text or "\\|" in text
    data = manifest(proj)
    assert data["frozen_files"][1]["description"].startswith("<script>")


# --------------------------------------------------------------- check --

@pytest.fixture
def frozen(proj):
    H.freeze(proj)
    return proj


def check(root, *extra, ref="HEAD"):
    return H.run(H.FREEZE, root, "check", "my-paper", "--ref", ref, *extra)


def test_check_clean(frozen):
    p = check(frozen)
    assert p.returncode == 0 and "ok" in p.stdout
    assert check(frozen, ref="my-paper-gold-v1").returncode == 0


def commit(root, msg="change"):
    H.git(root, "add", "-A")
    H.git(root, "commit", "-q", "-m", msg)


@pytest.mark.parametrize("path,text,expect", [
    (f"{GOLD}/results.csv", "total\n9\n", "frozen file " + GOLD + "/results.csv: sha256 differs"),
    (f"{GOLD}/FREEZE_NOTES.md", "changed\n", "FREEZE_NOTES.md: sha256 differs"),
    ("scripts/analysis/01_build.py", "x = 1\n", "script scripts/analysis/01_build.py: sha256 differs"),
    ("scripts/analysis/helpers.py", "x = 1\n", "module scripts/analysis/helpers.py: sha256 differs"),
    ("data/survey.csv", "value\n5\n", "input data/survey.csv: sha256 differs"),
    (f"{GOLD}/extra.csv", "x\n", "extra.csv: in HEAD but not in the manifest"),
])
def test_check_reports_each_mismatch_on_one_line(frozen, path, text, expect):
    H.write(frozen, path, text)
    commit(frozen)
    p = check(frozen)
    assert p.returncode == 1
    lines = [ln for ln in p.stdout.splitlines() if ln]
    assert len(lines) == 1 and expect in lines[0]
    assert check(frozen, ref="my-paper-gold-v1").returncode == 0


@pytest.mark.parametrize("path,label", [(f"{GOLD}/results.csv", "frozen file"), ("scripts/analysis/01_build.py", "script"),
                                        ("scripts/analysis/helpers.py", "module")])
def test_check_reports_a_file_missing_in_ref(frozen, path, label):
    H.git(frozen, "rm", "-q", path)
    commit(frozen)
    p = check(frozen)
    assert p.returncode == 1 and f"{label} {path}: missing in HEAD" in p.stdout


def test_check_skips_an_included_input_absent_from_ref(frozen):
    H.git(frozen, "rm", "-q", "data/survey.csv")
    commit(frozen)
    assert check(frozen).returncode == 0


def test_check_unusable_cases_exit_2(frozen):
    assert check(frozen, ref="no-such-ref").returncode == 2
    assert check(frozen, ref="--help").returncode == 2
    assert check(frozen, ref="").returncode == 2
    assert H.run(H.FREEZE, frozen, "check", "other", "--ref", "HEAD").returncode == 2
    assert H.run(H.FREEZE, frozen, "check", "../x", "--ref", "HEAD").returncode == 2
    H.git(frozen, "rm", "-q", f"{GOLD}/MANIFEST.json")
    commit(frozen)
    p = check(frozen)
    assert p.returncode == 2 and "MANIFEST.json" in p.stderr


def bad_manifests(m):
    def with_(fn):
        x = copy.deepcopy(m)
        fn(x)
        return x
    yield "unknown field", with_(lambda x: x.update(extra=1)), "unknown field"
    yield "missing field", with_(lambda x: x.pop("scripts")), "missing field"
    yield "wrong paper", with_(lambda x: x.update(paper_id="other")), "paper_id"
    yield "wrong tag", with_(lambda x: x.update(tag="my-paper-gold-v9")), "tag"
    yield "bool version", with_(lambda x: x.update(version=True)), "version"
    yield "bad hash", with_(lambda x: x["frozen_files"][0].update(sha256="zz")), "SHA-256"
    yield "traversal", with_(lambda x: x["scripts"][0].update(path="../../etc/passwd")), "'..'"
    yield "absolute", with_(lambda x: x["modules"][0].update(path="/etc/passwd")), "absolute"
    yield "frozen not list", with_(lambda x: x.update(frozen_files={})), "must be a list"
    yield "bytes str", with_(lambda x: x["scripts"][0].update(bytes="3")), "integer"
    yield "role", with_(lambda x: x["frozen_files"][0].update(role="x")), "role"
    yield "when", with_(lambda x: x["built"].update(when="never")), "when"
    yield "runner", with_(lambda x: x["scripts"][0].update(runner="evil")), "runner"
    yield "access", with_(lambda x: x["inputs"][0].update(access="?")), "access"
    yield "not object", [], "must be an object"
    yield "origin", with_(lambda x: x["environment"].update(packages=[{"name": "a", "version": "1", "origin": "z", "imports": []}])), "origin"
    yield "surrogate", with_(lambda x: x["built"].update(python="\ud800")), "lone surrogate"


def test_check_validates_the_manifest_as_untrusted_data(frozen):
    m = manifest(frozen)
    for i, (label, bad, msg) in enumerate(bad_manifests(m)):
        path = frozen / f"bad{i}.json"
        path.write_text(json.dumps(bad), encoding="ascii")
        p = check(frozen, "--manifest", path.name)
        assert p.returncode == 2 and msg in p.stderr, (label, p.stderr)
    (frozen / "deep.json").write_text("[" * 100000)
    assert check(frozen, "--manifest", "deep.json").returncode == 2
    assert check(frozen, "--manifest", "missing.json").returncode == 2
    good = frozen / "copy.json"
    good.write_text(json.dumps(m))
    assert check(frozen, "--manifest", "copy.json").returncode == 0


def test_check_with_a_manifest_path_compares_that_manifest(frozen):
    m = manifest(frozen)
    m["scripts"][0]["sha256"] = "0" * 64
    (frozen / "m.json").write_text(json.dumps(m))
    p = check(frozen, "--manifest", "m.json")
    assert p.returncode == 1 and "script scripts/analysis/01_build.py" in p.stdout


# ------------------------------------------------------- fix round 1 --

OUT_REFUSED = [f"{GOLD}/m", "papers/my-paper/GOLD_STANDARD/m", "papers/my-paper/gold_standard_archived_2026-12-01/m",
               "papers/my-paper/Gold_Standard_x", ".git/hooks/m", ".GIT/m", "../outside", "x/../../outside"]


@pytest.mark.parametrize("out", OUT_REFUSED)
def test_item1_out_dir_is_refused_inside_the_freeze_git_or_outside_root(proj, out):
    t = freeze_without_manifest(proj)
    (proj / "papers/my-paper/gold_standard_archived_2026-12-01").mkdir()
    before = sorted(str(p) for p in proj.rglob("*") if ".git" not in p.parts[len(proj.parts):])
    p = build(proj, H.good_spec(), "--ref", t, "--out-dir", out)
    assert p.returncode == 2 and "error:" in p.stderr
    after = sorted(str(p) for p in proj.rglob("*") if ".git" not in p.parts[len(proj.parts):])
    assert [x for x in after if "spec.json" not in x] == [x for x in before if "spec.json" not in x]
    assert not (proj / ".git/hooks/m").exists() and not (proj / "papers/my-paper/GOLD_STANDARD/MANIFEST.json").is_file()


@pytest.mark.parametrize("out", ["papers/my-paper/GOLD_STANDARD/s.json", "papers/my-paper/gold_standard_archived/s.json",
                                 ".git/hooks/pre-commit", ".Git/x", "../s.json"])
def test_item1_init_out_is_refused(proj, out):
    (proj / "papers/my-paper/gold_standard_archived").mkdir()
    p = H.run(H.FREEZE, proj, "init", "my-paper", "--out", out)
    assert p.returncode == 2 and "error:" in p.stderr
    assert not (proj / ".git/hooks/pre-commit").exists() and not (proj / ".Git/x").exists()
    assert not list((proj / "papers/my-paper").rglob("s.json"))


def test_item1_symlink_into_the_freeze_is_refused_and_at_freeze_still_writes_to_the_freeze(proj):
    t = freeze_without_manifest(proj)
    (proj / "link").symlink_to(proj / GOLD)
    p = build(proj, H.good_spec(), "--ref", t, "--out-dir", "link/m")
    assert p.returncode == 2 and not (proj / GOLD / "m").exists()
    (proj / "papers/my-paper/outputs").mkdir(exist_ok=True)
    H.git(proj, "tag", "-d", t)
    assert build(proj, H.good_spec()).returncode == 0 and (proj / GOLD / "MANIFEST.json").is_file()


def test_item2_oserror_is_a_plain_error_line(proj):
    t = freeze_without_manifest(proj)
    (proj / "afile").write_text("x")
    p = build(proj, H.good_spec(), "--ref", t, "--out-dir", "afile")
    assert p.returncode == 2 and p.stderr.startswith("error:")
    p = H.run(H.FREEZE, proj, "init", "my-paper", "--out", "afile/s.json")
    assert p.returncode == 2 and p.stderr.startswith("error:")
    p = build(proj, H.good_spec(), "--ref", t, "--out-dir", "afile/sub")
    assert p.returncode == 2 and p.stderr.startswith("error:")


def test_item9_control_characters_are_rejected_everywhere(proj):
    for field in ("description", "note"):
        spec = H.good_spec()
        spec["outputs"][0][field] = "x\x1b]0;x\x07"
        p = build(proj, spec)
        assert p.returncode == 2 and "control character" in p.stderr
    for fn in (mut(lambda s: s["environment"]["system"].append("a\x85b")),
               mut(lambda s: s["scripts"][0]["args"].append("a\tb")),
               mut(lambda s: s["scripts"][0].update(description="a\nb")),
               mut(lambda s: s["inputs"][0].update(how_to_obtain="a\x7fb"))):
        p = build(proj, fn(H.good_spec()))
        assert p.returncode == 2 and "control character" in p.stderr
    assert not (proj / GOLD / "MANIFEST.json").exists()
    H.freeze(proj)
    m = manifest(proj)
    for edit in (lambda x: x["built"].update(python="\x1b]0;x\x07"),
                 lambda x: x["frozen_files"][0].update(description="a\nb"),
                 lambda x: x["skipped_files"].append("a\x01"),
                 lambda x: x["scripts"][0]["args"].append("\x1b")):
        bad = copy.deepcopy(m)
        edit(bad)
        (proj / "bad.json").write_text(json.dumps(bad))
        p = check(proj, "--manifest", "bad.json")
        assert p.returncode == 2 and "control character" in p.stderr


def test_item10_skipped_files_are_recorded_and_printed(proj):
    H.write(proj, f"{GOLD}/.hidden.csv", "x")
    H.write(proj, f"{GOLD}/sub/__pycache__/a.pyc", "x")
    p = H.run(H.FREEZE, proj, "init", "my-paper", "--out", "spec.json")
    assert "skipped" in p.stdout and ".hidden.csv" in p.stdout and "__pycache__/a.pyc" in p.stdout
    p = build(proj, H.good_spec())
    assert p.returncode == 0 and ".hidden.csv" in p.stdout and "skipped" in p.stdout
    assert manifest(proj)["skipped_files"] == [".hidden.csv", "sub/__pycache__/a.pyc"]
    md_text = (proj / GOLD / "MANIFEST.md").read_text()
    assert "## Skipped files" in md_text and ".hidden.csv" in md_text
    H.git(proj, "add", "-A", "-f")
    H.git(proj, "commit", "-q", "-m", "x")
    assert check(proj).returncode == 0


def test_item11_init_prints_and_help_shows_the_spec_format(proj):
    p = H.run(H.FREEZE, proj, "init", "my-paper", "--out", "spec.json")
    h = H.run(H.FREEZE, proj, "init", "--help")
    for out in (p.stdout, h.stdout):
        for want in ("Spec format", "source_script", "produced_at", "how_to_obtain", "access", "python_path",
                     "\"included\"", "\"external\"", "cwd", "args", "control character"):
            assert want in out, want


def test_item4_produced_at_may_not_be_a_script_a_module_or_an_included_input(proj, monkeypatch):
    spec = H.good_spec()
    spec["outputs"][0]["produced_at"] = "scripts/analysis/01_build.py"
    p = build(proj, spec)
    assert p.returncode == 2 and "is a script or an included input" in p.stderr
    spec = H.good_spec()
    spec["outputs"][0]["produced_at"] = "data/survey.csv"
    assert "is a script or an included input" in build(proj, spec).stderr
    spec = H.good_spec()
    spec["outputs"][0]["produced_at"] = "scripts/analysis/helpers.py"
    H.write(proj, "scripts/analysis/helpers.py", H.RESULTS)  # same bytes as the frozen copy, so only the rule fires
    p = build(proj, spec)
    assert p.returncode == 2 and "is a module a script imports" in p.stderr
    H.write(proj, "scripts/analysis/helpers.py", H.HELPERS_PY)
    assert not (proj / GOLD / "MANIFEST.json").exists()
    H.freeze(proj)
    m = manifest(proj)
    for target in ("scripts/analysis/01_build.py", "scripts/analysis/helpers.py", "data/survey.csv"):
        bad = copy.deepcopy(m)
        bad["frozen_files"][1]["produced_at"] = target
        (proj / "bad.json").write_text(json.dumps(bad))
        p = check(proj, "--manifest", "bad.json")
        assert p.returncode == 2 and "is a script, module or included input" in p.stderr, target


def spec_with_scripts(extra_files, source):
    spec = H.good_spec()
    spec["scripts"][0]["path"] = "scripts/analysis/01_build.py"
    return spec


def test_item6_namespace_directory_without_init_resolves_from_import(proj, monkeypatch):
    H.write(proj, "scripts/analysis/utils/helper.py", "x = 1\n")
    H.write(proj, "scripts/analysis/01_build.py", "from utils import helper\n")
    m = build_with(proj, H.good_spec(), Fake(), monkeypatch)
    assert [x["path"] for x in m["modules"]] == ["scripts/analysis/utils/helper.py"]
    assert m["environment"]["unresolved_imports"] == []
    H.write(proj, "scripts/analysis/01_build.py", "from utils import nothing\n")
    m = build_with(proj, H.good_spec(), Fake(), monkeypatch)
    assert [u["import"] for u in m["environment"]["unresolved_imports"]] == ["utils"]


def test_item6_namespace_directory_in_a_package_directory_and_subpackage(proj, monkeypatch):
    H.write(proj, "scripts/analysis/utils/sub/__init__.py", "")
    H.write(proj, "scripts/analysis/utils/sub/deep.py", "")
    H.write(proj, "scripts/analysis/01_build.py", "from utils.sub import deep\nimport utils.sub.deep\n")
    m = build_with(proj, H.good_spec(), Fake(), monkeypatch)
    assert {x["path"] for x in m["modules"]} == {"scripts/analysis/utils/sub/__init__.py", "scripts/analysis/utils/sub/deep.py"}


def test_item7_a_package_wins_over_a_module_of_the_same_name(proj, monkeypatch):
    H.write(proj, "scripts/analysis/pk.py", "")
    H.write(proj, "scripts/analysis/pk/__init__.py", "")
    H.write(proj, "scripts/analysis/01_build.py", "import pk\n")
    m = build_with(proj, H.good_spec(), Fake(), monkeypatch)
    assert [x["path"] for x in m["modules"]] == ["scripts/analysis/pk/__init__.py"]


def test_item8_from_dot_import_unresolved_is_reported_unless_the_directory_is_a_package(proj, monkeypatch):
    H.write(proj, "scripts/analysis/01_build.py", "from . import nothing\nfrom . import helpers\nfrom . import *\n")
    m = build_with(proj, H.good_spec(), Fake(), monkeypatch)
    un = m["environment"]["unresolved_imports"]
    assert [u["import"] for u in un] == [".nothing"] and un[0]["imported_by"] == ["scripts/analysis/01_build.py"]
    assert "relative import" in un[0]["reason"]
    assert [x["path"] for x in m["modules"]] == ["scripts/analysis/helpers.py"]
    H.write(proj, "scripts/analysis/__init__.py", "")
    m = build_with(proj, H.good_spec(), Fake(), monkeypatch)
    assert m["environment"]["unresolved_imports"] == []


def test_nits_how_to_obtain_and_description_are_separated(proj):
    spec = H.good_spec()
    spec["inputs"].append({"path": "data/big.csv", "access": "external", "how_to_obtain": "download it",
                           "description": "the large file"})
    assert build(proj, spec).returncode == 0
    assert "download it; the large file" in (proj / GOLD / "MANIFEST.md").read_text()
