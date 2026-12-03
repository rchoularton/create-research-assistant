"""scripts/audit/consistency_check.py: plan, check and report. Offline, tmp_path only."""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from conftest import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts" / "audit" / "consistency_check.py"
sys.path.insert(0, str(REPO_ROOT / "scripts" / "audit"))
import consistency_check as CC  # noqa: E402

DAY = "2026-12-03"
RUN = f"outputs/consistency_check/{DAY}"


def run(root, *args):
    p = subprocess.run([sys.executable, str(SCRIPT), "--root", str(root), *args],
                       capture_output=True, text=True, encoding="utf-8")
    return p.returncode, p.stdout, p.stderr


def make_paper(root, pid, drafts=None, gold=None):
    d = root / "papers" / pid
    (d / "drafts").mkdir(parents=True)
    (d / "STATUS.md").write_text("---\npaper_id: %s\n---\n" % pid, encoding="utf-8")
    for name, text in (drafts or {}).items():
        (d / "drafts" / name).write_text(text, encoding="utf-8")
    for name, text in (gold or {}).items():
        (d / "gold_standard").mkdir(exist_ok=True)
        (d / "gold_standard" / name).write_text(text, encoding="utf-8")
    return d


@pytest.fixture
def proj(tmp_path):
    make_paper(tmp_path, "paper-a", {"a.md": "sample size n = 120\n"}, {"table.csv": "n,120\n"})
    make_paper(tmp_path, "paper-b", {"b.md": "sample size n = 118\n"})
    return tmp_path


def plan(root, *extra):
    return run(root, "plan", "--date", DAY, *extra)


def load_plan(root):
    return json.loads((root / RUN / "plan.json").read_text(encoding="utf-8"))


def set_config(root, text):
    (root / "research-config.yml").write_text(text, encoding="utf-8")


# ------------------------------------------------------------------ plan -----

def test_plan_defaults_and_summary(proj):
    rc, out, err = plan(proj)
    assert rc == 0, err
    p = load_plan(proj)
    assert [x["paper_id"] for x in p["papers"]] == ["paper-a", "paper-b"]
    assert p["dimensions"] == ["terminology", "statistics", "framing"]
    assert p["config"]["found"] is False and p["config"]["statistics_reference"] == "default" \
        and p["config"]["terminology_reference"] == "default"
    # default canonical: paper-a's non-empty gold standard, statistics only
    assert [(c["path"], c["covers"]) for c in p["canonical"]] == [("papers/paper-a/gold_standard", "statistics")]
    assert p["canonical"][0]["origin"] == "default" and "[default]" in out
    stats = next(a for a in p["analysts"] if a["dimension"] == "statistics")
    term = next(a for a in p["analysts"] if a["dimension"] == "terminology")
    assert len(stats["inputs"]["canonical_sources"]) == 1 and term["inputs"]["canonical_sources"] == []
    assert p["total_bytes"] > 0 and f"{p['total_bytes']:,}" in out
    assert "no research-config.yml" in out and "no chunking" in out
    assert "model opus" in out and "model sonnet" in out
    assert (proj / RUN / "results").is_dir()


def test_models_match_the_model_policy():
    import re
    text = (REPO_ROOT / ".claude" / "lib" / "model-policy.mjs").read_text(encoding="utf-8")
    aliases = dict(re.findall(r"(\w+):\s*'(\w+)'", re.search(r"ALIASES = \{(.*?)\}", text).group(1)))
    efforts = dict(re.findall(r"(\w+):\s*\{ model: '\w+',\s+effort: '(\w+)'", text))
    for dim, (tier, model, effort) in CC.ANALYST_ROUTE.items():
        assert aliases[tier] == model and efforts[tier] == effort, dim
    assert CC.ANALYST_ROUTE["terminology"][1] == "sonnet"
    assert CC.ANALYST_ROUTE["statistics"][1] == CC.ANALYST_ROUTE["framing"][1] == "opus"


@pytest.mark.parametrize("flags,dims", [
    (["--terms"], ["terminology"]), (["--stats"], ["statistics"]),
    (["--all"], ["terminology", "statistics", "framing"]),
    (["--terms", "--stats"], ["terminology", "statistics"]), ([], ["terminology", "statistics", "framing"])])
def test_dimension_flags(proj, flags, dims):
    assert plan(proj, *flags)[0] == 0
    assert load_plan(proj)["dimensions"] == dims


def test_focus_paper_still_reads_every_paper(proj):
    assert plan(proj, "paper-b")[0] == 0
    p = load_plan(proj)
    assert p["focus"] == "paper-b" and len(p["papers"]) == 2


def test_unknown_paper_id(proj):
    rc, _, err = plan(proj, "nope")
    assert rc == 2 and "unknown paper id 'nope'" in err


def test_folder_without_status_is_not_a_paper(proj):
    (proj / "papers" / "notes" / "drafts").mkdir(parents=True)
    (proj / "papers" / "notes" / "drafts" / "x.md").write_text("x", encoding="utf-8")
    assert plan(proj, "notes")[0] == 2


def test_fewer_than_two_papers_with_drafts(tmp_path):
    make_paper(tmp_path, "paper-a", {"a.md": "x"})
    make_paper(tmp_path, "paper-b")
    rc, _, err = plan(tmp_path)
    assert rc == 2 and "two or more papers" in err and "found 1" in err and "paper-b: no draft" in err
    assert not (tmp_path / RUN / "plan.json").exists()


def test_focus_paper_without_draft(proj):
    make_paper(proj, "paper-c")
    rc, _, err = plan(proj, "paper-c")
    assert rc == 2 and "paper-c" in err and "no draft" in err


def test_no_papers_folder(tmp_path):
    rc, _, err = plan(tmp_path)
    assert rc == 2 and "papers/" in err


def test_papers_without_drafts_are_listed_as_skipped(proj):
    make_paper(proj, "paper-c")
    rc, out, _ = plan(proj)
    assert rc == 0 and "skipped paper-c" in out
    assert load_plan(proj)["skipped"][0]["paper_id"] == "paper-c"


def test_draft_selection_newest_md_beats_newer_docx(proj):
    d = proj / "papers" / "paper-a" / "drafts"
    old, new = d / "v1.md", d / "v2.md"
    old.write_text("old", encoding="utf-8")
    new.write_text("new", encoding="utf-8")
    docx = d / "z.docx"
    docx.write_bytes(b"PK")
    os.utime(d / "a.md", (1000, 1000))
    os.utime(old, (2000, 2000))
    os.utime(new, (3000, 3000))
    os.utime(docx, (9000, 9000))
    rc, out, _ = plan(proj)
    assert rc == 0
    a = load_plan(proj)["papers"][0]
    assert a["draft"] == "papers/paper-a/drafts/v2.md" and a["needs_conversion"] is False
    assert a["newer_not_chosen"] == ["z.docx"] and "newer file(s) not chosen: z.docx" in out


def test_newest_means_mtime_not_version_in_the_name(proj):
    d = proj / "papers" / "paper-a" / "drafts"
    (d / "paper_v9.md").write_text("nine", encoding="utf-8")
    (d / "paper_v10.md").write_text("ten", encoding="utf-8")
    os.utime(d / "a.md", (1, 1))
    os.utime(d / "paper_v9.md", (5000, 5000))
    os.utime(d / "paper_v10.md", (4000, 4000))
    plan(proj)
    assert load_plan(proj)["papers"][0]["draft"].endswith("paper_v9.md")


def test_mtime_tie_goes_to_the_later_name(proj):
    d = proj / "papers" / "paper-a" / "drafts"
    (d / "b.md").write_text("bb", encoding="utf-8")
    for n in ("a.md", "b.md"):
        os.utime(d / n, (7000, 7000))
    plan(proj)
    assert load_plan(proj)["papers"][0]["draft"].endswith("b.md")


