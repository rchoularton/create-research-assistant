#!/usr/bin/env python3
"""
Deterministic results collector  --  part of the /claim-audit system.

Sub-agents (dispatched by the /claim-audit skill) write result files under
{run_dir}/agent_results/. This script, not a model, decides whether coverage is
complete and what the verdicts are. Every stage reads files and writes files;
none calls a model or touches the ledger.

Stages (run in this order):

  plan        Read agent_shards/index.json and print the dispatch plan: shards
              and claims per tier, the pinned model per tier, and the exact
              result file each agent must write. Writes nothing.

  check       THE ENUMERATION GUARANTEE. For every verify shard, read its result
              file and require exactly one result per claim_id in the shard: no
              missing id, no extra id, no duplicate id, no missing file, no
              unparseable line, and `state` one of VERIFIED_RECOMPUTED,
              VERIFIED_CORROBORATED, DISPUTED, UNREACHABLE. It also refuses:
                * a DISPUTED result with an empty finding_summary;
                * a claim with a non-empty expected_source marked
                  VERIFIED_RECOMPUTED unless expected_source_match is true;
                * a method result of STALE / NOT_IMPLEMENTED with an empty
                  finding_summary, and any method result whose verdict or
                  sentence index is invalid.
              Any violation exits 1, names the shard and the ids, and leaves no
              output files behind. On success it writes verifications.jsonl (the
              format `ledger.py apply-verifications` reads), verified_results.jsonl
              and method_claims.jsonl. `method` is derived from `state`;
              `anchor_id` comes from the shard file, never from the agent.

  candidates  Candidate findings: DISPUTED verify results and STALE /
              NOT_IMPLEMENTED method results, each with a stable key
              (f-<10 hex>) that names its refuter and adjudicator result files.

  panel       Read the two refuter results per candidate (lens A, lens B). Both
              refuted -> REFUTED. Both upheld -> UPHELD. Both missing ->
              UNRESOLVED. Anything else (including exactly one missing) needs
              adjudication; those candidates are listed in adjudication_needed.jsonl.

  finalize    Read adjudication results. A missing or invalid adjudication is
              UNRESOLVED; a tie is never UPHELD. Writes findings.jsonl (the
              format `ledger.py apply-findings` reads, including the refuted and
              unresolved findings) and counts.json.

Result file layout under {run_dir}/agent_results/:
  verify shard      same basename as the shard file, e.g. verify_001_stat.jsonl
                    one JSON object per line: claim_id, state, evidence,
                    expected_source_match, finding_summary
  method shard      same basename as the shard file, e.g. method_001.jsonl
                    one JSON object per line: index, claim, verdict, evidence,
                    finding_summary (an empty file means "no method claims")
  refuters          refute_<key>_A.json and refute_<key>_B.json:
                    {"refuted": true|false, "reason": "...", "lens": "A"|"B"}
  adjudicator       adjudicate_<key>.json: {"verdict": "UPHELD|REFUTED|UNRESOLVED",
                    "reason": "..."}

Usage:
    python3 scripts/audit/collect_results.py plan       --run-dir RUN_DIR
    python3 scripts/audit/collect_results.py check      --run-dir RUN_DIR
    python3 scripts/audit/collect_results.py candidates --run-dir RUN_DIR
    python3 scripts/audit/collect_results.py panel      --run-dir RUN_DIR
    python3 scripts/audit/collect_results.py finalize   --run-dir RUN_DIR

Exit codes: 0 success, 1 validation failure, 2 usage error.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ledger as L  # noqa: E402

VERIFY_STATES = ("VERIFIED_RECOMPUTED", "VERIFIED_CORROBORATED", "DISPUTED", "UNREACHABLE")
METHOD_FROM_STATE = {"VERIFIED_RECOMPUTED": "recomputed",
                     "VERIFIED_CORROBORATED": "corroborated",
                     "DISPUTED": "", "UNREACHABLE": ""}
METHOD_VERDICTS = ("IMPLEMENTED", "STALE", "NOT_IMPLEMENTED")
PANEL_VERDICTS = ("UPHELD", "REFUTED", "UNRESOLVED")

# Pinned model alias per tier name (aliases from .claude/lib/model-policy.mjs).
# The `model` field in index.json is deliberately ignored: it is null for the
# critique tiers, and a null would inherit whatever model the session runs on.
TIER_MODEL = {"stat": "opus", "figure": "opus", "refcheck": "haiku", "cheap": "haiku"}
METHOD_MODEL = "opus"

OUTPUTS_OF_CHECK = ("verifications.jsonl", "verified_results.jsonl", "method_claims.jsonl")


class Invalid(Exception):
    """A validation failure that should exit 1 with the message."""


# --------------------------------------------------------------------------- #
# File helpers
# --------------------------------------------------------------------------- #

def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def read_jsonl(path: Path) -> tuple[list[dict], list[str]]:
    """Return (records, problems). A line that is not a JSON object is a problem."""
    records, problems = [], []
    try:
        text = read_text(path)
    except (OSError, UnicodeDecodeError) as e:
        return [], [f"cannot read {path.name}: {e}"]
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            problems.append(f"line {n}: not valid JSON")
            continue
        if not isinstance(obj, dict):
            problems.append(f"line {n}: not a JSON object")
            continue
        records.append(obj)
    return records, problems


def read_json_object(path: Path):
    """Return (object or None, problem or None). Missing file -> (None, None)."""
    if not path.exists():
        return None, None
    try:
        obj = json.loads(read_text(path))
    except (OSError, UnicodeDecodeError, ValueError) as e:
        return None, f"{path.name}: unreadable ({e.__class__.__name__})"
    if not isinstance(obj, dict):
        return None, f"{path.name}: not a JSON object"
    return obj, None


def write_jsonl(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


def write_json(path: Path, obj) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def load_index(run_dir: Path) -> dict:
    p = run_dir / "agent_shards" / "index.json"
    if not p.exists():
        raise Invalid(f"{p} not found; run preshard_claims.py first")
    try:
        idx = json.loads(read_text(p))
    except (ValueError, UnicodeDecodeError) as e:
        raise Invalid(f"{p} is not valid JSON ({e})")
    if not isinstance(idx, dict) or not isinstance(idx.get("verifyShards"), list):
        raise Invalid(f"{p} has no verifyShards list")
    return idx


def results_dir(run_dir: Path) -> Path:
    return run_dir / "agent_results"


def shard_path(run_dir: Path, shard: dict) -> Path:
    """index.json stores the path preshard wrote; resolve it as written, then
    fall back to the shard directory in case the run dir was moved."""
    p = Path(shard["file"])
    if p.exists():
        return p
    alt = run_dir / "agent_shards" / p.name
    return alt if alt.exists() else p


def result_path(run_dir: Path, shard: dict) -> Path:
    return results_dir(run_dir) / Path(shard["file"]).name


# --------------------------------------------------------------------------- #
# plan
# --------------------------------------------------------------------------- #

def cmd_plan(run_dir: Path) -> int:
    idx = load_index(run_dir)
    shards = idx["verifyShards"]
    unknown = sorted({s.get("tier") for s in shards} - set(TIER_MODEL))
    if unknown:
        raise Invalid(f"unknown tier(s) in index.json: {unknown}")
    print("Dispatch plan (model is pinned by tier name; index.json `model` is ignored):")
    print(f"{'tier':<10}{'model':<8}{'shards':>7}{'claims':>8}")
    for tier, model in TIER_MODEL.items():
        ts = [s for s in shards if s["tier"] == tier]
        if ts:
            print(f"{tier:<10}{model:<8}{len(ts):>7}{sum(len(s['claim_ids']) for s in ts):>8}")
    ms = idx.get("methodShards") or []
    n_sent = sum(int(m.get("count", 0)) for m in ms)
    print(f"{'method':<10}{METHOD_MODEL:<8}{len(ms):>7}{n_sent:>8}  (sentences)")
    total = sum(len(s["claim_ids"]) for s in shards)
    print(f"total: {total} residual claims in {len(shards)} verify shards; "
          f"{len(ms)} method shards")
    print("\nShards and the result file each agent writes:")
    for s in shards:
        print(f"  verify  {s['tier']:<9}{TIER_MODEL[s['tier']]:<7}{len(s['claim_ids']):>4} claims  "
              f"{s['file']}  ->  {result_path(run_dir, s)}")
    for m in ms:
        print(f"  method  {'':<9}{METHOD_MODEL:<7}{int(m.get('count', 0)):>4} sentences  "
              f"{m['file']}  ->  {result_path(run_dir, m)}")
    return 0


# --------------------------------------------------------------------------- #
# check (the enumeration guarantee)
# --------------------------------------------------------------------------- #

def _str_field(rec: dict, name: str) -> str:
    v = rec.get(name, "")
    return v.strip() if isinstance(v, str) else ""


def check_verify_shard(run_dir: Path, shard: dict) -> tuple[list[dict], list[dict], list[str]]:
    """Return (verified rows, verifications rows, problems) for one shard."""
    label = f"shard {Path(shard['file']).name} (tier {shard.get('tier')})"
    problems: list[str] = []
    sp = shard_path(run_dir, shard)
    shard_claims, sprob = read_jsonl(sp)
    if sprob or not sp.exists():
        return [], [], [f"{label}: cannot read the shard file {sp}: {sprob or 'missing'}"]
    by_id = {c.get("claim_id"): c for c in shard_claims}
    want = list(shard.get("claim_ids") or [])
    if set(want) != set(by_id) or len(want) != len(set(want)):
        return [], [], [f"{label}: index.json claim_ids do not match the shard file; re-run preshard_claims.py"]

    rp = result_path(run_dir, shard)
    if not rp.exists():
        return [], [], [f"{label}: result file missing ({rp}); missing ids: {sorted(want)}"]
    recs, rprob = read_jsonl(rp)
    problems += [f"{label}: {p}" for p in rprob]

    seen: dict[str, int] = {}
    for r in recs:
        cid = r.get("claim_id")
        if isinstance(cid, str):
            seen[cid] = seen.get(cid, 0) + 1
    missing = sorted(set(want) - set(seen))
    extra = sorted(set(seen) - set(want))
    dups = sorted(c for c, n in seen.items() if n > 1)
    nonstr = sum(1 for r in recs if not isinstance(r.get("claim_id"), str))
    if missing:
        problems.append(f"{label}: missing result for claim_id(s) {missing}")
    if extra:
        problems.append(f"{label}: result for claim_id(s) not in the shard {extra}")
    if dups:
        problems.append(f"{label}: duplicate result for claim_id(s) {dups}")
    if nonstr:
        problems.append(f"{label}: {nonstr} result(s) without a string claim_id")

    verified, verifications = [], []
    for r in recs:
        cid = r.get("claim_id")
        if not isinstance(cid, str) or cid not in by_id or seen.get(cid) != 1:
            continue
        claim = by_id[cid]
        state = r.get("state")
        if state not in VERIFY_STATES:
            problems.append(f"{label}: claim_id {cid}: state {state!r} is not one of {list(VERIFY_STATES)}")
            continue
        summary = _str_field(r, "finding_summary")
        if state == "DISPUTED" and not summary:
            problems.append(f"{label}: claim_id {cid}: DISPUTED with an empty finding_summary")
            continue
        expected = (claim.get("expected_source") or "").strip()
        if state == "VERIFIED_RECOMPUTED" and expected and r.get("expected_source_match") is not True:
            problems.append(
                f"{label}: claim_id {cid}: has expected_source {expected!r} but is "
                f"VERIFIED_RECOMPUTED without expected_source_match=true")
            continue
        evidence = r.get("evidence", "")
        evidence = evidence.strip() if isinstance(evidence, str) else ""
        anchor = claim.get("anchor_id") or L.anchor_id(claim.get("context", ""), claim.get("structural") or None)
        verifications.append({"claim_id": cid, "state": state,
                              "method": METHOD_FROM_STATE[state], "evidence": evidence})
        verified.append({"claim_id": cid, "anchor_id": anchor, "state": state,
                         "method": METHOD_FROM_STATE[state], "evidence": evidence,
                         "finding_summary": summary if state == "DISPUTED" else "",
                         "tier": shard.get("tier", ""), "shard": Path(shard["file"]).name})
    return verified, verifications, problems


def check_method_shard(run_dir: Path, shard: dict) -> tuple[list[dict], list[str]]:
    label = f"method shard {Path(shard['file']).name}"
    sp = shard_path(run_dir, shard)
    sentences, sprob = read_jsonl(sp)
    if sprob or not sp.exists():
        return [], [f"{label}: cannot read the shard file {sp}: {sprob or 'missing'}"]
    by_index = {s.get("index"): s for s in sentences}
    rp = result_path(run_dir, shard)
    if not rp.exists():
        return [], [f"{label}: result file missing ({rp}); write an empty file if the shard has no method claims"]
    recs, rprob = read_jsonl(rp)
    problems = [f"{label}: {p}" for p in rprob]
    out = []
    for n, r in enumerate(recs, 1):
        idx = r.get("index")
        if isinstance(idx, bool) or idx not in by_index:
            problems.append(f"{label}: result {n}: index {idx!r} is not a sentence index in the shard")
            continue
        verdict = r.get("verdict")
        if verdict not in METHOD_VERDICTS:
            problems.append(f"{label}: result {n} (index {idx}): verdict {verdict!r} is not one of {list(METHOD_VERDICTS)}")
            continue
        claim = _str_field(r, "claim")
        if not claim:
            problems.append(f"{label}: result {n} (index {idx}): empty claim")
            continue
        summary = _str_field(r, "finding_summary")
        if verdict in ("STALE", "NOT_IMPLEMENTED") and not summary:
            problems.append(f"{label}: result {n} (index {idx}): {verdict} with an empty finding_summary")
            continue
        sent = by_index[idx]
        anchor = sent.get("anchor_id") or L.anchor_id(sent.get("sentence", ""))
        evidence = r.get("evidence", "")
        out.append({"index": idx, "anchor_id": anchor, "claim": claim, "verdict": verdict,
                    "evidence": evidence.strip() if isinstance(evidence, str) else "",
                    "finding_summary": summary if verdict != "IMPLEMENTED" else "",
                    "shard": Path(shard["file"]).name})
    return out, problems


def cmd_check(run_dir: Path) -> int:
    for name in OUTPUTS_OF_CHECK:   # never leave a previous pass's output behind
        (run_dir / name).unlink(missing_ok=True)
    idx = load_index(run_dir)
    problems: list[str] = []
    verified, verifications, methods = [], [], []
    for shard in idx["verifyShards"]:
        v, vf, p = check_verify_shard(run_dir, shard)
        verified += v
        verifications += vf
        problems += p
    for shard in idx.get("methodShards") or []:
        m, p = check_method_shard(run_dir, shard)
        methods += m
        problems += p

    known = {Path(s["file"]).name for s in idx["verifyShards"]} | \
            {Path(s["file"]).name for s in (idx.get("methodShards") or [])}
    rd = results_dir(run_dir)
    if rd.is_dir():
        for f in sorted(rd.glob("verify_*.jsonl")) + sorted(rd.glob("method_*.jsonl")):
            if f.name not in known:
                print(f"warning: {f.name} matches no shard in index.json and was ignored", file=sys.stderr)

    if problems:
        print(f"ENUMERATION CHECK FAILED: {len(problems)} problem(s). Nothing was written.", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        print("Re-dispatch the named shard(s); do not edit result files by hand.", file=sys.stderr)
        return 1

    write_jsonl(run_dir / "verifications.jsonl", verifications)
    write_jsonl(run_dir / "verified_results.jsonl", verified)
    write_jsonl(run_dir / "method_claims.jsonl", methods)
    total = sum(len(s["claim_ids"]) for s in idx["verifyShards"])
    by_state = {s: sum(1 for v in verified if v["state"] == s) for s in VERIFY_STATES}
    print(f"enumeration check passed: {len(verified)}/{total} claims, one result each, "
          f"across {len(idx['verifyShards'])} verify shard(s); {len(methods)} method claim(s)")
    print("  " + "  ".join(f"{k}: {n}" for k, n in by_state.items()))
    print(f"  wrote verifications.jsonl, verified_results.jsonl, method_claims.jsonl")
    return 0


# --------------------------------------------------------------------------- #
# candidates
# --------------------------------------------------------------------------- #

def finding_key(source: str, ident: str, summary: str) -> str:
    h = hashlib.sha1(f"{source}|{ident}|{summary}".encode("utf-8")).hexdigest()[:10]
    return f"f-{h}"


def _need(run_dir: Path, name: str) -> Path:
    p = run_dir / name
    if not p.exists():
        raise Invalid(f"{p} not found; run the earlier stage first")
    return p


def cmd_candidates(run_dir: Path) -> int:
    verified, p1 = read_jsonl(_need(run_dir, "verified_results.jsonl"))
    methods, p2 = read_jsonl(_need(run_dir, "method_claims.jsonl"))
    if p1 or p2:
        raise Invalid(f"unreadable check output: {p1 + p2}")
    cands, seen = [], set()
    for v in verified:
        if v["state"] == "DISPUTED" and v.get("finding_summary"):
            key = finding_key("verify", v["claim_id"], v["finding_summary"])
            if key in seen:
                continue
            seen.add(key)
            cands.append({"key": key, "source": "verify", "claim_id": v["claim_id"],
                          "anchor_id": v["anchor_id"], "summary": v["finding_summary"],
                          "evidence": v.get("evidence", ""), "verdict": "DISPUTED"})
    for m in methods:
        if m["verdict"] in ("STALE", "NOT_IMPLEMENTED") and m.get("finding_summary"):
            key = finding_key("method", m["anchor_id"], m["finding_summary"])
            if key in seen:
                continue   # same anchor and summary: ledger would give the same finding id
            seen.add(key)
            cands.append({"key": key, "source": "method", "claim_id": "",
                          "anchor_id": m["anchor_id"], "summary": m["finding_summary"],
                          "evidence": m.get("evidence", ""), "verdict": m["verdict"]})
    write_jsonl(run_dir / "candidates.jsonl", cands)
    print(f"{len(cands)} candidate finding(s) -> candidates.jsonl")
    for c in cands:
        print(f"  {c['key']}  [{c['source']}/{c['verdict']}]  refuters write "
              f"refute_{c['key']}_A.json and refute_{c['key']}_B.json")
    return 0


# --------------------------------------------------------------------------- #
# panel
# --------------------------------------------------------------------------- #

def read_refuter(run_dir: Path, key: str, lens: str):
    """Return (result or None, note). Missing or invalid -> None."""
    p = results_dir(run_dir) / f"refute_{key}_{lens}.json"
    obj, prob = read_json_object(p)
    if obj is None:
        return None, prob or "missing"
    if not isinstance(obj.get("refuted"), bool):
        return None, f"{p.name}: `refuted` is not true/false"
    reason = obj.get("reason", "")
    return {"refuted": obj["refuted"], "reason": reason if isinstance(reason, str) else "",
            "lens": lens}, ""


def panel_status(a, b) -> str:
    if a and b:
        if a["refuted"] and b["refuted"]:
            return "REFUTED"
        if not a["refuted"] and not b["refuted"]:
            return "UPHELD"
        return "NEEDS_ADJUDICATION"
    if not a and not b:
        return "UNRESOLVED"
    return "NEEDS_ADJUDICATION"   # exactly one lens missing


def cmd_panel(run_dir: Path) -> int:
    cands, prob = read_jsonl(_need(run_dir, "candidates.jsonl"))
    if prob:
        raise Invalid(f"candidates.jsonl unreadable: {prob}")
    panel, need = [], []
    for c in cands:
        a, na = read_refuter(run_dir, c["key"], "A")
        b, nb = read_refuter(run_dir, c["key"], "B")
        status = panel_status(a, b)
        row = {"key": c["key"], "status": status, "a": a, "b": b,
               "notes": [n for n in (na, nb) if n and n != "missing"]}
        panel.append(row)
        if status == "NEEDS_ADJUDICATION":
            need.append({**c, "a": a, "b": b})
    write_json(run_dir / "panel.json", panel)
    write_jsonl(run_dir / "adjudication_needed.jsonl", need)
    tally = {s: sum(1 for p in panel if p["status"] == s)
             for s in ("REFUTED", "UPHELD", "UNRESOLVED", "NEEDS_ADJUDICATION")}
    print("panel: " + "  ".join(f"{k}: {n}" for k, n in tally.items()))
    for n in need:
        print(f"  adjudicate {n['key']}: write adjudicate_{n['key']}.json")
    return 0


# --------------------------------------------------------------------------- #
# finalize
# --------------------------------------------------------------------------- #

def read_adjudication(run_dir: Path, key: str):
    p = results_dir(run_dir) / f"adjudicate_{key}.json"
    obj, prob = read_json_object(p)
    if obj is None:
        return None, prob or "adjudication missing"
    verdict = obj.get("verdict")
    if not isinstance(verdict, str) or verdict.strip().upper() not in PANEL_VERDICTS:
        return None, f"{p.name}: verdict {verdict!r} is not one of {list(PANEL_VERDICTS)}"
    reason = obj.get("reason", "")
    return {"verdict": verdict.strip().upper(), "reason": reason if isinstance(reason, str) else ""}, ""


def _lens_text(name: str, r) -> str:
    if r is None:
        return f"lens {name}: no valid result"
    return f"lens {name}: refuted={str(r['refuted']).lower()}; {r['reason']}".strip()


def cmd_finalize(run_dir: Path) -> int:
    cands, p1 = read_jsonl(_need(run_dir, "candidates.jsonl"))
    verified, p2 = read_jsonl(_need(run_dir, "verified_results.jsonl"))
    methods, p3 = read_jsonl(_need(run_dir, "method_claims.jsonl"))
    pj = _need(run_dir, "panel.json")
    if p1 or p2 or p3:
        raise Invalid(f"unreadable earlier output: {p1 + p2 + p3}")
    panel = {p["key"]: p for p in json.loads(read_text(pj))}
    if set(panel) != {c["key"] for c in cands}:
        raise Invalid("panel.json does not match candidates.jsonl; re-run `panel`")

    findings = []
    for c in cands:
        p = panel[c["key"]]
        status = p["status"]
        if status == "REFUTED":
            verdict, why = "REFUTED", "both lenses refuted"
        elif status == "UPHELD":
            verdict, why = "UPHELD", "both lenses upheld"
        elif status == "UNRESOLVED":
            verdict, why = "UNRESOLVED", "refutation incomplete (both lenses returned nothing)"
        else:
            adj, note = read_adjudication(run_dir, c["key"])
            if adj is None:
                verdict, why = "UNRESOLVED", f"adjudication incomplete ({note}); defaulted to an open question"
            else:
                verdict, why = adj["verdict"], adj["reason"] or "adjudicated"
        detail = (f"{why}. {_lens_text('A', p['a'])}. {_lens_text('B', p['b'])}. "
                  f"Evidence offered: {c.get('evidence', '')}").strip()
        findings.append({"anchor_id": c["anchor_id"], "summary": c["summary"],
                         "verdict": verdict, "detail": detail, "key": c["key"],
                         "source": c["source"]})
    write_jsonl(run_dir / "findings.jsonl", findings)

    def n_state(s):
        return sum(1 for v in verified if v["state"] == s)

    upheld = sum(1 for f in findings if f["verdict"] == "UPHELD")
    refuted = sum(1 for f in findings if f["verdict"] == "REFUTED")
    unresolved = sum(1 for f in findings if f["verdict"] == "UNRESOLVED")
    counts = {
        "verified": len(verified),
        "recomputed": n_state("VERIFIED_RECOMPUTED"),
        "corroborated": n_state("VERIFIED_CORROBORATED"),
        "unreachable": n_state("UNREACHABLE"),
        "disputed": n_state("DISPUTED"),
        "upheld": upheld, "refuted": refuted, "unresolved": unresolved,
        "false_finding_rate": (refuted / len(cands)) if cands else 0,
        "candidates": len(cands),
        "method_claims": len(methods),
    }
    write_json(run_dir / "counts.json", counts)
    print(f"findings: {upheld} upheld, {refuted} refuted, {unresolved} unresolved "
          f"(of {len(cands)} candidates; false-finding rate {counts['false_finding_rate']:.3f})")
    print("  wrote findings.jsonl, counts.json")
    return 0


# --------------------------------------------------------------------------- #

def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description="Collect and validate /claim-audit sub-agent results.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("plan", "check", "candidates", "panel", "finalize"):
        sub.add_parser(name).add_argument("--run-dir", type=Path, required=True)
    args = ap.parse_args(argv)
    if not args.run_dir.is_dir():
        print(f"error: --run-dir {args.run_dir} is not a directory", file=sys.stderr)
        return 2
    try:
        return {"plan": cmd_plan, "check": cmd_check, "candidates": cmd_candidates,
                "panel": cmd_panel, "finalize": cmd_finalize}[args.cmd](args.run_dir)
    except Invalid as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
