#!/usr/bin/env python3
"""
Deterministic results collector  --  part of the /claim-audit system.

Sub-agents (dispatched by the /claim-audit skill) write result files under
{run_dir}/agent_results/. This script, not a model, decides whether coverage is
complete and what the verdicts are. Every stage reads files and writes files;
none calls a model or writes to the ledger.

Stages (run in this order). Each stage first deletes the outputs of itself and of
every later stage, on success and on failure, so a stale file from an earlier pass
can never be picked up.

  plan        Read agent_shards/index.json and print the dispatch plan: shards
              and claims per tier, the pinned model per tier, and the exact
              result file each agent must write. Writes nothing.

  check       THE ENUMERATION GUARANTEE. For every verify shard, read its result
              file and require exactly one result per claim_id in the shard: no
              missing id, no extra id, no duplicate id, no missing file, no
              unparseable line, `state` one of VERIFIED_RECOMPUTED,
              VERIFIED_CORROBORATED, DISPUTED, UNREACHABLE, and non-empty
              `evidence`. It also refuses a DISPUTED result with an empty
              finding_summary and a claim with a non-empty expected_source marked
              VERIFIED_RECOMPUTED unless expected_source_match is true. For every
              method shard it requires at least one result row for every sentence
              index (verdict NO_CLAIM for a sentence that asserts no method). It
              cross-checks that the shards cover exactly the claims in
              claims_for_agents.jsonl. Any violation exits 1, names the shard and
              the ids, and leaves no output files behind. On success it writes
              verifications.jsonl (the format `ledger.py apply-verifications`
              reads), verified_results.jsonl and method_claims.jsonl. `method` is
              derived from `state`; `anchor_id` comes from the shard file.

  candidates  Candidate findings: DISPUTED verify results, STALE /
              NOT_IMPLEMENTED method results and leads.jsonl, merged into ONE
              candidate per (anchor_id, summary), because the ledger names a
              finding from exactly that pair. Each carries every claim_id and
              piece of evidence it merges and the text of the claim(s) it is
              about. The stable key (f-<10 hex>) names the refuter files.

  panel       Read the two refuter results per candidate (lens A, lens B). Both
              refuted -> REFUTED. Both upheld -> UPHELD. Both missing ->
              UNRESOLVED. Anything else (including exactly one missing or
              invalid) needs adjudication: adjudication_needed.jsonl.

  finalize    Re-derive the candidates and refuse to continue if they differ from
              candidates.jsonl. Read adjudication results. A missing or invalid
              adjudication is UNRESOLVED; a tie is never UPHELD; an adjudicated
              UPHELD becomes UNRESOLVED when either lens has no valid result.
              Refuses to write two rows that map to the same ledger finding.
              Writes findings.jsonl (the format `ledger.py apply-findings` reads,
              including refuted and unresolved findings) and counts.json.

  carried     Read-only. For findings carried in from earlier runs, propose the
              ledger transition this run's results support. Takes --paper and
              --run instead of --run-dir.

Result file layout under {run_dir}/agent_results/:
  verify shard      same basename as the shard file, e.g. verify_001_stat.jsonl
                    one JSON object per line: claim_id, state, evidence,
                    expected_source_match, finding_summary
  method shard      same basename as the shard file, e.g. method_001.jsonl
                    one JSON object per line: index, claim, verdict, evidence,
                    finding_summary; every sentence index needs a row
  refuters          refute_<key>_A.json and refute_<key>_B.json:
                    {"refuted": true|false, "reason": "...", "lens": "A"|"B"}
  adjudicator       adjudicate_<key>.json: {"verdict": "UPHELD|REFUTED|UNRESOLVED",
                    "reason": "..."}

Optional input written by the orchestrator, {run_dir}/leads.jsonl: one object per
line, {anchor_id, summary, evidence, origin} with origin "scanner" or "reexec".
A lead whose anchor_id is not an anchor in claims.jsonl or
sentences_for_model.jsonl is rejected.

Files are written as JSON Lines with ASCII-only escapes, and read by splitting
on "\\n" only, so no character inside a value can split a record.

Usage:
    python3 scripts/audit/collect_results.py plan       --run-dir RUN_DIR
    python3 scripts/audit/collect_results.py check      --run-dir RUN_DIR
    python3 scripts/audit/collect_results.py candidates --run-dir RUN_DIR
    python3 scripts/audit/collect_results.py panel      --run-dir RUN_DIR
    python3 scripts/audit/collect_results.py finalize   --run-dir RUN_DIR
    python3 scripts/audit/collect_results.py carried    --paper ID --run RUN [--repo-root DIR]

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
METHOD_VERDICTS = ("IMPLEMENTED", "STALE", "NOT_IMPLEMENTED", "NO_CLAIM")
PANEL_VERDICTS = ("UPHELD", "REFUTED", "UNRESOLVED")
LEAD_ORIGINS = ("scanner", "reexec")

# Pinned model alias per tier name (aliases from .claude/lib/model-policy.mjs).
# The `model` field in index.json is deliberately ignored: it is null for the
# critique tiers, and a null would inherit whatever model the session runs on.
TIER_MODEL = {"stat": "opus", "figure": "opus", "refcheck": "haiku", "cheap": "haiku"}
METHOD_MODEL = "opus"

CHECK_OUT = ("verifications.jsonl", "verified_results.jsonl", "method_claims.jsonl")
CANDIDATES_OUT = ("candidates.jsonl",)
PANEL_OUT = ("panel.json", "adjudication_needed.jsonl")
FINALIZE_OUT = ("findings.jsonl", "counts.json")
OUTPUTS_OF_CHECK = CHECK_OUT   # kept for callers that name the check outputs

# Characters that str.splitlines() treats as line breaks but JSON allows raw in a
# string. ledger.py reads with splitlines(), so none may reach it.
_SPLITTERS = "\x85  "


class Invalid(Exception):
    """A validation failure that should exit 1 with the message."""


# --------------------------------------------------------------------------- #
# File helpers
# --------------------------------------------------------------------------- #

def clear(run_dir: Path, *groups) -> None:
    for g in groups:
        for name in g:
            (run_dir / name).unlink(missing_ok=True)


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def read_jsonl(path: Path) -> tuple[list[dict], list[str]]:
    """Return (records, problems). A line that is not a JSON object is a problem.
    Records are separated by "\\n" only."""
    records, problems = [], []
    try:
        text = read_text(path)
    except (OSError, UnicodeDecodeError) as e:
        return [], [f"cannot read {path.name}: {e}"]
    for n, line in enumerate(text.split("\n"), 1):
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


def clean(obj):
    """Replace the characters splitlines() would split on, in every string."""
    if isinstance(obj, str):
        return "".join(" " if ch in _SPLITTERS else ch for ch in obj)
    if isinstance(obj, list):
        return [clean(x) for x in obj]
    if isinstance(obj, dict):
        return {clean(k): clean(v) for k, v in obj.items()}
    return obj


def write_jsonl(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for r in rows:
            fh.write(json.dumps(clean(r), ensure_ascii=True) + "\n")


def write_json(path: Path, obj) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(clean(obj), fh, ensure_ascii=True, indent=2)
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
    methods = idx.get("methodShards") or []
    if not isinstance(methods, list):
        raise Invalid(f"{p}: methodShards is not a list")
    for kind, shards in (("verifyShards", idx["verifyShards"]), ("methodShards", methods)):
        for i, s in enumerate(shards):
            if not isinstance(s, dict) or not isinstance(s.get("file"), str) or not s["file"]:
                raise Invalid(f"{p}: {kind}[{i}] is not an object with a string `file`")
            if kind == "verifyShards":
                if not isinstance(s.get("tier"), str):
                    raise Invalid(f"{p}: verifyShards[{i}] has no string `tier`")
                ids = s.get("claim_ids")
                if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
                    raise Invalid(f"{p}: verifyShards[{i}] has no list of string `claim_ids`")
    idx["methodShards"] = methods
    return idx


def results_dir(run_dir: Path) -> Path:
    return run_dir / "agent_results"


def shard_name(shard: dict) -> str:
    return Path(shard["file"]).name


def shard_path(run_dir: Path, shard: dict) -> Path:
    """The shard file, always inside {run_dir}/agent_shards/. A stored path that
    exists outside that folder is refused; a stale one (run dir moved) falls back
    to the shard folder."""
    base = (run_dir / "agent_shards").resolve()
    name = shard_name(shard)
    stored = Path(shard["file"])
    if stored.exists() and stored.resolve().parent != base:
        raise Invalid(f"shard file {stored} is outside {base}")
    if name in ("", ".", ".."):
        raise Invalid(f"shard file {shard['file']!r} has no file name")
    return base / name


def result_path(run_dir: Path, shard: dict) -> Path:
    return results_dir(run_dir) / shard_name(shard)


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
    ms = idx["methodShards"]
    n_sent = sum(int(m.get("count", 0) or 0) for m in ms)
    print(f"{'method':<10}{METHOD_MODEL:<8}{len(ms):>7}{n_sent:>8}  (sentences)")
    total = sum(len(s["claim_ids"]) for s in shards)
    print(f"total: {total} residual claims in {len(shards)} verify shards; "
          f"{len(ms)} method shards")
    print("\nShards and the result file each agent writes:")
    for s in shards:
        print(f"  verify  {s['tier']:<9}{TIER_MODEL[s['tier']]:<7}{len(s['claim_ids']):>4} claims  "
              f"{s['file']}  ->  {result_path(run_dir, s)}")
    for m in ms:
        print(f"  method  {'':<9}{METHOD_MODEL:<7}{int(m.get('count', 0) or 0):>4} sentences  "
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
    label = f"shard {shard_name(shard)} (tier {shard.get('tier')})"
    problems: list[str] = []
    sp = shard_path(run_dir, shard)
    shard_claims, sprob = read_jsonl(sp)
    if sprob or not sp.exists():
        return [], [], [f"{label}: cannot read the shard file {sp}: {sprob or 'missing'}"]
    if any(not isinstance(c.get("claim_id"), str) for c in shard_claims):
        return [], [], [f"{label}: the shard file has a record without a string claim_id"]
    by_id = {c["claim_id"]: c for c in shard_claims}
    want = list(shard["claim_ids"])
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
        evidence = _str_field(r, "evidence")
        if not evidence:
            problems.append(f"{label}: claim_id {cid}: {state} with empty or missing evidence")
            continue
        summary = _str_field(r, "finding_summary")
        if state == "DISPUTED" and not summary:
            problems.append(f"{label}: claim_id {cid}: DISPUTED with an empty finding_summary")
            continue
        expected = claim.get("expected_source") or ""
        if not isinstance(expected, str):
            problems.append(f"{label}: claim_id {cid}: expected_source in the shard file is not a string")
            continue
        expected = expected.strip()
        if state == "VERIFIED_RECOMPUTED" and expected and r.get("expected_source_match") is not True:
            problems.append(
                f"{label}: claim_id {cid}: has expected_source {expected!r} but is "
                f"VERIFIED_RECOMPUTED without expected_source_match=true")
            continue
        anchor = claim.get("anchor_id") or L.anchor_id(claim.get("context", ""), claim.get("structural") or None)
        verifications.append({"claim_id": cid, "state": state,
                              "method": METHOD_FROM_STATE[state], "evidence": evidence})
        verified.append({"claim_id": cid, "anchor_id": anchor, "state": state,
                         "method": METHOD_FROM_STATE[state], "evidence": evidence,
                         "finding_summary": summary if state == "DISPUTED" else "",
                         "claim": {k: claim.get(k, "") for k in
                                   ("type", "value", "context", "structural", "section")},
                         "tier": shard.get("tier", ""), "shard": shard_name(shard)})
    return verified, verifications, problems


def check_method_shard(run_dir: Path, shard: dict) -> tuple[list[dict], int, list[str]]:
    """Return (method claim rows excluding NO_CLAIM, rows incl. NO_CLAIM, problems)."""
    label = f"method shard {shard_name(shard)}"
    sp = shard_path(run_dir, shard)
    sentences, sprob = read_jsonl(sp)
    if sprob or not sp.exists():
        return [], 0, [f"{label}: cannot read the shard file {sp}: {sprob or 'missing'}"]
    if any(isinstance(s.get("index"), bool) or not isinstance(s.get("index"), int) for s in sentences):
        return [], 0, [f"{label}: the shard file has a sentence without an integer index"]
    by_index = {s["index"]: s for s in sentences}
    rp = result_path(run_dir, shard)
    if not rp.exists():
        return [], 0, [f"{label}: result file missing ({rp}); every sentence index needs a row: "
                       f"{sorted(by_index)}"]
    recs, rprob = read_jsonl(rp)
    problems = [f"{label}: {p}" for p in rprob]
    out, covered, rows = [], set(), 0
    for n, r in enumerate(recs, 1):
        idx = r.get("index")
        if isinstance(idx, bool) or not isinstance(idx, int) or idx not in by_index:
            problems.append(f"{label}: result {n}: index {idx!r} is not a sentence index in the shard")
            continue
        verdict = r.get("verdict")
        if verdict not in METHOD_VERDICTS:
            problems.append(f"{label}: result {n} (index {idx}): verdict {verdict!r} is not one of {list(METHOD_VERDICTS)}")
            continue
        covered.add(idx)
        rows += 1
        if verdict == "NO_CLAIM":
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
                    "sentence": sent.get("sentence", ""), "shard": shard_name(shard)})
    missing = sorted(set(by_index) - covered)
    if missing:
        problems.append(f"{label}: no result row for sentence index(es) {missing}")
    return out, rows, problems


def cmd_check(run_dir: Path) -> int:
    clear(run_dir, CHECK_OUT, CANDIDATES_OUT, PANEL_OUT, FINALIZE_OUT)
    idx = load_index(run_dir)
    problems: list[str] = []
    verified, verifications, methods = [], [], []
    n_method_rows = 0
    for shard in idx["verifyShards"]:
        v, vf, p = check_verify_shard(run_dir, shard)
        verified += v
        verifications += vf
        problems += p
    for shard in idx["methodShards"]:
        m, rows, p = check_method_shard(run_dir, shard)
        methods += m
        n_method_rows += rows
        problems += p

    # The shards must cover exactly the residual manifest: a claim dropped from
    # both the index and its shard file would otherwise pass.
    cfa = run_dir / "claims_for_agents.jsonl"
    manifest, mprob = read_jsonl(cfa) if cfa.exists() else ([], [f"{cfa.name} not found"])
    problems += [f"{cfa.name}: {p}" for p in mprob]
    if not mprob:
        in_shards = [c for s in idx["verifyShards"] for c in s["claim_ids"]]
        want = {c.get("claim_id") for c in manifest}
        dup = sorted({c for c in in_shards if in_shards.count(c) > 1})
        if set(in_shards) != want or dup:
            problems.append(
                f"shards do not cover claims_for_agents.jsonl: not in any shard "
                f"{sorted(want - set(in_shards))}; in a shard but not in the manifest "
                f"{sorted(set(in_shards) - want)}; in more than one shard {dup}; "
                f"re-run preshard_claims.py")

    known = {shard_name(s) for s in idx["verifyShards"]} | {shard_name(s) for s in idx["methodShards"]}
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
    n_sent = sum(int(m.get("count", 0) or 0) for m in idx["methodShards"])
    print(f"enumeration check passed: {len(verified)}/{total} claims, one result each, "
          f"across {len(idx['verifyShards'])} verify shard(s); {len(methods)} method claim(s) "
          f"from {n_sent} sentence(s)")
    print("  " + "  ".join(f"{k}: {n}" for k, n in by_state.items()))
    print("  wrote verifications.jsonl, verified_results.jsonl, method_claims.jsonl")
    return 0


# --------------------------------------------------------------------------- #
# candidates
# --------------------------------------------------------------------------- #

def finding_key(anchor: str, summary: str) -> str:
    h = hashlib.sha1(f"candidate|{anchor}|{summary}".encode("utf-8")).hexdigest()[:10]
    return f"f-{h}"


def ledger_finding_id(anchor: str, summary: str) -> str:
    """The id ledger.raise_finding gives this pair."""
    return f"F-{anchor}-{L._sha1(summary)[:6]}"


def _need(run_dir: Path, name: str) -> Path:
    p = run_dir / name
    if not p.exists():
        raise Invalid(f"{p} not found; run the earlier stage first")
    return p


def _read_all(run_dir: Path, name: str, required: bool = True) -> list[dict]:
    p = _need(run_dir, name) if required else run_dir / name
    if not p.exists():
        return []
    rows, prob = read_jsonl(p)
    if prob:
        raise Invalid(f"{name} unreadable: {prob}")
    return rows


def read_leads(run_dir: Path) -> list[dict]:
    rows = _read_all(run_dir, "leads.jsonl", required=False)
    if not rows:
        return []
    claims = _read_all(run_dir, "claims.jsonl")
    sentences = _read_all(run_dir, "sentences_for_model.jsonl", required=False)
    anchors = {c.get("anchor_id") for c in claims} | {s.get("anchor_id") for s in sentences}
    bad = []
    for n, r in enumerate(rows, 1):
        if not isinstance(r.get("anchor_id"), str) or r["anchor_id"] not in anchors:
            bad.append(f"lead {n}: anchor_id {r.get('anchor_id')!r} is not an anchor in the manifest")
        elif not _str_field(r, "summary"):
            bad.append(f"lead {n}: empty summary")
        elif not _str_field(r, "evidence"):
            bad.append(f"lead {n}: empty evidence")
        elif r.get("origin") not in LEAD_ORIGINS:
            bad.append(f"lead {n}: origin {r.get('origin')!r} is not one of {list(LEAD_ORIGINS)}")
    if bad:
        raise Invalid("leads.jsonl rejected: " + "; ".join(bad) +
                      ". A scanner hit or a difference that matches no manuscript claim "
                      "is not a manuscript finding: put it in RESIDUAL_RISK.md instead.")
    out = []
    for r in rows:
        a = r["anchor_id"]
        texts = [{k: c.get(k, "") for k in ("claim_id", "type", "value", "context", "structural", "section")}
                 for c in claims if c.get("anchor_id") == a][:5]
        if not texts:
            texts = [{"sentence": s.get("sentence", "")} for s in sentences if s.get("anchor_id") == a][:3]
        out.append({**r, "texts": texts})
    return out


def build_candidates(run_dir: Path) -> list[dict]:
    """One candidate per (anchor_id, summary), merged across all sources."""
    verified = _read_all(run_dir, "verified_results.jsonl")
    methods = _read_all(run_dir, "method_claims.jsonl")
    leads = read_leads(run_dir)
    merged: dict[tuple[str, str], dict] = {}

    def add(anchor, summary, source, claim_id, evidence, claim_text):
        k = (anchor, summary)
        c = merged.setdefault(k, {"key": finding_key(anchor, summary), "anchor_id": anchor,
                                  "summary": summary, "sources": [], "claim_ids": [],
                                  "evidence": [], "claims": []})
        if source not in c["sources"]:
            c["sources"].append(source)
        if claim_id and claim_id not in c["claim_ids"]:
            c["claim_ids"].append(claim_id)
        if evidence and evidence not in c["evidence"]:
            c["evidence"].append(evidence)
        for t in claim_text:
            if t not in c["claims"]:
                c["claims"].append(t)

    for v in verified:
        if v["state"] == "DISPUTED" and v.get("finding_summary"):
            add(v["anchor_id"], v["finding_summary"].strip(), "verify", v["claim_id"],
                v.get("evidence", ""), [{"claim_id": v["claim_id"], **v.get("claim", {})}])
    for m in methods:
        if m["verdict"] in ("STALE", "NOT_IMPLEMENTED") and m.get("finding_summary"):
            add(m["anchor_id"], m["finding_summary"].strip(), "method", "", m.get("evidence", ""),
                [{"sentence": m.get("sentence", ""), "method_claim": m["claim"],
                  "verdict": m["verdict"]}])
    for ld in leads:
        add(ld["anchor_id"], ld["summary"].strip(), f"lead:{ld['origin']}", "",
            ld["evidence"].strip(), ld["texts"])
    return list(merged.values())


def cmd_candidates(run_dir: Path) -> int:
    clear(run_dir, CANDIDATES_OUT, PANEL_OUT, FINALIZE_OUT)
    cands = build_candidates(run_dir)
    write_jsonl(run_dir / "candidates.jsonl", cands)
    print(f"{len(cands)} candidate finding(s) -> candidates.jsonl")
    for c in cands:
        print(f"  {c['key']}  [{'+'.join(c['sources'])}]  refuters write "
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
    reason = _str_field(obj, "reason")
    if not reason:
        return None, f"{p.name}: empty or missing `reason`"
    return {"refuted": obj["refuted"], "reason": reason, "lens": lens}, ""


def panel_status(a, b) -> str:
    if a and b:
        if a["refuted"] and b["refuted"]:
            return "REFUTED"
        if not a["refuted"] and not b["refuted"]:
            return "UPHELD"
        return "NEEDS_ADJUDICATION"
    if not a and not b:
        return "UNRESOLVED"
    return "NEEDS_ADJUDICATION"   # exactly one lens missing or invalid


def cmd_panel(run_dir: Path) -> int:
    clear(run_dir, PANEL_OUT, FINALIZE_OUT)
    cands = _read_all(run_dir, "candidates.jsonl")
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
    incomplete = [(p["key"], lens) for p in panel for lens, r in (("A", p["a"]), ("B", p["b"])) if r is None]
    for key, lens in incomplete:
        print(f"  lens {lens} has no valid result for {key}: re-dispatch it once, then re-run panel")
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
    reason = _str_field(obj, "reason")
    if not reason:
        return None, f"{p.name}: empty or missing `reason`"
    return {"verdict": verdict.strip().upper(), "reason": reason}, ""


def _lens_text(name: str, r) -> str:
    if r is None:
        return f"lens {name}: no valid result"
    return f"lens {name}: refuted={str(r['refuted']).lower()}; {r['reason']}".strip()


def cmd_finalize(run_dir: Path) -> int:
    clear(run_dir, FINALIZE_OUT)
    cands = _read_all(run_dir, "candidates.jsonl")
    verified = _read_all(run_dir, "verified_results.jsonl")
    methods = _read_all(run_dir, "method_claims.jsonl")
    pj = _need(run_dir, "panel.json")
    fresh = json.loads(json.dumps(build_candidates(run_dir)))
    if fresh != cands:
        raise Invalid("candidates.jsonl is stale: it differs from the candidates derived from "
                      "verified_results.jsonl, method_claims.jsonl and leads.jsonl. "
                      "Re-run `candidates` and `panel` (and re-dispatch the refuters).")
    try:
        panel = {p["key"]: p for p in json.loads(read_text(pj))}
    except (ValueError, KeyError, TypeError) as e:
        raise Invalid(f"panel.json is malformed ({e.__class__.__name__}); re-run `panel`")
    if set(panel) != {c["key"] for c in cands}:
        raise Invalid("panel.json does not match candidates.jsonl; re-run `panel`")

    findings, ids = [], {}
    for c in cands:
        p = panel[c["key"]]
        status = p["status"]
        if status == "REFUTED":
            verdict, why = "REFUTED", "both lenses refuted"
        elif status == "UPHELD":
            verdict, why = "UPHELD", "both lenses upheld"
        elif status == "UNRESOLVED":
            verdict, why = "UNRESOLVED", "refutation incomplete (both lenses returned nothing valid)"
        else:
            adj, note = read_adjudication(run_dir, c["key"])
            if adj is None:
                verdict, why = "UNRESOLVED", f"adjudication incomplete ({note}); defaulted to an open question"
            elif adj["verdict"] == "UPHELD" and (p["a"] is None or p["b"] is None):
                verdict = "UNRESOLVED"
                why = ("adjudicator said UPHELD but a lens has no valid result; an incomplete "
                       f"panel cannot uphold a finding. Adjudicator's reason: {adj['reason']}")
            else:
                verdict, why = adj["verdict"], adj["reason"]
        evidence = "; ".join(c.get("evidence", []))
        detail = (f"{why}. {_lens_text('A', p['a'])}. {_lens_text('B', p['b'])}. "
                  f"Evidence offered: {evidence}").strip()
        fid = ledger_finding_id(c["anchor_id"], c["summary"])
        if fid in ids:
            raise Invalid(f"candidates {ids[fid]} and {c['key']} map to the same ledger finding {fid}")
        ids[fid] = c["key"]
        findings.append({"anchor_id": c["anchor_id"], "summary": c["summary"],
                         "verdict": verdict, "detail": detail, "key": c["key"],
                         "sources": c["sources"]})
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
# carried (read-only)
# --------------------------------------------------------------------------- #

def cmd_carried(paper: str, run: str, repo_root: Path | None) -> int:
    st = L.load_state(paper, repo_root)
    if not any(r["run_id"] == run for r in st.runs):
        raise Invalid(f"no run {run!r} in the ledger for {paper!r}")
    rows = []
    for f in st.open_findings():
        if f.run_id == run:
            continue   # raised by this run
        claims = [c for c in st.claims.values() if c.anchor_id == f.anchor_id and c.run_id == run]
        states = {c.state for c in claims}
        if f.state == "ORPHANED":
            action, why = "AUTHOR_DECISION", "its anchor is absent from this run"
        elif f.state == "APPLIED" and claims and states <= {"VERIFIED_RECOMPUTED", "VERIFIED_CORROBORATED"}:
            action, why = "CLOSED_VERIFIED", f"all {len(claims)} claim(s) at this anchor verified in this run"
        elif f.state == "APPLIED" and "DISPUTED" in states:
            action, why = "UPHELD", "a claim at this anchor is still disputed in this run"
        elif f.state == "APPLIED":
            action, why = "KEEP_OPEN", f"claims at this anchor are not all verified (states: {sorted(states) or 'none'})"
        else:
            action, why = "WALK", f"state {f.state}: stays open for the walk"
        rows.append((f.finding_id, f.state, action, why, f.summary))
    if not rows:
        print("no findings carried in from earlier runs")
        return 0
    for fid, state, action, why, summary in rows:
        print(f"{fid}\t{state}\t{action}\t{why}\t{summary}")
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
    p = sub.add_parser("carried")
    p.add_argument("--paper", required=True)
    p.add_argument("--run", required=True)
    p.add_argument("--repo-root", type=Path, default=None)
    args = ap.parse_args(argv)
    try:
        if args.cmd == "carried":
            return cmd_carried(args.paper, args.run, args.repo_root)
        if not args.run_dir.is_dir():
            print(f"error: --run-dir {args.run_dir} is not a directory", file=sys.stderr)
            return 2
        return {"plan": cmd_plan, "check": cmd_check, "candidates": cmd_candidates,
                "panel": cmd_panel, "finalize": cmd_finalize}[args.cmd](args.run_dir)
    except Invalid as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as e:
        print(f"error: malformed input ({e.__class__.__name__}: {e})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
