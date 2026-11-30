#!/usr/bin/env bash
#
# Absence probe  --  Component 5 of the /claim-audit system.
#
# Resolves a METHOD / SOFTWARE / VALIDATION claim to one of:
#     IMPLEMENTED       found in current, deposited code
#     STALE             present in git history but not in current code
#     NOT_IMPLEMENTED   absent everywhere (highest standard of proof)
#
# Why a script, not a prompt: the search terms become RECORDED DATA, so the
# /claim-audit rule "absence of a grep hit is not absence of a claim"
# (.claude/skills/claim-audit/SKILL.md) is checkable after the fact. Asserting a
# negative off a single narrow grep is a common source of false findings. This
# tool therefore REQUIRES >= 5 terms, and every term + its hit count is written
# into the JSON verdict.
#
# It also runs the self-created-evidence check: any file offered as evidence is
# rejected if it is untracked or was first committed AFTER the run started -- an
# auditor must not cite a script the audit itself just wrote.
#
# Usage:
#   absence_probe.sh --claim-id C --term "canonical_api_name" \
#       --term "verbatim manuscript phrasing" --term t3 --term t4 --term t5 \
#       [--corpus DIR]... [--run-start 2026-07-26T00:00:00Z] [--json]
#
# Run it from the project root. Pass --corpus for each directory that holds the
# paper's analysis code (wherever the project keeps it, e.g. scripts/ or
# papers/{id}/). Without --corpus the defaults are every papers/*/code and every
# *code_archived* tree; a warning goes to stderr when none exists. Git history
# across ALL branches (pickaxe) is always searched.
#
# Output: a JSON verdict on stdout. Exit 0 always (the verdict is the product;
# NOT_IMPLEMENTED is a legitimate result, not a script error).

set -euo pipefail

CLAIM_ID=""
RUN_START=""
JSON_ONLY=0
declare -a TERMS=()
declare -a CORPUS=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --claim-id) CLAIM_ID="$2"; shift 2 ;;
    --term)     TERMS+=("$2"); shift 2 ;;
    --corpus)   CORPUS+=("$2"); shift 2 ;;
    --run-start) RUN_START="$2"; shift 2 ;;
    --json)     JSON_ONLY=1; shift ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

if [[ ${#TERMS[@]} -lt 5 ]]; then
  echo "ERROR: absence probe requires >= 5 search terms (got ${#TERMS[@]})." >&2
  echo "       Include the canonical API name AND the manuscript's literal phrasing." >&2
  exit 2
fi

# Default corpus if none given: every paper's code + archives.
if [[ ${#CORPUS[@]} -eq 0 ]]; then
  for d in papers/*/code; do [[ -d "$d" ]] && CORPUS+=("$d"); done
  while IFS= read -r d; do CORPUS+=("$d"); done < <(find . -type d -name '*code_archived*' 2>/dev/null)
fi
# Keep only existing dirs. The ${arr[@]+...} form keeps an empty array safe
# under `set -u` on bash < 4.4 (macOS ships bash 3.2).
declare -a CORPUS_OK=()
for d in ${CORPUS[@]+"${CORPUS[@]}"}; do [[ -e "$d" ]] && CORPUS_OK+=("$d"); done
if [[ ${#CORPUS_OK[@]} -eq 0 ]]; then
  echo "WARNING: no corpus directory found; only git history is searched. Pass --corpus DIR." >&2
fi

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
HITS="$WORK/hits.tsv"        # term \t file \t line \t text
SEARCHED="$WORK/searched.tsv" # term \t current_count \t history_count
: > "$HITS"; : > "$SEARCHED"

for term in "${TERMS[@]}"; do
  cur=0
  if [[ ${#CORPUS_OK[@]} -gt 0 ]]; then
    # -F fixed-string, -I skip binary, -n line numbers, -r recursive.
    while IFS= read -r line; do
      [[ -z "$line" ]] && continue
      file="${line%%:*}"; rest="${line#*:}"
      lineno="${rest%%:*}"; text="${rest#*:}"
      printf '%s\t%s\t%s\t%s\n' "$term" "$file" "$lineno" "${text:0:160}" >> "$HITS"
      cur=$((cur+1))
    done < <(grep -rInF -- "$term" "${CORPUS_OK[@]}" 2>/dev/null || true)
  fi
  # git pickaxe across all branches: was this string ever in history?
  hist=0
  if git rev-parse --git-dir >/dev/null 2>&1; then
    hist=$(git log --all --oneline -S"$term" 2>/dev/null | wc -l | tr -d ' ')
  fi
  printf '%s\t%s\t%s\n' "$term" "$cur" "$hist" >> "$SEARCHED"
done

# Assemble the JSON verdict + self-created-evidence check in python (safe
# escaping; the searching above stays in shell so terms are recorded data).
CLAIM_ID="$CLAIM_ID" RUN_START="$RUN_START" HITS="$HITS" SEARCHED="$SEARCHED" \
python3 - <<'PY'
import json, os, subprocess

claim_id = os.environ.get("CLAIM_ID", "")
run_start = os.environ.get("RUN_START", "")

searched = []
with open(os.environ["SEARCHED"]) as fh:
    for ln in fh:
        term, cur, hist = ln.rstrip("\n").split("\t")
        searched.append({"term": term, "current_count": int(cur),
                         "history_count": int(hist)})

hits = []
with open(os.environ["HITS"]) as fh:
    for ln in fh:
        parts = ln.rstrip("\n").split("\t")
        if len(parts) == 4:
            hits.append({"term": parts[0], "file": parts[1],
                         "line": int(parts[2]), "text": parts[3]})

def tracked(path):
    return subprocess.run(["git", "ls-files", "--error-unmatch", path],
                          capture_output=True).returncode == 0

def first_commit_iso(path):
    r = subprocess.run(["git", "log", "--diff-filter=A", "--format=%cI", "--", path],
                       capture_output=True, text=True)
    lines = [l for l in r.stdout.splitlines() if l.strip()]
    return lines[-1] if lines else ""

# Self-created-evidence check: reject untracked files, or files first committed
# after the run started.
evidence, rejected = [], []
for f in sorted({h["file"] for h in hits}):
    reason = ""
    if not tracked(f):
        reason = "untracked (possibly created by this audit run)"
    elif run_start:
        fc = first_commit_iso(f)
        if fc and fc > run_start:
            reason = f"first committed {fc} > run start {run_start}"
    if reason:
        rejected.append({"file": f, "reason": reason})
    else:
        evidence.append(f)

any_current = len(evidence) > 0
any_history = any(s["history_count"] > 0 for s in searched)

if any_current:
    verdict = "IMPLEMENTED"
elif any_history:
    verdict = "STALE"
else:
    verdict = "NOT_IMPLEMENTED"

# If the only current hits were self-created and rejected, we cannot claim
# IMPLEMENTED on them -- fall back to history/absence.
note = ""
if not any_current and any(h for h in hits) and rejected:
    note = ("current hits existed but all were rejected by the "
            "self-created-evidence check")

out = {
    "claim_id": claim_id,
    "verdict": verdict,
    "n_terms": len(searched),
    "searched": searched,
    "evidence": evidence,
    "rejected_evidence": rejected,
    "current_hits": hits[:50],
    "n_current_hits": len(hits),
    "run_start": run_start,
    "note": note,
}
print(json.dumps(out, indent=2, ensure_ascii=False))
PY
