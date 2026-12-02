#!/usr/bin/env python3
"""
Claim ledger + submission gate  --  part of the /claim-audit system.

THE artifact of an audit is an append-only event log, not a report. A report is
terminal: a finding in one cannot constrain the verdict of the next, and nobody
can measure what a report failed to look at. A value flagged "cannot reproduce"
in one audit can then ship in the submitted manuscript anyway, because the next
audit never sees the earlier flag. The ledger closes that hole:

  * ledger.jsonl is append-only. Current state is a FOLD over the events, so
    nothing is ever edited -- a correction is a new event, never a mutation.
  * Claim identity blanks out numerals (anchor_id), so CORRECTING a value keeps
    the anchor's identity and any open finding attached to it. That is the
    mechanism that keeps an earlier flag visible after the value is edited.
  * No run may report CLEAN while any non-terminal finding exists -- enforced
    here in code, not asked for in a prompt.
  * A finding cannot reach an author-facing REPORTED state without first having
    survived refutation (UPHELD). "No finding reaches the author before
    refutation" becomes a state-machine invariant.
  * The submission gate is binary and model-free.

Layout (paper-agnostic):
    papers/{paper_id}/audit/
        ledger.jsonl               <- append-only event log. THE artifact.
        LEDGER.md                  <- derived view, regenerated, never hand-edited
        runs/{run_id}/             <- run_id = YYYY-MM-DD_v{N}
            FREEZE.json  carryforward.jsonl  RESIDUAL_RISK.md

CLI (see `python3 scripts/audit/ledger.py --help`):
    init  start-run  add-claim  load-claims  verify  apply-verifications
    apply-findings  raise  transition  reconcile  status  gate  render

The process that drives these tools is the /claim-audit skill
(.claude/skills/claim-audit/SKILL.md).

This module is import-safe: all state is derived by fold_events(), and the ID
functions are pure, so the test-suite drives it without the CLI.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

# --------------------------------------------------------------------------- #
# States
# --------------------------------------------------------------------------- #

CLAIM_STATES = {
    "EXTRACTED",              # the only non-terminal claim state
    "VERIFIED_RECOMPUTED",    # recomputed from source  (counted separately!)
    "VERIFIED_CORROBORATED",  # matched a stored value  (counted separately!)
    "DISPUTED",
    "UNREACHABLE",
    "SUPERSEDED",
}
# A claim is "covered" once it leaves EXTRACTED. DISPUTED is covered but a
# DISPUTED claim always has an open finding, so the gate still blocks on it.
CLAIM_COVERED = CLAIM_STATES - {"EXTRACTED"}

FINDING_TERMINAL = {"REFUTED", "CLOSED_VERIFIED", "ACCEPTED_RISK", "CANCELLED"}
FINDING_NONTERMINAL = {"RAISED", "UPHELD", "REPORTED", "DECIDED", "APPLIED",
                       "DEFERRED", "ORPHANED"}
FINDING_STATES = FINDING_TERMINAL | FINDING_NONTERMINAL

# Allowed finding transitions. The load-bearing constraints:
#   * REPORTED is reachable from UPHELD, and from DEFERRED (an author decision on
#     an open question), so an author-facing finding normally survived refutation.
#   * CLOSED_VERIFIED is reachable from APPLIED and from ORPHANED. The /claim-audit
#     skill only ever closes an APPLIED finding; the ledger does not prevent
#     closing an orphaned one.
#   * ACCEPTED_RISK needs a dated decision. APPLIED allows it as the author's exit
#     for a fix that could not be re-verified.
FINDING_TRANSITIONS = {
    "RAISED":     {"REFUTED", "UPHELD", "CANCELLED", "DEFERRED", "ORPHANED"},
    "UPHELD":     {"REFUTED", "REPORTED", "CANCELLED", "DEFERRED", "ORPHANED"},
    "REPORTED":   {"DECIDED", "ACCEPTED_RISK", "CANCELLED", "DEFERRED", "ORPHANED"},
    "DECIDED":    {"APPLIED", "ACCEPTED_RISK", "CANCELLED", "ORPHANED"},
    "APPLIED":    {"CLOSED_VERIFIED", "UPHELD", "ORPHANED", "ACCEPTED_RISK"},   # re-open if verify fails
    "DEFERRED":   {"RAISED", "UPHELD", "REPORTED", "CANCELLED", "ORPHANED"},
    "ORPHANED":   {"REFUTED", "UPHELD", "CLOSED_VERIFIED", "CANCELLED"},
    # terminal states have no outgoing edges
    "REFUTED": set(), "CLOSED_VERIFIED": set(),
    "ACCEPTED_RISK": set(), "CANCELLED": set(),
}


# --------------------------------------------------------------------------- #
# Time (injectable for deterministic tests)
# --------------------------------------------------------------------------- #

def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------- #
# Pure ID functions
# --------------------------------------------------------------------------- #

_NUMERAL = re.compile(r"\d+(?:[.,]\d+)?%?")
_MARKUP = re.compile(r"[*_`#>|]|\^\d+\^|~~")
_WS = re.compile(r"\s+")


def normalize_context(text: str) -> str:
    """
    Canonical form of a claim's containing context, with EVERY numeral replaced
    by the sentinel <N>. Two sentences that differ only in their numbers
    normalize identically -- so correcting a value keeps the same anchor_id and
    its open finding stays attached. This is the load-bearing detail.
    """
    s = _MARKUP.sub(" ", text)
    s = s.casefold()
    s = _NUMERAL.sub("⟨N⟩", s)   # ⟨N⟩
    s = _WS.sub(" ", s).strip()
    return s


def _sha1(s: str) -> str:
    return hashlib.sha1(s.encode("utf-8")).hexdigest()


def anchor_id(context: str, structural: Optional[str] = None) -> str:
    """
    anchor_id identifies WHERE a claim lives, numerals blanked out. Pass
    `structural` for table cells / caption clauses (e.g.
    'TBL:table1:seasonal:median_duration') so reflow does not move the anchor.
    """
    basis = structural if structural else normalize_context(context)
    return _sha1(basis)[:10]


def claim_id(claim_type: str, context: str, value: str,
             structural: Optional[str] = None) -> str:
    """
    claim_id changes when the ASSERTED CONTENT changes. A corrected value mints
    a new claim under the SAME anchor -- letting the ledger ask "this anchor has
    an open finding and its value changed; was the finding closed?"
    """
    a = anchor_id(context, structural)
    return f"{claim_type}-{a}-{_sha1(str(value))[:6]}"


# --------------------------------------------------------------------------- #
# Event log I/O
# --------------------------------------------------------------------------- #

def audit_dir(paper_id: str, repo_root: Optional[Path] = None) -> Path:
    root = repo_root or Path(__file__).resolve().parents[2]
    return root / "papers" / paper_id / "audit"


def ledger_path(paper_id: str, repo_root: Optional[Path] = None) -> Path:
    return audit_dir(paper_id, repo_root) / "ledger.jsonl"


def append_event(paper_id: str, event: dict, repo_root: Optional[Path] = None) -> dict:
    """Append one event to the append-only log. Stamps ts if absent."""
    event.setdefault("ts", _now())
    p = ledger_path(paper_id, repo_root)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, ensure_ascii=True) + "\n")
    return event


def read_events(paper_id: str, repo_root: Optional[Path] = None) -> list[dict]:
    p = ledger_path(paper_id, repo_root)
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").split("\n"):
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


# --------------------------------------------------------------------------- #
# The reducer -- current state as a fold over events
# --------------------------------------------------------------------------- #

@dataclass
class Claim:
    claim_id: str
    anchor_id: str
    type: str
    value: str
    context: str = ""
    section: str = ""
    expected_source: str = ""
    state: str = "EXTRACTED"
    method: str = ""          # recomputed | corroborated
    evidence: str = ""
    run_id: str = ""


@dataclass
class Finding:
    finding_id: str
    anchor_id: str
    summary: str
    state: str = "RAISED"
    detail: str = ""
    run_id: str = ""
    history: list = field(default_factory=list)
    decision: str = ""
    decided_on: str = ""
    prior_refutation: bool = False
    # A finding raised again after it already existed keeps what came before:
    # one entry per earlier pass ({ended_in, run_id, history, decision, decided_on}).
    prior_passes: list = field(default_factory=list)
    reraised_from: str = ""     # the state the previous pass ended in


@dataclass
class LedgerState:
    paper_id: str
    claims: dict = field(default_factory=dict)      # claim_id -> Claim
    findings: dict = field(default_factory=dict)    # finding_id -> Finding
    runs: list = field(default_factory=list)        # [{run_id, docx_sha256, ...}]

    # --- derived helpers -------------------------------------------------- #
    def anchors_in_run(self, run_id: str) -> set:
        return {c.anchor_id for c in self.claims.values() if c.run_id == run_id}

    def open_findings(self) -> list:
        return [f for f in self.findings.values() if f.state in FINDING_NONTERMINAL]

    def coverage(self) -> tuple[int, int]:
        total = len(self.claims)
        covered = sum(1 for c in self.claims.values() if c.state in CLAIM_COVERED)
        return covered, total

    def claim_counts(self) -> dict:
        c = {s: 0 for s in CLAIM_STATES}
        for cl in self.claims.values():
            c[cl.state] = c.get(cl.state, 0) + 1
        return c

    def method_counts(self) -> dict:
        """How claims were verified — surfaces the deterministic split
        (data_match / structural_xref) vs agent recomputation, so efficiency is
        transparent rather than hidden."""
        m: dict = {}
        for cl in self.claims.values():
            if cl.state in CLAIM_COVERED:
                key = cl.method or ("agent" if cl.state == "VERIFIED_RECOMPUTED"
                                    else cl.state.lower())
                m[key] = m.get(key, 0) + 1
        return m

    def latest_run(self) -> Optional[dict]:
        return self.runs[-1] if self.runs else None


def fold_events(paper_id: str, events: list[dict]) -> LedgerState:
    st = LedgerState(paper_id=paper_id)
    for ev in events:
        kind = ev.get("event")
        if kind == "run.started":
            st.runs.append({
                "run_id": ev["run_id"],
                "docx_sha256": ev.get("docx_sha256", ""),
                "docx_path": ev.get("docx_path", ""),
                "ts": ev.get("ts", ""),
            })
        elif kind == "run.frozen":
            for r in st.runs:
                if r["run_id"] == ev["run_id"]:
                    r["docx_sha256"] = ev.get("docx_sha256", r["docx_sha256"])
                    r["frozen"] = True
        elif kind == "claim.extracted":
            st.claims[ev["claim_id"]] = Claim(
                claim_id=ev["claim_id"], anchor_id=ev["anchor_id"],
                type=ev.get("type", "NUM"), value=str(ev.get("value", "")),
                context=ev.get("context", ""), section=ev.get("section", ""),
                expected_source=ev.get("expected_source", ""),
                run_id=ev.get("run_id", ""),
            )
        elif kind == "claim.verified":
            c = st.claims.get(ev["claim_id"])
            if c:
                c.state = ev["state"]
                c.method = ev.get("method", "")
                c.evidence = ev.get("evidence", "")
        elif kind == "finding.raised":
            old = st.findings.get(ev["finding_id"])
            prior = list(old.prior_passes) if old else []
            if old:
                prior.append({"ended_in": old.state, "run_id": old.run_id,
                              "history": old.history, "decision": old.decision,
                              "decided_on": old.decided_on})
            st.findings[ev["finding_id"]] = Finding(
                finding_id=ev["finding_id"], anchor_id=ev["anchor_id"],
                summary=ev.get("summary", ""), detail=ev.get("detail", ""),
                run_id=ev.get("run_id", ""),
                prior_refutation=ev.get("prior_refutation", False),
                prior_passes=prior, reraised_from=old.state if old else "",
            )
        elif kind == "finding.state":
            f = st.findings.get(ev["finding_id"])
            if f:
                f.state = ev["to"]
                f.history.append({"to": ev["to"], "ts": ev.get("ts", ""),
                                  "note": ev.get("note", ""),
                                  "decision": ev.get("decision", ""),
                                  "decided_on": ev.get("decided_on", "")})
                if ev.get("decision"):
                    f.decision = ev["decision"]
                    f.decided_on = ev.get("decided_on", "")
    return st


def load_state(paper_id: str, repo_root: Optional[Path] = None) -> LedgerState:
    return fold_events(paper_id, read_events(paper_id, repo_root))


# --------------------------------------------------------------------------- #
# Mutations (each appends exactly one event)
# --------------------------------------------------------------------------- #

class LedgerError(Exception):
    pass


def raise_finding(paper_id: str, anchor: str, summary: str, run_id: str = "",
                  detail: str = "", repo_root: Optional[Path] = None,
                  ts: Optional[str] = None) -> str:
    """Raise a finding against an anchor. Warns if the anchor was refuted before."""
    st = load_state(paper_id, repo_root)
    prior_refuted = any(
        f.anchor_id == anchor and f.state == "REFUTED"
        for f in st.findings.values()
    )
    fid = f"F-{anchor}-{_sha1(summary)[:6]}"
    ev = {"event": "finding.raised", "finding_id": fid, "anchor_id": anchor,
          "summary": summary, "detail": detail, "run_id": run_id,
          "prior_refutation": prior_refuted}
    if ts:
        ev["ts"] = ts
    append_event(paper_id, ev, repo_root)
    return fid


def transition_finding(paper_id: str, finding_id: str, to_state: str,
                       note: str = "", decision: str = "", decided_on: str = "",
                       repo_root: Optional[Path] = None,
                       ts: Optional[str] = None) -> None:
    if to_state not in FINDING_STATES:
        raise LedgerError(f"unknown finding state {to_state!r}")
    st = load_state(paper_id, repo_root)
    f = st.findings.get(finding_id)
    if not f:
        raise LedgerError(f"no such finding {finding_id!r}")
    allowed = FINDING_TRANSITIONS.get(f.state, set())
    if to_state not in allowed:
        raise LedgerError(
            f"illegal transition {f.state} -> {to_state} for {finding_id}. "
            f"Allowed: {sorted(allowed) or 'none (terminal)'}")
    if to_state == "ACCEPTED_RISK" and not decision:
        raise LedgerError("ACCEPTED_RISK requires a dated author --decision")
    ev = {"event": "finding.state", "finding_id": finding_id, "to": to_state,
          "note": note}
    if decision:
        ev["decision"] = decision
        ev["decided_on"] = decided_on or _now()[:10]
    if ts:
        ev["ts"] = ts
    append_event(paper_id, ev, repo_root)


def reconcile(paper_id: str, run_id: str, repo_root: Optional[Path] = None) -> dict:
    """
    Start-of-run control step. Produces the carry-forward set (all non-terminal
    findings, re-injected as mandatory re-checks) and flags orphans: an open
    finding whose anchor no longer appears among the current run's claims.
    """
    st = load_state(paper_id, repo_root)
    open_f = st.open_findings()
    run_anchors = st.anchors_in_run(run_id)
    carry, orphaned = [], []
    for f in open_f:
        if f.state == "ORPHANED":
            continue
        if run_anchors and f.anchor_id not in run_anchors:
            orphaned.append(f)
            transition_finding(paper_id, f.finding_id, "ORPHANED",
                               note=f"anchor absent from run {run_id}",
                               repo_root=repo_root)
        else:
            carry.append(f)
    d = audit_dir(paper_id, repo_root) / "runs" / run_id
    d.mkdir(parents=True, exist_ok=True)
    with (d / "carryforward.jsonl").open("w", encoding="utf-8") as fh:
        for f in carry:
            fh.write(json.dumps({"finding_id": f.finding_id,
                                 "anchor_id": f.anchor_id,
                                 "state": f.state,
                                 "summary": f.summary}) + "\n")
    return {"carried": len(carry), "orphaned": len(orphaned),
            "carry_ids": [f.finding_id for f in carry],
            "orphan_ids": [f.finding_id for f in orphaned]}


# Map a workflow panel verdict onto ledger finding states. UPHELD findings are
# reported to the author (REPORTED); REFUTED ones are recorded terminally (the
# refuted set is as valuable as the confirmed set -- a re-raise then warns);
# UNRESOLVED ones become DEFERRED open questions that block the gate until the
# author dispositions them.
_VERDICT_PATH = {
    "UPHELD": ["UPHELD", "REPORTED"],
    "REFUTED": ["REFUTED"],
    "UNRESOLVED": ["DEFERRED"],
}


_RERAISE_FROM = ("REFUTED", "CLOSED_VERIFIED", "CANCELLED")   # terminal: raise the finding afresh
# open states a new UPHELD verdict moves forward with legal transitions
_UPHOLD_MOVES = {"RAISED": ["UPHELD", "REPORTED"], "UPHELD": ["REPORTED"],
                 "APPLIED": ["UPHELD", "REPORTED"], "DEFERRED": ["UPHELD", "REPORTED"],
                 "ORPHANED": ["UPHELD", "REPORTED"]}


def apply_finding_checked(paper_id: str, anchor: str, summary: str, verdict: str,
                          run_id: str = "", detail: str = "",
                          repo_root: Optional[Path] = None) -> tuple[str, Optional[str], str]:
    """Apply a panel verdict to the finding it names, by the finding's existing
    state. Returns (finding_id, unchanged_state, note): unchanged_state is the
    existing state when the finding was left alone (no event appended), else None;
    note says what it was before when the verdict changed an existing finding.

    New verdict UPHELD     none: raise, UPHELD, REPORTED. RAISED: UPHELD, REPORTED.
                           UPHELD: REPORTED. APPLIED / DEFERRED / ORPHANED: UPHELD,
                           REPORTED. REFUTED / CLOSED_VERIFIED / CANCELLED: raise
                           again, UPHELD, REPORTED. REPORTED, DECIDED, ACCEPTED_RISK:
                           left.
    New verdict UNRESOLVED none or REFUTED / CLOSED_VERIFIED / CANCELLED: raise,
                           DEFERRED. RAISED: DEFERRED. Every other state: left.
    New verdict REFUTED    none: raise, REFUTED. RAISED: REFUTED. Every other
                           state: left.
    Every transition carries a note naming the run and the panel verdict.
    """
    verdict = verdict.upper()
    if verdict not in _VERDICT_PATH:
        raise LedgerError(f"unknown verdict {verdict!r}")
    fid = f"F-{anchor}-{_sha1(summary)[:6]}"
    existing = load_state(paper_id, repo_root).findings.get(fid)
    state = existing.state if existing else None
    note = f"run {run_id or '?'}: panel verdict {verdict}"
    before = f"was {state.lower().replace('_', ' ')} before" if state else ""

    reraise = False
    moves: list = []
    if state == "RAISED" and verdict in ("REFUTED", "UNRESOLVED"):
        moves = list(_VERDICT_PATH[verdict])      # finish a row interrupted after finding.raised
    elif state is None:
        reraise, moves = True, list(_VERDICT_PATH[verdict])
    elif verdict == "UPHELD" and state in _RERAISE_FROM:
        reraise, moves = True, ["UPHELD", "REPORTED"]
    elif verdict == "UPHELD" and state in _UPHOLD_MOVES:
        moves = _UPHOLD_MOVES[state]
    elif verdict == "UNRESOLVED" and state in _RERAISE_FROM:
        reraise, moves = True, ["DEFERRED"]
    else:
        return fid, state, ""
    if reraise:
        raise_finding(paper_id, anchor, summary, run_id, detail, repo_root)
    for to in moves:
        transition_finding(paper_id, fid, to, note=note, repo_root=repo_root)
    return fid, None, before


def apply_finding(paper_id: str, anchor: str, summary: str, verdict: str,
                  run_id: str = "", detail: str = "",
                  repo_root: Optional[Path] = None) -> str:
    """Apply a panel verdict (see apply_finding_checked) and return the finding id."""
    return apply_finding_checked(paper_id, anchor, summary, verdict, run_id,
                                 detail, repo_root)[0]


# --------------------------------------------------------------------------- #
# The gate -- binary, model-free
# --------------------------------------------------------------------------- #

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


# The four mandated residual-risk items (the residual-risk step of the
# /claim-audit skill, .claude/skills/claim-audit/SKILL.md). Each is a
# (label, predicate) pair matched on stems, so natural phrasing passes but a
# missing topic still fails. Deliberately not a rigid template.
RESIDUAL_REQUIRED = [
    ("corroboration-vs-recomputation", lambda t: "corroborat" in t),
    ("artifacts-never-opened", lambda t: "opened" in t or "not open" in t),
    ("unverifiable-items", lambda t: "unverif" in t),
    ("own-false-finding-count", lambda t: "false" in t and "finding" in t),
]


def _residual_risk_ok(paper_id: str, run_id: str,
                      repo_root: Optional[Path] = None) -> tuple[bool, str]:
    p = audit_dir(paper_id, repo_root) / "runs" / run_id / "RESIDUAL_RISK.md"
    if not p.exists():
        return False, f"RESIDUAL_RISK.md missing at {p}"
    text = p.read_text(encoding="utf-8").casefold()
    if len(text.strip()) < 80:
        return False, "RESIDUAL_RISK.md is present but trivial"
    missing = [label for label, pred in RESIDUAL_REQUIRED if not pred(text)]
    if missing:
        return False, f"RESIDUAL_RISK.md does not address: {missing}"
    return True, "ok"


def gate(paper_id: str, submit_docx: Optional[Path] = None,
         repo_root: Optional[Path] = None) -> dict:
    """
    Returns {"pass": bool, "checks": [...], "reasons": [...]}. Exits non-zero
    from the CLI unless every check passes. No model judges any of this.
    """
    st = load_state(paper_id, repo_root)
    checks, reasons = [], []

    def chk(name, ok, why=""):
        checks.append({"check": name, "pass": bool(ok), "detail": why})
        if not ok:
            reasons.append(f"{name}: {why}")

    # 1. An audit run whose frozen docx SHA256 == the file being submitted.
    run = st.latest_run()
    if submit_docx is None:
        chk("docx_hash_match", False, "no --submit-docx given")
    elif not run or not run.get("docx_sha256"):
        chk("docx_hash_match", False, "no frozen run with a docx SHA256")
    else:
        want = sha256_file(Path(submit_docx))
        ok = want == run["docx_sha256"]
        chk("docx_hash_match", ok,
            "" if ok else f"submitted {want[:12]} != frozen {run['docx_sha256'][:12]}")

    # 2. Zero non-terminal findings (ACCEPTED_RISK with dated decision passes).
    open_f = st.open_findings()
    chk("no_open_findings", len(open_f) == 0,
        "" if not open_f else
        f"{len(open_f)} non-terminal: {[f.finding_id for f in open_f][:6]}")

    # 3. Manifest coverage == 100%, UNREACHABLE listed.
    covered, total = st.coverage()
    if total == 0:
        chk("full_coverage", False, "no claims extracted")
    else:
        ok = covered == total
        chk("full_coverage", ok,
            "" if ok else f"{covered}/{total} claims covered")

    # 4. RESIDUAL_RISK.md present with the four mandated items.
    if run:
        ok, why = _residual_risk_ok(paper_id, run["run_id"], repo_root)
        chk("residual_risk", ok, why)
    else:
        chk("residual_risk", False, "no run to hold RESIDUAL_RISK.md")

    passed = all(c["pass"] for c in checks)
    return {"pass": passed, "checks": checks, "reasons": reasons,
            "counts": st.claim_counts(), "open_findings": len(open_f),
            "coverage": f"{covered}/{total}" if total else "0/0"}


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #

def earlier_decision(f) -> str:
    """The most recent decision recorded in an earlier pass, as text ('' if none)."""
    for p in reversed(f.prior_passes):
        if p.get("decision"):
            return f"{p['decision']} (on {p.get('decided_on') or 'an unrecorded date'})"
    return ""


def describe_moves(history: list) -> str:
    """Moves with their notes and decisions, e.g. 'UPHELD -> DECIDED [note] "decision" (date)'."""
    parts = []
    for h in history:
        t = h["to"]
        if h.get("note"):
            t += f" [{h['note']}]"
        if h.get("decision"):
            t += f' decision "{h["decision"]}"' + (f" ({h['decided_on']})" if h.get("decided_on") else "")
        parts.append(t)
    return " -> ".join(parts) or "no moves"


def describe_pass(p: dict) -> str:
    run = f"run {p.get('run_id') or '?'}"
    d = p.get("decision")
    tail = f'; final decision "{d}" ({p.get("decided_on") or "undated"})' if d else ""
    return f"{run}: {describe_moves(p['history'])}; ended {p['ended_in']}{tail}"


def detected_again(f) -> str:
    if not f.reraised_from:
        return ""
    d = earlier_decision(f)
    return (f"detected again after {f.reraised_from}"
            + (f"; earlier decision: {d}" if d else ""))


def render_markdown(paper_id: str, repo_root: Optional[Path] = None) -> str:
    st = load_state(paper_id, repo_root)
    covered, total = st.coverage()
    counts = st.claim_counts()
    open_f = st.open_findings()
    clean = len(open_f) == 0 and total > 0 and covered == total
    lines = [f"# Claim-audit ledger — {paper_id}", ""]
    lines.append("**Status:** " + ("CLEAN" if clean
                 else "NOT CLEAN — open findings or incomplete coverage"))
    lines.append("")
    lines.append("## Claims")
    lines.append(f"- total: {total}  |  covered: {covered}/{total}")
    lines.append(f"- recomputed: {counts['VERIFIED_RECOMPUTED']}  |  "
                 f"corroborated: {counts['VERIFIED_CORROBORATED']}  |  "
                 f"unreachable: {counts['UNREACHABLE']}  |  "
                 f"disputed: {counts['DISPUTED']}  |  "
                 f"extracted(open): {counts['EXTRACTED']}")
    lines.append("")
    lines.append(f"## Findings ({len(st.findings)} total, {len(open_f)} open)")
    for f in sorted(st.findings.values(), key=lambda x: x.finding_id):
        flag = "" if f.state in FINDING_TERMINAL else "  ⟵ OPEN"
        warn = "  ⚠ re-raised after prior refutation" if f.prior_refutation else ""
        lines.append(f"- `{f.finding_id}` [{f.state}] {f.summary}{flag}{warn}")
        if f.reraised_from:
            lines.append(f"  - ↻ {detected_again(f)}")
        for i, p in enumerate(f.prior_passes, 1):
            lines.append(f"  - earlier pass {i} ({describe_pass(p)})")
    lines.append("")
    lines.append("_Derived from ledger.jsonl — do not hand-edit._")
    return "\n".join(lines) + "\n"


def write_render(paper_id: str, repo_root: Optional[Path] = None) -> Path:
    p = audit_dir(paper_id, repo_root) / "LEDGER.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(render_markdown(paper_id, repo_root), encoding="utf-8")
    return p


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def _next_run_id(paper_id: str, repo_root: Optional[Path]) -> str:
    st = load_state(paper_id, repo_root)
    today = _now()[:10]
    n = 1 + sum(1 for r in st.runs if r["run_id"].startswith(today))
    return f"{today}_v{n}"


def _read_rows(path: Path) -> list:
    """Every non-blank line of a JSON Lines file as (line number, record). A line
    that is not valid JSON becomes (n, None), which callers reject."""
    out = []
    for n, line in enumerate(path.read_text(encoding="utf-8").split("\n"), 1):
        line = line.strip()
        if not line:
            continue
        try:
            out.append((n, json.loads(line)))
        except ValueError:
            out.append((n, None))
    return out


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Claim ledger + submission gate.")
    ap.add_argument("--repo-root", type=Path, default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, **kw):
        return sub.add_parser(name, **kw)

    p = add("init"); p.add_argument("paper_id")
    p = add("start-run"); p.add_argument("paper_id"); p.add_argument("--docx", type=Path)
    p = add("add-claim")
    p.add_argument("paper_id"); p.add_argument("--run", required=True)
    p.add_argument("--type", default="NUM"); p.add_argument("--value", required=True)
    p.add_argument("--context", default=""); p.add_argument("--structural", default="")
    p.add_argument("--section", default=""); p.add_argument("--expected-source", default="")
    p = add("load-claims"); p.add_argument("paper_id"); p.add_argument("--run", required=True)
    p.add_argument("--file", type=Path, required=True)
    p = add("verify"); p.add_argument("paper_id"); p.add_argument("--claim", required=True)
    p.add_argument("--state", required=True, choices=sorted(CLAIM_STATES))
    p.add_argument("--method", default="", choices=["", "recomputed", "corroborated"])
    p.add_argument("--evidence", default="")
    p = add("apply-verifications"); p.add_argument("paper_id")
    p.add_argument("--file", type=Path, required=True)
    p = add("apply-findings"); p.add_argument("paper_id"); p.add_argument("--run", default="")
    p.add_argument("--file", type=Path, required=True)
    p = add("raise"); p.add_argument("paper_id"); p.add_argument("--anchor", required=True)
    p.add_argument("--summary", required=True); p.add_argument("--run", default="")
    p.add_argument("--detail", default="")
    p = add("transition"); p.add_argument("paper_id"); p.add_argument("--finding", required=True)
    p.add_argument("--to", required=True, choices=sorted(FINDING_STATES))
    p.add_argument("--note", default=""); p.add_argument("--decision", default="")
    p = add("reconcile"); p.add_argument("paper_id"); p.add_argument("--run", required=True)
    p = add("status"); p.add_argument("paper_id")
    p = add("render"); p.add_argument("paper_id")
    p = add("gate"); p.add_argument("paper_id"); p.add_argument("--submit-docx", type=Path)
    p.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)
    rr = args.repo_root
    pid = args.paper_id

    if args.cmd == "init":
        audit_dir(pid, rr).mkdir(parents=True, exist_ok=True)
        ledger_path(pid, rr).touch()
        print(f"initialised {audit_dir(pid, rr)}")
        return 0

    if args.cmd == "start-run":
        run_id = _next_run_id(pid, rr)
        ev = {"event": "run.started", "run_id": run_id}
        if args.docx:
            ev["docx_sha256"] = sha256_file(args.docx)
            ev["docx_path"] = str(args.docx)
        append_event(pid, ev, rr)
        print(run_id)
        return 0

    if args.cmd == "add-claim":
        cid = claim_id(args.type, args.context, args.value,
                       args.structural or None)
        aid = anchor_id(args.context, args.structural or None)
        append_event(pid, {"event": "claim.extracted", "claim_id": cid,
                           "anchor_id": aid, "type": args.type,
                           "value": args.value, "context": args.context,
                           "section": args.section, "run_id": args.run,
                           "expected_source": args.expected_source}, rr)
        print(cid)
        return 0

    if args.cmd == "load-claims":
        n = 0
        for line in args.file.read_text(encoding="utf-8").split("\n"):
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            ctx = rec.get("context", "")
            structural = rec.get("structural")
            cid = rec.get("claim_id") or claim_id(
                rec.get("type", "NUM"), ctx, rec.get("value", ""), structural)
            aid = rec.get("anchor_id") or anchor_id(ctx, structural)
            append_event(pid, {"event": "claim.extracted", "claim_id": cid,
                               "anchor_id": aid, "type": rec.get("type", "NUM"),
                               "value": str(rec.get("value", "")), "context": ctx,
                               "section": rec.get("section", ""),
                               "run_id": args.run,
                               "expected_source": rec.get("expected_source", "")}, rr)
            n += 1
        print(f"loaded {n} claims into run {args.run}")
        return 0

    if args.cmd == "verify":
        if not args.claim or args.claim not in load_state(pid, rr).claims:
            print(f"ERROR: the ledger holds no claim {args.claim!r}; nothing was recorded",
                  file=sys.stderr)
            return 2
        append_event(pid, {"event": "claim.verified", "claim_id": args.claim,
                           "state": args.state, "method": args.method,
                           "evidence": args.evidence}, rr)
        print(f"{args.claim} -> {args.state}")
        return 0

    if args.cmd == "apply-verifications":
        known = load_state(pid, rr).claims
        rows = _read_rows(args.file)
        bad = []
        for n_, rec in rows:
            if not isinstance(rec, dict):
                bad.append(f"row {n_}: not a JSON object")
            elif rec.get("state") not in CLAIM_STATES:
                bad.append(f"row {n_}: state {rec.get('state')!r} is not a claim state "
                           f"({', '.join(sorted(CLAIM_STATES))})")
        if bad:
            print("ERROR: nothing was applied.\n  " + "\n  ".join(bad), file=sys.stderr)
            return 1
        n = unknown = 0
        for n_, rec in rows:
            if not rec.get("claim_id") or rec["claim_id"] not in known:
                print(f"  unknown claim {rec.get('claim_id')!r}: not in the ledger, skipped",
                      file=sys.stderr)
                unknown += 1
                continue
            append_event(pid, {"event": "claim.verified",
                               "claim_id": rec["claim_id"],
                               "state": rec["state"],
                               "method": rec.get("method", ""),
                               "evidence": rec.get("evidence", "")}, rr)
            n += 1
        print(f"applied {n}, unknown {unknown}")
        return 1 if unknown else 0

    if args.cmd == "apply-findings":
        rows = _read_rows(args.file)
        bad = []
        for n_, rec in rows:
            if not isinstance(rec, dict):
                bad.append(f"row {n_}: not a JSON object")
                continue
            if not isinstance(rec.get("anchor_id"), str) or not rec["anchor_id"].strip():
                bad.append(f"row {n_}: no anchor_id")
            if not isinstance(rec.get("summary"), str) or not rec["summary"].strip():
                bad.append(f"row {n_}: empty summary")
            if not isinstance(rec.get("verdict"), str) or rec["verdict"].upper() not in _VERDICT_PATH:
                bad.append(f"row {n_}: verdict {rec.get('verdict')!r} is not one of "
                           f"{sorted(_VERDICT_PATH)}")
        if bad:
            print("ERROR: nothing was applied.\n  " + "\n  ".join(bad), file=sys.stderr)
            return 1
        n = {"UPHELD": 0, "REFUTED": 0, "UNRESOLVED": 0}
        unchanged = 0
        for n_, rec in rows:
            verdict = rec["verdict"].upper()
            fid, left, note = apply_finding_checked(
                pid, rec["anchor_id"], rec["summary"], verdict,
                run_id=args.run, detail=rec.get("detail", ""), repo_root=rr)
            if left is not None:
                unchanged += 1
                print(f"  unchanged {fid} [{left}] this run: {verdict}")
                continue
            if note:
                print(f"  {fid}: {note}; moved by this run's panel verdict {verdict}")
            n[verdict] += 1
        print(f"applied findings — upheld {n['UPHELD']}, refuted {n['REFUTED']}, "
              f"unresolved {n['UNRESOLVED']}, left unchanged {unchanged}")
        return 0

    if args.cmd == "raise":
        fid = raise_finding(pid, args.anchor, args.summary, args.run,
                            args.detail, rr)
        print(fid)
        return 0

    if args.cmd == "transition":
        try:
            transition_finding(pid, args.finding, args.to, note=args.note,
                               decision=args.decision, repo_root=rr)
        except LedgerError as e:
            print(f"ERROR: {e}", file=sys.stderr)
            return 2
        print(f"{args.finding} -> {args.to}")
        return 0

    if args.cmd == "reconcile":
        res = reconcile(pid, args.run, rr)
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "status":
        st = load_state(pid, rr)
        covered, total = st.coverage()
        c = st.claim_counts()
        open_f = st.open_findings()
        clean = not open_f and total > 0 and covered == total
        mc = st.method_counts()
        method_line = "  ".join(f"{k}:{v}" for k, v in sorted(mc.items())) or "none"
        print(f"{pid}: claims {covered}/{total} covered | "
              f"recomputed {c['VERIFIED_RECOMPUTED']} corroborated "
              f"{c['VERIFIED_CORROBORATED']} unreachable {c['UNREACHABLE']} | "
              f"open findings {len(open_f)} | "
              f"{'CLEAN' if clean else 'NOT CLEAN'}")
        print(f"  by method: {method_line}")
        for f in open_f:
            again = f" ↻ {detected_again(f)}" if f.reraised_from else ""
            print(f"  OPEN {f.finding_id} [{f.state}] {f.summary}{again}")
            for i, p in enumerate(f.prior_passes, 1):
                print(f"    earlier pass {i}: {describe_pass(p)}")
        return 0

    if args.cmd == "render":
        p = write_render(pid, rr)
        print(f"wrote {p}")
        return 0

    if args.cmd == "gate":
        res = gate(pid, args.submit_docx, rr)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            for c in res["checks"]:
                mark = "✓" if c["pass"] else "✗"
                print(f"  {mark} {c['check']}"
                      + (f"  — {c['detail']}" if c["detail"] else ""))
            print(f"\nGATE: {'PASS' if res['pass'] else 'FAIL'}  "
                  f"(coverage {res['coverage']}, open findings {res['open_findings']})")
        return 0 if res["pass"] else 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
