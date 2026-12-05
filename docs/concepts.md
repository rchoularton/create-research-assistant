# Concepts

The kit rests on three ideas: a **four-layer memory model** so context lands in exactly one place, a **14-phase paper pipeline** gated by a gold-standard freeze, and a **pluggable backend layer** for data and references. This page explains all three.

## The four-layer memory model

Each layer has a single home and a clear trigger for what goes there. The boundary rule: **paper / project state never goes in auto-memory** — it belongs in `papers/{p}/STATUS.md` (and `research_memory/episodic/_internal/` if the corpus add-on is enabled).

```mermaid
flowchart TD
    L1["Layer 1 — Behaviour rules<br/>.claude/rules/*.md<br/>auto-loaded by Claude Code"]
    L2["Layer 2 — Cross-session context<br/>~/.claude/projects/.../memory/<br/>user profile, durable feedback, learnings"]
    L3["Layer 3 — Corpus memory (optional)<br/>research_memory/<br/>episodic + semantic over literature & projects"]
    L4["Layer 4 — Paper deep work<br/>papers/{p}/<br/>STATUS.md · NOTES.md · METHODS_LOG.md · PLAN.md"]

    L1 --> L2 --> L3 --> L4
```

| Layer | Path | Loaded by | What belongs |
|---|---|---|---|
| 1. Behaviour rules | `.claude/rules/*.md` | Claude Code, auto-loaded by `paths:` frontmatter (or always-on) | Promoted from feedback memory when a correction recurs 2+ times. Rationale: [Rules history](rules-history.md) |
| 2. Cross-session context | `~/.claude/projects/{slug}/memory/` | Claude Code, auto-loads `MEMORY.md` (≤200 lines) at session start | User profile & preferences, durable cross-cutting feedback, dated learnings |
| 3. Corpus memory (optional add-on) | `research_memory/` | `/research-memory` skill, grep | Per-source findings (`episodic/_external/`), rolling per-artifact state (`episodic/_internal/`), synthesis (`semantic/`) |
| 4. Paper deep work | `papers/{p}/` | Read/written directly, injected each turn by a hook once `.current_paper` is set | Phase/status dashboard, long-form analytical history, methods decisions |

**The capture → index → promote loop:** `/retro` writes a dated `learning_*.md` into Layer 2; a fact gets a one-line entry in `MEMORY.md`; when a feedback memory recurs, it gets promoted into a Layer 1 rule and the original is archived.

**Boundary decision tree** — when you have something to record, ask in order:

1. A behavioural rule that should auto-fire? → Layer 1
2. About a specific paper / project? → Layer 4 (+ Layer 3 if the corpus add-on is enabled)
3. A finding from a literature source? → Layer 3 (`episodic/_external/`)
4. Cross-cutting context about the user, the project, or how to work? → Layer 2
5. A phase transition or status change? → Layer 4 (`STATUS.md`)

If it fits in two places, the deeper / more specific home wins (4 > 3 > 2 > 1).

## Rules and hooks

Two mechanisms keep the assistant consistent. **Rules** are Markdown files in `.claude/rules/` that Claude Code loads as guidance; **hooks** are scripts registered in `.claude/settings.json` that the harness runs on events. Background for each rule is in [Rules history](rules-history.md).

| Rule | Purpose |
|---|---|
| `always-run-the-check.md` | Verify before asserting; read and verify without asking, ask before writing shared state. |
| `gold-standard.md` | What gold standard means and the freeze and versioning discipline between freezes. |
| `no-unapproved-tasks.md` | No tasks, scope or follow-ups on a task list without explicit approval. |
| `one-at-a-time.md` | Present each item, question or decision one at a time and wait. |
| `outputs.md` | Output and file-management conventions. Path-scoped to `outputs/`, `papers/`, `scripts/`. |
| `reviewer-response-prose.md` | Reviewer-response format and prose standard. Path-scoped to `papers/*/reviews/`. |
| `rigor.md` | Read existing work first, no embellishment, only frozen pipelines are canonical, run skills to their full process. |
| `token-budget.md` | Route each task to the cheapest model tier that meets its bar; reserve the strong model for QC gates. |
| `tooling.md` | Terminal-first workflow; tool output may not be visible in the editor. |
| `wren-voice.md` | How Wren writes its own findings and summaries; never overrides the author's paper-writing rules. |

| Hook | Event | What it does |
|---|---|---|
| `session-start-learnings.py` | SessionStart | Injects recent `/retro` learnings; after a compaction, re-pins the active paper, latest gold tag and recorded `AUTHOR DECISION` lines. |
| `session-start-welcome.py` | SessionStart | Points a fresh project at `/setup wren` until onboarding completes. |
| `user-prompt-paper-context.py` | UserPromptSubmit | Prepends a one-line tag for the active paper and phase. |
| `pre-tool-unattended-guard.sh` | PreToolUse | Does nothing unless `WREN_UNATTENDED` is set; then it **blocks** (exit 2) any call off its allowlist. See [Library automation](guides/library-automation.md). |
| `pre-write-safety-guard.sh` | PreToolUse (writes) | **Blocks** writes under paths listed in `paths.protected_write_paths`. |
| `pre-task-model-advisory.py` | PreToolUse (sub-agents) | **Advises only**: reminds you to pin a model when `Explore` or `general-purpose` launches without one. |
| `post-write-outputs-manifest.py` | PostToolUse (writes) | **Advises only**: reminds you to add a new `outputs/` subdirectory to `MANIFEST.md`. |
| `post-agent-review-gate.py` | PostToolUse (sub-agents) | **Blocks** a `peer-review-editor` or `qc-team-leader` verdict when a required earlier-stage file in `papers/{id}/reviews/` is missing; a skipped comparative analysis only warns. |
| `stop-retro-nudge.sh` | Stop | **Advises only**: suggests `/retro` after a longer session. |
| `stop-session-capture.sh` | Stop | Opt-in (`tiers.session_capture`): captures the last exchange for `/recall` without delaying session end. See [Session memory](guides/session-memory.md). |

