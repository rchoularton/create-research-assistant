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
    r = tool("collect_results.py", "leftover", "--paper", PAPER, "--run", "nope", "--repo-root", audit.root)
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


def test_the_same_finding_upheld_again_has_already_moved_and_is_kept_open(tmp_path):
    a, fid = applied_finding_run(tmp_path)
    b = second_run(a, duration="14.2")                       # the manuscript was not corrected
    b.write_agent_results()
    b.collect("check")
    b.panel(a=False, b=False)
    b.collect("finalize")
    r = b.ledger("apply-findings", PAPER, "--run", b.run, "--file", b.run_dir / "findings.jsonl")
    assert f"{fid}: was applied before; moved by this run's panel verdict UPHELD" in r.stdout
    assert "left unchanged 0" in r.stdout
    assert b.ledger("apply-verifications", PAPER, "--file", b.run_dir / "verifications.jsonl").returncode == 0
    # the ledger did it, by legal transitions, with a note naming the run and the verdict
    notes = [e["note"] for e in b.events() if e["event"] == "finding.state" and e["finding_id"] == fid][-2:]
    assert all(b.run in n and "panel verdict UPHELD" in n for n in notes)
    out = b.carried()
    line = result_of(out, fid)
    assert "state: REPORTED" in out and line.startswith("KEEP_OPEN") and "not APPLIED" in line
    assert "this run's panel verdict for this same finding: UPHELD" in out
    assert "REOPEN" not in out


def test_a_different_upheld_finding_at_the_same_anchor_leaves_an_applied_one_applied_and_is_named(tmp_path):
    a, fid = applied_finding_run(tmp_path)
    b = second_run(a)
    b.write_agent_results(disputed_value="14.1", note=" (a different finding)")
    b.collect("check")
    b.panel(a=False, b=False)
    b.ingest()
    out = b.carried()
    other = [l for l in out.splitlines() if "raised a different finding at this anchor" in l]
    assert other and "UPHELD" in other[0] and "a different finding" in other[0]
    assert "state: APPLIED" in out
    assert result_of(out, fid).startswith("KEEP_OPEN") and "different finding at the anchor" in result_of(out, fid)


def test_an_orphaned_finding_detected_again_and_upheld_is_moved_by_the_ledger(tmp_path):
    a, fid = applied_finding_run(tmp_path)
    a.advance(fid, "ORPHANED")
    b = second_run(a, duration="14.2")
    b.write_agent_results()
    b.collect("check")
    b.panel(a=False, b=False)
    b.ingest()
    out = b.carried()
    assert "state: REPORTED" in out and "this run's panel verdict for this same finding: UPHELD" in out
    assert result_of(out, fid).startswith("KEEP_OPEN")


def test_anchor_absent_follows_orphaned_to_cancelled_and_the_gate_then_passes(tmp_path):
    a, fid = applied_finding_run(tmp_path)
    b = second_run(a, sentences=["We enrolled 312.5 people across the study.",
                                 "We used a permutation test to compare groups."])
    clean_second_run(b)
    assert result_of(b.carried(), fid) == "ANCHOR_ABSENT"
    # undecided: the finding stays open and blocks the gate
    b.advance(fid, "ORPHANED")
    gate = b.ledger("gate", PAPER, "--submit-docx", b.docx, "--json")
    assert [c["check"] for c in json.loads(gate.stdout)["checks"] if not c["pass"]] == ["no_open_findings"]
    # with the author's agreement: CANCELLED with a note; CLOSED_VERIFIED and UPHELD are not on this path
    r = b.ledger("transition", PAPER, "--finding", fid, "--to", "CANCELLED",
                 "--note", f"the anchor left the manuscript in run {b.run}")
    assert r.returncode == 0, r.stderr
    assert b.ledger("gate", PAPER, "--submit-docx", b.docx).returncode == 0


def test_an_already_orphaned_finding_goes_straight_to_cancelled(tmp_path):
    a, fid = applied_finding_run(tmp_path)
    a.advance(fid, "ORPHANED")
    b = second_run(a, sentences=["We used a permutation test to compare groups."], name="gone.docx")
    clean_second_run(b)
    assert "state: ORPHANED" in b.carried() and result_of(b.carried(), fid) == "ANCHOR_ABSENT"
    assert b.ledger("transition", PAPER, "--finding", fid, "--to", "CANCELLED").returncode == 0


