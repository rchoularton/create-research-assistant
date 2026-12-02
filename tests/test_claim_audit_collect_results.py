"""scripts/audit/collect_results.py: the deterministic results collector.

Every branch of the verify check (the enumeration guarantee), the candidate
list, the refuter panel table and finalize. The three source-bug fixes are
marked SOURCE-BUG FIX. No network, no model: synthetic result files only.
"""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

from conftest import REPO_ROOT

sys.path.insert(0, str(REPO_ROOT / "scripts" / "audit"))
import collect_results as C  # noqa: E402

COLLECT = REPO_ROOT / "scripts" / "audit" / "collect_results.py"
PRESHARD = REPO_ROOT / "scripts" / "audit" / "preshard_claims.py"


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

def jl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def claim(i, ctype="NUM", value=None, context=None, expected=""):
    value = value if value is not None else f"{i}.5"
    return {"claim_id": f"C{i:04d}", "anchor_id": f"A{i:04d}", "type": ctype,
            "value": value, "context": context or f"value {value}",
            "structural": "", "expected_source": expected}


def make_run(tmp_path, claims, sentences=()):
    run = tmp_path / "run"
    run.mkdir()
    jl(run / "claims_for_agents.jsonl", claims)
    jl(run / "sentences_for_model.jsonl", list(sentences))
    r = subprocess.run([sys.executable, str(PRESHARD), "--run-dir", str(run)],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return run


def index(run):
    return json.loads((run / "agent_shards" / "index.json").read_text(encoding="utf-8"))


def res_file(run, shard):
    return run / "agent_results" / C.Path(shard["file"]).name


def ok_row(cid, state="VERIFIED_CORROBORATED", **kw):
    return {"claim_id": cid, "state": state, "evidence": "outputs/x.csv:3", **kw}


def write_all_ok(run, overrides=None):
    """Write a passing result file for every verify shard; overrides maps claim_id -> row."""
    overrides = overrides or {}
    for s in index(run)["verifyShards"]:
        jl(res_file(run, s), [overrides.get(c, ok_row(c)) for c in s["claim_ids"]])


def cli(run, cmd):
    return subprocess.run([sys.executable, str(COLLECT), cmd, "--run-dir", str(run)],
                          capture_output=True, text=True, timeout=30)


def read_jl(path):
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


@pytest.fixture
def run3(tmp_path):
    """Three stat claims in one shard."""
    return make_run(tmp_path, [claim(1), claim(2), claim(3)])


# --------------------------------------------------------------------------- #
# plan
# --------------------------------------------------------------------------- #

def test_plan_pins_models_by_tier_and_ignores_index_model(tmp_path):
    claims = [claim(1), claim(2, "FIGURE-DESCRIPTION", "x", "x"),
              claim(3, "REFERENCE", "r", "r"), claim(4, value="3", context="3 arms")]
    run = make_run(tmp_path, claims, [{"index": 0, "sentence": "s", "anchor_id": "S0"}])
    assert all(s["model"] in (None, "haiku") for s in index(run)["verifyShards"])
    r = cli(run, "plan")
    assert r.returncode == 0, r.stderr
    rows = {l.split()[0]: l.split()[1] for l in r.stdout.splitlines()
            if l.split() and l.split()[0] in ("stat", "figure", "refcheck", "cheap", "method")}
    assert rows == {"stat": "opus", "figure": "opus", "refcheck": "haiku",
                    "cheap": "haiku", "method": "opus"}
    assert "agent_results" in r.stdout


def test_plan_unknown_tier_exits_1(run3):
    idx = index(run3)
    idx["verifyShards"][0]["tier"] = "mystery"
    (run3 / "agent_shards" / "index.json").write_text(json.dumps(idx), encoding="utf-8")
    assert cli(run3, "plan").returncode == 1


# --------------------------------------------------------------------------- #
# check: the enumeration guarantee
# --------------------------------------------------------------------------- #

def test_check_passes_and_writes_ledger_format(run3):
    write_all_ok(run3, {
        "C0001": ok_row("C0001", "VERIFIED_RECOMPUTED", anchor_id="FORGED"),
        "C0002": ok_row("C0002", "VERIFIED_CORROBORATED"),
        "C0003": {"claim_id": "C0003", "state": "UNREACHABLE", "evidence": "no source"},
    })
    r = cli(run3, "check")
    assert r.returncode == 0, r.stderr
    v = {x["claim_id"]: x for x in read_jl(run3 / "verifications.jsonl")}
    assert set(v) == {"C0001", "C0002", "C0003"}
    assert v["C0001"]["method"] == "recomputed"
    assert v["C0002"]["method"] == "corroborated"
    assert v["C0003"]["method"] == ""
    assert set(v["C0001"]) == {"claim_id", "state", "method", "evidence"}
    full = {x["claim_id"]: x for x in read_jl(run3 / "verified_results.jsonl")}
    assert full["C0001"]["anchor_id"] == "A0001"      # from the shard, not the agent's "FORGED"


def test_check_method_is_derived_from_state_not_from_agent(run3):
    write_all_ok(run3, {"C0001": ok_row("C0001", "VERIFIED_CORROBORATED", method="recomputed")})
    assert cli(run3, "check").returncode == 0
    v = {x["claim_id"]: x for x in read_jl(run3 / "verifications.jsonl")}
    assert v["C0001"]["method"] == "corroborated"


def test_check_missing_id_exits_1_names_shard_and_id(run3):
    shard = index(run3)["verifyShards"][0]
    jl(res_file(run3, shard), [ok_row("C0001"), ok_row("C0002")])
    r = cli(run3, "check")
    assert r.returncode == 1
    assert "verify_001_stat.jsonl" in r.stderr and "C0003" in r.stderr
    assert not (run3 / "verifications.jsonl").exists()


def test_check_extra_id_exits_1(run3):
    shard = index(run3)["verifyShards"][0]
    jl(res_file(run3, shard), [ok_row(c) for c in shard["claim_ids"]] + [ok_row("C9999")])
    r = cli(run3, "check")
    assert r.returncode == 1 and "C9999" in r.stderr and "not in the shard" in r.stderr


def test_check_duplicate_id_exits_1(run3):
    shard = index(run3)["verifyShards"][0]
    jl(res_file(run3, shard), [ok_row(c) for c in shard["claim_ids"]] + [ok_row("C0002")])
    r = cli(run3, "check")
    assert r.returncode == 1 and "duplicate" in r.stderr and "C0002" in r.stderr


def test_check_duplicate_that_replaces_a_missing_id_still_fails(run3):
    shard = index(run3)["verifyShards"][0]
    jl(res_file(run3, shard), [ok_row("C0001"), ok_row("C0002"), ok_row("C0002")])
    r = cli(run3, "check")
    assert r.returncode == 1 and "C0003" in r.stderr and "duplicate" in r.stderr


def test_check_missing_file_exits_1(run3):
    r = cli(run3, "check")
    assert r.returncode == 1
    assert "result file missing" in r.stderr and "C0001" in r.stderr


def test_check_unparseable_line_exits_1(run3):
    shard = index(run3)["verifyShards"][0]
    res_file(run3, shard).parent.mkdir(parents=True)
    res_file(run3, shard).write_text(
        "\n".join([json.dumps(ok_row("C0001")), "{not json", json.dumps(ok_row("C0002")),
                   json.dumps(ok_row("C0003"))]) + "\n", encoding="utf-8")
    r = cli(run3, "check")
    assert r.returncode == 1 and "line 2" in r.stderr and "not valid JSON" in r.stderr


def test_check_non_object_line_exits_1(run3):
    shard = index(run3)["verifyShards"][0]
    res_file(run3, shard).parent.mkdir(parents=True)
    res_file(run3, shard).write_text("[1, 2]\n", encoding="utf-8")
    r = cli(run3, "check")
    assert r.returncode == 1 and "not a JSON object" in r.stderr


def test_check_non_utf8_result_file_exits_1(run3):
    shard = index(run3)["verifyShards"][0]
    res_file(run3, shard).parent.mkdir(parents=True)
    res_file(run3, shard).write_bytes(b"\xff\xfe\x00bad")
    assert cli(run3, "check").returncode == 1


@pytest.mark.parametrize("bad", ["PROBABLY_FINE", "verified_recomputed", "", None, 3, "EXTRACTED"])
def test_check_invalid_state_exits_1(run3, bad):
    write_all_ok(run3, {"C0002": {"claim_id": "C0002", "state": bad, "evidence": "e"}})
    r = cli(run3, "check")
    assert r.returncode == 1 and "C0002" in r.stderr and "state" in r.stderr


def test_check_result_without_claim_id_exits_1(run3):
    shard = index(run3)["verifyShards"][0]
    jl(res_file(run3, shard), [ok_row(c) for c in shard["claim_ids"]] + [{"state": "DISPUTED"}])
    r = cli(run3, "check")
    assert r.returncode == 1 and "without a string claim_id" in r.stderr


def test_check_reports_every_failing_shard(tmp_path):
    claims = [claim(i) for i in range(1, 27)]    # 26 stat claims -> shards of 25 + 1
    run = make_run(tmp_path, claims)
    shards = index(run)["verifyShards"]
    assert len(shards) == 2
    jl(res_file(run, shards[0]), [ok_row(c) for c in shards[0]["claim_ids"][:-1]])
    r = cli(run, "check")
    assert r.returncode == 1
    assert "verify_001_stat.jsonl" in r.stderr and "verify_002_stat.jsonl" in r.stderr


def test_check_failure_removes_output_of_an_earlier_pass(run3):
    write_all_ok(run3)
    assert cli(run3, "check").returncode == 0
    assert (run3 / "verifications.jsonl").exists()
    shard = index(run3)["verifyShards"][0]
    jl(res_file(run3, shard), [ok_row("C0001")])
    assert cli(run3, "check").returncode == 1
    for name in C.OUTPUTS_OF_CHECK:
        assert not (run3 / name).exists(), name


def test_check_index_claim_ids_must_match_shard_file(run3):
    idx = index(run3)
    idx["verifyShards"][0]["claim_ids"] = ["C0001", "C0002"]
    (run3 / "agent_shards" / "index.json").write_text(json.dumps(idx), encoding="utf-8")
    write_all_ok(run3)
    r = cli(run3, "check")
    assert r.returncode == 1 and "do not match the shard file" in r.stderr


def test_check_missing_index_exits_1(tmp_path):
    (tmp_path / "run").mkdir()
    r = cli(tmp_path / "run", "check")
    assert r.returncode == 1 and "index.json" in r.stderr


def test_usage_errors_exit_2(tmp_path):
    assert subprocess.run([sys.executable, str(COLLECT), "check"],
                          capture_output=True, text=True).returncode == 2
    assert subprocess.run([sys.executable, str(COLLECT), "nonsense", "--run-dir", str(tmp_path)],
                          capture_output=True, text=True).returncode == 2
    assert cli(tmp_path / "does-not-exist", "check").returncode == 2


def test_check_stray_result_file_warns_but_does_not_fail(run3):
    write_all_ok(run3)
    jl(run3 / "agent_results" / "verify_099_stat.jsonl", [ok_row("C0001")])
    r = cli(run3, "check")
    assert r.returncode == 0 and "verify_099_stat.jsonl" in r.stderr


def test_check_accepts_a_utf8_bom_and_non_ascii_text(run3):
    shard = index(run3)["verifyShards"][0]
    res_file(run3, shard).parent.mkdir(parents=True)
    rows = [ok_row(c, evidence="données ✓") for c in shard["claim_ids"]]
    res_file(run3, shard).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                                     encoding="utf-8-sig")
    assert cli(run3, "check").returncode == 0


