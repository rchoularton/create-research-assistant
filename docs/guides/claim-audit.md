# Claim audit

`/claim-audit` checks a finished manuscript against its source data, code and figures. It
lists every claim, verifies each one against source rather than prose, has independent agents
try to destroy every finding before you see it, and records the whole run in an append-only
ledger. A binary gate then says whether the file you are about to submit is the file that was
audited and whether anything is still open.

!!! warning "Not yet run on a real manuscript"
    The tools and the skill are tested with synthetic manuscripts and synthetic sub-agent results. None of it has been run on a real paper, and the sub-agent prompts have not been tuned on real claims. Windows is untested. Treat the first run as a trial: read the dispatch plan, watch the first batch, and read the residual-risk note critically. Two known limits: text inside tracked moves can be extracted twice, and the console output of the tools can fail under a locale that is not UTF-8 (set `LC_ALL=en_US.UTF-8`, or similar).

## What it is for

A review that reads the prose and agrees with it accumulates corroboration without acquiring
evidence. The audit is built to avoid that:

- **Numbers are not the only claims.** A sentence that says a test or tool was used has no
  number to compare, so a check that only compares numbers never sees it. The audit also
  resolves method claims against the code.
- **Coverage is counted.** Every claim is extracted before any is verified, and the audit
  reports claims checked over claims extracted.
- **Findings are attacked first.** A finding reaches you only after two refuters, each told to
  default to "refuted", have failed to knock it down.
- **It says what it could not reach**, and reports its own false-finding rate.

## When to run it