@pytest.mark.parametrize("missing", ["candidates.jsonl", "findings.jsonl", "method_claims.jsonl"])
def test_carried_fails_closed_when_one_of_this_runs_files_is_missing(tmp_path, missing):
    a, fid = applied_finding_run(tmp_path)
    b = second_run(a)
    clean_second_run(b)
    assert b.carried()
    (b.run_dir / missing).unlink()
    r = tool("collect_results.py", "carried", "--paper", PAPER, "--run", b.run, "--repo-root", b.root)
    assert r.returncode == 1 and missing in r.stderr and "ELIGIBLE_TO_CLOSE" not in r.stdout


def test_carried_fails_closed_after_check_is_re_run(tmp_path):
    a, fid = applied_finding_run(tmp_path)
    b = second_run(a)
    clean_second_run(b)
    b.collect("check")                         # re-running check clears candidates.jsonl and findings.jsonl
    r = tool("collect_results.py", "carried", "--paper", PAPER, "--run", b.run, "--repo-root", b.root)
    assert r.returncode == 1 and "candidates.jsonl" in r.stderr


def test_an_upheld_lead_at_the_anchor_is_never_missed_by_carried(tmp_path):
    a, fid = applied_finding_run(tmp_path)
    b = second_run(a)
    b.write_agent_results(disputed_value=None)
    b.collect("check")
    b.write_leads([{"anchor_id": a.anchor_of("median duration"), "summary": "a lead", "evidence": "d",
                    "origin": "reexec"}])
    b.panel(a=False, b=False)
    b.ingest()
    out = b.carried()
    assert result_of(out, fid).startswith("KEEP_OPEN") and "candidate at the anchor (UPHELD)" in out


def test_carried_and_leftover_derive_the_run_folder_and_refuse_a_missing_one(tmp_path):
    a, fid = applied_finding_run(tmp_path)
    b = second_run(a)
    clean_second_run(b)
    import shutil
    shutil.rmtree(b.run_dir)
    for stage in ("carried", "leftover"):
        r = tool("collect_results.py", stage, "--paper", PAPER, "--run", b.run, "--repo-root", b.root)
        assert r.returncode == 1 and "does not exist" in r.stderr
    r = tool("collect_results.py", "carried", "--paper", PAPER, "--run", b.run, "--run-dir", "x", "--repo-root", b.root)
    assert r.returncode == 2                     # the flag is gone: the folder is never taken from the caller


def test_sources_are_combined_across_several_earlier_runs(tmp_path):
    root = tmp_path / "proj"
    runs = root / "papers" / PAPER / "audit" / "runs"
    fid = C.ledger_finding_id("A1", "same summary")
    for name, srcs in (("2026-01-01_v1", ["verify"]), ("2026-01-02_v1", ["lead:scanner"]),
                       ("2026-01-03_v1", ["method", "verify"])):
        jl(runs / name / "findings.jsonl", [{"anchor_id": "A1", "summary": "same summary",
                                              "verdict": "UPHELD", "sources": srcs}])
    jl(runs / "2026-01-04_v1" / "findings.jsonl", [{"anchor_id": "A1", "summary": "same summary",
                                                     "verdict": "UPHELD", "sources": ["other"]}])   # the current run
    jl(runs / "2026-01-00_v1" / "findings.jsonl", [{"anchor_id": "A1", "summary": "same summary"}])  # no sources
    got = C.earlier_sources(PAPER, "2026-01-04_v1", root)
    assert got == {fid: {"verify", "lead:scanner", "method"}}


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


def lead_second_run(tmp_path, steps=None):
    a, fid = applied_finding_run(tmp_path, with_lead=True)
    assert "lead:scanner" in read_jl(a.run_dir / "findings.jsonl")[0]["sources"]
    b = second_run(a)
    if steps is not None:
        (b.run_dir / "steps_run.json").write_text(steps, encoding="utf-8")
    clean_second_run(b)
    return a, b, fid


@pytest.mark.parametrize("steps", [None, '{"scanner": false, "reexec": true}', "{broken", "[]", '{"scanner": "yes"}'])
def test_a_lead_sourced_finding_is_kept_open_unless_its_step_was_repeated(tmp_path, steps):
    a, b, fid = lead_second_run(tmp_path, steps)
    out = b.carried()
    line = result_of(out, fid)
    assert line.startswith("KEEP_OPEN") and "scanner step was not repeated" in line and "repeat the scanner step" in line
    assert "scanner=False" in out