# --- SOURCE-BUG FIX 1: DISPUTED with an empty finding_summary was silently dropped

@pytest.mark.parametrize("summary", ["", "   ", None])
def test_check_disputed_without_summary_is_a_validation_failure(run3, summary):
    row = {"claim_id": "C0001", "state": "DISPUTED", "evidence": "e"}
    if summary is not None:
        row["finding_summary"] = summary
    write_all_ok(run3, {"C0001": row})
    r = cli(run3, "check")
    assert r.returncode == 1
    assert "C0001" in r.stderr and "DISPUTED with an empty finding_summary" in r.stderr


def test_check_disputed_with_summary_passes(run3):
    write_all_ok(run3, {"C0001": {"claim_id": "C0001", "state": "DISPUTED", "evidence": "e",
                                  "finding_summary": "paper says 12.5, source says 11.9"}})
    assert cli(run3, "check").returncode == 0


# --- SOURCE-BUG FIX 3: expected_source is enforced for VERIFIED_RECOMPUTED
# (ledger.py stores expected_source but never checks it)

def test_ledger_does_not_itself_enforce_expected_source():
    import inspect
    import ledger as L
    assert "expected_source" not in inspect.getsource(L.main).split('if args.cmd == "apply-verifications"')[1] \
        .split('if args.cmd == "apply-findings"')[0]


