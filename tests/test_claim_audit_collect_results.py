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


def method_rows(n=3, overrides=None):
    """A row for every sentence index 0..n-1: NO_CLAIM unless overridden by index."""
    overrides = overrides or {}
    rows = []
    for i in range(n):
        rows += overrides.get(i, [{"index": i, "verdict": "NO_CLAIM"}])
    return rows


def test_method_missing_result_file_fails(runm):
    write_all_ok(runm)
    r = cli(runm, "check")
    assert r.returncode == 1 and "method_001.jsonl" in r.stderr and "result file missing" in r.stderr


def test_method_empty_result_file_no_longer_passes_for_a_shard_with_sentences(runm):
    """B2: the method pass is enumerated, every sentence needs a row."""
    write_all_ok(runm)
    jl(method_file(runm), [])
    r = cli(runm, "check")
    assert r.returncode == 1
    assert "method_001.jsonl" in r.stderr and "[0, 1, 2]" in r.stderr


def test_method_all_no_claim_passes_and_records_the_no_claim_rows(runm):
    write_all_ok(runm)
    jl(method_file(runm), method_rows())
    assert cli(runm, "check").returncode == 0
    rows = read_jl(runm / "method_claims.jsonl")
    assert [r["verdict"] for r in rows] == ["NO_CLAIM"] * 3 and [r["index"] for r in rows] == [0, 1, 2]
    cli(runm, "candidates")
    assert read_jl(runm / "candidates.jsonl") == []


def test_method_missing_index_is_named(runm):
    write_all_ok(runm)
    jl(method_file(runm), [{"index": 0, "verdict": "NO_CLAIM"}, {"index": 2, "verdict": "NO_CLAIM"}])
    r = cli(runm, "check")
    assert r.returncode == 1 and "method_001.jsonl" in r.stderr and "[1]" in r.stderr


def test_method_two_rows_for_one_sentence_are_allowed(runm):
    write_all_ok(runm)
    two = [{"index": 1, "claim": "a", "verdict": "IMPLEMENTED", "evidence": "x"},
           {"index": 1, "claim": "b", "verdict": "IMPLEMENTED", "evidence": "y"}]
    jl(method_file(runm), method_rows(overrides={1: two}))
    assert cli(runm, "check").returncode == 0
    assert len([r for r in read_jl(runm / "method_claims.jsonl") if r["verdict"] != "NO_CLAIM"]) == 2


def test_method_results_take_anchor_from_the_shard(runm):
    write_all_ok(runm)
    jl(method_file(runm), method_rows(overrides={
        0: [{"index": 0, "claim": "test A", "verdict": "IMPLEMENTED", "evidence": "a.py:3",
             "anchor_id": "FORGED"}],
        2: [{"index": 2, "claim": "test B", "verdict": "NOT_IMPLEMENTED", "evidence": "probe",
             "finding_summary": "no test B anywhere"}]}))
    assert cli(runm, "check").returncode == 0
    m = {x["index"]: x for x in read_jl(runm / "method_claims.jsonl")}
    assert m[0]["anchor_id"] == "S0000" and m[2]["anchor_id"] == "S0002"
    assert m[2]["sentence"] == "We used test 2."


@pytest.mark.parametrize("verdict", ["STALE", "NOT_IMPLEMENTED"])
@pytest.mark.parametrize("summary", ["", "  "])
def test_method_stale_or_missing_without_summary_is_a_validation_failure(runm, verdict, summary):
    """SOURCE-BUG FIX 2: dropped silently by the JavaScript."""
    write_all_ok(runm)
    jl(method_file(runm), method_rows(overrides={1: [
        {"index": 1, "claim": "c", "verdict": verdict, "evidence": "e", "finding_summary": summary}]}))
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
    jl(method_file(runm), method_rows() + [row])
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
        {"index": 0, "claim": "test A", "verdict": "STALE", "evidence": "history only",
         "finding_summary": "test A only in old commit"},
        {"index": 1, "claim": "OLS", "verdict": "IMPLEMENTED", "evidence": "m.py:1"}])
    assert cli(run, "check").returncode == 0
    return run


