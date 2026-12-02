"""The /claim-audit tool chain end to end, with synthetic sub-agent results.

A small hand-built .docx goes through start-run, reconcile, freeze, extract, load,
mechanical verification, pre-sharding, the collector, the ledger ingest, the
leftover and carried stages, a residual-risk note and the submission gate, in the
order the skill runs them. The sub-agent result files are written by the test; no
model, no network. The helper lives in tests/claim_audit_chain.py.
"""
from __future__ import annotations

import json
import sys

import pytest

from claim_audit_chain import AUDIT, PAPER, RESIDUAL_RISK, Audit, jl, read_jl, sentences_for, tool

sys.path.insert(0, str(AUDIT))
import collect_results as C  # noqa: E402


@pytest.fixture
def audit(tmp_path):
    return Audit(tmp_path).start()


def test_full_chain_ends_with_the_gate_passing(audit):
    assert audit.write_agent_results() is not None
    audit.collect("check")
    key = audit.panel(a=True, b=False, adjudication="REFUTED")
    assert [n["key"] for n in read_jl(audit.run_dir / "adjudication_needed.jsonl")] == [key]
    audit.ingest()
    counts = json.loads((audit.run_dir / "counts.json").read_text(encoding="utf-8"))
    assert counts["disputed"] == 1 and counts["refuted"] == 1 and counts["false_finding_rate"] == 1

    status = audit.ledger("status", PAPER).stdout.splitlines()[0]
    assert "open findings 0" in status and status.endswith("| CLEAN") and "NOT CLEAN" not in status
    gate = audit.ledger("gate", PAPER, "--submit-docx", audit.docx)
    assert gate.returncode == 0, gate.stdout + gate.stderr
    assert "GATE: PASS" in gate.stdout


def test_a_short_shard_stops_the_collector_and_the_gate_does_not_pass(audit):
    audit.write_agent_results(drop_last_of_first_shard=True)
    r = tool("collect_results.py", "check", "--run-dir", audit.run_dir)
    assert r.returncode == 1
    assert "missing result for claim_id" in r.stderr
    assert not (audit.run_dir / "verifications.jsonl").exists()

    # Nothing from the failed pass reaches the ledger, so coverage stays incomplete.
    (audit.run_dir / "RESIDUAL_RISK.md").write_text(RESIDUAL_RISK, encoding="utf-8")
    gate = audit.ledger("gate", PAPER, "--submit-docx", audit.docx, "--json")
    assert gate.returncode == 1
    failed = [c["check"] for c in json.loads(gate.stdout)["checks"] if not c["pass"]]
    assert failed == ["full_coverage"]


def test_an_upheld_finding_blocks_the_gate_until_it_is_closed_in_a_later_run(tmp_path):
    a = Audit(tmp_path).start(duration="14.2")
    a.write_agent_results()
    a.collect("check")
    a.panel(a=False, b=False)
    a.ingest()
    first = a.ledger("status", PAPER)
    assert "open findings 1" in first.stdout and "NOT CLEAN" in first.stdout
    assert a.ledger("gate", PAPER, "--submit-docx", a.docx).returncode == 1
    fid = a.open_finding_id()
    a.advance(fid, "DECIDED", "APPLIED")          # the author decides and edits the manuscript

    b = Audit(root=a.root).start(duration="14.1", name="manuscript_revised.docx")
    assert b.run != a.run
    b.write_agent_results(disputed_value=None)
    b.collect("check")
    b.collect("candidates")
    b.collect("panel")
    b.ingest()
    out = b.carried()
    assert fid in out and "result: ELIGIBLE_TO_CLOSE" in out
    b.advance(fid, "CLOSED_VERIFIED")
    # The first run's disputed claim (14.2) stays DISPUTED in the ledger; DISPUTED counts as covered.
    assert b.ledger("gate", PAPER, "--submit-docx", b.docx).returncode == 0