def test_check_recomputed_with_expected_source_needs_a_match(tmp_path):
    run = make_run(tmp_path, [claim(1, expected="outputs/table1.csv:median"), claim(2)])
    write_all_ok(run, {"C0001": ok_row("C0001", "VERIFIED_RECOMPUTED", expected_source_match=False)})
    r = cli(run, "check")
    assert r.returncode == 1 and "C0001" in r.stderr and "expected_source" in r.stderr


def test_check_recomputed_with_expected_source_and_missing_match_flag_fails(tmp_path):
    run = make_run(tmp_path, [claim(1, expected="outputs/table1.csv:median")])
    write_all_ok(run, {"C0001": ok_row("C0001", "VERIFIED_RECOMPUTED")})
    assert cli(run, "check").returncode == 1


def test_check_recomputed_with_expected_source_and_true_match_passes(tmp_path):
    run = make_run(tmp_path, [claim(1, expected="outputs/table1.csv:median")])
    write_all_ok(run, {"C0001": ok_row("C0001", "VERIFIED_RECOMPUTED", expected_source_match=True)})
    assert cli(run, "check").returncode == 0


def test_check_expected_source_match_must_be_boolean_true(tmp_path):
    run = make_run(tmp_path, [claim(1, expected="outputs/table1.csv:median")])
    write_all_ok(run, {"C0001": ok_row("C0001", "VERIFIED_RECOMPUTED", expected_source_match="yes")})
    assert cli(run, "check").returncode == 1


