"""The /claim-audit tool chain end to end, with synthetic sub-agent results.

A small hand-built .docx goes through freeze, extract, load, mechanical
verification, pre-sharding, the collector, the ledger ingest, a residual-risk
note and the submission gate, exactly in the order the skill runs them. The
sub-agent result files are written by the test; no model and no network.
"""
from __future__ import annotations

import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from conftest import REPO_ROOT

AUDIT = REPO_ROOT / "scripts" / "audit"
PAPER = "example-paper"
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
SENTENCES = [
    "We enrolled 312.5 people across the study.",
    "The median duration was 14.2 days in 2021.",
    "We used a permutation test to compare groups.",
    "Figure 1. Map of sites. Sites are shown in blue.",
]
RESIDUAL_RISK = """# Residual risk

1. Corroborated rather than recomputed: every claim resolved by data matching or by reading a
   stored value is corroborated, not recomputed.
2. Artifacts never opened: none; the one figure was opened.
3. Unverifiable items: none were unverifiable in this synthetic run.
4. False findings: the audit raised one finding that both lenses and the adjudicator refuted,
   a false-finding rate of 1.0 for this run.
"""


def tool(script, *args, cwd=None):
    return subprocess.run([sys.executable, str(AUDIT / script), *map(str, args)],
                          capture_output=True, text=True, cwd=cwd, timeout=60)


def jl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def read_jl(path):
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


@pytest.fixture
def audit(tmp_path):
    """Everything up to and including pre-sharding. Returns a namespace-like dict."""
    root = tmp_path / "my project"
    docx = root / "papers" / PAPER / "drafts" / "manuscript.docx"
    docx.parent.mkdir(parents=True)
    body = "".join(f"<w:p><w:r><w:t>{t}</w:t></w:r></w:p>" for t in SENTENCES)
    with zipfile.ZipFile(docx, "w") as z:
        z.writestr("word/document.xml", f"<w:document {W}><w:body>{body}</w:body></w:document>")

    def ledger(*a):
        return tool("ledger.py", "--repo-root", root, *a)

    r = ledger("start-run", PAPER)
    assert r.returncode == 0, r.stderr
    run = r.stdout.strip()
    run_dir = root / "papers" / PAPER / "audit" / "runs" / run
    assert ledger("reconcile", PAPER, "--run", run).returncode == 0
    r = tool("freeze_docx.py", "--repo-root", root, "--paper", PAPER, "--run", run, "--docx", docx)
    assert r.returncode == 0, r.stderr
    assert tool("extract_claims.py", "--freeze", run_dir).returncode == 0
    r = ledger("load-claims", PAPER, "--run", run, "--file", run_dir / "claims.jsonl")
    assert r.returncode == 0, r.stderr

    src = run_dir / "source_data"
    src.mkdir()
    (src / "table1.csv").write_text("group,n\nall,312.5\n", encoding="utf-8")   # staged copy
    assert tool("verify_mechanical.py", "--run-dir", run_dir).returncode == 0
    r = ledger("apply-verifications", PAPER, "--file", run_dir / "mechanical_verifications.jsonl")
    assert r.returncode == 0, r.stderr
    assert tool("preshard_claims.py", "--run-dir", run_dir).returncode == 0
    return {"root": root, "docx": docx, "run": run, "run_dir": run_dir, "ledger": ledger}


def shard_index(run_dir):
    return json.loads((run_dir / "agent_shards" / "index.json").read_text(encoding="utf-8"))


