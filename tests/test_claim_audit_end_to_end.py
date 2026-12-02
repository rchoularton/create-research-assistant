"""The /claim-audit tool chain end to end, with synthetic sub-agent results.

A small hand-built .docx goes through freeze, extract, load, reconcile, mechanical
verification, pre-sharding, the collector, the ledger ingest, the carried-finding
step, a residual-risk note and the submission gate, in the order the skill runs
them. The sub-agent result files are written by the test; no model, no network.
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


def sentences_for(duration="14.2"):
    return [
        "We enrolled 312.5 people across the study.",
        f"The median duration was {duration} days in 2021.",
        "We used a permutation test to compare groups.",
        "Figure 1. Map of sites. Sites are shown in blue.",
    ]


RESIDUAL_RISK = """# Residual risk

1. Corroborated rather than recomputed: every claim resolved by data matching or by reading a
   stored value is corroborated, not recomputed.
2. Artifacts never opened: none; the one figure was opened.
3. Unverifiable items: none were unverifiable in this synthetic run.
4. False findings: the audit raised one finding that the panel refuted, so the false-finding
   rate for this run is recorded in counts.json.
"""
SEP = " "   # a line separator inside a value must not break any file


def tool(script, *args, cwd=None):
    return subprocess.run([sys.executable, str(AUDIT / script), *map(str, args)],
                          capture_output=True, text=True, cwd=cwd, timeout=60)


def jl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def read_jl(path):
    return [json.loads(l) for l in path.read_text(encoding="utf-8").split("\n") if l.strip()]


class Audit:
    """One paper in a throwaway project root; each call to `start` is one run."""

    def __init__(self, tmp_path=None, root=None):
        self.root = root or tmp_path / "my project"
        (self.root / "papers" / PAPER / "drafts").mkdir(parents=True, exist_ok=True)

    def ledger(self, *a):
        return tool("ledger.py", "--repo-root", self.root, *a)

    def start(self, duration="14.2", name="manuscript.docx"):
        """start-run, freeze, extract, load-claims, reconcile, stage, mechanical, shard."""
        self.docx = self.root / "papers" / PAPER / "drafts" / name
        body = "".join(f"<w:p><w:r><w:t>{t}</w:t></w:r></w:p>" for t in sentences_for(duration))
        with zipfile.ZipFile(self.docx, "w") as z:
            z.writestr("word/document.xml", f"<w:document {W}><w:body>{body}</w:body></w:document>")
        r = self.ledger("start-run", PAPER)
        assert r.returncode == 0, r.stderr
        self.run = r.stdout.strip()
        assert self.run
        self.run_dir = self.root / "papers" / PAPER / "audit" / "runs" / self.run
        r = tool("freeze_docx.py", "--repo-root", self.root, "--paper", PAPER, "--run", self.run,
                 "--docx", self.docx)
        assert r.returncode == 0, r.stderr
        assert tool("extract_claims.py", "--freeze", self.run_dir).returncode == 0
        r = self.ledger("load-claims", PAPER, "--run", self.run, "--file", self.run_dir / "claims.jsonl")
        assert r.returncode == 0, r.stderr
        r = self.ledger("reconcile", PAPER, "--run", self.run)   # after load-claims, so orphans are detected
        assert r.returncode == 0, r.stderr
        src = self.run_dir / "source_data"
        src.mkdir()
        (src / "table1.csv").write_text("group,n\nall,312.5\n", encoding="utf-8")   # staged copy
        assert tool("verify_mechanical.py", "--run-dir", self.run_dir).returncode == 0
        r = self.ledger("apply-verifications", PAPER, "--file", self.run_dir / "mechanical_verifications.jsonl")
        assert r.returncode == 0, r.stderr
        assert tool("preshard_claims.py", "--run-dir", self.run_dir).returncode == 0
        return self

    def index(self):
        return json.loads((self.run_dir / "agent_shards" / "index.json").read_text(encoding="utf-8"))

    def write_agent_results(self, disputed_value="14.2", drop_last_of_first_shard=False, note=""):
        """Play the sub-agents: one result per claim, one claim DISPUTED (or none)."""
        idx, out, disputed = self.index(), self.run_dir / "agent_results", None
        for n, shard in enumerate(idx["verifyShards"]):
            rows = []
            for c in read_jl(Path(shard["file"])):
                if disputed_value and c["value"] == disputed_value and c["type"] == "NUM" and disputed is None:
                    disputed = c["claim_id"]
                    rows.append({"claim_id": c["claim_id"], "state": "DISPUTED",
                                 "evidence": f"table1.csv{SEP}row 3",
                                 "finding_summary": f"paper says {disputed_value} days, source says 14.1{note}"})
                else:
                    rows.append({"claim_id": c["claim_id"], "state": "VERIFIED_CORROBORATED",
                                 "evidence": "frozen text, internally consistent"})
            if drop_last_of_first_shard and n == 0:
                rows = rows[:-1]
            jl(out / Path(shard["file"]).name, rows)
        for m in idx["methodShards"]:
            rows = []
            for s in read_jl(Path(m["file"])):
                if "permutation" in s["sentence"]:
                    rows.append({"index": s["index"], "claim": "permutation test", "verdict": "IMPLEMENTED",
                                 "evidence": "analysis.py:12 (probe: 5 terms, 3 hits)"})
                else:
                    rows.append({"index": s["index"], "verdict": "NO_CLAIM"})
            jl(out / Path(m["file"]).name, rows)
        return disputed

    def collect(self, stage, ok=True):
        r = tool("collect_results.py", stage, "--run-dir", self.run_dir)
        assert (r.returncode == 0) == ok, r.stderr
        return r

    def panel(self, a, b, adjudication=None):
        """Run candidates + panel for the single candidate; write the lens results."""
        self.collect("candidates")
        key = read_jl(self.run_dir / "candidates.jsonl")[0]["key"]
        out = self.run_dir / "agent_results"
        out.mkdir(exist_ok=True)
        for lens, refuted in (("A", a), ("B", b)):
            (out / f"refute_{key}_{lens}.json").write_text(
                json.dumps({"refuted": refuted, "reason": f"lens {lens}{SEP}reasoning", "lens": lens}),
                encoding="utf-8")
        self.collect("panel")
        if adjudication:
            (out / f"adjudicate_{key}.json").write_text(
                json.dumps({"verdict": adjudication, "reason": "adjudicated"}), encoding="utf-8")
        return key

    def ingest(self):
        """finalize, then apply findings BEFORE verifications, as the skill does."""
        self.collect("finalize")
        r = self.ledger("apply-findings", PAPER, "--run", self.run, "--file", self.run_dir / "findings.jsonl")
        assert r.returncode == 0, r.stderr
        r = self.ledger("apply-verifications", PAPER, "--file", self.run_dir / "verifications.jsonl")
        assert r.returncode == 0, r.stderr
        (self.run_dir / "RESIDUAL_RISK.md").write_text(RESIDUAL_RISK, encoding="utf-8")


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


def open_finding_id(a):
    out = a.ledger("status", PAPER).stdout
    return [l.split()[1] for l in out.splitlines() if l.strip().startswith("OPEN")][0]


def test_an_upheld_finding_blocks_the_gate_until_it_is_closed_in_a_later_run(tmp_path):
    a = Audit(tmp_path).start(duration="14.2")
    a.write_agent_results()
    a.collect("check")
    a.panel(a=False, b=False)
    a.ingest()
    first = a.ledger("status", PAPER)
    assert "open findings 1" in first.stdout and "NOT CLEAN" in first.stdout
    assert a.ledger("gate", PAPER, "--submit-docx", a.docx).returncode == 1
    fid = open_finding_id(a)
    for state in ("DECIDED", "APPLIED"):          # the author decides and edits the manuscript
        assert a.ledger("transition", PAPER, "--finding", fid, "--to", state).returncode == 0

    # Second run on the corrected file: the finding is carried and can be closed.
    b = Audit(root=a.root).start(duration="14.1", name="manuscript_revised.docx")
    assert b.run != a.run
    b.write_agent_results(disputed_value=None)
    b.collect("check")
    b.collect("candidates")
    b.collect("panel")
    b.ingest()
    # The carried step runs after the ingest, so it sees this run's verdicts.
    carried = tool("collect_results.py", "carried", "--paper", PAPER, "--run", b.run,
                   "--repo-root", b.root)
    assert carried.returncode == 0, carried.stderr
    row = carried.stdout.strip().split("\t")
    assert row[0] == fid and row[1] == "APPLIED" and row[2] == "CLOSED_VERIFIED"
    assert b.ledger("transition", PAPER, "--finding", fid, "--to", "CLOSED_VERIFIED").returncode == 0
    gate = b.ledger("gate", PAPER, "--submit-docx", b.docx)
    assert gate.returncode == 0, gate.stdout + gate.stderr


def test_a_carried_applied_finding_whose_claim_is_still_disputed_goes_back_to_upheld(tmp_path):
    a = Audit(tmp_path).start()
    a.write_agent_results()
    a.collect("check")
    a.panel(a=False, b=False)
    a.ingest()
    fid = open_finding_id(a)
    for state in ("DECIDED", "APPLIED"):
        a.ledger("transition", PAPER, "--finding", fid, "--to", state)
    b = Audit(root=a.root).start(duration="14.2", name="again.docx")   # not actually corrected
    b.write_agent_results(note=" (second look)")   # a differently worded finding: the old one is carried
    b.collect("check")
    b.panel(a=False, b=False)
    b.ingest()
    carried = tool("collect_results.py", "carried", "--paper", PAPER, "--run", b.run, "--repo-root", b.root)
    assert [r.split("\t")[:3] for r in carried.stdout.strip().splitlines()] == [[fid, "APPLIED", "UPHELD"]]


def test_carried_with_nothing_to_carry(audit):
    r = tool("collect_results.py", "carried", "--paper", PAPER, "--run", audit.run, "--repo-root", audit.root)
    assert r.returncode == 0 and "no findings carried" in r.stdout
    assert tool("collect_results.py", "carried", "--paper", PAPER, "--run", "nope",
                "--repo-root", audit.root).returncode == 1
