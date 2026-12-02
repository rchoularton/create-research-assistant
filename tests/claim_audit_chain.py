"""Test helper (not a test module): drives the /claim-audit tool chain on a small
hand-built .docx with synthetic sub-agent results, in the order the skill runs it.
No model, no network."""
from __future__ import annotations

import json
import subprocess
import sys
import zipfile
from pathlib import Path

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
SEP = "\u2028"   # a line separator inside a value must not break any file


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

    def start(self, duration="14.2", name="manuscript.docx", sentences=None):
        """start-run, reconcile, freeze, extract, load-claims, stage, mechanical, shard."""
        self.docx = self.root / "papers" / PAPER / "drafts" / name
        body = "".join(f"<w:p><w:r><w:t>{t}</w:t></w:r></w:p>" for t in (sentences or sentences_for(duration)))
        with zipfile.ZipFile(self.docx, "w") as z:
            z.writestr("word/document.xml", f"<w:document {W}><w:body>{body}</w:body></w:document>")
        r = self.ledger("start-run", PAPER)
        assert r.returncode == 0, r.stderr
        self.run = r.stdout.strip()
        assert self.run
        self.run_dir = self.root / "papers" / PAPER / "audit" / "runs" / self.run
        r = self.ledger("reconcile", PAPER, "--run", self.run)   # right after start-run, as the skill does
        assert r.returncode == 0, r.stderr
        r = tool("freeze_docx.py", "--repo-root", self.root, "--paper", PAPER, "--run", self.run,
                 "--docx", self.docx)
        assert r.returncode == 0, r.stderr
        assert tool("extract_claims.py", "--freeze", self.run_dir).returncode == 0
        r = self.ledger("load-claims", PAPER, "--run", self.run, "--file", self.run_dir / "claims.jsonl")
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

    def write_agent_results(self, disputed_value="14.2", drop_last_of_first_shard=False, note="",
                            states=None, method_overrides=None):
        """Play the sub-agents: one result per claim, one claim DISPUTED (or none)."""
        idx, out, disputed = self.index(), self.run_dir / "agent_results", None
        for n, shard in enumerate(idx["verifyShards"]):
            rows = []
            for c in read_jl(Path(shard["file"])):
                if states and c["value"] in states and c["type"] == "NUM":
                    rows.append({"claim_id": c["claim_id"], "state": states[c["value"]],
                                 "evidence": "synthetic"})
                elif disputed_value and c["value"] == disputed_value and c["type"] == "NUM" and disputed is None:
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
                if method_overrides and s["index"] in method_overrides:
                    rows += method_overrides[s["index"]]
                elif "permutation" in s["sentence"]:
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



    def write_leads(self, rows):
        jl(self.run_dir / "leads.jsonl", rows)

    def anchor_of(self, fragment):
        for c in read_jl(self.run_dir / "claims.jsonl"):
            if fragment in c["context"]:
                return c["anchor_id"]
        raise AssertionError(fragment)

    def carried(self):
        r = tool("collect_results.py", "carried", "--paper", PAPER, "--run", self.run,
                 "--repo-root", self.root)
        assert r.returncode == 0, r.stderr
        return r.stdout

    def leftover(self):
        r = tool("collect_results.py", "leftover", "--paper", PAPER, "--run", self.run,
                 "--repo-root", self.root)
        assert r.returncode == 0, r.stderr
        return r.stdout

    def open_finding_id(self):
        out = self.ledger("status", PAPER).stdout
        return [l.split()[1] for l in out.splitlines() if l.strip().startswith("OPEN")][0]

    def advance(self, fid, *states):
        for st in states:
            r = self.ledger("transition", PAPER, "--finding", fid, "--to", st)
            assert r.returncode == 0, r.stderr

    def events(self):
        p = self.root / "papers" / PAPER / "audit" / "ledger.jsonl"
        return [json.loads(l) for l in p.read_text(encoding="utf-8").split("\n") if l.strip()]