def test_the_gate_fails_on_an_abandoned_run_until_leftover_claims_are_superseded(tmp_path):
    a = Audit(tmp_path).start(sentences=["We enrolled 77.5 people.", "Median stay was 4.4 days."])
    # run a is abandoned here: claims loaded, nothing verified beyond the mechanical pass
    b = Audit(root=a.root).start(sentences=sentences_for("14.2"), name="other_text.docx")
    b.write_agent_results(disputed_value=None)
    b.collect("check")
    b.collect("candidates")
    b.collect("panel")
    b.ingest()
    gate = b.ledger("gate", PAPER, "--submit-docx", b.docx, "--json")
    assert gate.returncode == 1
    assert [c["check"] for c in json.loads(gate.stdout)["checks"] if not c["pass"]] == ["full_coverage"]

    listed = b.leftover().strip().splitlines()
    leftover_ids = [l.split("\t")[0] for l in listed[1:]]
    assert listed[0].startswith(f"{len(leftover_ids)} leftover claim(s)") and leftover_ids
    # exactly the claims of run a that run b does not contain and that were never verified
    in_a = {c["claim_id"] for c in read_jl(a.run_dir / "claims.jsonl")}
    in_b = {c["claim_id"] for c in read_jl(b.run_dir / "claims.jsonl")}
    mech = {v["claim_id"] for v in read_jl(a.run_dir / "mechanical_verifications.jsonl")}
    assert set(leftover_ids) == (in_a - in_b) - mech

    for cid in leftover_ids:
        r = b.ledger("verify", PAPER, "--claim", cid, "--state", "SUPERSEDED",
                     "--evidence", f"not in the manuscript audited in run {b.run}")
        assert r.returncode == 0, r.stderr
    assert b.leftover().startswith("0 leftover claim(s)")
    gate = b.ledger("gate", PAPER, "--submit-docx", b.docx)
    assert gate.returncode == 0, gate.stdout + gate.stderr


def test_leftover_for_an_unknown_run_exits_1(audit):
    r = tool("collect_results.py", "leftover", "--paper", PAPER, "--run", "nope",
             "--run-dir", audit.run_dir, "--repo-root", audit.root)
    assert r.returncode == 1


# --- line separators end to end (part 1 tools and the collector)

@pytest.mark.parametrize("sep", [" ", " ", "\u0085"])
def test_a_manuscript_with_a_line_separator_next_to_a_number_goes_end_to_end(tmp_path, sep):
    sents = [f"We enrolled 312.5{sep}people across the study.",
             f"The median duration was 14.2 days{sep}in 2021.",
             "We used a permutation test to compare groups."]
    a = Audit(tmp_path).start(sentences=sents)
    for name in ("claims.jsonl", "sentences_for_model.jsonl", "claims_for_agents.jsonl"):
        text = (a.run_dir / name).read_text(encoding="utf-8")
        assert len(text.splitlines()) == len(text.split("\n")) - 1, name   # no stray separator
    for shard in (a.run_dir / "agent_shards").glob("*.jsonl"):
        t = shard.read_text(encoding="utf-8")
        assert len(t.splitlines()) == len(t.split("\n")) - 1, shard.name
    a.write_agent_results()
    a.collect("check")
    a.panel(a=False, b=False)
    a.ingest()
    ledger_text = (a.root / "papers" / PAPER / "audit" / "ledger.jsonl").read_text(encoding="utf-8")
    assert len(ledger_text.splitlines()) == len(ledger_text.split("\n")) - 1
    assert a.ledger("status", PAPER).returncode == 0
    # the finding id the collector computes is the one the ledger derived
    f = read_jl(a.run_dir / "findings.jsonl")[0]
    assert C.ledger_finding_id(f["anchor_id"], f["summary"]) == a.open_finding_id()


def test_a_lead_containing_a_separator_no_longer_makes_finalize_refuse(tmp_path):
    a = Audit(tmp_path).start()
    a.write_agent_results(disputed_value=None)
    a.collect("check")
    a.write_leads([{"anchor_id": a.anchor_of("median duration"), "summary": "typed by hand here",
                    "evidence": "make_doc.py:9\u0085line", "origin": "scanner"}])
    key = a.panel(a=False, b=False)
    a.collect("finalize")
    assert read_jl(a.run_dir / "findings.jsonl")[0]["key"] == key
    a.ingest()
    assert a.ledger("status", PAPER).returncode == 0


