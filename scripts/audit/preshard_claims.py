#!/usr/bin/env python3
"""Pre-shard the residual claims manifest to disk so the /claim-audit
verification pass does not have to regurgitate the whole manifest through a
model (the "Load" bottleneck). The /claim-audit skill
(.claude/skills/claim-audit/SKILL.md) dispatches from index.json, so its tier
names must match TIER below (tiering: tier_of; method chunk: METHOD_CHUNK=30).

Writes to {run_dir}/agent_shards/:
  verify_<NN>_<tier>.jsonl   full claim objects for that shard
  method_<NN>.jsonl          prose sentences for the method pass
  index.json                 lightweight shard index the workflow embeds:
     { verifyShards:[{tier,key,model,effort,size,file,claim_ids:[...]}],
       methodShards:[{file,count,indices:[...]}],
       totals:{claims,sentences} }

Deterministic (no model). Safe to re-run; overwrites the shard dir.
"""
import argparse, json, re, shutil
from pathlib import Path

# Tier name -> shard size, model alias and effort. "haiku" corresponds to
# ALIASES.triage in .claude/lib/model-policy.mjs; None means the caller's model.
TIER = {
    "stat":     {"size": 25, "model": None,    "effort": "high"},
    "figure":   {"size": 8,  "model": None,    "effort": "high"},
    "refcheck": {"size": 40, "model": "haiku", "effort": "low"},
    "cheap":    {"size": 80, "model": "haiku", "effort": "low"},
}
METHOD_CHUNK = 30

_SCALE = re.compile(r"(thousand|million|billion|trillion|mn|bn)")

def is_distinctive(value, context):
    v = str(value).strip()
    if "." in v:
        return True
    digits = re.sub(r"[^\d]", "", v).lstrip("0")
    if len(digits) >= 4:
        return True
    low = (context or "").lower()
    vlow = re.escape(v.lower())
    if _SCALE.search(low) and re.search(rf"{vlow}\s+(thousand|million|billion|trillion|mn|bn)", low):
        return True
    return False

def tier_of(c):
    t = c.get("type")
    if t in ("REFERENCE", "CITATION"):
        return "refcheck"
    if t == "FIGURE-DESCRIPTION":
        return "figure"
    if t == "NUM" and is_distinctive(c.get("value"), c.get("context")):
        return "stat"
    return "cheap"

def _dumps(obj):
    """One JSON Lines record. Readable UTF-8, except that the three characters
    str.splitlines() would split on are escaped, so no reader can break a record."""
    text = json.dumps(obj, ensure_ascii=False)
    return text.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029").replace("\x85", "\\u0085")


def chunk(lst, n):
    return [lst[i:i + n] for i in range(0, len(lst), n)]

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", required=True)
    args = ap.parse_args()
    run_dir = Path(args.run_dir)

    claims = [json.loads(l) for l in (run_dir / "claims_for_agents.jsonl").read_text(encoding="utf-8").split("\n") if l.strip()]
    sents_path = run_dir / "sentences_for_model.jsonl"
    sentences = [json.loads(l) for l in sents_path.read_text(encoding="utf-8").split("\n") if l.strip()] if sents_path.exists() else []

    out = run_dir / "agent_shards"
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    # group by tier, then figures by figure-key, then chunk to tier size
    by_tier = {"stat": [], "figure": [], "refcheck": [], "cheap": []}
    for c in claims:
        by_tier[tier_of(c)].append(c)

    verify_shards = []
    n = 0
    for tier, cs in by_tier.items():
        if not cs:
            continue
        # NB: the "figure" tier is fed all caption clauses (incl. table
        # captions), so we do NOT sub-group per caption paragraph — that
        # fragments 20 clauses into a dozen single-image agents. Chunk the
        # whole tier to size; the verify prompt routes image vs table-caption
        # clauses itself.
        groups = {tier: list(cs)}
        for key, gcs in groups.items():
            for part in chunk(gcs, TIER[tier]["size"]):
                n += 1
                fn = f"verify_{n:03d}_{tier}.jsonl"
                (out / fn).write_text("".join(_dumps(c) + "\n" for c in part), encoding="utf-8")
                verify_shards.append({
                    "tier": tier, "key": key,
                    "model": TIER[tier]["model"], "effort": TIER[tier]["effort"],
                    "size": len(part), "file": str(out / fn),
                    "claim_ids": [c["claim_id"] for c in part],
                })

    method_shards = []
    for i, part in enumerate(chunk(sentences, METHOD_CHUNK), 1):
        fn = f"method_{i:03d}.jsonl"
        (out / fn).write_text("".join(_dumps(s) + "\n" for s in part), encoding="utf-8")
        method_shards.append({"file": str(out / fn), "count": len(part),
                              "indices": [s.get("index") for s in part]})

    index = {
        "verifyShards": verify_shards,
        "methodShards": method_shards,
        "totals": {"claims": len(claims), "sentences": len(sentences)},
    }
    (out / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")

    tier_counts = {t: sum(1 for s in verify_shards if s["tier"] == t) for t in TIER}
    claim_counts = {t: sum(len(s["claim_ids"]) for s in verify_shards if s["tier"] == t) for t in TIER}
    print(f"pre-sharded {len(claims)} claims -> {len(verify_shards)} verify shards; "
          f"{len(sentences)} sentences -> {len(method_shards)} method shards")
    print("  by tier (shards):", tier_counts)
    print("  by tier (claims):", claim_counts)
    print("  index:", out / "index.json")

if __name__ == "__main__":
    main()