def test_check_expected_source_does_not_restrict_other_states_or_empty_expected(tmp_path):
    run = make_run(tmp_path, [claim(1, expected="outputs/t.csv"), claim(2)])
    write_all_ok(run, {"C0001": ok_row("C0001", "VERIFIED_CORROBORATED", expected_source_match=False),
                       "C0002": ok_row("C0002", "VERIFIED_RECOMPUTED")})
    assert cli(run, "check").returncode == 0


# --- method results

def sentence(i, text=None):
    return {"index": i, "sentence": text or f"We used test {i}.", "anchor_id": f"S{i:04d}"}


@pytest.fixture
def runm(tmp_path):
    return make_run(tmp_path, [claim(1)], [sentence(0), sentence(1), sentence(2)])


def method_file(run):
    return run / "agent_results" / "method_001.jsonl"


def test_method_empty_result_file_passes_but_missing_file_fails(runm):
    write_all_ok(runm)
    r = cli(runm, "check")
    assert r.returncode == 1 and "method_001.jsonl" in r.stderr and "result file missing" in r.stderr
    jl(method_file(runm), [])
    assert cli(runm, "check").returncode == 0
    assert read_jl(runm / "method_claims.jsonl") == []


def test_method_results_take_anchor_from_the_shard(runm):
    write_all_ok(runm)
    jl(method_file(runm), [
        {"index": 0, "claim": "chi-square", "verdict": "IMPLEMENTED", "evidence": "a.py:3",
         "anchor_id": "FORGED"},
        {"index": 2, "claim": "bootstrap", "verdict": "NOT_IMPLEMENTED", "evidence": "probe",
         "finding_summary": "no bootstrap anywhere"}])
    assert cli(runm, "check").returncode == 0
    m = {x["index"]: x for x in read_jl(runm / "method_claims.jsonl")}
    assert m[0]["anchor_id"] == "S0000" and m[2]["anchor_id"] == "S0002"


@pytest.mark.parametrize("verdict", ["STALE", "NOT_IMPLEMENTED"])
@pytest.mark.parametrize("summary", ["", "  "])
def test_method_stale_or_missing_without_summary_is_a_validation_failure(runm, verdict, summary):
    """SOURCE-BUG FIX 2: dropped silently by the JavaScript."""
    write_all_ok(runm)
    jl(method_file(runm), [{"index": 1, "claim": "c", "verdict": verdict, "evidence": "e",
                            "finding_summary": summary}])
    r = cli(runm, "check")
    assert r.returncode == 1 and "empty finding_summary" in r.stderr and "index 1" in r.stderr