# --- carried: each word, and each condition that withholds ELIGIBLE_TO_CLOSE

def applied_finding_run(tmp_path, with_lead=False):
    """Run a upholds one finding on the duration sentence; the author applies a fix."""
    a = Audit(tmp_path).start(duration="14.2")
    if with_lead:
        a.write_agent_results(disputed_value=None)
        a.collect("check")
        a.write_leads([{"anchor_id": a.anchor_of("median duration"), "summary": "lead summary",
                        "evidence": "d", "origin": "scanner"}])
    else:
        a.write_agent_results()
        a.collect("check")
    a.panel(a=False, b=False)
    a.ingest()
    fid = a.open_finding_id()
    a.advance(fid, "DECIDED", "APPLIED")
    return a, fid


def second_run(a, duration="14.1", sentences=None, name="second.docx"):
    return Audit(root=a.root).start(duration=duration, name=name, sentences=sentences)


def clean_second_run(b, **kw):
    b.write_agent_results(disputed_value=None, **kw)
    b.collect("check")
    b.collect("candidates")
    b.collect("panel")
    b.ingest()


def result_of(out, fid):
    block = out[out.index(fid):]
    line = [l for l in block.splitlines() if l.strip().startswith("result:")][0]
    return line.strip()[len("result: "):]


def test_eligible_to_close(tmp_path):
    a, fid = applied_finding_run(tmp_path)
    b = second_run(a)
    clean_second_run(b)
    out = b.carried()
    assert result_of(out, fid) == "ELIGIBLE_TO_CLOSE"
    assert "sources: verify" in out and "state: APPLIED" in out
    assert "claims at the anchor in this run" in out and "method rows at the anchor" in out


def test_anchor_absent(tmp_path):
    a, fid = applied_finding_run(tmp_path)
    b = second_run(a, sentences=["We enrolled 312.5 people across the study.",
                                 "We used a permutation test to compare groups."])
    clean_second_run(b)
    assert result_of(b.carried(), fid) == "ANCHOR_ABSENT"


def test_reopen_names_the_upheld_finding_and_the_open_finding_is_not_reset(tmp_path):
    a, fid = applied_finding_run(tmp_path)
    b = second_run(a, duration="14.2")                       # the manuscript was not corrected
    b.write_agent_results()
    b.collect("check")
    key = b.panel(a=False, b=False)
    b.collect("finalize")
    r = b.ledger("apply-findings", PAPER, "--run", b.run, "--file", b.run_dir / "findings.jsonl")
    assert "left unchanged 1" in r.stdout and "unchanged" in r.stdout
    assert b.ledger("apply-verifications", PAPER, "--file", b.run_dir / "verifications.jsonl").returncode == 0
    line = result_of(b.carried(), fid)
    assert line.startswith("REOPEN") and key in line


def test_a_claim_that_is_unreachable_withholds_eligibility(tmp_path):
    a, fid = applied_finding_run(tmp_path)
    b = second_run(a)
    clean_second_run(b, states={"14.1": "UNREACHABLE"})
    line = result_of(b.carried(), fid)
    assert line.startswith("KEEP_OPEN") and "claims not verified" in line and "UNREACHABLE" in line


def test_only_some_claims_verified_withholds_eligibility(tmp_path):
    a, fid = applied_finding_run(tmp_path)
    b = second_run(a)
    clean_second_run(b, states={"2021": "UNREACHABLE"})        # 14.1 verified, 2021 not
    line = result_of(b.carried(), fid)
    assert line.startswith("KEEP_OPEN") and "claims not verified" in line


def test_a_refuted_candidate_at_the_anchor_withholds_eligibility(tmp_path):
    a, fid = applied_finding_run(tmp_path)
    b = second_run(a)
    b.write_agent_results(disputed_value="14.1", note=" (a different finding)")
    b.collect("check")
    b.panel(a=True, b=True)                                     # refuted by both lenses
    b.ingest()
    line = result_of(b.carried(), fid)
    assert line.startswith("KEEP_OPEN") and "candidate at the anchor (REFUTED)" in line


