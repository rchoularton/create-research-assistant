# Outputs Manifest

Registry of every directory under `outputs/`. Add a one-line entry when you create a new output directory (enforced by `.claude/rules/outputs.md` and the post-write hook). This keeps `outputs/` from sprawling into version-ambiguous duplicates.

**Status key:** `authoritative` · `current` · `stale` · `empty` · `archived`

| Directory | Status | What it holds | Produced by |
|-----------|--------|---------------|-------------|
| `_logs/` | current | Processing logs from scripts | (various) |
| `pdf-fill/` | current | `/pdf-fill` JSONL logs, manual-download lists (`<paper>-manual.md`), reparent log; created on `--apply` | `scripts/zotero/pdf-fill.mjs`, `reparent-orphan-attachments.mjs` |
| `librarian/` | current | Approval queues (`*.json`, see `scripts/zotero/README.md`) and duplicate reports from the librarian scripts; queue files are rewritten in place as you decide | `scripts/zotero/approval-queue.mjs`, `scripts/zotero/detect-duplicates.mjs` |
| `consistency_check/` | current | One folder per run date: `plan.json`, the analysts' `results/*.json` and `findings.json` for `/consistency-check`; created on first run | `scripts/audit/consistency_check.py` |
| `code_capsule/` | current | `/code-capsule`: one folder per capsule (`<tag>/`, `<tag>-2/` when it exists) and, for a freeze without a manifest, `<tag>_spec.json` and `<tag>_manifest/`; created on first run | `scripts/capsule/code_capsule.py`, `scripts/capsule/freeze_manifest.py` |

_Add rows as you create output directories. Name directories after the analysis script (snake_case)._