@pytest.mark.parametrize("row,needle", [
    ({"index": 9, "claim": "c", "verdict": "IMPLEMENTED"}, "index 9"),
    ({"claim": "c", "verdict": "IMPLEMENTED"}, "index None"),
    ({"index": True, "claim": "c", "verdict": "IMPLEMENTED"}, "index True"),
    ({"index": 0, "claim": "c", "verdict": "MAYBE"}, "verdict"),
    ({"index": 0, "claim": "", "verdict": "IMPLEMENTED"}, "empty claim"),
])
def test_method_invalid_rows_fail(runm, row, needle):
    write_all_ok(runm)
    jl(method_file(runm), [row])
    r = cli(runm, "check")
    assert r.returncode == 1 and needle in r.stderr


# --------------------------------------------------------------------------- #
# candidates
# --------------------------------------------------------------------------- #

def prepared(tmp_path):
    """Two DISPUTED verify claims, one method STALE, one method IMPLEMENTED."""
    run = make_run(tmp_path, [claim(1), claim(2), claim(3)],
                   [sentence(0), sentence(1)])
    write_all_ok(run, {
        "C0001": {"claim_id": "C0001", "state": "DISPUTED", "evidence": "e1", "finding_summary": "off by 3"},
        "C0002": {"claim_id": "C0002", "state": "DISPUTED", "evidence": "e2", "finding_summary": "wrong year"}})
    jl(method_file(run), [
        {"index": 0, "claim": "permutation", "verdict": "STALE", "evidence": "history only",
         "finding_summary": "permutation test only in old commit"},
        {"index": 1, "claim": "OLS", "verdict": "IMPLEMENTED", "evidence": "m.py:1"}])
    assert cli(run, "check").returncode == 0
    return run


def test_candidates_are_disputed_and_stale_or_not_implemented_only(tmp_path):
    run = prepared(tmp_path)
    r = cli(run, "candidates")
    assert r.returncode == 0, r.stderr
    cands = read_jl(run / "candidates.jsonl")
    assert [(c["source"], c["summary"]) for c in cands] == [
        ("verify", "off by 3"), ("verify", "wrong year"), ("method", "permutation test only in old commit")]
    assert cands[0]["anchor_id"] == "A0001" and cands[2]["anchor_id"] == "S0000"
    assert len({c["key"] for c in cands}) == 3
    assert all(c["key"].startswith("f-") and len(c["key"]) == 12 for c in cands)


def test_candidate_keys_are_stable_across_reruns(tmp_path):
    run = prepared(tmp_path)
    cli(run, "candidates")
    first = [c["key"] for c in read_jl(run / "candidates.jsonl")]
    cli(run, "candidates")
    assert [c["key"] for c in read_jl(run / "candidates.jsonl")] == first


def test_candidates_dedupe_identical_method_findings(tmp_path):
    run = make_run(tmp_path, [claim(1)], [sentence(0)])
    write_all_ok(run)
    row = {"index": 0, "claim": "c", "verdict": "NOT_IMPLEMENTED", "evidence": "e", "finding_summary": "absent"}
    jl(method_file(run), [row, dict(row, claim="c again")])
    assert cli(run, "check").returncode == 0
    cli(run, "candidates")
    assert len(read_jl(run / "candidates.jsonl")) == 1


def test_candidates_with_none_writes_empty_file(tmp_path):
    run = make_run(tmp_path, [claim(1)])
    write_all_ok(run)
    assert cli(run, "check").returncode == 0
    assert cli(run, "candidates").returncode == 0
    assert read_jl(run / "candidates.jsonl") == []


def test_candidates_before_check_exits_1(tmp_path):
    run = make_run(tmp_path, [claim(1)])
    assert cli(run, "candidates").returncode == 1


# --------------------------------------------------------------------------- #
# panel table
# --------------------------------------------------------------------------- #

def refute(run, key, lens, refuted, reason="r"):
    p = run / "agent_results" / f"refute_{key}_{lens}.json"
    p.parent.mkdir(exist_ok=True)
    p.write_text(json.dumps({"refuted": refuted, "reason": reason, "lens": lens}), encoding="utf-8")


@pytest.mark.parametrize("a,b,status", [
    (True, True, "REFUTED"),
    (False, False, "UPHELD"),
    (True, False, "NEEDS_ADJUDICATION"),
    (False, True, "NEEDS_ADJUDICATION"),
    (True, None, "NEEDS_ADJUDICATION"),      # exactly one lens missing
    (False, None, "NEEDS_ADJUDICATION"),
    (None, True, "NEEDS_ADJUDICATION"),
    (None, False, "NEEDS_ADJUDICATION"),
    (None, None, "UNRESOLVED"),
])
def test_panel_table(tmp_path, a, b, status):
    run = prepared(tmp_path)
    cli(run, "candidates")
    key = read_jl(run / "candidates.jsonl")[0]["key"]
    if a is not None:
        refute(run, key, "A", a)
    if b is not None:
        refute(run, key, "B", b)
    assert cli(run, "panel").returncode == 0
    panel = {p["key"]: p for p in json.loads((run / "panel.json").read_text(encoding="utf-8"))}
    assert panel[key]["status"] == status
    need = [n["key"] for n in read_jl(run / "adjudication_needed.jsonl")]
    assert (key in need) == (status == "NEEDS_ADJUDICATION")


