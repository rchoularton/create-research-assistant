# Welcome to Wren

New here? Open your project in Claude Code and run:

```
/setup wren
```

That starts a guided onboarding — a short tour, a few questions about your research, the
right tools set up to match, and your first paper — so you leave with real momentum
instead of a blank page. This page is the same tour in written form; read it here or let
`/setup wren` walk you through it.

Wren is an agentic research assistant for [Claude Code](https://claude.com/claude-code).
You drive everything from the terminal by asking; there is nothing else to open, and
nothing external is required to start.

---

## 1. A memory that persists

Wren keeps context in a **four-layer memory model**, each layer with one home so nothing
lands in the wrong place:

1. **Behaviour rules** (`.claude/rules/`) — always-on guidance the assistant follows.
2. **Cross-session context** (`~/.claude/projects/.../memory/`) — who you are, durable
   preferences, and dated learnings, loaded at the start of every session.
3. **Corpus memory** (`research_memory/`, optional add-on) — findings across your
   literature and projects, queryable with `/research-memory`.
4. **Per-paper deep work** (`papers/{id}/`) — each paper's status, notes, and methods log.

The rule of thumb: paper and project state lives with the paper, never in general memory.
Full detail in [Concepts → the four-layer memory model](concepts.md#the-four-layer-memory-model).

## 2. The 14-phase pipeline and the gold-standard gate

Every paper moves through **14 phases**, tracked in its `STATUS.md` (`phase: N`), from
scoping through data, analysis, drafting, review, and publication.

**Phase 7 is the gate: the gold-standard freeze.** Before you write a word of prose, the
analysis is verified, git-tagged, and archived as canonical. That is the discipline that
stops you drafting on numbers that later change — run `/gold-standard` to do it. See the
full pipeline diagram in [Concepts → the 14-phase pipeline](concepts.md#the-14-phase-paper-pipeline).

## 3. The skills

Type these as slash commands once your project is open. All 25 ship in the box —
[full reference](skills.md).

- **Orient & manage** — `/research`, `/paper`, `/setup`
- **Write & submit** — `/draft`, `/cover-letter`, `/revision-response`, `/ref-check`, `/submission-prep`, `/peer-review`, `/figure`
- **Discover** — `/literature-scan`, `/lit-digest`, `/zotero-audit`, `/pdf-fill`, `/librarian-team`
- **Rigor & memory** — `/gold-standard`, `/qc-team`, `/claim-audit`, `/consistency-check`, `/code-capsule`, `/rigor-check`, `/methods-audit`, `/research-memory`, `/recall`, `/retro`

## 4. Audit, QC, and peer review

The rigor gates that keep the research honest:

- **`/gold-standard`** — freeze and verify an analysis as canonical (the Phase 7 gate), with a manifest of the scripts, inputs and environment.
- **`/code-capsule`** — package a frozen analysis as a reproducibility capsule built from the freeze tag; assembled, not run, unless you ask for a test run.
- **`/qc-team`** — a three-agent adversarial QC of a draft: a Skeptic attacks it against
  the source data, a Responder defends it, and a Team Leader issues the verdict.
- **`/claim-audit`** — the pre-submission audit: it lists every claim in the finished
  manuscript, verifies each against the source data, code and figures, has two refuter agents
  attack every finding, and ends in a gate that checks the file you submit is the file audited.
  See the [guide](guides/claim-audit.md).
- **`/consistency-check`** — for a portfolio of two or more papers: analyst agents compare
  terminology, statistics and framing across the drafts and against the canonical sources you
  name in `research-config.yml`, and a script validates what they report.
- **`/submission-prep`** — checks a draft and its figures against the target journal's guidelines. Scripts measure word counts and figure size; an agent with `Edit` and `NotebookEdit` disallowed writes a compliance table and proposes edits you approve one at a time.
- **`/peer-review`** — evaluates a draft against its target journal's guidelines in four
  stages: guidelines ingestion, comparative analysis, three independent referee agents
  (methods, significance, presentation), and a handling editor who scores it and issues a
  decision.
- **`/rigor-check`** — a mid-session self-audit that catches drift, shortcuts, and
  unjustified assumptions during long working sessions.

A hook blocks the editor's or team leader's verdict when a required earlier-stage report
is missing from `papers/{id}/reviews/`.

## 5. Pluggable tools

Beyond Claude Code itself, nothing in the core needs a database, a reference manager, or any other account. You choose the
backends per project in `research-config.yml`, and `/setup wren` sets them up to match
your data:

- **Database** — `files` (default, zero setup) → `sqlite`/`duckdb` (local, structured) →
  `directus-local` (Docker, admin UI + API) → `managed` (any host).
- **References** — `bibtex` (default, universal) or `zotero` (live, via MCP).

Switching later is a config change plus `./setup.sh`. Detail in
[Databases](guides/databases.md) and [References & integrations](guides/references.md).

---

## Where to go next

- Run `/setup wren` if you haven't — it does everything above and sets up your first paper.
- Already set up? Run `/paper` to start or resume a paper, or `/research` to see the whole
  workspace.
- Prefer to read first? Continue to the [Getting Started](getting-started.md) walkthrough.