def test_docx_and_pdf_fallback_needs_conversion(proj):
    d = proj / "papers" / "paper-b" / "drafts"
    (d / "b.md").unlink()
    (d / "x.docx").write_bytes(b"PKdocx")
    (d / "y.pdf").write_bytes(b"%PDF")
    os.utime(d / "x.docx", (1000, 1000))
    os.utime(d / "y.pdf", (2000, 2000))
    (d / "~$lock.docx").write_bytes(b"lock")
    rc, out, _ = plan(proj)
    b = load_plan(proj)["papers"][1]
    assert rc == 0 and b["draft"].endswith("y.pdf") and b["needs_conversion"] and b["read_path"] is None
    assert "NEEDS CONVERSION" in out and "Ready to dispatch: NO" in out and load_plan(proj)["ready"] is False
    md = proj / "converted.md"
    md.write_text("converted text", encoding="utf-8")
    rc, out, _ = plan(proj, "--converted", f"paper-b={md}")
    b = load_plan(proj)["papers"][1]
    assert rc == 0 and b["read_path"] == "converted.md" and b["draft"].endswith("y.pdf")
    assert load_plan(proj)["ready"] is True and "Ready to dispatch: yes" in out


def test_empty_and_hidden_drafts_are_ignored(proj):
    d = proj / "papers" / "paper-b" / "drafts"
    (d / "empty.md").write_text("", encoding="utf-8")
    (d / ".hidden.md").write_text("zzz", encoding="utf-8")
    os.utime(d / "b.md", (1, 1))
    plan(proj)
    assert load_plan(proj)["papers"][1]["draft"].endswith("b.md")


def test_draft_override(proj):
    other = proj / "papers" / "paper-a" / "drafts" / "alt.md"
    other.write_text("alt", encoding="utf-8")
    rc, out, _ = plan(proj, "--draft", "paper-a=papers/paper-a/drafts/alt.md")
    a = load_plan(proj)["papers"][0]
    assert rc == 0 and a["draft"].endswith("alt.md") and a["chosen_by"] == "override" and "(override)" in out


@pytest.mark.parametrize("arg,msg", [
    ("paper-a=missing.md", "file not found"), ("ghost=papers/paper-a/drafts/a.md", "unknown paper id"),
    ("paper-a", "needs paper-id=path"), ("paper-a=", "needs paper-id=path"),
    ("paper-a=papers/paper-a/notes.txt", "must be .md, .docx or .pdf")])
def test_bad_overrides(proj, arg, msg):
    (proj / "papers" / "paper-a" / "notes.txt").write_text("x", encoding="utf-8")
    rc, _, err = plan(proj, "--draft", arg)
    assert rc == 2 and msg in err


def test_bad_converted(proj):
    rc, _, err = plan(proj, "--converted", "paper-a=papers/paper-a/drafts/a.md")
    assert rc == 2 and "already Markdown" in err


def test_bad_date(proj):
    for d in ("2026-13-45", "12/03/2026"):
        rc, _, err = run(proj, "plan", "--date", d)
        assert rc == 2 and "--date" in err


def test_replan_with_only_a_plan_reuses_and_clears_the_folder(proj):
    plan(proj)
    (proj / RUN / "stray.txt").write_text("keep", encoding="utf-8")
    rc, out, _ = plan(proj)
    assert rc == 0 and load_plan(proj)["run_dir"] == RUN and "holds only an earlier plan" in out
    assert (proj / RUN / "stray.txt").exists()


def test_replan_after_results_uses_the_next_free_folder_and_keeps_the_old_results(proj):
    plan(proj)
    put(proj, "terminology", [])
    rc, out, _ = plan(proj)
    assert rc == 0 and f"{RUN}-2" in out and "already holds results" in out
    assert (proj / RUN / "results" / "terminology.json").is_file()  # untouched
    assert json.loads((proj / (RUN + "-2") / "plan.json").read_text(encoding="utf-8"))["run_dir"] == RUN + "-2"
    (proj / (RUN + "-2") / "findings.json").write_text("{}", encoding="utf-8")
    rc, out, _ = plan(proj)
    assert f"{RUN}-3" in out
    # a third plan with only a plan in -3 reuses -3
    rc, out, _ = plan(proj)
    assert f"{RUN}-3" in out and not (proj / (RUN + "-4")).exists()


# --------------------------------------------------------------- config ------

CFG_OK = """
domain:
  key_terms: ["response rate", "sample size"]
consistency:
  canonical_sources:
    - "refs/terms.md"
    - {path: "refs/stats", covers: statistics, note: "frozen tables"}
    - {path: "refs/both.csv"}
"""


def make_refs(root):
    (root / "refs" / "stats").mkdir(parents=True)
    (root / "refs" / "terms.md").write_text("terms", encoding="utf-8")
    (root / "refs" / "stats" / "t.csv").write_text("a,1\n", encoding="utf-8")
    (root / "refs" / "both.csv").write_text("b,2\n", encoding="utf-8")


def test_config_entries_string_mapping_and_default_covers(proj):
    make_refs(proj)
    set_config(proj, CFG_OK)
    rc, out, err = plan(proj)
    assert rc == 0, err
    p = load_plan(proj)
    got = {c["path"]: (c["covers"], c["note"], c["origin"]) for c in p["canonical"]}
    assert got == {"refs/terms.md": ("both", "", "configured"),
                   "refs/stats": ("statistics", "frozen tables", "configured"),
                   "refs/both.csv": ("both", "", "configured")}
    by = {a["dimension"]: [s["path"] for s in a["inputs"]["canonical_sources"]] for a in p["analysts"]}
    assert by["terminology"] == ["refs/terms.md", "refs/both.csv"]
    assert by["statistics"] == ["refs/terms.md", "refs/stats", "refs/both.csv"]
    assert by["framing"] == []
    # both dimensions are covered by configured entries: no default gold standard, no key_terms
    assert p["config"]["statistics_reference"] == p["config"]["terminology_reference"] == "configured"
    assert next(a for a in p["analysts"] if a["dimension"] == "terminology")["inputs"]["key_terms"] == []
    assert "3 canonical source(s)" in out and "[configured]" in out


def test_default_key_terms_reach_the_terminology_analyst(proj):
    set_config(proj, CFG_OK.split("consistency:")[0])
    rc, out, _ = plan(proj)
    t = next(a for a in load_plan(proj)["analysts"] if a["dimension"] == "terminology")
    assert rc == 0 and t["inputs"]["key_terms"] == ["response rate", "sample size"]
    assert "domain.key_terms (2 term(s))" in out


@pytest.mark.parametrize("cfg", ["", "consistency:\n  canonical_sources: []\n", "consistency:\n", "domain: {}\n"])
def test_empty_or_absent_list_uses_defaults(proj, cfg):
    set_config(proj, cfg)
    rc, out, _ = plan(proj)
    c = load_plan(proj)["config"]
    assert rc == 0 and c["statistics_reference"] == c["terminology_reference"] == "default"
    assert "Statistics reference: default" in out and "Terminology reference: default" in out


def test_defaults_are_per_dimension_terminology_only_config(proj):
    """A configured terminology source must not stop the gold standard being the statistics default."""
    make_refs(proj)
    set_config(proj, 'domain:\n  key_terms: ["x"]\nconsistency:\n  canonical_sources: [{path: refs/terms.md, covers: terminology}]\n')
    assert plan(proj)[0] == 0
    p = load_plan(proj)
    assert p["config"]["terminology_reference"] == "configured" and p["config"]["statistics_reference"] == "default"
    origins = {c["path"]: c["origin"] for c in p["canonical"]}
    assert origins == {"refs/terms.md": "configured", "papers/paper-a/gold_standard": "default"}
    by = {a["dimension"]: a["inputs"] for a in p["analysts"]}
    assert [s["path"] for s in by["statistics"]["canonical_sources"]] == ["papers/paper-a/gold_standard"]
    assert [s["path"] for s in by["terminology"]["canonical_sources"]] == ["refs/terms.md"]
    assert by["terminology"]["key_terms"] == []  # a configured terminology source replaces key_terms