def test_candidates_are_disputed_and_stale_or_not_implemented_only(tmp_path):
    run = prepared(tmp_path)
    r = cli(run, "candidates")
    assert r.returncode == 0, r.stderr
    cands = read_jl(run / "candidates.jsonl")
    assert [(c["sources"], c["summary"]) for c in cands] == [
        (["verify"], "off by 3"), (["verify"], "wrong year"), (["method"], "test A only in old commit")]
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
    assert r.returncode == 1 and "stale" in r.stderr


def test_non_utf8_locale_does_not_break_output(tmp_path):
    import os
    run = make_run(tmp_path, [claim(1)])
    env = dict(os.environ, LC_ALL="C", PYTHONIOENCODING="ascii")

    def collect(stage):
        return subprocess.run([sys.executable, str(COLLECT), stage, "--run-dir", str(run)],
                              capture_output=True, env=env, timeout=30)

    write_all_ok(run, {"C0001": {"claim_id": "C0001", "state": "caf\u00e9", "evidence": "x"}})
    bad = collect("check")
    assert bad.returncode == 1 and "caf\u00e9".encode("utf-8") in bad.stderr
    write_all_ok(run, {"C0001": ok_row("C0001", evidence="\u00e9")})
    good = collect("check")
    assert good.returncode == 0 and b"enumeration check passed: 1/1 claims" in good.stdout


# --------------------------------------------------------------------------- #
# Fix round 1
# --------------------------------------------------------------------------- #

def dispute(cid, summary, evidence="e"):
    return {"claim_id": cid, "state": "DISPUTED", "evidence": evidence, "finding_summary": summary}


# --- A1: one candidate per (anchor_id, summary)

def same_anchor_run(tmp_path, summaries=("off by 3", "off by 3")):
    c1, c2 = claim(1), dict(claim(2), anchor_id="A0001")
    run = make_run(tmp_path, [c1, c2])
    write_all_ok(run, {"C0001": dispute("C0001", summaries[0], "ev one"),
                       "C0002": dispute("C0002", summaries[1], "ev two")})
    assert cli(run, "check").returncode == 0
    return run


def test_same_anchor_and_summary_is_one_candidate_carrying_both_claims(tmp_path):
    run = same_anchor_run(tmp_path)
    assert cli(run, "candidates").returncode == 0
    cands = read_jl(run / "candidates.jsonl")
    assert len(cands) == 1
    c = cands[0]
    assert c["claim_ids"] == ["C0001", "C0002"] and c["evidence"] == ["ev one", "ev two"]
    assert [t["claim_id"] for t in c["claims"]] == ["C0001", "C0002"]


def test_same_anchor_different_summary_stays_two_candidates(tmp_path):
    run = same_anchor_run(tmp_path, ("off by 3", "off by 4"))
    cli(run, "candidates")
    assert len(read_jl(run / "candidates.jsonl")) == 2


def test_verify_and_method_findings_with_the_same_anchor_and_summary_merge(tmp_path):
    run = make_run(tmp_path, [dict(claim(1), anchor_id="S0000")], [sentence(0)])
    write_all_ok(run, {"C0001": dispute("C0001", "same thing")})
    jl(method_file(run), [{"index": 0, "claim": "x", "verdict": "NOT_IMPLEMENTED",
                           "evidence": "probe", "finding_summary": "same thing"}])
    assert cli(run, "check").returncode == 0
    cli(run, "candidates")
    cands = read_jl(run / "candidates.jsonl")
    assert len(cands) == 1 and cands[0]["sources"] == ["method", "verify"]


def test_merged_candidate_has_one_panel_and_one_finalized_row(tmp_path):
    run = same_anchor_run(tmp_path)
    cli(run, "candidates")
    key = read_jl(run / "candidates.jsonl")[0]["key"]
    refute(run, key, "A", False)
    refute(run, key, "B", False)
    assert cli(run, "panel").returncode == 0 and cli(run, "finalize").returncode == 0
    rows = read_jl(run / "findings.jsonl")
    assert len(rows) == 1 and rows[0]["verdict"] == "UPHELD"


def test_finalize_refuses_two_rows_for_one_ledger_finding(tmp_path, monkeypatch):
    run, keys = run_to_panel(tmp_path, [(True, True)] * 3)
    monkeypatch.setattr(C, "ledger_finding_id", lambda anchor, summary: "F-same")
    assert C.main(["finalize", "--run-dir", str(run)]) == 1
    assert not (run / "findings.jsonl").exists()


