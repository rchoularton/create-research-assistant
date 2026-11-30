"""scripts/audit/ledger.py: claim ledger + submission gate.

The tests that matter most:

  * test_corrected_value_keeps_open_finding -- the failure the design exists to
    prevent: a finding is open, the underlying value is corrected (so the claim
    text changes), the audit re-runs, and it must NOT report CLEAN; the finding
    must surface via its anchor.
  * test_gate_* -- the gate fails on hash mismatch, on a non-terminal finding,
    on missing RESIDUAL_RISK, and on <100% coverage. No model involved.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import REPO_ROOT

sys.path.insert(0, str(REPO_ROOT / "scripts" / "audit"))
import ledger as L  # noqa: E402

LEDGER = REPO_ROOT / "scripts" / "audit" / "ledger.py"
PAPER = "example-paper"


# --------------------------------------------------------------------------- #
# fixtures / helpers
# --------------------------------------------------------------------------- #

@pytest.fixture
def root(tmp_path) -> Path:
    """A throwaway project root so tests never touch the real papers/ tree."""
    d = tmp_path / "my project"
    (d / "papers" / PAPER).mkdir(parents=True)
    return d


def _write_docx(root: Path, name: str, content: bytes) -> Path:
    p = root / name
    p.write_bytes(content)
    return p


def _good_residual(root: Path, paper: str, run_id: str):
    d = L.audit_dir(paper, root) / "runs" / run_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "RESIDUAL_RISK.md").write_text(
        "## Residual risk\n"
        "- Claims verified by corroboration rather than recomputation: 2\n"
        "- Artifacts in scope that were never opened: none\n"
        "- Anything unverifiable and why: one legacy figure source lost\n"
        "- The audit's own false-finding count: 1 refuted of 5 raised\n",
        encoding="utf-8")


# --------------------------------------------------------------------------- #
# ID semantics -- the load-bearing detail
# --------------------------------------------------------------------------- #

def test_anchor_stable_across_value_correction():
    ctx_wrong = "the intervention accounts for 48% of the change"
    ctx_right = "the intervention accounts for 52% of the change"
    assert L.anchor_id(ctx_wrong) == L.anchor_id(ctx_right), \
        "anchor must be invariant to the numeral"
    assert L.claim_id("NUM", ctx_wrong, "48%") != L.claim_id("NUM", ctx_right, "52%"), \
        "claim_id must change when the asserted value changes"


def test_normalize_blanks_numerals():
    assert L.normalize_context("median follow-up of 3 months") == \
           L.normalize_context("median follow-up of 20 months")


# --------------------------------------------------------------------------- #
# Corrected value, still-open finding
# --------------------------------------------------------------------------- #

def test_corrected_value_keeps_open_finding(root):
    paper = PAPER

    # Run 1: extract the wrong claim, raise a finding against its anchor.
    run1 = "2026-01-01_v1"
    L.append_event(paper, {"event": "run.started", "run_id": run1}, root)
    ctx = "the intervention accounts for 48% of the change"
    aid = L.anchor_id(ctx)
    cid1 = L.claim_id("NUM", ctx, "48%")
    L.append_event(paper, {"event": "claim.extracted", "claim_id": cid1,
                           "anchor_id": aid, "type": "NUM", "value": "48%",
                           "context": ctx, "run_id": run1}, root)
    fid = L.raise_finding(paper, aid, "48% cannot be reproduced (pipeline gives ~52%)",
                          run_id=run1, repo_root=root)

    # The finding is open -> the ledger must NOT be CLEAN.
    st = L.load_state(paper, root)
    assert st.open_findings(), "finding should be open after being raised"
    assert "NOT CLEAN" in L.render_markdown(paper, root)

    # Run 2 (much later): the value is 'corrected' in the manuscript to 52%,
    # which MINTS A NEW CLAIM UNDER THE SAME ANCHOR. The old finding was never
    # closed. The system must still see it via the anchor.
    run2 = "2029-06-01_v1"
    L.append_event(paper, {"event": "run.started", "run_id": run2}, root)
    ctx2 = "the intervention accounts for 52% of the change"
    cid2 = L.claim_id("NUM", ctx2, "52%")
    assert cid2 != cid1
    assert L.anchor_id(ctx2) == aid, "corrected value keeps the same anchor"
    L.append_event(paper, {"event": "claim.extracted", "claim_id": cid2,
                           "anchor_id": aid, "type": "NUM", "value": "52%",
                           "context": ctx2, "run_id": run2}, root)
    L.append_event(paper, {"event": "claim.verified", "claim_id": cid2,
                           "state": "VERIFIED_RECOMPUTED", "method": "recomputed"}, root)

    # reconcile must carry the still-open finding forward (its anchor is present
    # in run2), NOT orphan it, NOT drop it.
    rec = L.reconcile(paper, run2, root)
    assert fid in rec["carry_ids"], "the open finding must be carried forward"

    # And the gate must refuse to pass while it is open.
    res = L.gate(paper, repo_root=root)
    assert not res["pass"]
    assert any("no_open_findings" in r for r in res["reasons"])


# --------------------------------------------------------------------------- #
# Gate arithmetic -- no model
# --------------------------------------------------------------------------- #

@pytest.fixture
def clean_paper(root):
    """A paper whose ledger passes every gate check EXCEPT the one each test
    breaks. Returns (root, paper, run_id, submitted_docx_path)."""
    paper = PAPER
    docx = _write_docx(root, "submitted.docx", b"PK\x03\x04 fake docx bytes one")
    sha = L.sha256_file(docx)
    run = "2026-02-02_v1"
    L.append_event(paper, {"event": "run.started", "run_id": run,
                           "docx_sha256": sha, "docx_path": str(docx)}, root)
    # one fully-verified claim -> 100% coverage, no open findings
    ctx = "we analysed 49 sites over 13 years"
    cid = L.claim_id("NUM", ctx, "49")
    L.append_event(paper, {"event": "claim.extracted", "claim_id": cid,
                           "anchor_id": L.anchor_id(ctx), "type": "NUM",
                           "value": "49", "context": ctx, "run_id": run}, root)
    L.append_event(paper, {"event": "claim.verified", "claim_id": cid,
                           "state": "VERIFIED_RECOMPUTED", "method": "recomputed"}, root)
    _good_residual(root, paper, run)
    return root, paper, run, docx


def test_gate_passes_when_all_conditions_met(clean_paper):
    root, paper, run, docx = clean_paper
    res = L.gate(paper, submit_docx=docx, repo_root=root)
    assert res["pass"], res["reasons"]


def test_gate_fails_on_hash_mismatch(clean_paper):
    root, paper, run, docx = clean_paper
    tampered = _write_docx(root, "tampered.docx", b"PK\x03\x04 DIFFERENT bytes two")
    res = L.gate(paper, submit_docx=tampered, repo_root=root)
    assert not res["pass"]
    assert any("docx_hash_match" in r for r in res["reasons"])


def test_gate_fails_on_open_finding(clean_paper):
    root, paper, run, docx = clean_paper
    ctx = "we analysed 49 sites over 13 years"
    L.raise_finding(paper, L.anchor_id(ctx), "site count looks off",
                    run_id=run, repo_root=root)
    res = L.gate(paper, submit_docx=docx, repo_root=root)
    assert not res["pass"]
    assert any("no_open_findings" in r for r in res["reasons"])


def test_gate_fails_on_missing_residual_risk(clean_paper):
    root, paper, run, docx = clean_paper
    (L.audit_dir(paper, root) / "runs" / run / "RESIDUAL_RISK.md").unlink()
    res = L.gate(paper, submit_docx=docx, repo_root=root)
    assert not res["pass"]
    assert any("residual_risk" in r for r in res["reasons"])


def test_gate_fails_on_incomplete_coverage(clean_paper):
    root, paper, run, docx = clean_paper
    # add an un-verified claim -> coverage drops below 100%
    ctx = "the gap narrowed by 42 percent"
    cid = L.claim_id("NUM", ctx, "42")
    L.append_event(paper, {"event": "claim.extracted", "claim_id": cid,
                           "anchor_id": L.anchor_id(ctx), "type": "NUM",
                           "value": "42", "context": ctx, "run_id": run}, root)
    res = L.gate(paper, submit_docx=docx, repo_root=root)
    assert not res["pass"]
    assert any("full_coverage" in r for r in res["reasons"])


# --------------------------------------------------------------------------- #
# State-machine invariants
# --------------------------------------------------------------------------- #

def test_cannot_report_finding_before_refutation(root):
    """A finding cannot reach author-facing REPORTED without surviving refute."""
    paper = PAPER
    fid = L.raise_finding(paper, "abc1234567", "some claim is wrong", repo_root=root)
    # RAISED -> REPORTED is illegal; must go through UPHELD first.
    with pytest.raises(L.LedgerError):
        L.transition_finding(paper, fid, "REPORTED", repo_root=root)
    L.transition_finding(paper, fid, "UPHELD", repo_root=root)
    L.transition_finding(paper, fid, "REPORTED", repo_root=root)  # now legal
    st = L.load_state(paper, root)
    assert st.findings[fid].state == "REPORTED"


def test_reraise_after_refutation_is_flagged(root):
    paper = PAPER
    aid = "anchor0001"
    f1 = L.raise_finding(paper, aid, "claim is wrong", repo_root=root)
    L.transition_finding(paper, f1, "REFUTED", repo_root=root)
    f2 = L.raise_finding(paper, aid, "claim is wrong, take two", repo_root=root)
    st = L.load_state(paper, root)
    assert st.findings[f2].prior_refutation, \
        "re-raising a refuted anchor must carry the prior-refutation warning"


def test_recomputed_and_corroborated_counted_separately(root):
    paper = PAPER
    for i, method in enumerate(["recomputed", "corroborated"]):
        ctx = f"claim number {i} says something"
        cid = L.claim_id("NUM", ctx, str(i))
        L.append_event(paper, {"event": "claim.extracted", "claim_id": cid,
                               "anchor_id": L.anchor_id(ctx), "type": "NUM",
                               "value": str(i), "context": ctx}, root)
        state = "VERIFIED_RECOMPUTED" if method == "recomputed" else "VERIFIED_CORROBORATED"
        L.append_event(paper, {"event": "claim.verified", "claim_id": cid,
                               "state": state, "method": method}, root)
    counts = L.load_state(paper, root).claim_counts()
    assert counts["VERIFIED_RECOMPUTED"] == 1
    assert counts["VERIFIED_CORROBORATED"] == 1


def test_apply_finding_verdict_paths(root):
    """Verification verdicts map to the right ledger states: UPHELD->REPORTED
    (open, author-facing), REFUTED->terminal, UNRESOLVED->DEFERRED (open)."""
    paper = PAPER
    f_up = L.apply_finding(paper, "anchorUP01", "upheld thing", "UPHELD", repo_root=root)
    f_re = L.apply_finding(paper, "anchorRE01", "refuted thing", "REFUTED", repo_root=root)
    f_un = L.apply_finding(paper, "anchorUN01", "unclear thing", "UNRESOLVED", repo_root=root)
    st = L.load_state(paper, root)
    assert st.findings[f_up].state == "REPORTED"
    assert st.findings[f_re].state == "REFUTED"
    assert st.findings[f_un].state == "DEFERRED"
    # REFUTED is terminal (not open); REPORTED and DEFERRED are open -> block gate.
    open_ids = {f.finding_id for f in st.open_findings()}
    assert f_up in open_ids and f_un in open_ids and f_re not in open_ids


def test_apply_findings_records_refuted_set(root):
    """The refuted set is recorded so a later re-raise of the same anchor warns."""
    paper = PAPER
    L.apply_finding(paper, "anchorDUP1", "claim wrong", "REFUTED", repo_root=root)
    f2 = L.raise_finding(paper, "anchorDUP1", "claim wrong again", repo_root=root)
    assert L.load_state(paper, root).findings[f2].prior_refutation


def test_append_only_roundtrip(root):
    """State is a pure fold over events -- nothing is ever mutated in place."""
    paper = PAPER
    L.append_event(paper, {"event": "run.started", "run_id": "r1"}, root)
    events = L.read_events(paper, root)
    st = L.fold_events(paper, events)
    assert st.latest_run()["run_id"] == "r1"


# --------------------------------------------------------------------------- #
# CLI (the interface the /claim-audit skill drives)
# --------------------------------------------------------------------------- #

def _cli(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(LEDGER), "--repo-root", str(root), *args],
        capture_output=True, text=True, timeout=30,
    )


def test_cli_end_to_end_gate_pass_and_illegal_transition(root):
    """init -> start-run -> load-claims -> apply-verifications -> raise ->
    transition -> gate, through the command line, with the exit codes the
    skill relies on (0 ok, 2 illegal transition, 1 gate fail)."""
    docx = _write_docx(root, "submitted.docx", b"PK\x03\x04 cli docx")
    assert _cli(root, "init", PAPER).returncode == 0
    r = _cli(root, "start-run", PAPER, "--docx", str(docx))
    assert r.returncode == 0
    run_id = r.stdout.strip()
    assert run_id.endswith("_v1")

    ctx = "we enrolled 312 participants"
    claims = root / "claims.jsonl"
    claims.write_text(json.dumps({"type": "NUM", "value": "312", "context": ctx}) + "\n",
                      encoding="utf-8")
    r = _cli(root, "load-claims", PAPER, "--run", run_id, "--file", str(claims))
    assert r.returncode == 0 and "loaded 1 claims" in r.stdout

    cid = L.claim_id("NUM", ctx, "312")
    ver = root / "ver.jsonl"
    ver.write_text(json.dumps({"claim_id": cid, "state": "VERIFIED_RECOMPUTED",
                               "method": "recomputed", "evidence": "n=312"}) + "\n",
                   encoding="utf-8")
    assert _cli(root, "apply-verifications", PAPER, "--file", str(ver)).returncode == 0

    r = _cli(root, "raise", PAPER, "--anchor", L.anchor_id(ctx),
             "--summary", "count disagrees with roster", "--run", run_id)
    assert r.returncode == 0
    fid = r.stdout.strip()
    bad = _cli(root, "transition", PAPER, "--finding", fid, "--to", "REPORTED")
    assert bad.returncode == 2 and "illegal transition" in bad.stderr
    assert _cli(root, "transition", PAPER, "--finding", fid, "--to", "REFUTED").returncode == 0

    # No RESIDUAL_RISK.md yet -> gate fails with exit 1.
    fail = _cli(root, "gate", PAPER, "--submit-docx", str(docx), "--json")
    assert fail.returncode == 1
    assert json.loads(fail.stdout)["pass"] is False

    _good_residual(root, PAPER, run_id)
    ok = _cli(root, "gate", PAPER, "--submit-docx", str(docx))
    assert ok.returncode == 0, ok.stdout
    assert "GATE: PASS" in ok.stdout