def test_defaults_are_per_dimension_statistics_only_config(proj):
    make_refs(proj)
    set_config(proj, 'domain:\n  key_terms: ["alpha"]\nconsistency:\n  canonical_sources: [{path: refs/stats, covers: statistics}]\n')
    assert plan(proj)[0] == 0
    p = load_plan(proj)
    assert p["config"]["statistics_reference"] == "configured" and p["config"]["terminology_reference"] == "default"
    by = {a["dimension"]: a["inputs"] for a in p["analysts"]}
    assert [s["path"] for s in by["statistics"]["canonical_sources"]] == ["refs/stats"]
    assert by["terminology"]["key_terms"] == ["alpha"] and by["terminology"]["canonical_sources"] == []


def test_empty_gold_standard_is_not_canonical(proj):
    make_paper(proj, "paper-c", {"c.md": "x"})
    (proj / "papers" / "paper-c" / "gold_standard").mkdir()
    (proj / "papers" / "paper-c" / "gold_standard" / ".gitkeep").write_text("", encoding="utf-8")
    plan(proj)
    assert [c["path"] for c in load_plan(proj)["canonical"]] == ["papers/paper-a/gold_standard"]


def test_missing_canonical_path_is_named(proj):
    set_config(proj, 'consistency:\n  canonical_sources: ["nope/here.md", {path: "also/gone"}]\n')
    rc, _, err = plan(proj)
    assert rc == 2 and "nope/here.md" in err and "also/gone" in err
    assert not (proj / RUN / "plan.json").exists()