def test_a_lead_sourced_finding_is_eligible_when_every_origin_among_its_sources_was_repeated(tmp_path):
    a, b, fid = lead_second_run(tmp_path, '{"scanner": true, "reexec": false}')
    out = b.carried()
    assert result_of(out, fid) == "ELIGIBLE_TO_CLOSE" and "scanner=True" in out


def test_every_lead_origin_among_the_sources_must_be_repeated(tmp_path):
    a, fid = applied_finding_run(tmp_path, with_lead=True)
    # the same finding was also found by a re-execution lead in an earlier run
    f = read_jl(a.run_dir / "findings.jsonl")
    f[0]["sources"] = ["lead:reexec", "lead:scanner"]
    jl(a.run_dir / "findings.jsonl", f)
    b = second_run(a)
    (b.run_dir / "steps_run.json").write_text('{"scanner": true}', encoding="utf-8")
    clean_second_run(b)
    line = result_of(b.carried(), fid)
    assert line.startswith("KEEP_OPEN") and "repeat the reexec step" in line and "repeat the scanner step" not in line


def test_an_applied_finding_that_stays_keep_open_can_be_accepted_as_a_risk_and_the_gate_passes(tmp_path):
    a, b, fid = lead_second_run(tmp_path)                       # steps_run.json missing: not repeated
    assert result_of(b.carried(), fid).startswith("KEEP_OPEN")
    r = b.ledger("transition", PAPER, "--finding", fid, "--to", "ACCEPTED_RISK",
                 "--decision", "2026-12-02 fix applied; could not be re-verified")
    assert r.returncode == 0, r.stderr
    assert b.ledger("gate", PAPER, "--submit-docx", b.docx).returncode == 0


def test_a_fix_marked_applied_during_this_run_is_not_eligible(tmp_path):
    a = Audit(tmp_path).start(duration="14.2")
    a.write_agent_results()
    a.collect("check")
    a.panel(a=False, b=False)
    a.ingest()
    fid = a.open_finding_id()
    a.advance(fid, "DECIDED")                                    # DECIDED when run 2 starts
    b = second_run(a, duration="14.2")                           # run 2 froze the unrevised manuscript
    clean_second_run(b, states=None)
    b.advance(fid, "APPLIED")                                    # the walk marks it applied during run 2
    out = b.carried()
    line = result_of(out, fid)
    assert "marked APPLIED during this run" in out
    assert line.startswith("KEEP_OPEN") and "audit the revised manuscript in a new run" in line


def test_unknown_sources_are_never_eligible(tmp_path):
    a, fid = applied_finding_run(tmp_path)
    (a.run_dir / "findings.jsonl").unlink()
    b = second_run(a)
    clean_second_run(b)
    out = b.carried()
    line = result_of(out, fid)
    assert "sources: unknown" in out and line.startswith("KEEP_OPEN") and "unknown" in line


def test_a_finding_that_is_not_applied_is_kept_open_and_only_the_three_words_appear(tmp_path):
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
    assert set(words) <= {"ANCHOR_ABSENT", "ELIGIBLE_TO_CLOSE", "KEEP_OPEN"}


def test_an_orphaned_finding_whose_anchor_is_back_stays_open_and_one_whose_anchor_is_gone_is_absent(tmp_path):
    a, fid = applied_finding_run(tmp_path)
    a.advance(fid, "ORPHANED")
    b = second_run(a)
    clean_second_run(b)
    assert result_of(b.carried(), fid).startswith("KEEP_OPEN")
    c = second_run(a, sentences=["We used a permutation test to compare groups."], name="third.docx")
    clean_second_run(c)
    assert result_of(c.carried(), fid) == "ANCHOR_ABSENT"


def test_carried_with_nothing_to_carry_still_needs_this_runs_files(audit):
    args = ("collect_results.py", "carried", "--paper", PAPER, "--run", audit.run, "--repo-root", audit.root)
    assert tool(*args).returncode == 1                          # nothing has been collected yet
    audit.write_agent_results(disputed_value=None)
    audit.collect("check")
    audit.collect("candidates")
    audit.collect("panel")
    audit.collect("finalize")
    r = tool(*args)
    assert r.returncode == 0 and "no findings carried" in r.stdout
    assert tool("collect_results.py", "carried", "--paper", PAPER, "--run", "nope",
                "--repo-root", audit.root).returncode == 1