# --- A2: line-separator characters

def test_line_separators_in_values_never_split_a_record(tmp_path):
    seps = "  \u0085"
    run = make_run(tmp_path, [claim(1)])
    shard = index(run)["verifyShards"][0]
    res_file(run, shard).parent.mkdir(parents=True)
    res_file(run, shard).write_text(
        json.dumps({"claim_id": "C0001", "state": "DISPUTED", "evidence": f"a{seps}b",
                    "finding_summary": f"x{seps}y"}, ensure_ascii=False) + "\n", encoding="utf-8")
    assert cli(run, "check").returncode == 0
    cli(run, "candidates")
    key = read_jl(run / "candidates.jsonl")[0]["key"]
    refute(run, key, "A", False, f"reason{seps}one")
    refute(run, key, "B", False, f"reason{seps}two")
    cli(run, "panel")
    assert cli(run, "finalize").returncode == 0
    for name in ("verifications.jsonl", "verified_results.jsonl", "candidates.jsonl", "findings.jsonl"):
        text = (run / name).read_text(encoding="utf-8")
        assert text.isascii(), name
        assert len(text.splitlines()) == 1, name
        assert not any(ch in text for ch in seps)


# --- A3: an incomplete panel cannot uphold

@pytest.mark.parametrize("which", ["A", "B"])
def test_adjudicated_upheld_with_one_lens_missing_becomes_unresolved(tmp_path, which):
    run, keys = run_to_panel(tmp_path, [(False, None) if which == "B" else (None, False),
                                        (True, True), (True, True)])
    adjudicate(run, keys[0], "UPHELD")
    assert cli(run, "finalize").returncode == 0
    f = findings_by_key(run)[keys[0]]
    assert f["verdict"] == "UNRESOLVED" and "incomplete panel" in f["detail"]


def test_adjudicated_upheld_with_one_lens_invalid_becomes_unresolved(tmp_path):
    run, keys = run_to_panel(tmp_path, [(False, None), (True, True), (True, True)])
    (run / "agent_results" / f"refute_{keys[0]}_B.json").write_text('{"refuted": false}', encoding="utf-8")
    cli(run, "panel")
    adjudicate(run, keys[0], "UPHELD")
    cli(run, "finalize")
    assert findings_by_key(run)[keys[0]]["verdict"] == "UNRESOLVED"


def test_adjudicated_refuted_with_one_lens_missing_stands(tmp_path):
    run, keys = run_to_panel(tmp_path, [(False, None), (True, True), (True, True)])
    adjudicate(run, keys[0], "REFUTED")
    cli(run, "finalize")
    assert findings_by_key(run)[keys[0]]["verdict"] == "REFUTED"


def test_adjudicated_upheld_with_both_lenses_present_stands(tmp_path):
    run, keys = run_to_panel(tmp_path, [(True, False), (True, True), (True, True)])
    adjudicate(run, keys[0], "UPHELD")
    cli(run, "finalize")
    assert findings_by_key(run)[keys[0]]["verdict"] == "UPHELD"


def test_panel_names_the_lens_to_re_dispatch(tmp_path):
    run, keys = run_to_panel(tmp_path, [(True, None), (True, True), (True, True)])
    r = cli(run, "panel")
    assert f"lens B has no valid result for {keys[0]}" in r.stdout


# --- A4: leads go through the panel

def write_leads(run, rows):
    jl(run / "leads.jsonl", rows)


def lead_run(tmp_path):
    run = make_run(tmp_path, [claim(1), claim(2)], [sentence(0)])
    write_all_ok(run)
    jl(method_file(run), [{"index": 0, "verdict": "NO_CLAIM"}])
    jl(run / "claims.jsonl", [claim(1), claim(2)])
    jl(run / "sentences_for_model.jsonl", [sentence(0)])
    assert cli(run, "check").returncode == 0
    return run


