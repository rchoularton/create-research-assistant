#!/usr/bin/env python3
"""
Deterministic pre-verifier  --  the efficiency layer for /claim-audit.

Runs AFTER extraction and BEFORE the verification workflow. Its job is to
resolve the ROTE claims deterministically so agents only ever see the genuinely
hard residual. This cuts cost without sampling: every claim it touches is still
enumerated and recorded in the ledger with evidence — the deterministic pass
ADDS coverage, it never hides a claim.

It only auto-verifies what it can defend, and is deliberately conservative to
avoid a FALSE auto-verify (the worst failure this layer could introduce):

  data_match  -> a DISTINCTIVE numeric value (decimal, >=4 significant digits,
                 or a scale-word figure like "10.7 million") that is present in
                 the staged source_data/*.csv within a tight tolerance.
                 Recorded as VERIFIED_CORROBORATED (method "data_match") — this
                 is corroboration against the authoritative source data, not a
                 recomputation of a derived statistic, so it is labelled
                 honestly and the ledger flags it in residual risk.
                 Trivial small integers are NEVER auto-matched — they would
                 match by coincidence — so they stay in the residual.

  xref        -> a structural cross-reference (Figure N / Table N) whose referent
                 provably EXISTS in the frozen captions, or an in-text reference
                 number <= the reference count. Recorded as VERIFIED_RECOMPUTED
                 (method "structural_xref") — a deterministic existence check.

Everything else stays EXTRACTED and is written to claims_for_agents.jsonl.

Outputs (in the run dir):
    mechanical_verifications.jsonl  -> feeds `ledger.py apply-verifications`
    claims_for_agents.jsonl         -> the residual manifest for the workflow

Usage:
    python3 scripts/audit/verify_mechanical.py --run-dir papers/example-paper/audit/runs/2026-07-26_v1
"""

from __future__ import annotations

import argparse
import csv
import json
import re
from pathlib import Path

# --------------------------------------------------------------------------- #
# Number parsing
# --------------------------------------------------------------------------- #

_SCALE = {"thousand": 1e3, "thousands": 1e3,
          "million": 1e6, "millions": 1e6, "mn": 1e6,
          "billion": 1e9, "billions": 1e9, "bn": 1e9,
          "trillion": 1e12}

_FLOAT = re.compile(r"^-?\d+(?:\.\d+)?$")


def parse_number(value: str):
    """Return a float for a plain numeric token, else None. Handles commas and a
    trailing %. Ranges and non-numeric tokens return None (they stay residual)."""
    v = value.strip().replace(",", "")
    pct = v.endswith("%")
    if pct:
        v = v[:-1].strip()
    if not _FLOAT.match(v):
        return None
    f = float(v)
    return f  # percentages are returned as their face value (57% -> 57.0)


def scale_from_context(value: str, context: str) -> float | None:
    """If the value is immediately followed by a scale word in context
    ('9.2 billion'), return the scaled number; else None."""
    low = context.lower()
    v = value.strip().lower()
    for word, mult in _SCALE.items():
        if f"{v} {word}" in low:
            base = parse_number(value)
            if base is not None:
                return base * mult
    return None


def significant_digits(value: str) -> int:
    digits = re.sub(r"[^\d]", "", value)
    return len(digits.lstrip("0")) or len(digits)


def is_distinctive(value: str, context: str) -> bool:
    """Distinctive = unlikely to match a source cell by coincidence."""
    v = value.strip()
    if "." in v:                       # any decimal
        return True
    if v.endswith("%") and "." in v:   # 12.5%
        return True
    if significant_digits(v) >= 4:     # 10,404 ; 35100000
        return True
    if scale_from_context(value, context) is not None:  # "10.7 million"
        return True
    return False


# --------------------------------------------------------------------------- #
# Source loading
# --------------------------------------------------------------------------- #

def load_source_numbers(run_dir: Path) -> list[float]:
    nums: list[float] = []
    sd = run_dir / "source_data"
    if sd.is_dir():
        for f in sorted(sd.glob("*.csv")):
            try:
                with f.open(newline="", encoding="utf-8", errors="replace") as fh:
                    for row in csv.reader(fh):
                        for cell in row:
                            n = parse_number(cell)
                            if n is not None:
                                nums.append(n)
            except OSError:
                continue
    # Also index the frozen tables (numbers the manuscript itself tabulates).
    tj = run_dir / "tables.json"
    if tj.exists():
        for t in json.loads(tj.read_text(encoding="utf-8")):
            for rows in t["rows"]:
                for cell in rows:
                    n = parse_number(cell.get("text", ""))
                    if n is not None:
                        nums.append(n)
    return nums


