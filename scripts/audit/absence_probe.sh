#!/usr/bin/env bash
#
# Absence probe  --  part of the /claim-audit system.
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

usage_error() { echo "ERROR: $*" >&2; exit 2; }
need_value() {  # $1 = flag, $2 = number of remaining args (incl. the flag)
  [[ "$2" -ge 2 ]] || usage_error "$1 needs a value."
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --claim-id) need_value "$1" $#; CLAIM_ID="$2"; shift 2 ;;
    --term)     need_value "$1" $#
                [[ -n "$2" ]] || usage_error "--term must not be empty."
                TERMS+=("$2"); shift 2 ;;
    --corpus)   need_value "$1" $#; CORPUS+=("$2"); shift 2 ;;
    --run-start) need_value "$1" $#; RUN_START="$2"; shift 2 ;;
    --json)     JSON_ONLY=1; shift ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

if [[ ${#TERMS[@]} -lt 5 ]]; then
  echo "ERROR: absence probe requires >= 5 search terms (got ${#TERMS[@]})." >&2
  echo "       Include the canonical API name AND the manuscript's literal phrasing." >&2
  exit 2
fi

# --run-start must be an ISO 8601 timestamp WITH a timezone (Z or +HH:MM), so
# it can be compared with commit dates as an instant, not as a string.
if [[ -n "$RUN_START" ]]; then
  RUN_START="$RUN_START" python3 - <<'PY' || exit 2
import os, sys
from datetime import datetime
v = os.environ["RUN_START"].strip()
try:
    dt = datetime.fromisoformat(v[:-1] + "+00:00" if v.endswith(("Z", "z")) else v)
except ValueError:
    sys.exit(f"ERROR: --run-start {v!r} is not an ISO 8601 timestamp.")
if dt.tzinfo is None:
    sys.exit(f"ERROR: --run-start {v!r} has no timezone; add Z or +HH:MM.")
PY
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
# One record set per term, indexed by position, so no term, file name or line
# content is ever used as a field separator:
#   term_<i>   the term, byte for byte
#   hits_<i>   raw `grep --null` output: <file>\0<line>:<text>\n per hit
#   hist_<i>   number of commits whose diff adds or removes the term
i=0
for term in "${TERMS[@]}"; do
  printf '%s' "$term" > "$WORK/term_$i"
  : > "$WORK/hits_$i"
  if [[ ${#CORPUS_OK[@]} -gt 0 ]]; then
    # -F fixed-string, -I skip binary, -n line numbers, -r recursive, -H always
    # print the file name (even for a single-file corpus),
    # --null a NUL after the file name (GNU and BSD grep; not -Z, which BSD
    # grep reads as --decompress).
    grep -rHInF --null -- "$term" "${CORPUS_OK[@]}" > "$WORK/hits_$i" 2>/dev/null || true
  fi
  # git pickaxe across all branches: was this string ever in history?
  hist=0
  if git rev-parse --git-dir >/dev/null 2>&1; then
    hist=$(git log --all --oneline -S"$term" 2>/dev/null | wc -l | tr -d ' ')
  fi
  printf '%s' "$hist" > "$WORK/hist_$i"
  i=$((i+1))
done

# Assemble the JSON verdict + self-created-evidence check in python (safe
# escaping; the searching above stays in shell so terms are recorded data).
CLAIM_ID="$CLAIM_ID" RUN_START="$RUN_START" WORK="$WORK" N_TERMS="$i" \
python3 - <<'PY'
import json, os, subprocess, sys
from datetime import datetime

claim_id = os.environ.get("CLAIM_ID", "")
run_start = os.environ.get("RUN_START", "")
work = os.environ["WORK"]


def _text(b: bytes) -> str:
    return b.decode("utf-8", "replace")


def _parse_iso(v: str):
    v = v.strip()
    if v.endswith(("Z", "z")):
        v = v[:-1] + "+00:00"   # Python 3.9's fromisoformat has no 'Z'
    return datetime.fromisoformat(v)


def _read(name: str) -> bytes:
    with open(os.path.join(work, name), "rb") as fh:
        return fh.read()


searched, hits = [], []
for i in range(int(os.environ["N_TERMS"])):
    term = _text(_read(f"term_{i}"))
    n = 0
    for ln in _read(f"hits_{i}").split(b"\n"):
        if not ln:
            continue
        # <file>\0<line>:<text>. The file name ends at the NUL; the line
        # number ends at the first ':' after it; the rest, tabs and colons
        # included, is the text.
        fname, sep, rest = ln.partition(b"\0")
        lineno, sep2, text = rest.partition(b":")
        if not sep or not sep2 or not lineno.isdigit():
            continue
        n += 1
        hits.append({"term": term, "file": os.fsdecode(fname),
                     "line": int(lineno), "text": _text(text)[:160]})
    searched.append({"term": term, "current_count": n,
                     "history_count": int(_text(_read(f"hist_{i}")) or 0)})


def tracked(path):
    return subprocess.run(["git", "ls-files", "--error-unmatch", path],
                          capture_output=True).returncode == 0


def first_commit_iso(path):
    r = subprocess.run(["git", "log", "--diff-filter=A", "--format=%cI", "--", path],
                       capture_output=True, text=True)
    lines = [l for l in r.stdout.splitlines() if l.strip()]
    return lines[-1] if lines else ""


# Self-created-evidence check: reject untracked files, or files first committed
# after the run started. Both instants are compared timezone-aware.
run_start_dt = _parse_iso(run_start) if run_start else None
evidence, rejected = [], []
for f in sorted({h["file"] for h in hits}):
    reason = ""
    if not tracked(f):
        reason = "untracked (possibly created by this audit run)"
    elif run_start_dt is not None:
        fc = first_commit_iso(f)
        if fc and _parse_iso(fc) > run_start_dt:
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
# UTF-8 regardless of locale (a C locale would otherwise fail on non-ASCII).
sys.stdout.buffer.write((json.dumps(out, indent=2, ensure_ascii=False) + "\n")
                        .encode("utf-8", "replace"))
PY