def test_a_lead_becomes_a_candidate_with_its_claim_text_and_goes_through_the_panel(tmp_path):
    run = lead_run(tmp_path)
    write_leads(run, [{"anchor_id": "A0002", "summary": "literal typed by hand",
                       "evidence": "make_doc.py:40", "origin": "scanner"}])
    assert cli(run, "candidates").returncode == 0
    c = read_jl(run / "candidates.jsonl")[0]
    assert c["sources"] == ["lead:scanner"] and c["anchor_id"] == "A0002"
    assert c["claims"][0]["context"] == "value 2.5"
    refute(run, c["key"], "A", False)
    refute(run, c["key"], "B", False)
    cli(run, "panel")
    assert cli(run, "finalize").returncode == 0
    assert findings_by_key(run)[c["key"]]["verdict"] == "UPHELD"


def test_a_lead_on_a_prose_sentence_carries_the_sentence(tmp_path):
    run = lead_run(tmp_path)
    write_leads(run, [{"anchor_id": "S0000", "summary": "differs", "evidence": "diff", "origin": "reexec"}])
    cli(run, "candidates")
    c = read_jl(run / "candidates.jsonl")[0]
    assert c["sources"] == ["lead:reexec"] and c["claims"] == [{"sentence": "We used test 0."}]


@pytest.mark.parametrize("lead", [
    {"anchor_id": "NOPE", "summary": "s", "evidence": "e", "origin": "scanner"},
    {"anchor_id": "A0001", "summary": "", "evidence": "e", "origin": "scanner"},
    {"anchor_id": "A0001", "summary": "s", "evidence": "", "origin": "scanner"},
    {"anchor_id": "A0001", "summary": "s", "evidence": "e", "origin": "guess"},
    {"summary": "s", "evidence": "e", "origin": "scanner"},
])
def test_an_invalid_lead_is_rejected(tmp_path, lead):
    run = lead_run(tmp_path)
    write_leads(run, [lead])
    r = cli(run, "candidates")
    assert r.returncode == 1 and "leads.jsonl rejected" in r.stderr


def test_a_lead_merges_with_a_verify_finding_on_the_same_anchor_and_summary(tmp_path):
    run = make_run(tmp_path, [claim(1)])
    write_all_ok(run, {"C0001": dispute("C0001", "same")})
    jl(run / "claims.jsonl", [claim(1)])
    assert cli(run, "check").returncode == 0
    write_leads(run, [{"anchor_id": "A0001", "summary": "same", "evidence": "d", "origin": "scanner"}])
    cli(run, "candidates")
    c = read_jl(run / "candidates.jsonl")
    assert len(c) == 1 and c[0]["sources"] == ["lead:scanner", "verify"]


# --- A5: stale files from an earlier pass

LATER_THAN_CHECK = ("candidates.jsonl", "panel.json", "adjudication_needed.jsonl", "findings.jsonl", "counts.json")


def test_check_clears_every_later_stage_output_on_success_and_failure(tmp_path):
    run, keys = run_to_panel(tmp_path, [(False, False), (True, True), (True, True)])
    assert cli(run, "finalize").returncode == 0
    for name in ("candidates.jsonl", "panel.json", "findings.jsonl", "counts.json"):
        assert (run / name).exists(), name
    shard = index(run)["verifyShards"][0]
    jl(res_file(run, shard), [ok_row(c) for c in shard["claim_ids"]])    # nothing disputed now
    assert cli(run, "check").returncode == 0
    for name in LATER_THAN_CHECK:
        assert not (run / name).exists(), name
    assert cli(run, "finalize").returncode == 1                            # cannot reuse the old verdict
    assert not (run / "findings.jsonl").exists()

    (tmp_path / "second").mkdir()
    run2, _ = run_to_panel(tmp_path / "second", [(False, False), (True, True), (True, True)])
    jl(res_file(run2, index(run2)["verifyShards"][0]), [ok_row("C0001")])
    assert cli(run2, "check").returncode == 1                              # failure also clears
    for name in LATER_THAN_CHECK:
        assert not (run2 / name).exists(), name


def test_candidates_and_panel_clear_their_later_outputs(tmp_path):
    run, keys = run_to_panel(tmp_path, [(False, False), (True, True), (True, True)])
    cli(run, "finalize")
    cli(run, "panel")
    assert not (run / "findings.jsonl").exists() and not (run / "counts.json").exists()
    cli(run, "finalize")
    cli(run, "candidates")
    for name in ("panel.json", "adjudication_needed.jsonl", "findings.jsonl", "counts.json"):
        assert not (run / name).exists(), name