def test_a_stale_method_row_at_a_sentence_sharing_the_anchor_withholds_eligibility(tmp_path):
    a, fid = applied_finding_run(tmp_path)
    b = second_run(a)
    idx = [s["index"] for s in read_jl(b.run_dir / "sentences_for_model.jsonl")
           if "median duration" in s["sentence"]][0]
    b.write_agent_results(disputed_value=None, method_overrides={idx: [
        {"index": idx, "claim": "median", "verdict": "STALE", "evidence": "history only",
         "finding_summary": "median only in an old commit"}]})
    b.collect("check")
    b.panel(a=True, b=True)
    b.ingest()
    line = result_of(b.carried(), fid)
    assert line.startswith("KEEP_OPEN") and "not IMPLEMENTED or NO_CLAIM" in line


def test_a_sentence_with_no_method_row_withholds_eligibility(tmp_path):
    a, fid = applied_finding_run(tmp_path)
    b = second_run(a)
    b.write_agent_results(disputed_value=None)
    b.collect("check")
    rows = read_jl(b.run_dir / "method_claims.jsonl")
    jl(b.run_dir / "method_claims.jsonl", [r for r in rows if "median duration" not in r["sentence"]])
    b.collect("candidates")
    b.collect("panel")
    b.ingest()
    line = result_of(b.carried(), fid)
    assert line.startswith("KEEP_OPEN") and "no method row" in line


def test_a_lead_sourced_finding_is_never_eligible(tmp_path):
    a, fid = applied_finding_run(tmp_path, with_lead=True)
    assert "lead:scanner" in read_jl(a.run_dir / "findings.jsonl")[0]["sources"]
    b = second_run(a)
    clean_second_run(b)
    line = result_of(b.carried(), fid)
    assert line.startswith("KEEP_OPEN") and "lead" in line and "repeat that step" in line


def test_unknown_sources_are_never_eligible(tmp_path):
    a, fid = applied_finding_run(tmp_path)
    (a.run_dir / "findings.jsonl").unlink()
    b = second_run(a)
    clean_second_run(b)
    out = b.carried()
    line = result_of(out, fid)
    assert "sources: unknown" in out and line.startswith("KEEP_OPEN") and "unknown" in line


def test_a_finding_that_is_not_applied_is_kept_open_and_only_the_four_words_appear(tmp_path):
    a = Audit(tmp_path).start()
    a.write_agent_results()
    a.collect("check")
    a.panel(a=False, b=False)
    a.ingest()
    fid = a.open_finding_id()                                   # REPORTED, no fix recorded
    b = second_run(a)
    clean_second_run(b)
    out = b.carried()
    assert result_of(out, fid).startswith("KEEP_OPEN") and "not APPLIED" in out
    words = [l.strip().split()[1] for l in out.splitlines() if l.strip().startswith("result:")]
    assert set(words) <= {"ANCHOR_ABSENT", "REOPEN", "ELIGIBLE_TO_CLOSE", "KEEP_OPEN"}


def test_an_orphaned_finding_whose_anchor_is_back_stays_open_and_one_whose_anchor_is_gone_is_absent(tmp_path):
    a, fid = applied_finding_run(tmp_path)
    a.advance(fid, "ORPHANED")
    b = second_run(a)
    clean_second_run(b)
    assert result_of(b.carried(), fid).startswith("KEEP_OPEN")
    c = second_run(a, sentences=["We used a permutation test to compare groups."], name="third.docx")
    clean_second_run(c)
    assert result_of(c.carried(), fid) == "ANCHOR_ABSENT"


def test_carried_with_nothing_to_carry(audit):
    r = tool("collect_results.py", "carried", "--paper", PAPER, "--run", audit.run,
             "--run-dir", audit.run_dir, "--repo-root", audit.root)
    assert r.returncode == 0 and "no findings carried" in r.stdout
    assert tool("collect_results.py", "carried", "--paper", PAPER, "--run", "nope",
                "--run-dir", audit.run_dir, "--repo-root", audit.root).returncode == 1