def test_absolute_and_tilde_paths(proj, tmp_path_factory, monkeypatch):
    out = tmp_path_factory.mktemp("elsewhere")
    (out / "canon.md").write_text("abc", encoding="utf-8")
    home = tmp_path_factory.mktemp("home")
    (home / "t.md").write_text("zz", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    set_config(proj, f'consistency:\n  canonical_sources: ["{out / "canon.md"}", "~/t.md"]\n')
    rc = CC.main(["--root", str(proj), "plan", "--date", DAY])  # in process: HOME is patched here only
    assert rc == 0
    paths = [c["path"] for c in load_plan(proj)["canonical"]]
    assert paths == [(out / "canon.md").resolve().as_posix(), (home / "t.md").resolve().as_posix()]


@pytest.mark.parametrize("cfg,msg", [
    ("consistency: 3\n", "consistency must be a mapping"),
    ("consistency:\n  canonical_sources: nope\n", "must be a list"),
    ("consistency:\n  canonical_sources: [5]\n", "must be a path string or a mapping"),
    ("consistency:\n  canonical_sources: ['']\n", "empty path"),
    ("consistency:\n  canonical_sources: [{covers: both}]\n", "path is required"),
    ("consistency:\n  canonical_sources: [{path: x, covers: sometimes}]\n", "covers must be one of"),
    ("consistency:\n  canonical_sources: [{path: x, cover: both}]\n", "unknown key(s) cover"),
    ("consistency:\n  canonical_sources: [{path: x, note: [1]}]\n", "note must be a string"),
    ("consistency:\n  other: 1\n", "not a known key"),
    ("domain:\n  key_terms: [1, 2]\n", "key_terms must be a list of strings"),
    ("domain: 5\n", "domain must be a mapping"),
    ("- a\n- b\n", "must be a mapping at the top level"),
    ("a: [unclosed\n", "cannot be read")])
def test_malformed_config(proj, cfg, msg):
    set_config(proj, cfg)
    rc, _, err = plan(proj)
    assert rc == 2 and msg in err


def test_all_config_errors_are_reported_together(proj):
    set_config(proj, "consistency:\n  canonical_sources: [5, {path: x, covers: q}]\n")
    rc, _, err = plan(proj)
    assert rc == 2 and err.count("error:") == 2


# ----------------------------------------------------------------- check -----

def finding(**kw):
    f = {"title": "sample size", "severity": "medium",
         "papers": [{"paper_id": "paper-a", "value": "n = 120", "location": "Methods"},
                    {"paper_id": "paper-b", "value": "n = 118", "location": "Methods"}],
         "canonical": None, "explanation": "The papers differ.", "suggestion": ""}
    f.update(kw)
    return f


def put(root, dim, findings, **extra):
    path = root / RUN / "results" / f"{dim}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"dimension": dim, "findings": findings, **extra}), encoding="utf-8")
    return path


def check(root):
    return run(root, "check", "--run-dir", RUN)


def findings_json(root):
    return json.loads((root / RUN / "findings.json").read_text(encoding="utf-8"))


HIGH = dict(severity="high", canonical={"value": "n = 120", "source": "papers/paper-a/gold_standard/table.csv"})


@pytest.fixture
def planned(proj):
    assert plan(proj)[0] == 0
    return proj


def test_check_all_valid(planned):
    put(planned, "terminology", [finding(title="response rate", severity="low")])
    put(planned, "statistics", [finding(**HIGH), finding(title="other")])
    put(planned, "framing", [])
    rc, out, _ = check(planned)
    assert rc == 0 and "terminology: ok, 1 finding(s)" in out and "framing: ok, 0 finding(s)" in out
    f = findings_json(planned)
    assert [x["id"] for x in f["dimensions"]["statistics"]["findings"]] == ["S1", "S2"]
    assert f["dimensions"]["terminology"]["findings"][0]["id"] == "T1"


def test_check_missing_file_exits_1_but_keeps_valid_dimensions(planned):
    put(planned, "terminology", [])
    put(planned, "statistics", [])
    rc, out, _ = check(planned)
    f = findings_json(planned)
    assert rc == 1 and "framing: NOT COMPLETED (missing)" in out
    assert f["dimensions"]["framing"] == {"status": "not_run", "reason": "missing",
                                          "errors": [f"no result file at {RUN}/results/framing.json"]}
    assert f["dimensions"]["terminology"]["status"] == "ran"


def test_check_malformed_json(planned):
    for d in ("terminology", "statistics", "framing"):
        put(planned, d, [])
    (planned / RUN / "results" / "framing.json").write_text("{not json", encoding="utf-8")
    rc, out, _ = check(planned)
    assert rc == 1 and "framing: NOT COMPLETED (invalid)" in out and "not valid JSON" in out


def test_one_bad_finding_rejects_the_whole_file(planned):
    for d in ("terminology", "framing"):
        put(planned, d, [])
    put(planned, "statistics", [finding(), finding(severity="critical")])
    rc, out, _ = check(planned)
    f = findings_json(planned)
    assert rc == 1 and "finding 2, field severity: must be one of high, medium, low" in out
    assert f["dimensions"]["statistics"]["status"] == "not_run" and "findings" not in f["dimensions"]["statistics"]


@pytest.mark.parametrize("mut,msg", [
    ({"severity": "Severe"}, "field severity: must be one of"),
    ({"severity": None}, "field severity: must be one of"),
    ({"title": ""}, "field title: is required"),
    ({"explanation": 3}, "field explanation: must be a string"),
    ({"suggestion": 3}, "field suggestion: must be a string"),
    ({"extra": 1}, "field extra: unknown field(s)"),
    ({"papers": []}, "field papers: must be a non-empty list"),
    ({"papers": "x"}, "field papers: must be a non-empty list"),
    ({"papers": [{"paper_id": "paper-a", "value": "n", "location": "m"}]}, "needs at least two papers"),
    ({"papers": [{"paper_id": "paper-a", "value": "n", "location": "m"}] * 2}, "needs at least two papers"),
    ({"papers": [{"paper_id": "ghost", "value": "n", "location": "m"},
                 {"paper_id": "paper-a", "value": "n", "location": "m"}]}, "is not a paper in the plan"),
    ({"papers": [{"paper_id": "paper-a", "value": "", "location": "m"},
                 {"paper_id": "paper-b", "value": "n", "location": "m"}]}, "field value: is required"),
    ({"papers": [{"paper_id": "paper-a", "value": "n", "location": "", "x": 1},
                 {"paper_id": "paper-b", "value": "n", "location": "m"}]}, "field location: is required"),
    ({"papers": ["x", "y"]}, "must be an object"),
    ({"severity": "high"}, "field severity: high means it contradicts a canonical source"),
    ({"canonical": {"value": "1", "source": "s"}}, "field severity: medium means no canonical source settles it"),
    ({"canonical": {"value": "1"}, "severity": "low"}, "field canonical: must be null or an object"),
    ({"canonical": "n = 120", "severity": "low"}, "field canonical: must be null or an object")])
def test_finding_validation(planned, mut, msg):
    put(planned, "terminology", [])
    put(planned, "framing", [])
    put(planned, "statistics", [finding(**mut)])
    rc, out, _ = check(planned)
    assert rc == 1 and msg in out, out


def test_one_paper_plus_canonical_is_enough(planned):
    for d in ("terminology", "framing"):
        put(planned, d, [])
    one = finding(papers=[finding()["papers"][1]], **HIGH)
    put(planned, "statistics", [one])
    assert check(planned)[0] == 0


def test_canonical_value_without_a_canonical_source_is_rejected(planned):
    put(planned, "statistics", [])
    put(planned, "framing", [])
    put(planned, "terminology", [finding(**HIGH)])  # no canonical source covers terminology by default
    rc, out, _ = check(planned)
    assert rc == 1 and "no canonical source covering terminology" in out


@pytest.mark.parametrize("body,msg", [
    ([], "must be a JSON object"),
    ({"dimension": "framing", "findings": []}, "field dimension: must be 'statistics'"),
    ({"dimension": "statistics"}, "field findings: must be a list"),
    ({"dimension": "statistics", "findings": [], "note": "x"}, "unknown top-level field"),
])
def test_top_level_validation(planned, body, msg):
    put(planned, "terminology", [])
    put(planned, "framing", [])
    (planned / RUN / "results" / "statistics.json").write_text(json.dumps(body), encoding="utf-8")
    rc, out, _ = check(planned)
    assert rc == 1 and msg in out


def test_check_without_a_plan(tmp_path):
    rc, _, err = run(tmp_path, "check", "--run-dir", RUN)
    assert rc == 1 and "plan stage" in err


def test_check_rerun_deletes_its_own_earlier_output(planned):
    for d in ("terminology", "statistics", "framing"):
        put(planned, d, [])
    assert check(planned)[0] == 0
    (planned / RUN / "results" / "framing.json").unlink()
    assert check(planned)[0] == 1
    assert findings_json(planned)["dimensions"]["framing"]["status"] == "not_run"


def test_only_selected_dimensions_are_expected(proj):
    plan(proj, "--terms")
    put(proj, "terminology", [])
    rc, out, _ = check(proj)
    assert rc == 0 and "statistics" not in out


def test_run_dir_outside_the_run_base_is_refused(proj):
    rc, _, err = run(proj, "check", "--run-dir", "papers")
    assert rc == 1


# ---------------------------------------------------------------- report -----

def report(root, *extra):
    return run(root, "report", "--run-dir", RUN, "--date", DAY, *extra)


@pytest.fixture
def checked(planned):
    put(planned, "terminology", [finding(title="response rate", severity="low")])
    put(planned, "statistics", [
        finding(title="low one", severity="low"),
        finding(title="high one", **HIGH),
        finding(title="only b and c", papers=[
            {"paper_id": "paper-b", "value": "61%", "location": "Results"},
            {"paper_id": "paper-b", "value": "62%", "location": "Abstract"}], severity="high",
            canonical={"value": "61%", "source": "papers/paper-a/gold_standard/table.csv"})])
    put(planned, "framing", [])
    assert check(planned)[0] == 0
    return planned


def test_report_content_and_order(checked):
    rc, out, _ = report(checked)
    assert rc == 0 and "papers/consistency_check_2026-12-03.md" in out
    text = (checked / "papers" / f"consistency_check_{DAY}.md").read_text(encoding="utf-8")
    for needle in (
                   "# Consistency Check Report", "## Papers and drafts read", "papers/paper-a/drafts/a.md",
                   "## Canonical sources read", "papers/paper-a/gold_standard", "- Ran: terminology, statistics, framing",
                   "- Not run: none", "| statistics | 2 | 0 | 1 | 3 |", "## Framing findings", "No findings.",
                   "analyst findings, not verified results"):
        assert needle in text, needle
    assert "Cross-Paper References" not in text
    assert "| `papers/paper-a/gold_standard` | statistics | default |" in text
    assert text.index("### S2 [high]") < text.index("### S3 [high]") < text.index("### S1 [low]")
    assert text.index("## Terminology findings") < text.index("## Statistics findings") < text.index("## Framing findings")
    assert '"n = 120" (Methods)' in text


def test_report_never_overwrites(checked):
    for n in (1, 2, 3):
        assert report(checked)[0] == 0
    names = sorted(p.name for p in (checked / "papers").glob("consistency_check_*.md"))
    assert names == ["consistency_check_2026-12-03-2.md", "consistency_check_2026-12-03-3.md",
                     "consistency_check_2026-12-03.md"]
    first = (checked / "papers" / names[2]).read_text(encoding="utf-8")
    assert "# Consistency Check Report" in first


def test_report_focus_filters_and_writes_the_paper_copy(checked):
    stats = json.loads((checked / RUN / "results" / "statistics.json").read_text(encoding="utf-8"))
    put(checked, "statistics", stats["findings"] + [finding(title="only a", papers=[
        {"paper_id": "paper-a", "value": "x", "location": "l"}], **HIGH)])
    assert check(checked)[0] == 0
    rc, out, _ = report(checked, "--focus", "paper-a")
    assert rc == 0
    mine = (checked / "papers" / "paper-a" / "reviews" / f"consistency_check_{DAY}.md").read_text(encoding="utf-8")
    assert "findings involving `paper-a`" in mine and "### S3" not in mine and "### S2" in mine and "### S4" in mine
    full = (checked / "papers" / f"consistency_check_{DAY}.md").read_text(encoding="utf-8")
    assert "### S3" in full
    rc, out, _ = report(checked, "--focus", "paper-a")
    assert (checked / "papers" / "paper-a" / "reviews" / f"consistency_check_{DAY}-2.md").is_file()


def test_report_focus_unknown_paper(checked):
    assert report(checked, "--focus", "ghost")[0] == 1


def test_report_focus_must_match_a_focused_plan(proj):
    plan(proj, "paper-a")
    for d in ("terminology", "statistics", "framing"):
        put(proj, d, [])
    check(proj)
    rc, _, err = report(proj, "--focus", "paper-b")
    assert rc == 1 and "planned for 'paper-a'" in err
    assert report(proj, "--focus", "paper-a")[0] == 0


def test_report_states_dimensions_not_run(planned):
    put(planned, "terminology", [finding()])
    put(planned, "statistics", [])
    assert check(planned)[0] == 1
    assert report(planned)[0] == 0
    text = (planned / "papers" / f"consistency_check_{DAY}.md").read_text(encoding="utf-8")
    assert "- Not run: framing (missing)" in text and "This run is incomplete" in text
    assert "| framing | not run | not run | not run | not run |" in text and "Not run (missing)." in text


def test_report_refuses_when_nothing_ran(planned):
    assert check(planned)[0] == 1
    rc, _, err = report(planned)
    assert rc == 1 and "nothing to report" in err
    assert not list((planned / "papers").glob("consistency_check_*.md"))


def test_report_needs_a_check_first(planned):
    rc, _, err = report(planned)
    assert rc == 1 and "check stage" in err


def test_report_refuses_a_result_changed_after_check(checked):
    put(checked, "framing", [finding(title="late")])
    rc, _, err = report(checked)
    assert rc == 1 and "changed after the check stage" in err


def test_report_refuses_findings_from_another_plan(checked):
    pj = checked / RUN / "plan.json"
    pj.write_text(pj.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    rc, _, err = report(checked)
    assert rc == 1 and "different plan" in err


def test_non_ascii_and_line_separators_in_quoted_values(planned):
    nasty = "résumé – ± 1.5 # Injected heading | a |\u0085end\nline2"
    papers = [{"paper_id": "paper-a", "value": nasty, "location": "Section §3 x"},
              {"paper_id": "paper-b", "value": "plain", "location": "Methods"}]
    put(planned, "terminology", [finding(papers=papers, title="t itle")])
    put(planned, "statistics", [])
    put(planned, "framing", [])
    assert check(planned)[0] == 0
    raw = (planned / RUN / "findings.json").read_bytes()
    assert raw.isascii()  # ensure_ascii=True
    assert report(planned)[0] == 0
    text = (planned / "papers" / f"consistency_check_{DAY}.md").read_text(encoding="utf-8")
    assert "résumé" in text and "±" in text
    for ch in (" ", " ", "\u0085"):
        assert ch not in text
    assert "\\u2028" in text
    # the text splits on \n only; the quoted value cannot start a heading
    assert not any(line.startswith("# Injected") or line.startswith("| a |") for line in text.split("\n"))


def test_script_never_writes_to_a_draft_or_gold_standard(checked):
    before = {p: p.read_bytes() for p in (checked / "papers").rglob("*") if p.is_file()}
    report(checked, "--focus", "paper-a")
    for p, b in before.items():
        assert p.read_bytes() == b


# ------------------------------------------------------------ quote check ----

def set_draft(root, pid, text):
    """Edit a draft and plan again (a draft changed after the plan is refused by check)."""
    import shutil
    (root / "papers" / pid / "drafts" / ("a.md" if pid == "paper-a" else "b.md")).write_text(text, encoding="utf-8")
    shutil.rmtree(root / RUN / "results", ignore_errors=True)
    (root / RUN / "findings.json").unlink(missing_ok=True)
    assert plan(root)[0] == 0


def one_quote(value, pid="paper-a"):
    return finding(papers=[{"paper_id": pid, "value": value, "location": "Methods"},
                           {"paper_id": "paper-b", "value": "n = 118", "location": "Methods"}])


def qc(root, value):
    put(root, "terminology", [])
    put(root, "framing", [])
    put(root, "statistics", [one_quote(value)])
    rc, out, _ = check(root)
    assert rc == 0, out
    f = findings_json(root)["dimensions"]["statistics"]["findings"][0]
    return f["papers"][0]["quote_found"], f["quote_check"], out


def test_quote_found_and_not_found(planned):
    assert qc(planned, "n = 120")[:2] == (True, "all_found")
    found, status, out = qc(planned, "n = 999")
    assert (found, status) == (False, "some_missing") and "1 finding(s) with a quote not found in the draft (1 quote(s))" in out


def test_quote_check_statuses(planned):
    put(planned, "terminology", [])
    put(planned, "framing", [])
    miss = [{"paper_id": "paper-a", "value": "nope", "location": "l"},
            {"paper_id": "paper-b", "value": "also nope", "location": "l"}]
    put(planned, "statistics", [finding(papers=miss)])
    assert check(planned)[0] == 0  # not found never invalidates or drops the finding
    f = findings_json(planned)["dimensions"]["statistics"]["findings"]
    assert len(f) == 1 and f[0]["quote_check"] == "none_found"


@pytest.mark.parametrize("draft,value", [
    ("Sample SIZE n = 120", "sample size N = 120"),                 # case-fold
    ("sample   size\n\tn = 120", "sample size n = 120"),         # whitespace runs, NBSP, newline
    ("a **bold** and _italic_ and `code` term", "a bold and italic and code term"),  # emphasis
    ("the ﬁrst result, 1⁄2", "the first result, 1⁄2"),  # NFKC ligature
    ("value x y z", "value x y z"),                         # U+2028 / U+2029 in the draft
    ("café résumé ± 2", "CAFÉ RÉSUMÉ ± 2"),  # non-ASCII
])
def test_quote_found_only_after_each_normalisation(planned, draft, value):
    set_draft(planned, "paper-a", draft + "\n")
    found, status, _ = qc(planned, value)
    assert found is True and status == "all_found"


def test_normalisation_unit():
    assert CC.normalise("**Bold** _x_ `y`  z") == "bold x y z"
    assert CC.normalise("ﬁ") == "fi" and CC.normalise("A  B\n\nC") == "a b c"
    assert CC.normalise("n=120") != CC.normalise("n = 120")  # no fuzzy matching


def test_quote_spanning_a_line_break(planned):
    set_draft(planned, "paper-a", "the response\nrate was high\n")
    assert qc(planned, "the response rate was high")[:2] == (True, "all_found")
    set_draft(planned, "paper-a", "the response\n\n- rate was high\n")
    assert qc(planned, "the response rate was high")[0] is False  # a list marker is not whitespace


def test_near_miss_is_not_matched(planned):
    assert qc(planned, "sample size n = 12")[0] is False  # 12 is the start of 120, not the number
    assert qc(planned, "sample sizes n = 120")[0] is False
    assert qc(planned, "sample size n = 120")[0] is True


def test_u2028_and_non_ascii_inside_the_value(planned):
    set_draft(planned, "paper-a", "résumé a b – end\n")
    assert qc(planned, "RÉSUMÉ a b – end")[:2] == (True, "all_found")


@pytest.mark.parametrize("value", ["", "   ", " \n", "**", "`_`"])
def test_empty_or_marker_only_value_never_matches(planned, value):
    set_draft(planned, "paper-a", "text ** with `_` markers\n")
    put(planned, "terminology", [])
    put(planned, "framing", [])
    papers = [{"paper_id": "paper-a", "value": value or "x", "location": "l"},
              {"paper_id": "paper-b", "value": "n = 118", "location": "l"}]
    if value.strip():
        put(planned, "statistics", [finding(papers=papers[:1] + papers[1:])])
        papers[0]["value"] = value
        put(planned, "statistics", [finding(papers=papers)])
        assert check(planned)[0] == 0
        e = findings_json(planned)["dimensions"]["statistics"]["findings"][0]["papers"][0]
        assert e["quote_found"] is False
    else:
        assert CC.quote_in(value, CC.normalise("anything")) is False
        # an empty value is also rejected by validation
        put(planned, "statistics", [finding(papers=[dict(papers[0], value=value), papers[1]])])
        rc, out, _ = check(planned)
        assert rc == 1 and "field value: is required" in out


def test_draft_missing_at_check_time(planned):
    for d in ("terminology", "statistics", "framing"):
        put(planned, d, [])
    (planned / "papers" / "paper-b" / "drafts" / "b.md").unlink()
    rc, out, err = check(planned)
    assert rc == 1 and "paper-b" in err and "not found or unreadable at check time" in err
    assert not (planned / RUN / "findings.json").exists()


def test_converted_draft_text_is_what_is_checked(proj):
    d = proj / "papers" / "paper-b" / "drafts"
    (d / "b.md").unlink()
    (d / "x.pdf").write_bytes(b"%PDF")
    conv = proj / "conv.md"
    conv.write_text("converted: n = 118\n", encoding="utf-8")
    assert plan(proj, "--converted", f"paper-b={conv}")[0] == 0
    put(proj, "terminology", [])
    put(proj, "framing", [])
    put(proj, "statistics", [finding(papers=[{"paper_id": "paper-b", "value": "converted: n = 118", "location": "l"},
                                              {"paper_id": "paper-a", "value": "n = 120", "location": "l"}])])
    assert check(proj)[0] == 0
    assert findings_json(proj)["dimensions"]["statistics"]["findings"][0]["quote_check"] == "all_found"


def test_unconverted_draft_stops_check(proj):
    d = proj / "papers" / "paper-b" / "drafts"
    (d / "b.md").unlink()
    (d / "x.pdf").write_bytes(b"%PDF")
    plan(proj)
    rc, _, err = check(proj)
    assert rc == 1 and "never converted" in err


def test_report_marks_unfound_quotes_counts_them_and_adds_the_footer(planned):
    put(planned, "terminology", [])
    put(planned, "framing", [])
    put(planned, "statistics", [finding(title="ok quote", severity="low"),
                                one_quote("n = 999")])
    assert check(planned)[0] == 0
    assert report(planned)[0] == 0
    text = (planned / "papers" / f"consistency_check_{DAY}.md").read_text(encoding="utf-8")
    assert '"n = 999" (Methods) **[quote not found]**' in text
    assert '"n = 120" (Methods)\n' in text  # found: no marker
    assert "| Quote not found |" in text and "| statistics | 0 | 1 | 1 | 2 | 1 |" in text
    assert "1 finding(s) quote text the script could not find in the draft" in text and "Check these first" in text
    assert "Canonical-source values are not checked this way" in text


def test_report_has_no_warning_line_when_every_quote_is_found(planned):
    for d in ("terminology", "framing"):
        put(planned, d, [])
    put(planned, "statistics", [finding(title="ok quote", severity="low")])
    check(planned)
    report(planned)
    text = (planned / "papers" / f"consistency_check_{DAY}.md").read_text(encoding="utf-8")
    assert "could not find in the draft" not in text and "[quote not found]" not in text
    assert "Canonical-source values are not checked this way" in text


# ------------------------------------------------- error lines for the rerun --

def test_error_lines_name_file_finding_field_and_rule(planned):
    put(planned, "terminology", [])
    put(planned, "framing", [])
    put(planned, "statistics", [finding(), finding(severity="high"),
                                finding(canonical={"value": "1", "source": "papers/paper-a/gold_standard/table.csv:2"})])
    rc, out, _ = check(planned)
    assert rc == 1
    lines = [l[4:] for l in out.split("\n") if l.startswith("  - ")]
    f = f"{RUN}/results/statistics.json"
    want_high = [l for l in lines if "finding 2" in l]
    want_med = [l for l in lines if "finding 3" in l]
    assert len(want_high) == 1 and len(want_med) == 1 and not [l for l in lines if "finding 1" in l]
    for l, rule in ((want_high[0], "high means it contradicts a canonical source"),
                    (want_med[0], "medium means no canonical source settles it")):
        assert l.startswith(f"{f}, finding ") and ", field severity: " in l and rule in l
        assert "\n" not in l  # one line
    # the lines were also stored for the rerun
    stored = findings_json(planned)["dimensions"]["statistics"]["errors"]
    assert stored == lines


def test_every_error_line_has_the_four_parts(planned):
    put(planned, "terminology", [])
    put(planned, "framing", [])
    put(planned, "statistics", [finding(severity="bad", title="", extra=1,
                                        papers=[{"paper_id": "ghost", "value": "", "location": "l"}])])
    rc, out, _ = check(planned)
    lines = [l[4:] for l in out.split("\n") if l.startswith("  - ")]
    assert rc == 1 and len(lines) >= 5
    import re
    for l in lines:
        assert re.match(rf"^{re.escape(RUN)}/results/statistics\.json, finding \d+(, papers\[\d+\])?, field [^:]+: .+", l), l


def test_canonical_value_with_no_covering_source_names_the_rule(planned):
    put(planned, "statistics", [])
    put(planned, "framing", [])
    put(planned, "terminology", [finding(**HIGH)])
    rc, out, _ = check(planned)
    assert rc == 1 and "terminology.json, finding 1, field canonical: must be null: the plan lists no canonical source covering terminology" in out


# ============================== fix round 1 ===================================

def stats_only(root, findings):
    put(root, "terminology", [])
    put(root, "framing", [])
    put(root, "statistics", findings)
    return check(root)


# 1 key_terms can be cited as canonical ----------------------------------------

def test_key_terms_count_as_a_covering_source_for_terminology(proj):
    set_config(proj, 'domain:\n  key_terms: ["response rate"]\n')
    assert plan(proj)[0] == 0
    put(proj, "statistics", [])
    put(proj, "framing", [])
    ok = finding(severity="high", canonical={"value": "response rate", "source": "domain.key_terms"})
    put(proj, "terminology", [ok])
    assert check(proj)[0] == 0
    bad = finding(severity="high", canonical={"value": "x", "source": "domain.key_termsX"})
    put(proj, "terminology", [bad])
    rc, out, _ = check(proj)
    assert rc == 1 and "canonical.source: must begin with the path" in out and "domain.key_terms" in out


def test_empty_key_terms_error_names_key_terms(planned):
    stats_only(planned, [])
    put(planned, "terminology", [finding(**HIGH)])
    rc, out, _ = check(planned)
    assert rc == 1 and "domain.key_terms is empty" in out


# 2 / 4 no traceback on any wrong type, depth or unreadable file ---------------

@pytest.mark.parametrize("mut", [
    {"papers": [{"paper_id": ["a"], "value": "v", "location": "l"}, {"paper_id": "paper-b", "value": "v", "location": "l"}]},
    {"papers": [{"paper_id": {"a": 1}, "value": "v", "location": "l"}] * 2},
    {"papers": [{"paper_id": 5, "value": "v", "location": "l"}] * 2},
    {"papers": {"a": 1}}, {"papers": 5}, {"papers": [None, 3]},
    {"papers": [{"paper_id": "paper-a", "value": ["v"], "location": "l"}, {"paper_id": "paper-b", "value": 5, "location": {}}]},
    {"title": ["t"]}, {"title": 5}, {"title": None}, {"explanation": {"a": 1}}, {"suggestion": [1]}, {"suggestion": None},
    {"severity": ["high"]}, {"severity": {"a": 1}}, {"severity": 3},
    {"canonical": ["a", 1]}, {"canonical": "text"}, {"canonical": 5}, {"canonical": {}},
    {"canonical": {"value": ["v"], "source": 5}}, {"canonical": {"value": "v", "source": ["s"]}},
    {"canonical": {1: "a"}},
])
def test_wrong_types_give_one_line_errors_never_a_traceback(planned, mut):
    rc, out, err = stats_only(planned, [finding(**mut)])
    assert rc == 1 and "Traceback" not in out + err
    lines = [l for l in out.split("\n") if l.startswith("  - ")]
    assert lines and all(", field " in l and l.count("\n") == 0 for l in lines)


@pytest.mark.parametrize("body", [[1, 2], "text", 5, None, {"dimension": ["statistics"], "findings": []},
                                  {"dimension": "statistics", "findings": "x"}, {"dimension": "statistics", "findings": [5, None, "x"]},
                                  {"dimension": "statistics", "findings": {"a": 1}}])
def test_wrong_top_level_types_never_crash(planned, body):
    put(planned, "terminology", [])
    put(planned, "framing", [])
    (planned / RUN / "results" / "statistics.json").write_text(json.dumps(body), encoding="utf-8")
    rc, out, err = check(planned)
    assert rc == 1 and "Traceback" not in out + err and "statistics: NOT COMPLETED (invalid)" in out


# 3 lone surrogates -------------------------------------------------------------

def test_lone_surrogate_is_rejected_by_check(planned):
    path = put(planned, "statistics", [])
    put(planned, "terminology", [])
    put(planned, "framing", [])
    bad = json.dumps({"dimension": "statistics", "findings": [finding(title="t\ud800")]})  # ensure_ascii escapes it
    path.write_text(bad, encoding="utf-8")
    rc, out, err = check(planned)
    assert rc == 1 and "finding 1, field title: contains a lone surrogate" in out and "Traceback" not in err


def test_report_failure_leaves_no_file(checked, monkeypatch):
    plan_ = CC.load_plan(checked, checked / RUN)
    findings = json.loads((checked / RUN / "findings.json").read_text(encoding="utf-8"))
    findings["dimensions"]["statistics"]["findings"][0]["title"] = "t\ud800"
    (checked / RUN / "findings.json").write_text(json.dumps(findings), encoding="utf-8")
    # the stored plan hash still matches; only the findings text is bad
    rc, out, err = report(checked)
    assert rc == 1 and "not valid UTF-8" in err
    assert not list((checked / "papers").glob("consistency_check_*.md"))


def test_publish_removes_a_partial_file_when_the_write_fails(tmp_path, monkeypatch):
    real = open

    class Boom:
        def __init__(self, fh):
            self.fh = fh

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.fh.close()

        def write(self, data):
            self.fh.write(b"par")
            raise OSError(28, "No space left on device")

    monkeypatch.setattr("builtins.open", lambda p, m="r", *a, **k: Boom(real(p, m, *a, **k)) if "x" in m else real(p, m, *a, **k))
    with pytest.raises(CC.Fail) as e:
        CC.publish(tmp_path / "papers", DAY, b"data")
    assert e.value.code == 1 and "cannot write" in e.value.lines[0]
    assert not list((tmp_path / "papers").glob("*.md"))


# 4 deep nesting, unreadable file, dangling symlink -----------------------------

def test_deeply_nested_result_file_is_invalid_not_a_crash(planned):
    put(planned, "terminology", [])
    put(planned, "framing", [])
    (planned / RUN / "results" / "statistics.json").write_text("[" * 200000 + "]" * 200000, encoding="utf-8")
    rc, out, err = check(planned)
    assert rc == 1 and "Traceback" not in err and "statistics: NOT COMPLETED (invalid)" in out


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs permission bits")
def test_unreadable_result_file_is_invalid_not_a_crash(planned):
    p = put(planned, "statistics", [])
    put(planned, "terminology", [])
    put(planned, "framing", [])
    p.chmod(0)
    try:
        rc, out, err = check(planned)
    finally:
        p.chmod(0o644)
    assert rc == 1 and "Traceback" not in err and "cannot be read" in out


def test_dangling_symlink_at_the_report_path_does_not_hang(checked):
    link = checked / "papers" / f"consistency_check_{DAY}.md"
    os.symlink(checked / "nowhere.md", link)
    rc, out, _ = report(checked)
    assert rc == 0 and f"consistency_check_{DAY}-2.md" in out
    assert os.path.islink(link) and not (checked / "nowhere.md").exists()


def test_publish_search_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(os.path, "lexists", lambda p: True)
    with pytest.raises(CC.Fail) as e:
        CC.publish(tmp_path, DAY, b"x")
    assert "no free report name" in e.value.lines[0]


# 5 run folders --------------------------------------------------------------------
# (see test_replan_after_results_uses_the_next_free_folder_and_keeps_the_old_results)


# 6 sources read ---------------------------------------------------------------------

def test_report_lists_only_sources_given_to_an_analyst_that_ran(proj):
    assert plan(proj, "--terms")[0] == 0  # the statistics default is in the plan but given to nobody
    put(proj, "terminology", [])
    assert check(proj)[0] == 0 and report(proj)[0] == 0
    text = (proj / "papers" / f"consistency_check_{DAY}.md").read_text(encoding="utf-8")
    sec = text.split("## Canonical sources read")[1].split("## Summary")[0]
    assert "gold_standard" not in sec and "None read" in sec


def test_sources_of_a_dimension_that_did_not_complete_are_not_listed_as_read(planned):
    put(planned, "terminology", [])
    put(planned, "framing", [])
    check(planned)  # statistics missing
    assert report(planned)[0] == 0
    text = (planned / "papers" / f"consistency_check_{DAY}.md").read_text(encoding="utf-8")
    sec = text.split("## Canonical sources read")[1].split("## Summary")[0]
    assert "Not read (statistics did not complete): `papers/paper-a/gold_standard`" in sec
    assert "| `papers/paper-a/gold_standard` |" not in sec


# 7 boundary rule ---------------------------------------------------------------------

@pytest.mark.parametrize("text,value,found", [
    ("p = 0.051 was", "p = 0.05", False), ("the share was 15% here", "5%", False),
    ("there were 1,204 people", "204", False), ("there were 204 people", "204", True),
    ("value 3.5 and 3.55", "3.5", True),                 # a later, clean occurrence still counts
    ("3.55 then 3.5.", "3.5", True),                      # sentence-ending full stop
    ("rate was 61%, and", "61%", True), ("n = 120.", "n = 120", True),
    ("n = 120.5", "n = 120", False), ("n = 120,5", "n = 120", False), ("n = 120, 5", "n = 120", True),
    ("x1,204", "204", False), ("a 1.204 b", "204", False), ("the cat", "cat", True), ("concat", "cat", False),
    ("category", "cat", False), ("a cat's", "cat", True),
])
def test_boundary_rule(text, value, found):
    assert CC.quote_in(value, CC.normalise(text)) is found


# 8 typographic variants, each alone ----------------------------------------------------

@pytest.mark.parametrize("draft,value", [
    ("it’s the “mean”", "it's the \"mean\""),            # curly quotes
    ("range 3–5", "range 3-5"), ("range 3−5", "range 3-5"), ("a—b", "a-b"),
    ("a‐b", "a-b"), ("a―b", "a-b"),                              # dash family
    ("re­sponse rate", "response rate"),                               # soft hyphen
    ("p \\< 0.05 and 5 \\% more", "p < 0.05 and 5 % more"),                # backslash escape
    ("the rate[^1] was high[^note-2].", "the rate was high."),             # footnote refs
    ("the rate was high", "the rate’s".replace("’s", " was high")),
])
def test_each_typographic_normalisation_alone(draft, value):
    assert CC.quote_in(value, CC.normalise(draft)) is True


def test_normalisation_does_not_do_more_than_listed():
    n = CC.normalise
    assert n("1,204") != n("1204")                  # no thousands folding
    assert n("co-\noperate") != n("cooperate")      # no de-hyphenation
    assert n("a | b") != n("a b")                   # no table parsing
    assert "[^" not in n("x[^a] y") and n("x [text](url)") == "x [text](url)"


# 9 default / owner in inputs ------------------------------------------------------------

def test_inputs_carry_origin_and_owning_paper(proj):
    make_refs(proj)
    set_config(proj, 'consistency:\n  canonical_sources: [{path: refs/terms.md, covers: terminology}]\n')
    assert plan(proj)[0] == 0
    by = {a["dimension"]: a["inputs"]["canonical_sources"] for a in load_plan(proj)["analysts"]}
    assert by["statistics"] == [{"path": "papers/paper-a/gold_standard", "covers": "statistics",
                                 "note": "frozen gold standard of paper-a", "origin": "default", "paper_id": "paper-a"}]
    assert by["terminology"][0]["origin"] == "configured" and by["terminology"][0]["paper_id"] is None


# 10 made-up sources -----------------------------------------------------------------------

@pytest.mark.parametrize("source,ok", [
    ("papers/paper-a/gold_standard", True), ("papers/paper-a/gold_standard/table.csv", True),
    ("papers/paper-a/gold_standard/table.csv, row 4", True), ("papers/paper-a/gold_standard/table.csv:12", True),
    ("papers/paper-a/gold_standard2/table.csv", False), ("papers/paper-b/gold_standard/table.csv", False),
    ("the lab notebook", False), ("domain.key_terms", False)])
def test_canonical_source_must_start_with_a_listed_path(planned, source, ok):
    f = finding(severity="high", canonical={"value": "n = 120", "source": source})
    rc, out, _ = stats_only(planned, [f])
    assert (rc == 0) is ok, out
    if not ok:
        assert "canonical.source: must begin with the path of a canonical source given to this analyst" in out


# 11 free text is escaped -------------------------------------------------------------------

def test_free_text_renders_as_plain_text(planned):
    evil = "[click](http://x.example) ![img](http://x.example/p.png) <b>bold</b> <script>x</script> a&b #h *i* `c`"
    f = finding(title=evil, explanation=evil, suggestion=evil, severity="high",
                canonical={"value": "n = 120", "source": "papers/paper-a/gold_standard/t.csv " + evil},
                papers=[{"paper_id": "paper-a", "value": "n = 120", "location": evil},
                        {"paper_id": "paper-b", "value": "n = 118", "location": "ok"}])
    assert stats_only(planned, [f])[0] == 0
    assert report(planned)[0] == 0
    text = (planned / "papers" / f"consistency_check_{DAY}.md").read_text(encoding="utf-8")
    body = text.split("## Statistics findings")[1].split("\n---\n")[0]
    for live in ("[click](", "![img](", "<b>", "<script>", "a&b", " *i* ", "`c`"):
        assert live not in body, live
    assert "\\[click\\](http://x.example)" in body and "&lt;b>bold&lt;/b>" in body and "a&amp;b" in body
    assert md_roundtrip_safe(body)


def md_roundtrip_safe(body):
    return "<" not in body.replace("&lt;", "")


def test_md_escapes_backslash_first():
    assert CC.md("a\\b *c*") == "a\\\\b \\*c\\*"
    assert CC.md("x y") == "x y"


# 12 draft changed after the plan ------------------------------------------------------------

def test_draft_edited_between_plan_and_check_is_refused(planned):
    for d in ("terminology", "statistics", "framing"):
        put(planned, d, [])
    (planned / "papers" / "paper-b" / "drafts" / "b.md").write_text("sample size n = 119\n", encoding="utf-8")
    rc, _, err = check(planned)
    assert rc == 1 and "paper-b: the draft changed since the plan" in err and "run the plan again" in err
    assert not (planned / RUN / "findings.json").exists()


def test_plan_records_the_draft_hash(proj):
    import hashlib
    plan(proj)
    p = load_plan(proj)["papers"][0]
    assert p["read_sha256"] == hashlib.sha256((proj / p["read_path"]).read_bytes()).hexdigest()


# 13 PyYAML branch ---------------------------------------------------------------------------

def test_missing_pyyaml_is_a_clear_error(proj):
    (proj / "research-config.yml").write_text("domain: {}\n", encoding="utf-8")
    code = ("import sys, runpy; sys.modules['yaml'] = None; "
            f"sys.argv = [{str(SCRIPT)!r}, '--root', {str(proj)!r}, 'plan']; "
            f"runpy.run_path({str(SCRIPT)!r}, run_name='__main__')")
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert p.returncode == 2 and "PyYAML is not installed" in p.stderr and "Traceback" not in p.stderr


def test_ci_installs_pyyaml_before_the_tests():
    ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    step = ci.split("- name: Run tests")[1].split("- name:")[0]
    assert "pyyaml" in step.lower() and "npm run test" in step


# 14 wording and rendering ---------------------------------------------------------------------

def test_rule_line_is_preceded_by_a_blank_line_after_a_not_run_section(planned):
    put(planned, "terminology", [])
    put(planned, "framing", [])
    check(planned)  # statistics missing -> "Not run" is the last section line before the rule
    report(planned)
    lines = (planned / "papers" / f"consistency_check_{DAY}.md").read_text(encoding="utf-8").split("\n")
    for i, l in enumerate(lines):
        if l == "---":
            assert lines[i - 1] == "" and lines[i + 1] == ""


def test_check_counts_findings_and_quotes_separately(planned):
    miss = [{"paper_id": "paper-a", "value": "nope", "location": "l"},
            {"paper_id": "paper-b", "value": "also nope", "location": "l"}]
    rc, out, _ = stats_only(planned, [finding(papers=miss), finding()])
    assert rc == 0 and "2 finding(s) with a quote not found" not in out
    assert "1 finding(s) with a quote not found in the draft (2 quote(s))" in out


def test_plan_says_which_defaults_are_not_used(proj):
    make_refs(proj)
    set_config(proj, 'domain:\n  key_terms: ["a"]\nconsistency:\n  canonical_sources: ["refs/both.csv"]\n')
    rc, out, _ = plan(proj)
    assert rc == 0
    assert "Default not used: papers/paper-a/gold_standard (a configured source covers statistics" in out
    assert "Default not used: domain.key_terms (a configured source covers terminology" in out
    assert {u["path"] for u in load_plan(proj)["defaults_not_used"]} == {"papers/paper-a/gold_standard", "domain.key_terms"}


def test_gold_standard_ignores_caches_and_dotfiles(tmp_path):
    d = make_paper(tmp_path, "paper-z", {"z.md": "x"})
    gs = d / "gold_standard"
    (gs / "__pycache__").mkdir(parents=True)
    (gs / "__pycache__" / "x.pyc").write_bytes(b"1")
    (gs / ".hidden").write_text("h", encoding="utf-8")
    (gs / ".git").mkdir()
    (gs / ".git" / "HEAD").write_text("ref", encoding="utf-8")
    (gs / ".DS_Store").write_bytes(b"1")
    assert CC.has_gold_standard(d) is False
    (gs / "table.csv").write_text("a", encoding="utf-8")
    assert CC.has_gold_standard(d) is True


# 15 source hygiene -----------------------------------------------------------------------------

def test_script_and_skill_files_hold_no_line_separator_characters_and_the_script_is_ascii():
    files = [SCRIPT, REPO_ROOT / ".claude/skills/consistency-check/SKILL.md",
             REPO_ROOT / ".claude/skills/consistency-check/PROMPTS.md"]
    for f in files:
        text = f.read_text(encoding="utf-8")
        for ch in (" ", " ", "\u0085"):
            assert ch not in text, (f.name, hex(ord(ch)))
    assert SCRIPT.read_bytes().isascii()


def test_docs_example_is_neutral():
    doc = (REPO_ROOT / "docs" / "configuration.md").read_text(encoding="utf-8")
    assert "references/glossary.md" in doc and "house glossary" in doc and "labels.py" not in doc


# ============================== fix round 2 ===================================

def test_plain_text_is_left_readable():
    text = ("The papers differ. See references/glossary.md (section 2.1) for the 3.5% rate - it is 12.5, "
            "not 12-5! Item #3 + more > less.")
    assert CC.md(text) == text
    assert CC.cell("a.b (c) - d") == "a.b (c) - d" and CC.cell("a | b") == "a \\| b"


def test_inert_text_escape_set_is_exact():
    assert CC.md("\\ ` * _ [ ] < &") == "\\\\ \\` \\* \\_ \\[ \\] &lt; &amp;"
    for live in ("[a](http://x.example)", "![i](http://x.example/p.png)", "<b>t</b>", "*e*", "`c`", "_u_"):
        out = CC.md(live)
        assert "[a](" not in out and "![i](" not in out and "<b>" not in out
        assert "*e*" not in out and "`c`" not in out and "_u_" not in out


def test_report_renders_a_plain_explanation_unchanged_and_markup_inert(planned):
    plain = "The papers differ. See references/glossary.md (section 2.1); the rate is 3.5 - not 3-5."
    f = finding(explanation=plain, title="rate (3.5)", suggestion="Use 3.5. Then re-run.")
    assert stats_only(planned, [f])[0] == 0 and report(planned)[0] == 0
    text = (planned / "papers" / f"consistency_check_{DAY}.md").read_text(encoding="utf-8")
    assert f"- Issue: {plain}\n" in text and "### S1 [medium] rate (3.5)" in text
    assert "Use 3.5. Then re-run." in text and "\\." not in text


@pytest.mark.parametrize("source,ok", [
    ("domain.key_terms", True), ("domain.key_terms, entry 1", True), ("domain.key_terms: entry 1", True),
    ("domain.key_terms entry 1", True), ("domain.key_terms_extra", False), ("domain.key_termsX", False),
    ("domain.key_terms2", False), ("other.key_terms", False)])
def test_key_terms_source_rule(proj, source, ok):
    set_config(proj, 'domain:\n  key_terms: ["response rate"]\n')
    assert plan(proj)[0] == 0
    put(proj, "statistics", [])
    put(proj, "framing", [])
    put(proj, "terminology", [finding(severity="high", canonical={"value": "response rate", "source": source})])
    rc, out, _ = check(proj)
    assert (rc == 0) is ok, out