def test_finalize_refuses_when_leads_changed_after_candidates(tmp_path):
    run, keys = run_to_panel(tmp_path, [(True, True)] * 3)
    jl(run / "claims.jsonl", [claim(1)])
    write_leads(run, [{"anchor_id": "A0001", "summary": "late lead", "evidence": "d", "origin": "scanner"}])
    r = cli(run, "finalize")
    assert r.returncode == 1 and "stale" in r.stderr
    assert not (run / "findings.jsonl").exists()


# --- B1: evidence and reasons are required

@pytest.mark.parametrize("state", list(C.VERIFY_STATES))
@pytest.mark.parametrize("evidence", ["", "   ", None, 5])
def test_every_verify_state_needs_evidence(run3, state, evidence):
    row = {"claim_id": "C0001", "state": state, "finding_summary": "s"}
    if evidence is not None:
        row["evidence"] = evidence
    write_all_ok(run3, {"C0001": row})
    r = cli(run3, "check")
    assert r.returncode == 1 and "C0001" in r.stderr and "evidence" in r.stderr


@pytest.mark.parametrize("reason", ["", "  ", None, 3])
def test_a_refuter_result_without_a_reason_is_invalid(tmp_path, reason):
    run = prepared(tmp_path)
    cli(run, "candidates")
    key = read_jl(run / "candidates.jsonl")[0]["key"]
    obj = {"refuted": True, "lens": "A"}
    if reason is not None:
        obj["reason"] = reason
    (run / "agent_results").mkdir(exist_ok=True)
    (run / "agent_results" / f"refute_{key}_A.json").write_text(json.dumps(obj), encoding="utf-8")
    refute(run, key, "B", True)
    cli(run, "panel")
    panel = {p["key"]: p for p in json.loads((run / "panel.json").read_text(encoding="utf-8"))}
    assert panel[key]["a"] is None and panel[key]["status"] == "NEEDS_ADJUDICATION"


def test_an_adjudication_without_a_reason_is_unresolved(tmp_path):
    run, keys = run_to_panel(tmp_path, [(True, False), (True, True), (True, True)])
    (run / "agent_results" / f"adjudicate_{keys[0]}.json").write_text(
        json.dumps({"verdict": "REFUTED", "reason": " "}), encoding="utf-8")
    cli(run, "finalize")
    assert findings_by_key(run)[keys[0]]["verdict"] == "UNRESOLVED"


# --- B3: the claim text travels with the candidate

def test_candidates_carry_the_text_of_the_claim(tmp_path):
    run = prepared(tmp_path)
    cli(run, "candidates")
    cands = read_jl(run / "candidates.jsonl")
    v = cands[0]["claims"][0]
    assert v["claim_id"] == "C0001" and v["type"] == "NUM" and v["value"] == "1.5"
    assert v["context"] == "value 1.5"
    m = cands[2]["claims"][0]
    assert m["sentence"] == "We used test 0." and m["method_claim"] == "test A"


# --- B9: cross-checks and clean failures

def write_index(run, idx):
    (run / "agent_shards" / "index.json").write_text(json.dumps(idx), encoding="utf-8")


def test_a_claim_dropped_from_both_index_and_shard_is_caught(run3):
    idx = index(run3)
    shard = idx["verifyShards"][0]
    kept = shard["claim_ids"][:-1]
    shard["claim_ids"] = kept
    write_index(run3, idx)
    sp = C.Path(shard["file"])
    jl(sp, [c for c in read_jl(sp) if c["claim_id"] in kept])
    for s in idx["verifyShards"]:
        jl(res_file(run3, s), [ok_row(c) for c in s["claim_ids"]])
    r = cli(run3, "check")
    assert r.returncode == 1 and "not in any shard" in r.stderr and "C0003" in r.stderr


def test_a_shard_file_outside_the_shard_folder_is_refused(run3, tmp_path):
    idx = index(run3)
    outside = tmp_path / "elsewhere.jsonl"
    outside.write_text("".join(json.dumps(c) + "\n" for c in
                               read_jl(C.Path(idx["verifyShards"][0]["file"]))), encoding="utf-8")
    idx["verifyShards"][0]["file"] = str(outside)
    write_index(run3, idx)
    r = cli(run3, "check")
    assert r.returncode == 1 and "outside" in r.stderr