def test_panel_invalid_refuter_file_counts_as_missing(tmp_path):
    run = prepared(tmp_path)
    cli(run, "candidates")
    key = read_jl(run / "candidates.jsonl")[0]["key"]
    refute(run, key, "A", True)
    (run / "agent_results" / f"refute_{key}_B.json").write_text('{"refuted": "yes"}', encoding="utf-8")
    cli(run, "panel")
    panel = {p["key"]: p for p in json.loads((run / "panel.json").read_text(encoding="utf-8"))}
    assert panel[key]["status"] == "NEEDS_ADJUDICATION" and panel[key]["b"] is None
    assert panel[key]["notes"]
    (run / "agent_results" / f"refute_{key}_A.json").write_text("{broken", encoding="utf-8")
    cli(run, "panel")
    panel = {p["key"]: p for p in json.loads((run / "panel.json").read_text(encoding="utf-8"))}
    assert panel[key]["status"] == "UNRESOLVED"


def test_panel_before_candidates_exits_1(tmp_path):
    run = make_run(tmp_path, [claim(1)])
    assert cli(run, "panel").returncode == 1


# --------------------------------------------------------------------------- #
# finalize
# --------------------------------------------------------------------------- #

def adjudicate(run, key, verdict, reason="because"):
    (run / "agent_results" / f"adjudicate_{key}.json").write_text(
        json.dumps({"verdict": verdict, "reason": reason}), encoding="utf-8")


def run_to_panel(tmp_path, plan):
    """plan: list of (a, b) per candidate, in candidate order (None = missing)."""
    run = prepared(tmp_path)
    cli(run, "candidates")
    keys = [c["key"] for c in read_jl(run / "candidates.jsonl")]
    for key, (a, b) in zip(keys, plan):
        if a is not None:
            refute(run, key, "A", a)
        if b is not None:
            refute(run, key, "B", b)
    assert cli(run, "panel").returncode == 0
    return run, keys


def findings_by_key(run):
    return {f["key"]: f for f in read_jl(run / "findings.jsonl")}


def test_finalize_panel_verdicts_without_adjudication(tmp_path):
    run, keys = run_to_panel(tmp_path, [(True, True), (False, False), (None, None)])
    assert cli(run, "finalize").returncode == 0
    f = findings_by_key(run)
    assert [f[k]["verdict"] for k in keys] == ["REFUTED", "UPHELD", "UNRESOLVED"]
    # the refuted and unresolved findings are written too
    assert len(read_jl(run / "findings.jsonl")) == 3
    c = json.loads((run / "counts.json").read_text(encoding="utf-8"))
    assert (c["upheld"], c["refuted"], c["unresolved"]) == (1, 1, 1)
    assert c["false_finding_rate"] == pytest.approx(1 / 3)


def test_finalize_findings_file_is_in_apply_findings_format(tmp_path):
    run, keys = run_to_panel(tmp_path, [(False, False), (True, True), (True, True)])
    cli(run, "finalize")
    rows = read_jl(run / "findings.jsonl")
    for r in rows:
        assert {"anchor_id", "summary", "verdict", "detail"} <= set(r)
        assert r["verdict"] in ("UPHELD", "REFUTED", "UNRESOLVED")
        assert r["anchor_id"]


def test_finalize_adjudicated_verdicts(tmp_path):
    run, keys = run_to_panel(tmp_path, [(True, False), (False, True), (True, None)])
    adjudicate(run, keys[0], "UPHELD")
    adjudicate(run, keys[1], "refuted")            # case-insensitive
    adjudicate(run, keys[2], "UNRESOLVED")
    assert cli(run, "finalize").returncode == 0
    f = findings_by_key(run)
    assert [f[k]["verdict"] for k in keys] == ["UPHELD", "REFUTED", "UNRESOLVED"]
    assert "because" in f[keys[0]]["detail"]