## The 14-phase paper pipeline

Every paper moves through phases tracked in its `STATUS.md` frontmatter (`phase: N`). Phase 7 — the gold-standard freeze — is the critical gate: analysis must be verified, git-tagged, and archived as canonical **before any prose is written**. This stops drafting on numbers that later change.

```mermaid
flowchart LR
    P1[1 Scoping] --> P2[2 Data inventory] --> P3[3 Exploratory analysis] --> P4[4 Methods design] --> P5[5 Analysis build]
    P5 --> P6["6 QC review<br/>/qc-team"]
    P6 --> P7{{"7 GOLD STANDARD FREEZE<br/>/gold-standard<br/>NO DRAFTING BEFORE THIS"}}
    P7 --> P8["8 Drafting<br/>/draft"]
    P8 --> P9["9 Figures<br/>/figure"]
    P9 --> P10[10 Internal review] --> P11[11 QC of draft]
    P11 --> P12["12 Submission prep<br/>/submission-prep<br/>/cover-letter"]
    P12 --> P13["13 Peer review response<br/>/revision-response"]
    P13 --> P14[14 Publication]

    style P7 fill:#f9a825,stroke:#e65100,stroke-width:3px,color:#000
```

Skills covering these phases: `/qc-team` (phases 6 and 11), `/claim-audit` (11), `/consistency-check` (11, two or more papers), `/gold-standard` (7), `/code-capsule` (14), `/draft` (8), `/figure` (9), `/peer-review` (10), `/ref-check` (10), `/submission-prep` (12), then `/cover-letter` and `/revision-response` for submission and the reviewer response. `/methods-audit` audits a paper's analysis scripts before you freeze, and `/literature-scan` supports discovery.

### The freeze manifest

`/gold-standard` writes `MANIFEST.json` and `MANIFEST.md` into `gold_standard/` before the tag: every frozen file with its SHA-256, the scripts that make them in run order, the local modules those scripts import, the inputs they read, and the environment. `/code-capsule` reads it. A freeze that already exists without a manifest is never edited; `/code-capsule` builds the manifest outside it, under `outputs/code_capsule/`, from the files at the tag.

Limits: dependency analysis covers Python scripts only (imports found with `ast`); dynamic imports and data files a script reads are not detected; nothing rewrites a script, so absolute paths and network use are reported, not fixed. The capsule uses the folder names of a Code Ocean capsule but has no Dockerfile or `metadata.yml`, uploads nothing, and was not tested on Code Ocean. Git LFS and Windows are untested.

Each paper lives at `papers/{id}/` with `STATUS.md`, `PLAN.md`, `METHODS_LOG.md`, `NOTES.md`, `config.json`, and `drafts/ figures/ outputs/ reviews/ gold_standard/` subfolders. Duplicate `papers/example-paper/` to start a new one. See [Papers & the build engine](guides/papers.md) for the Markdown⇄Word tooling that sits inside this pipeline.

## Pluggable backends

Nothing in the core requires a database, a reference manager, or any external account. Both the data layer and the reference layer are chosen per-project in `research-config.yml` and can be upgraded later without touching any skill or script that reads through them.

```mermaid
flowchart TB
    subgraph Data["Database backend — research-config.yml: database.backend"]
        direction LR
        D0["Tier 0<br/>files<br/>(default, no server)"] --> D1["Tier 1<br/>sqlite / duckdb<br/>(local file)"] --> D2["Tier 2<br/>directus-local<br/>(Docker, free)"] --> D3["Tier 3<br/>managed<br/>(any host)"]
    end
    subgraph Refs["Reference provider — research-config.yml: references.provider"]
        direction LR
        R0["bibtex<br/>(default, universal .bib/CSL-JSON)"]
        R1["zotero<br/>(live, via community MCP)"]
        R2["mendeley<br/>(via .bib export)"]
    end
```

- **Database tiers** — start at `files` (Markdown/CSV/JSON, zero setup) and move up only when you need structured queries (`sqlite`/`duckdb`) or a full admin UI + API + MCP (`directus-local` via Docker, or `managed` on any host). Detail in [Databases](guides/databases.md).
- **Reference providers** — `bibtex` works with any manager and needs no external service; `zotero` opts into a live library via MCP; `mendeley` is supported today via `.bib` export (no turnkey MCP exists yet). Detail in [References & integrations](guides/references.md).

Switching tiers is a config change plus `./setup.sh` — it re-renders `.mcp.json` with the right connector blocks, it never requires rewriting the skills or scripts that consume the data.