@pytest.mark.parametrize("bad", [
    {"verifyShards": ["not an object"]},
    {"verifyShards": [{"tier": "stat", "claim_ids": []}]},
    {"verifyShards": [{"file": "x", "tier": "stat", "claim_ids": [1]}]},
    {"verifyShards": [], "methodShards": [5]},
    {"verifyShards": [], "methodShards": "no"},
])
def test_a_malformed_index_is_a_clean_exit_1(run3, bad):
    write_index(run3, bad)
    for stage in ("check", "plan"):
        r = cli(run3, stage)
        assert r.returncode == 1 and "Traceback" not in r.stderr and "index.json" in r.stderr


def test_a_non_string_expected_source_is_a_clean_exit_1(tmp_path):
    run = make_run(tmp_path, [dict(claim(1), expected_source=["a.csv"])])
    write_all_ok(run)
    r = cli(run, "check")
    assert r.returncode == 1 and "expected_source" in r.stderr and "Traceback" not in r.stderr


@pytest.mark.parametrize("content", ["{broken", "[1, 2]", '[{"no_key": 1}]', "5"])
def test_a_malformed_panel_json_is_a_clean_exit_1(tmp_path, content):
    run, keys = run_to_panel(tmp_path, [(True, True)] * 3)
    (run / "panel.json").write_text(content, encoding="utf-8")
    r = cli(run, "finalize")
    assert r.returncode == 1 and "Traceback" not in r.stderr and "panel" in r.stderr


# --------------------------------------------------------------------------- #
# Fix round 2
# --------------------------------------------------------------------------- #

# --- item 6: the key covers the candidate's whole content

def test_a_changed_candidate_gets_a_new_key_and_old_refuter_files_match_nothing(tmp_path):
    run = make_run(tmp_path, [claim(1)])
    write_all_ok(run, {"C0001": dispute("C0001", "same")})
    jl(run / "claims.jsonl", [claim(1)])
    assert cli(run, "check").returncode == 0
    cli(run, "candidates")
    old = read_jl(run / "candidates.jsonl")[0]["key"]
    refute(run, old, "A", False)
    refute(run, old, "B", False)
    cli(run, "panel")
    write_leads(run, [{"anchor_id": "A0001", "summary": "same", "evidence": "new evidence", "origin": "scanner"}])
    r = cli(run, "candidates")
    new = read_jl(run / "candidates.jsonl")[0]["key"]
    assert new != old
    assert f"refute_{old}_A.json" in r.stderr and "matches no current candidate" in r.stderr
    cli(run, "panel")
    panel = json.loads((run / "panel.json").read_text(encoding="utf-8"))
    assert panel[0]["status"] == "UNRESOLVED" and panel[0]["a"] is None and panel[0]["b"] is None
    # an old adjudication is warned about too
    adjudicate(run, old, "UPHELD")
    assert f"adjudicate_{old}.json" in cli(run, "candidates").stderr


def test_the_key_is_stable_for_unchanged_content(tmp_path):
    run = prepared(tmp_path)
    cli(run, "candidates")
    first = [c["key"] for c in read_jl(run / "candidates.jsonl")]
    cli(run, "candidates")
    assert [c["key"] for c in read_jl(run / "candidates.jsonl")] == first


def test_a_lead_with_separators_roundtrips_through_finalize(tmp_path):
    run = make_run(tmp_path, [claim(1)])
    write_all_ok(run)
    jl(run / "claims.jsonl", [claim(1)])
    assert cli(run, "check").returncode == 0
    write_leads(run, [{"anchor_id": "A0001", "summary": "a\u2028b\u2029c\u0085d",
                       "evidence": "e\u2028f", "origin": "reexec"}])
    cli(run, "candidates")
    key = read_jl(run / "candidates.jsonl")[0]["key"]
    refute(run, key, "A", False)
    refute(run, key, "B", False)
    cli(run, "panel")
    assert cli(run, "finalize").returncode == 0
    f = read_jl(run / "findings.jsonl")[0]
    assert f["summary"] == "a\u2028b\u2029c\u0085d"