def write_agent_results(run_dir, disputed_value="14.2", drop_last_of_first_shard=False):
    """Play the sub-agents: one result per claim, one claim DISPUTED."""
    idx = shard_index(run_dir)
    out = run_dir / "agent_results"
    disputed = None
    for n, shard in enumerate(idx["verifyShards"]):
        rows = []
        for c in read_jl(Path(shard["file"])):
            if c["value"] == disputed_value and c["type"] == "NUM" and disputed is None:
                disputed = c["claim_id"]
                rows.append({"claim_id": c["claim_id"], "state": "DISPUTED", "evidence": "table1.csv",
                             "finding_summary": "paper says 14.2 days, source says 14.1"})
            else:
                rows.append({"claim_id": c["claim_id"], "state": "VERIFIED_CORROBORATED",
                             "evidence": "frozen text, internally consistent"})
        if drop_last_of_first_shard and n == 0:
            rows = rows[:-1]
        jl(out / shard["file"].rsplit("/", 1)[1], rows)
    for m in idx["methodShards"]:
        sentences = read_jl(Path(m["file"]))
        target = next(s for s in sentences if "permutation" in s["sentence"])
        jl(out / m["file"].rsplit("/", 1)[1], [
            {"index": target["index"], "claim": "permutation test", "verdict": "IMPLEMENTED",
             "evidence": "analysis.py:12 (probe: 5 terms, 3 hits)"}])
    return disputed


def test_full_chain_ends_with_the_gate_passing(audit):
    run_dir, run, root, ledger = audit["run_dir"], audit["run"], audit["root"], audit["ledger"]
    assert write_agent_results(run_dir) is not None

    def collect(stage):
        r = tool("collect_results.py", stage, "--run-dir", run_dir)
        assert r.returncode == 0, r.stderr
        return r

    collect("check")
    collect("candidates")
    cands = read_jl(run_dir / "candidates.jsonl")
    assert len(cands) == 1 and cands[0]["verdict"] == "DISPUTED"
    key = cands[0]["key"]
    (run_dir / "agent_results" / f"refute_{key}_A.json").write_text(
        json.dumps({"refuted": True, "reason": "rounding", "lens": "A"}), encoding="utf-8")
    (run_dir / "agent_results" / f"refute_{key}_B.json").write_text(
        json.dumps({"refuted": False, "reason": "evidence is real", "lens": "B"}), encoding="utf-8")
    collect("panel")
    assert [n["key"] for n in read_jl(run_dir / "adjudication_needed.jsonl")] == [key]
    (run_dir / "agent_results" / f"adjudicate_{key}.json").write_text(
        json.dumps({"verdict": "REFUTED", "reason": "14.1 rounds to 14.2 in the source precision"}),
        encoding="utf-8")
    collect("finalize")
    counts = json.loads((run_dir / "counts.json").read_text(encoding="utf-8"))
    assert counts["disputed"] == 1 and counts["refuted"] == 1 and counts["false_finding_rate"] == 1

    r = ledger("apply-verifications", PAPER, "--file", run_dir / "verifications.jsonl")
    assert r.returncode == 0, r.stderr
    r = ledger("apply-findings", PAPER, "--run", run, "--file", run_dir / "findings.jsonl")
    assert r.returncode == 0 and "refuted 1" in r.stdout, r.stderr
    (run_dir / "RESIDUAL_RISK.md").write_text(RESIDUAL_RISK, encoding="utf-8")

    r = ledger("status", PAPER)
    assert "open findings 0" in r.stdout and "CLEAN" in r.stdout
    gate = ledger("gate", PAPER, "--submit-docx", audit["docx"])
    assert gate.returncode == 0, gate.stdout + gate.stderr
    assert "GATE: PASS" in gate.stdout


def test_a_short_shard_stops_the_collector_and_the_gate_does_not_pass(audit):
    run_dir, run, ledger = audit["run_dir"], audit["run"], audit["ledger"]
    write_agent_results(run_dir, drop_last_of_first_shard=True)
    r = tool("collect_results.py", "check", "--run-dir", run_dir)
    assert r.returncode == 1
    assert "missing result for claim_id" in r.stderr
    assert not (run_dir / "verifications.jsonl").exists()

    # Nothing from the failed pass reaches the ledger, so coverage stays incomplete.
    (run_dir / "RESIDUAL_RISK.md").write_text(RESIDUAL_RISK, encoding="utf-8")
    gate = ledger("gate", PAPER, "--submit-docx", audit["docx"], "--json")
    assert gate.returncode == 1
    failed = [c["check"] for c in json.loads(gate.stdout)["checks"] if not c["pass"]]
    assert failed == ["full_coverage"]