@pytest.mark.parametrize("content", [None, "{broken", "[]", '{"verdict": "TIE"}', '{"verdict": ""}',
                                     '{"verdict": 4}', '{"reason": "no verdict"}'])
def test_finalize_missing_or_invalid_adjudication_is_unresolved(tmp_path, content):
    run, keys = run_to_panel(tmp_path, [(True, False), (True, True), (True, True)])
    if content is not None:
        (run / "agent_results" / f"adjudicate_{keys[0]}.json").write_text(content, encoding="utf-8")
    assert cli(run, "finalize").returncode == 0
    assert findings_by_key(run)[keys[0]]["verdict"] == "UNRESOLVED"


def test_finalize_a_tie_never_becomes_upheld(tmp_path):
    run, keys = run_to_panel(tmp_path, [(True, False), (False, True), (True, True)])
    adjudicate(run, keys[0], "TIE")
    adjudicate(run, keys[1], "UPHELD or REFUTED")
    cli(run, "finalize")
    f = findings_by_key(run)
    assert f[keys[0]]["verdict"] == "UNRESOLVED" and f[keys[1]]["verdict"] == "UNRESOLVED"


def test_finalize_ignores_an_adjudication_for_a_panel_resolved_finding(tmp_path):
    run, keys = run_to_panel(tmp_path, [(True, True), (True, True), (True, True)])
    adjudicate(run, keys[0], "UPHELD")
    cli(run, "finalize")
    assert findings_by_key(run)[keys[0]]["verdict"] == "REFUTED"


def test_finalize_counts_fields(tmp_path):
    run = make_run(tmp_path, [claim(i) for i in range(1, 6)])
    write_all_ok(run, {
        "C0001": ok_row("C0001", "VERIFIED_RECOMPUTED"),
        "C0003": {"claim_id": "C0003", "state": "UNREACHABLE", "evidence": "x"},
        "C0004": {"claim_id": "C0004", "state": "DISPUTED", "finding_summary": "bad", "evidence": "x"},
        "C0005": {"claim_id": "C0005", "state": "DISPUTED", "finding_summary": "worse", "evidence": "x"}})
    assert cli(run, "check").returncode == 0
    cli(run, "candidates")
    keys = [c["key"] for c in read_jl(run / "candidates.jsonl")]
    refute(run, keys[0], "A", True)
    refute(run, keys[0], "B", True)
    refute(run, keys[1], "A", False)
    refute(run, keys[1], "B", False)
    cli(run, "panel")
    cli(run, "finalize")
    c = json.loads((run / "counts.json").read_text(encoding="utf-8"))
    assert c == {"verified": 5, "recomputed": 1, "corroborated": 1, "unreachable": 1, "disputed": 2,
                 "upheld": 1, "refuted": 1, "unresolved": 0, "false_finding_rate": 0.5,
                 "candidates": 2, "method_claims": 0}


def test_finalize_no_candidates_has_zero_false_finding_rate(tmp_path):
    run = make_run(tmp_path, [claim(1)])
    write_all_ok(run)
    for stage in ("check", "candidates", "panel", "finalize"):
        assert cli(run, stage).returncode == 0
    c = json.loads((run / "counts.json").read_text(encoding="utf-8"))
    assert c["false_finding_rate"] == 0 and c["verified"] == 1
    assert (run / "findings.jsonl").read_text(encoding="utf-8") == ""


def test_finalize_requires_panel(tmp_path):
    run = prepared(tmp_path)
    cli(run, "candidates")
    assert cli(run, "finalize").returncode == 1


def test_finalize_rejects_a_stale_panel(tmp_path):
    run, keys = run_to_panel(tmp_path, [(True, True)] * 3)
    cands = read_jl(run / "candidates.jsonl")
    jl(run / "candidates.jsonl", cands[:2])
    r = cli(run, "finalize")
    assert r.returncode == 1 and "panel.json does not match" in r.stderr


def test_non_utf8_locale_does_not_break_output(tmp_path):
    run = make_run(tmp_path, [claim(1)])
    write_all_ok(run, {"C0001": ok_row("C0001", evidence="é")})
    import os
    env = dict(os.environ, LC_ALL="C", PYTHONIOENCODING="ascii")
    r = subprocess.run([sys.executable, str(COLLECT), "check", "--run-dir", str(run)],
                       capture_output=True, env=env, timeout=30)
    assert r.returncode == 0