At Phase 11 of the [14-phase pipeline](../concepts.md#the-14-phase-paper-pipeline), on the
manuscript you intend to submit, after the analysis is frozen with `/gold-standard`. It sits
beside `/qc-team`: `/qc-team` is an open-ended adversarial read of the draft, and `/claim-audit`
is an enumerated check against the source. Run it again whenever the manuscript changes after an
audit, because the gate compares file hashes.

## What you need

- A `.docx` manuscript. The skill asks which exact file; it reads it and never modifies it.
- The output tables the manuscript reports from, normally in `papers/{id}/gold_standard/`.
  The skill copies the CSV files you confirm into the run folder.
- The folders that hold the paper's analysis code.
- For references, the provider in `research-config.yml`: `zotero` (read tools, live library),
  `bibtex` (the `.bib` file), or neither, in which case reference claims are `UNREACHABLE`.

## The steps

State lives under `papers/{id}/audit/`. The steps are the audit's own, not the pipeline's
phases.

| Step | What happens | Sub-agents |
|---|---|---|
| 1 | Confirm the manuscript file with you | none |
| 2 | Start a run, carry open findings forward, freeze the file (SHA256, accepted text, tables, captions, references, images) | none |
| 3 | Look at every figure and write notes | none (the orchestrating session itself) |
| 4 | Extract every claim into the manifest and load it into the ledger | none |
| 5 | Re-run the pipeline in an isolated copy and diff against the frozen outputs (skipped with `--no-reexec` or when nothing changed) | none |
| 6 | Stage source tables, resolve rote claims by script, scan document-generation scripts, shard the rest | none |
| 7 | Show the dispatch plan and ask whether to proceed | none |
| 8 | Verify the residual claims; resolve method claims against code; run the enumeration check | yes |
| 9 | Refute every candidate finding with two lenses; adjudicate disagreements | yes |
| 10 | Write verdicts to the ledger | none |
| 11 | Write the residual-risk note | none |
| 12 | Report, then walk the open findings one at a time | none |
| 13 | The submission gate (`--gate` runs only this) | none |

The script `scripts/audit/collect_results.py` does the arithmetic between the sub-agent steps:
it checks that every shard returned exactly one valid result per claim, lists the candidate
findings, tallies the refuter panel and writes the final verdicts. No model decides coverage.

## Claim states

| State | Meaning |
|---|---|
| `EXTRACTED` | In the manifest, not yet verified. |
| `VERIFIED_RECOMPUTED` | Recomputed from source data or code, or a structural cross-reference confirmed to exist. |
| `VERIFIED_CORROBORATED` | Matched a stored value. This is weaker than recomputation and is counted separately. |
| `DISPUTED` | The source disagrees. It always has a finding attached. |
| `UNREACHABLE` | Could not be checked, with the reason recorded. Covered, but listed in the residual-risk note. |

A claim with a pre-registered expected source can be `VERIFIED_RECOMPUTED` only if the evidence
came from that source.

## Finding states

`RAISED` (internal) → `UPHELD` (survived refutation) → `REPORTED` (shown to you) → `DECIDED` →
`APPLIED` → `CLOSED_VERIFIED`. A finding that fails refutation becomes `REFUTED`, which is
terminal and recorded: raising the same anchor again later produces a warning. A finding the
panel could not settle becomes `DEFERRED`, an open question. You can also end a finding as
`ACCEPTED_RISK` with a dated decision, or `CANCELLED`. `CLOSED_VERIFIED` is reachable only from `APPLIED`, so a finding cannot be closed without a re-verified fix, and the skill sends every finding through the refuter panel before `REPORTED`.

## The gate

```bash
python3 scripts/audit/ledger.py gate <paper-id> --submit-docx "<the exact file being submitted>"
```

It passes only when all four hold:

1. the SHA256 of the frozen manuscript equals the bytes of the file you submit;
2. no finding is non-terminal (`ACCEPTED_RISK` with a dated decision counts as terminal);
3. every claim in the manifest is covered, with `UNREACHABLE` claims listed;
4. `RESIDUAL_RISK.md` addresses the four required items: claims verified by corroboration rather
   than recomputation, artifacts in scope that were never opened, anything unverifiable, and
   the audit's own false-finding count.

It is model-free: nothing judges any of it.

## Rules of the method

- Audit the submitted file itself and hash it, not an extract.
- A stored value is not evidence when it can be recomputed. Say which you did.
- The absence of a search hit is not the absence of a claim. A negative needs at least five
  search terms, including the canonical name and the manuscript's own wording, and every term
  is recorded.
- Only the named primary source can establish a mismatch with an external attribution.
- No finding reaches the author before refutation.
- Report the audit's own error rate.
- A detected finding needs a closure path, or it will be found again later.
- For references, read the citation field code or item key, not the rendered entry. A list can
  render correctly while pointing at a deleted or changed record.
- Reconcile every count against a second count before treating a gap as a finding.
- Values that reach the manuscript without passing through the pipeline are unverified by
  construction, so document-generation scripts are scanned for hand-typed values.

## Cost

Most steps are scripts and cost no model tokens. Sub-agents are used in Steps 8 and 9 only, and
the skill shows the plan and asks before dispatching anything.

| Work | Model |
|---|---|
| Statistics (`stat` shards) and figure captions (`figure` shards) | `opus` |
| Method claims against code | `opus` |
| Both refuters and the adjudicator | `opus` |
| References and citations (`refcheck` shards) | `haiku` |
| Low-stakes numerals (`cheap` shards) | `haiku` |

Models are pinned by tier name and passed on every dispatch, so a quality-control step never
runs on a cheaper model by inheritance. The number of shards depends on how much of the
manuscript the script pass resolves; the more of your source tables you stage, the fewer claims
reach an agent.

## Limitations

- Not yet run on a real manuscript (see the note at the top).
- Windows is untested.
- Tracked-move text can be extracted twice, which can duplicate a claim.
- Console output can fail under a non-UTF-8 locale.
- Only `.docx` manuscripts. Only CSV source tables are matched by script; other formats are
  left to the sub-agents.
- Small integers are never auto-matched against source data, so the sub-agent residual is
  larger than the claim count suggests.
- A claim stays `DISPUTED` after its finding is refuted. The refutation is recorded on the
  finding; the residual-risk note gives the count.
- Interactive only. There is no headless mode and no per-section scoping.