# --- item 8: method cross-checks, evidence, mixed verdicts

def test_a_sentence_missing_from_every_method_shard_is_caught(runm):
    write_all_ok(runm)
    jl(method_file(runm), method_rows())
    jl(runm / "sentences_for_model.jsonl", [sentence(0), sentence(1), sentence(2), sentence(7)])
    r = cli(runm, "check")
    assert r.returncode == 1 and "method shards do not cover" in r.stderr and "[7]" in r.stderr


def test_sentences_with_no_method_shards_are_caught(tmp_path):
    run = make_run(tmp_path, [claim(1)])
    write_all_ok(run)
    jl(run / "sentences_for_model.jsonl", [sentence(0)])
    r = cli(run, "check")
    assert r.returncode == 1 and "no method shards" in r.stderr


def test_a_shard_index_list_that_disagrees_with_the_shard_file_is_caught(runm):
    write_all_ok(runm)
    jl(method_file(runm), method_rows())
    idx = index(runm)
    idx["methodShards"][0]["indices"] = [0, 1]
    write_index(runm, idx)
    r = cli(runm, "check")
    assert r.returncode == 1 and "`indices` do not match" in r.stderr


@pytest.mark.parametrize("evidence", ["", "  ", None])
@pytest.mark.parametrize("verdict", ["IMPLEMENTED", "STALE", "NOT_IMPLEMENTED"])
def test_a_method_row_needs_evidence(runm, verdict, evidence):
    write_all_ok(runm)
    row = {"index": 1, "claim": "c", "verdict": verdict, "finding_summary": "s"}
    if evidence is not None:
        row["evidence"] = evidence
    jl(method_file(runm), method_rows(overrides={1: [row]}))
    r = cli(runm, "check")
    assert r.returncode == 1 and "empty or missing evidence" in r.stderr


def test_no_claim_does_not_need_evidence(runm):
    write_all_ok(runm)
    jl(method_file(runm), method_rows())
    assert cli(runm, "check").returncode == 0


def test_no_claim_mixed_with_another_verdict_on_one_index_is_a_validation_failure(runm):
    write_all_ok(runm)
    mixed = [{"index": 1, "verdict": "NO_CLAIM"},
             {"index": 1, "claim": "c", "verdict": "IMPLEMENTED", "evidence": "x"}]
    jl(method_file(runm), method_rows(overrides={1: mixed}))
    r = cli(runm, "check")
    assert r.returncode == 1 and "both a NO_CLAIM row and another verdict" in r.stderr and "[1]" in r.stderr


def test_reordering_the_merged_inputs_does_not_change_the_key(tmp_path):
    run = same_anchor_run(tmp_path)
    cli(run, "candidates")
    first = read_jl(run / "candidates.jsonl")[0]
    # the same two disputed claims reported in the opposite order
    shard = index(run)["verifyShards"][0]
    jl(res_file(run, shard), [dispute("C0002", "off by 3", "ev two"), dispute("C0001", "off by 3", "ev one")])
    assert cli(run, "check").returncode == 0
    cli(run, "candidates")
    again = read_jl(run / "candidates.jsonl")[0]
    assert again["key"] == first["key"] and again == first
    assert again["claim_ids"] == sorted(again["claim_ids"])


def test_changed_evidence_changes_the_key(tmp_path):
    run = same_anchor_run(tmp_path)
    cli(run, "candidates")
    first = read_jl(run / "candidates.jsonl")[0]["key"]
    write_all_ok(run, {"C0001": dispute("C0001", "off by 3", "different"),
                       "C0002": dispute("C0002", "off by 3", "ev two")})
    assert cli(run, "check").returncode == 0
    cli(run, "candidates")
    assert read_jl(run / "candidates.jsonl")[0]["key"] != first


def test_two_no_claim_rows_for_one_index_are_rejected(runm):
    write_all_ok(runm)
    twice = [{"index": 1, "verdict": "NO_CLAIM"}, {"index": 1, "verdict": "NO_CLAIM"}]
    jl(method_file(runm), method_rows(overrides={1: twice}))
    r = cli(runm, "check")
    assert r.returncode == 1 and "more than one NO_CLAIM row" in r.stderr and "[1]" in r.stderr