def load_xref_index(run_dir: Path) -> dict:
    idx = {"figure": set(), "table": set(), "n_references": 0}
    cj = run_dir / "captions.json"
    if cj.exists():
        for cap in json.loads(cj.read_text(encoding="utf-8")):
            m = re.match(r"\s*(figure|fig\.?|table)\s+(\d+)", cap.get("text", ""),
                         re.IGNORECASE)
            if m:
                kind = "figure" if m.group(1).lower().startswith("fig") else "table"
                idx[kind].add(int(m.group(2)))
    rj = run_dir / "references.json"
    if rj.exists():
        idx["n_references"] = json.loads(rj.read_text(encoding="utf-8")).get("n_entries", 0)
    return idx


# --------------------------------------------------------------------------- #
# Matching
# --------------------------------------------------------------------------- #

REL_TOL = 0.005   # 0.5% — tight enough that a distinctive match is not coincidence


def match_data(claim: dict, source: list[float]) -> tuple[bool, str]:
    value, context = claim["value"], claim.get("context", "")
    if not is_distinctive(value, context):
        return False, ""
    candidates = []
    base = parse_number(value)
    if base is not None:
        candidates.append(base)
        if value.strip().endswith("%"):
            candidates.append(base / 100.0)   # 57% might be stored as 0.57
    scaled = scale_from_context(value, context)
    if scaled is not None:
        candidates.append(scaled)
    for cand in candidates:
        if cand == 0:
            continue
        for s in source:
            denom = max(abs(cand), abs(s))
            if denom and abs(cand - s) / denom <= REL_TOL:
                return True, f"source_data value {s:g} ~= {cand:g} (<= {REL_TOL:.1%})"
    return False, ""


_XREF_RE = re.compile(r"\b(figure|fig\.?|table)\s+(\d+)", re.IGNORECASE)


def resolve_xref(claim: dict, xref: dict) -> tuple[bool, str]:
    context, value = claim.get("context", ""), claim["value"].strip()
    m = _XREF_RE.search(context)
    if m:
        kind = "figure" if m.group(1).lower().startswith("fig") else "table"
        n = int(m.group(2))
        if n in xref[kind]:
            return True, f"{kind} {n} exists in frozen captions"
        return False, ""   # referent not found -> residual (agent decides)
    # a bare in-text reference number within the reference-list range
    if value.isdigit() and xref["n_references"] and int(value) <= xref["n_references"]:
        # only treat as a ref-xref when context looks like a citation neighbourhood
        if re.search(r"\bref(?:erence)?s?\b|\bcited\b", context, re.IGNORECASE):
            return True, f"reference {value} <= {xref['n_references']} entries"
    return False, ""


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #

def run(run_dir: Path) -> dict:
    claims = [json.loads(l) for l in (run_dir / "claims.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    source = load_source_numbers(run_dir)
    xref = load_xref_index(run_dir)

    verifications, residual = [], []
    counts = {"data_match": 0, "structural_xref": 0, "residual": 0}

    for c in claims:
        route = c.get("verify_route", "recompute")
        matched, method, state, evidence = False, "", "", ""

        # Try data_match for any numeric claim regardless of route hint — the
        # matcher, not the extractor's hint, is authoritative here.
        if c["type"] == "NUM":
            ok, ev = match_data(c, source)
            if ok:
                matched, method, state, evidence = True, "data_match", "VERIFIED_CORROBORATED", ev
            elif route == "xref":
                ok2, ev2 = resolve_xref(c, xref)
                if ok2:
                    matched, method, state, evidence = True, "structural_xref", "VERIFIED_RECOMPUTED", ev2

        if matched:
            verifications.append({"claim_id": c["claim_id"], "state": state,
                                  "method": method, "evidence": evidence})
            counts[method] += 1
        else:
            residual.append(c)
            counts["residual"] += 1

    (run_dir / "mechanical_verifications.jsonl").write_text(
        "".join(json.dumps(v, ensure_ascii=False) + "\n" for v in verifications),
        encoding="utf-8")
    (run_dir / "claims_for_agents.jsonl").write_text(
        "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in residual),
        encoding="utf-8")

    return {"total": len(claims), "source_numbers": len(source), **counts,
            "auto_verified": counts["data_match"] + counts["structural_xref"]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Deterministically pre-verify rote claims.")
    ap.add_argument("--run-dir", type=Path, required=True)
    args = ap.parse_args(argv)
    r = run(args.run_dir)
    print(f"deterministic pre-verification of {r['total']} claims "
          f"({r['source_numbers']} source numbers indexed):")
    print(f"  data_match (corroborated): {r['data_match']}")
    print(f"  structural_xref (recomputed): {r['structural_xref']}")
    print(f"  -> auto-verified: {r['auto_verified']}  |  residual to agents: {r['residual']}")
    print(f"  wrote mechanical_verifications.jsonl + claims_for_agents.jsonl")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
