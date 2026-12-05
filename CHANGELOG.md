# Changelog

All notable changes to Wren (`create-wren`) are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/); versions are integer-ish semver.

## [0.13.0] - 2026-12-05

Submission-grade audit: `/claim-audit`, `/consistency-check`, `/code-capsule` and
`/submission-prep`, a reworked `/ref-check`, and a freeze manifest written by `/gold-standard`.
The tests use synthetic inputs and fakes. None of the new skills or agents has been run with real
sub-agents or on a real paper yet, so make the first run an attended one on a single paper.

### Added
- `journal-submission-prep` and `reference-manager` agents, the new `/submission-prep` skill (Phase 12) and a reworked `/ref-check` (#28). Both agents run on `sonnet` with `Edit` and `NotebookEdit` disallowed; `Write` (for the report) and `Bash` remain, so leaving the draft and the library untouched otherwise rests on the agents' instructions. Each is told to write one report. `/ref-check` stays one command and keeps `--format`, `--gaps` and `--zotero`; it gains `--comments`, `--numbering` and `--score`, and the full check now runs all of them. It runs `scripts/references/ref_scan.py` (`comments`: every Word comment with its anchor text and paragraph, or inline markers in Markdown; `numbering`: cited numbers against the numbered list, with gaps, duplicates and first-mention order) and then dispatches the `reference-manager` agent, which writes a report with a readiness score from five fixed-weight criteria (the score is the agent's assessment and is withheld when a criterion is not assessed). `/submission-prep` reuses the `/peer-review` guidelines cache, runs `scripts/submission/submission_scan.py` (`counts`, `figures` with pixel size and dpi only where the file records them, `phrases`) and dispatches the `journal-submission-prep` agent, which writes a compliance table (`MET`, `NOT MET`, `NOT CHECKED`) and proposed edits you approve one at a time. The standing-context budget rises from 34,300 to 34,600 bytes for the two agent descriptions. Limits: numbering covers bracketed numeric citations only; word counts follow one stated rule and may differ from a journal's; the phrase count is not an AI-detector score. Not yet run with real sub-agents or on a real paper.
- Claim-audit tooling in `scripts/audit/` (#8): an append-only claim ledger with a model-free submission gate (`ledger.py`), manuscript freeze and extraction (`freeze_docx.py`), mechanical claim extraction (`extract_claims.py`), deterministic pre-verification (`verify_mechanical.py`), residual sharding (`preshard_claims.py`), a doc-gen literal scanner (`scan_docgen_literals.py`) and an absence probe (`absence_probe.sh`).
- `/claim-audit` (#8): the pre-submission audit skill, with its sub-agent prompt templates (`.claude/skills/claim-audit/PROMPTS.md`), `scripts/audit/collect_results.py` (a deterministic collector that decides coverage and verdicts from sub-agent result files: the enumeration check, candidate findings, the two-lens refuter panel and final verdicts), and a [claim audit guide](docs/guides/claim-audit.md). Sub-agents are ad-hoc Agent-tool dispatches with models pinned by tier name; the skill shows the dispatch plan and asks once before dispatching. Not yet run on a real manuscript.
- `/consistency-check` (#29): a cross-paper audit of terminology, statistics and framing for two or more papers. The skill dispatches one analyst sub-agent per dimension from prompt templates (`.claude/skills/consistency-check/PROMPTS.md`; statistics and framing on `opus`, terminology on `sonnet`) after one confirmation of the plan. `scripts/audit/consistency_check.py` has three stages: `plan` (papers, the draft chosen for each, canonical sources, dimensions, total size), `check` (validates every result file whole or not at all, with a severity enum) and `report` (a dated Markdown report that never overwrites, with an optional copy filtered to one paper). New config key `consistency.canonical_sources` in `research-config.yml`; defaults apply per dimension (each paper's non-empty `gold_standard/` for statistics when no entry covers it, `domain.key_terms` for terminology likewise), and sources are marked `configured` or `default`. Known limit: no chunking for portfolios too large for one pass. Not yet run with real sub-agents.
- `/code-capsule` (#27): packages a paper's frozen analysis into a reproducibility capsule under `outputs/code_capsule/<tag>/`, built from the freeze tag and copied byte for byte (`code`, `data`, `environment`, `expected`, `results`, `REPRODUCING.md`, `capsule.json`). `scripts/capsule/freeze_manifest.py` (`init`, `build`, `check`) records each frozen file, script, local module (Python `ast` import analysis), input and package with SHA-256; `scripts/capsule/code_capsule.py` (`audit`, `build`) re-hashes what it writes and lists gaps and portability findings; `scripts/capsule/capsule_verify.py` compares what a re-run writes with the frozen files. `/gold-standard` gains a step that writes `MANIFEST.json` and `MANIFEST.md` into the freeze before the tag. A freeze without a manifest is never edited: the manifest is built outside it. Limits: Python-only dependency analysis, no script rewriting, not tested on Code Ocean or with Git LFS or Windows; the capsule uses Code Ocean folder names but is not Code Ocean compatible.

### Changed
- `scripts/audit/freeze_docx.py` (#28): accepted text no longer includes text moved away in a tracked move (`w:moveFrom`, which Word stores with `w:t`); the destination (`w:moveTo`) is kept. This changes extracted text, table cells and captions for a manuscript with tracked moves; a freeze made before this change is not affected.
- Claim-audit tools (#8): JSON Lines are written with ASCII-only escapes (`ledger.py`, `extract_claims.py`, `verify_mechanical.py`; `preshard_claims.py` escapes only U+2028, U+2029 and U+0085) and read by splitting on `\n`, so those characters inside a manuscript value no longer break `claims.jsonl` or the ledger; ledgers written the old way still load. `ledger.py apply-findings` now moves a finding by its existing state with legal transitions (an open finding the panel upholds again goes to `REPORTED`; reported, decided and accepted-risk findings are left alone; a refuted, closed or cancelled one is raised again), prints each finding it left alone, and a re-raised finding keeps its earlier history and decision, shown as detected again in `status` and `LEDGER.md`. `ledger.py verify` and `apply-verifications` refuse claim ids the ledger does not hold, `apply-findings` and `apply-verifications` validate the whole file before applying anything, and an applied finding can now be accepted as a risk.

## [0.12.1] - 2026-11-23

Documentation fixes only: no change to skills, agents, hooks, rules or scripts. Published so the
npm package page and the template in new projects carry the corrections.

### Fixed
- Docs and README brought up to date with 0.9 to 0.12: skill count and lists on the Welcome page, `/qc-team` and `/figure` no longer described as planned, the review suites, session memory and library automation added to the README and home page, a library automation caveat (tested with fakes only) in that guide, the guides linked from the home page, `weekly_librarian` in the configuration reference, and the rules and hooks listed on the Concepts page.
- `CLAUDE_REFERENCE.template.md`, rendered into every new project, no longer describes `/qc-team` and `/figure` as planned.
- The README's two diagrams are now SVG images (generated by `assets/diagrams/build_diagrams.py`), because the npm package page does not render Mermaid and showed them as code.

## [0.12.0] - 2026-11-23

Library automation: a dependency-free Zotero client, `/pdf-fill`, and `/librarian-team`, a
weekly audit and discovery run whose proposals go to an approval queue you review. Unattended
runs are confined by a fail-closed PreToolUse hook. The test suite uses fakes, so none of this has
been run against a live library yet: start with a dry run on one paper.

### Added
- Zotero client and `/pdf-fill` (#26): a dependency-free client (`scripts/zotero/_lib/zotero-client.mjs`: user/group URLs, 412/403/429 handling, the documented file-upload flow, a `.env` parser) and `npm run pdf:fill -- <paper>`, which attaches missing PDFs from Unpaywall, OpenAlex and publisher meta tags, verifies each by re-reading, and lists leftovers (optionally behind `INSTITUTION_PROXY_PREFIX`) in `outputs/pdf-fill/`. Dry run by default.
- `npm run zotero:reparent -- <plan.json>`: plan-driven repair of parentless Zotero attachments (dry run by default, re-read verification, JSONL log, idempotent). The approval-queue fixes named in the issue are deferred to #7.
- Librarian scripts, part 1 of #7: `npm run zotero:queue` (`scripts/zotero/approval-queue.mjs`) reviews and applies a queue of proposed Zotero changes (status, approve, approve-all, reject, skip, reconcile). Reject/skip persist with `decided_at`, `fix_metadata` refuses placeholder values and drops fields invalid for the item type, approved `add_item` records with a DOI are typed from Crossref, every write carries the item version and is re-read before the action is marked `applied`, and the queue file is rewritten atomically. Schema in `scripts/zotero/README.md`; queues live in `outputs/librarian/`.
- `npm run zotero:duplicates` (`scripts/zotero/detect-duplicates.mjs`): read-only duplicate report grouped by exact DOI, then fuzzy title. `scripts/zotero/_lib/crossref-item.mjs` maps a Crossref work to a correctly typed Zotero item.
- Librarian agents and queue builder, part 2 of #7: `librarian-cataloguer` (`haiku`) and `librarian-scout` (`sonnet`) sub-agents, read-only on the library through a `tools:` allowlist, each writing a report and a `*.proposals.json` to `outputs/librarian/`. The scout derives its paper set at run time from `papers/*/STATUS.md` and `research-config.yml`. `npm run zotero:build-queue` (`scripts/zotero/build-queue.mjs`) validates and de-duplicates the proposals into an approval queue, with rejected items and reasons in `rejected_<date>.json`. Standing-context budget raised from 34,000 to the new measured total (two new agent descriptions).
- `/librarian-team` skill, part 3 of #7 (closes it): a weekly full run (cataloguer and scout in parallel, a duplicate scan, the queue builder, a dated report), `--review` (one action per message), `--approve-all` (one confirmation), and `--headless` for unattended runs. Skill count is now 21.
- `npm run zotero:duplicates -- --proposals <file>` writes one `merge_duplicate` proposal per same-type group, never across item types (keeper: most non-empty fields, then earliest `dateAdded`, then key). `npm run zotero:queue -- approve-all --pending <file>` also runs actions still `pending`.
- Unattended safety: the scheduled `weekly_librarian` job (`scheduler.jobs.weekly_librarian`, off by default) exports `WREN_UNATTENDED=1`, which turns on a new PreToolUse hook (`.claude/hooks/pre-tool-unattended-guard.sh`, registered for Bash, Write/Edit/MultiEdit/NotebookEdit and mcp__ tools) that denies everything except four exact commands, the librarian report and proposals files, and read-only Zotero tools. Project allow rules are additive to `--allowedTools`, so the tool list alone is not a boundary. Script-level guards back it up: the queue script refuses approve, approve-all, reject, skip and `reconcile --apply`; `pdf-fill` and `reparent` refuse `--apply`; `build-queue` refuses `--force`; and the duplicate scan and queue builder write only inside `outputs/librarian/`. New guide: `docs/guides/library-automation.md`.

## [0.11.0] - 2026-11-07

Front door plus session memory: `/research` opens with a deterministic status report
(`npm run status`), papers carry a `next:` line, the papers table is generated, and an
opt-in Stop hook captures each exchange for `/recall` with a sandboxed summariser.

### Added
- Opt-in session capture (#25): `tiers.session_capture: true` makes a Stop hook write 2-5 summary bullets per exchange (one detached `claude -p --model haiku` call) to `<memory>/context/sessions/YYYY-MM-DD.md`; `/recall` (`npm run recall -- <terms>`) searches them with dates and session headings; a small "Recent sessions" block joins session start. Off by default. See `docs/guides/session-memory.md`.
- Front door status (#24): `scripts/utils/wren_status.py` (`npm run status`, no model tokens) reports papers by tier with their `next:` line and each scheduled job's last run, verdict and overdue state; `npm run papers:table` regenerates the table in `papers/README.md` from frontmatter; a `next:` key in the STATUS.md template.

### Changed
- `/research` prints the status report verbatim and offers Papers, Library and Memory; `/paper` presents and keeps `next:` honest.

## [0.10.0] - 2026-11-03

Context diet plus rules refresh: three new always-on rules, the standing context trimmed
with a size guard, a document-to-Markdown cache so PDFs and Word files are read as cheap
text, and a tighter npm tarball.

### Added
- Three always-on behaviour rules: `always-run-the-check.md` (verify before asserting; read without asking, ask before writing shared state; re-read after a write), `wren-voice.md` (clean, precise, transparent writing voice that never overrides the author's own rules), and `gold-standard.md` (frozen means immutable, changes take integer version n+1, superseded freezes archived).
- `.claude/lib/doc_to_md.py` + `normalize-to-md.mjs` (`npm run doc:md -- <file>`): converts PDF, docx, xlsx and pptx to Markdown once, cached under `.cache/md/` keyed on path + mtime + size; wired into six skills that read documents (#23).

### Changed
- `.npmignore` now excludes `tests/`, `requirements-dev.txt`, `.github/`, `mkdocs.yml` and `.claude/worktrees/` from the npm tarball; `tests/test_npm_pack.py` guards it (#41).
- `outputs.md` archive convention: stale files and directories are renamed in place as `_archived_<YYYY-MM-DD>`; `ARCHIVED_<reason>/` is reserved for periodic sweeps; check for active readers first.
- `one-at-a-time.md`: the Word manuscript-edit prompt must state that the user approves the change before it is applied; "go ahead with all of them" is listed as not a batch request.
- `reviewer-response-prose.md`: run the `ai-detection-evaluator` agent over the response before resubmission.
- Context diet: standing context cut about 16% (40,413 to 33,904 bytes); obligations unchanged, rationale and examples moved to `docs/rules-history.md`; `npm run context:size` measures it and a test holds the budget.

## [0.9.0] - 2026-11-02

The review suite plus harness-enforced rigor: `/peer-review` becomes a multi-agent suite,
and five hooks make rigor rule 5 something the harness checks instead of something it asks for.
Tests now run in CI (`npm run test`).

Rebuilds `/peer-review` as a multi-agent suite, completing the roadmap's "QC / figure /
peer-review agent suites" trio (`/qc-team` and `/figure` shipped the pattern in 0.7).

### Added
- `post-agent-review-gate` PostToolUse hook (`Agent|Task`): blocks a `peer-review-editor` or `qc-team-leader` verdict when a required prior-stage file in `papers/{id}/reviews/` is missing, and warns on a skipped comparative analysis. Fails open when the paper or version cannot be pinned.
- `session-start-learnings` hook re-pins a "Pinned Anchors" block (active paper, latest `{id}-gold-v{n}` tag, recorded `AUTHOR DECISION` lines) on SessionStart with source `compact`.
- `pre-task-model-advisory` PreToolUse hook (`Agent|Task`): non-blocking reminder to pin a model when `Explore` or `general-purpose` is launched without one (token-budget rule 6).
- Read-only reviewer agents (`disallowedTools: Edit, NotebookEdit`) and `npm run audit:models` model-policy drift check.
- **Four peer-review sub-agents** (`.claude/agents/`), mirroring the `/qc-team` structure —
  isolated so no referee is primed by another's reasoning:
  - `peer-reviewer-methods` (`opus`) — methods, data, statistics, reproducibility; scores
    Methodology.
  - `peer-reviewer-significance` (`opus`) — originality, contribution, literature, journal fit;
    scores Originality, Significance, Journal Fit.
  - `peer-reviewer-presentation` (`sonnet`) — writing, structure, figures, format limits; scores
    Presentation. On the produce tier because presentation critique is lighter than the methods
    and significance passes (see the token-budget rule).
  - `peer-review-editor` (`opus`) — reconciles the three reports, spot-checks the highest-stakes
    disputes against the source data, computes the weighted overall, and issues the decision plus
    a deduplicated, prioritized action list.
Wren still ships 18 skills; the sub-agent tier grows from 5 to 9 agents.

### Changed
- `user-prompt-paper-context` hook reads stdin with a bounded `select`, so an open pipe without EOF no longer stalls the prompt.
- `critique` tier pinned to `opus`; `MODEL_IDS` refreshed to the Claude 5.5 line.
- **`/peer-review` is now an orchestrated agent suite, not a single forked context.** The skill
  drops `context: fork` and runs on the main loop, so its guidelines and comparative-analysis
  checkpoints are real pauses instead of self-checks. It runs the two web-research stages
  (journal guidelines, comparable papers), fans out to three independent referee sub-agents, then
  hands a handling editor the finished reports. Existing output filenames (`peer_review_v{N}.md`,
  `recommendations_v{N}.md`) are unchanged; two new per-referee reports are added alongside them.

## [0.8.0] - 2026-08-02

Adds headless scheduling + email and the weekly literature digest (roadmap milestone 0.8).
`/librarian-team` (the heavier library-automation skill) is deferred to its own release, 0.8.1.

### Added
- **Scheduled-jobs + email tier** — `scripts/setup/install_scheduled.py` renders per-job runner
  scripts and a launchd agent (macOS) or cron line (Linux) from `research-config.yml`, and
  prints the exact activation command rather than registering the job itself. `./setup.sh
  --with-schedule` now runs it. Cross-platform, opt-in, nothing scheduled until you enable and
  activate a job. Docs: [Scheduled jobs](https://rchoularton.github.io/wren/guides/scheduled-jobs/).
- **`/lit-digest`** `[--since N] [--paper <id>]` — a fast cross-paper sweep for new
  publications: one web search per paper, aggregated into a markdown + JSON digest under
  `outputs/lit_digests/`, with an optional Gmail draft (never sent). Headless-safe, so the
  `weekly_digest` scheduled job runs it unattended.

### Changed
- Gmail is wired as a Claude-account-connected integration; the digest job includes
  `mcp__claude_ai_Gmail__create_draft` in its `--allowedTools` only when
  `integrations.gmail.enabled`. Wren ships 18 skills.

## [0.7.0] - 2026-08-02

Introduces the sub-agent tier, the two flagship agent-team review skills, and cost-aware
model routing (roadmap milestone 0.7).

### Added
- **Sub-agent tier** (`.claude/agents/`) — focused personas Claude Code runs in isolated
  contexts via the Agent tool, with a README documenting the convention. Set `model:` per
  agent to pick a tier.
- **`/qc-team`** `[paper-id] [--skeptic-only]` — three-agent adversarial QC: a Skeptic
  attacks the draft against its source data, a Responder defends, a Team Leader adjudicates
  into a Must-Fix / Should-Fix verdict. Agents `qc-skeptic`, `qc-responder`, `qc-team-leader`
  (all `opus`), run in isolation so the review stays honest.
- **`/figure`** `[paper-id] [--figure N] [--all] [--score-only]` — a Designer → Critic loop
  that iterates a figure to publication quality. `figure-designer` (`sonnet`) edits and
  regenerates; `scientific-graphics-reviewer` (`opus`) scores on an 8-dimension rubric with
  hard gates and a ≥95% pass threshold.
- **Token management** — `.claude/lib/model-policy.mjs` (critique/produce/triage →
  opus/sonnet/haiku), an always-on `.claude/rules/token-budget.md` rule, and
  `scripts/utils/token_report.py` (`npm run tokens`) reporting usage by model/agent from
  local session logs. No API, nothing leaves your machine.

### Changed
- The "Model Selection" note in `CLAUDE_REFERENCE` now points at the real model-policy +
  token-budget rule. Wren ships 17 skills; the sub-agent tier retires the "planned" caveat on
  `/qc-team` and `/figure`.

## [0.6.0] - 2026-08-02

Three new skills, genericized from the private research system — quick rigor and reference
wins (roadmap milestone 0.6).

### Added
- **`/methods-audit`** `[paper-id] [--fix]` — audits a paper's analysis scripts for
  exploration artifacts, stale intermediates, reproducibility gaps (missing seeds, absolute
  paths), inconsistent parameters, and statistical gaps, cross-checked against `METHODS_LOG.md`.
  A QC pass to run before the gold-standard freeze.
- **`/ref-check`** `[paper-id] [--format] [--gaps] [--zotero]` — validates a draft's citations
  against your reference library (Zotero MCP or the `.bib` file), finds uncited claims,
  verifies sources support their claims, and checks formatting against the target journal.
- **`/zotero-audit`** `[--collection <name>] [--since <date>] [--fix]` — scans a Zotero library
  for items missing metadata, tags, PDFs, or collections; classifies severity; and can
  auto-complete metadata from Crossref (per-item approval). Needs `references.provider: zotero`.

## [0.5.0] - 2026-08-02

Brings the Wren logo to every surface it can reach.

### Added
- **Colored wren at scaffold time.** `npm create wren` now prints the pixel-wren in its
  banner — rendered in the logo's real colors via half-block characters, with a
  monochrome fallback under `NO_COLOR` and nothing when output is piped/CI. Generated
  into `bin/wren-art.mjs` from the same 16×16 grid as the logo, so it never drifts.
- **Docs site branding** — header logo and browser-tab favicon (mkdocs-material
  `theme.logo`/`theme.favicon`), plus a logo hero on the docs home page.
- **Logo on the README / npm page.**
- **GitHub social-preview card** (`assets/logo/wren-social.png`, 1280×640) generated from
  the logo grid; upload once in repo Settings.

### Changed
- `assets/logo/generate_logo.py` is now the single source for the SVG, the PNG rasters,
  the terminal art, and the social card — all from one `GRID`/`PALETTE`.
- Fresh-project nudge emoji `👋` → `🐦`.

## [0.4.0] - 2026-08-02

Adds a guided first-run experience so a new project starts with orientation and
momentum instead of an empty paper portfolio.

### Added
- **Guided onboarding — `/setup wren`.** A conversational first-run flow: a short
  tour of the system (four-layer memory, the 14-phase pipeline and gold-standard
  gate, the skill map, and the audit/QC/peer-review functions), an interview about
  the researcher's interests, data requirements, and paper ideas, tool + plugin
  setup (database backend, reference manager, integrations) matched to those needs,
  and their first paper — or a planned paper series. Honors the one-at-a-time,
  no-unapproved-tasks, and rigor rules; flags `/qc-team` and `/figure` as
  planned-not-shipped.
- **`docs/welcome.md`** — a single-source quick guide the tour narrates from, added
  to the docs nav.
- **One-time fresh-project nudge** (`session-start-welcome.py` SessionStart hook):
  points a new project at `/setup wren`, then self-disables via a `.wren/onboarded`
  marker once onboarding completes. Silent outside a Wren project.

### Changed
- **`/setup` now has two modes.** `/setup wren` runs the guided onboarding above;
  bare `/setup` keeps the plain reconfigure-the-renderer behavior.
- **Post-scaffold handoff leads with `/setup wren`.** The `npm create wren` CLI
  message and the `verify_install` success line now point at the guided tour (with
  `/paper` as the jump-straight-in alternative); QUICKSTART, Getting Started, and the
  README first step updated to match.

## [0.3.0] - 2026-08-02

### Changed
- Renamed the project to **Wren**. The npm package is now `create-wren`; install with `npm create wren@latest my-research`. The previous package name `create-research-assistant` is superseded. Documentation moved to https://rchoularton.github.io/wren/.

## [0.2.0] — 2026-08-01

Fixes a scaffold-time install failure reported on a real machine, hardens the
setup pipeline, and ships four writing skills.

### Fixed
- **Install no longer fails at verify.** `scrub_check` (a maintainer publish gate)
  was running as a hard check during a user's install; with no git repo in the
  fresh project it scanned the gitignored `research-config.yml` and flagged the
  user's own home path. Removed it from `verify_install`; the scaffolder now runs
  `git init`; and `scrub_check`'s no-git fallback excludes rendered/user files.
- **PyYAML bootstrap** in `setup.sh` no longer aborts on PEP-668
  "externally-managed" Python — it tries `--user` / `--break-system-packages` and
  prints clear guidance instead of hard-failing.
- **Config writing is YAML-safe.** Interactive answers containing quotes,
  backslashes, or newlines no longer produce invalid `research-config.yml`.
- **`paper:build` / `paper:extract`** now print a clear "run `npm run paper:setup`"
  message when `python-docx` / `markdown` aren't installed, instead of a traceback;
  QUICKSTART documents the one-time `paper:setup` step.
- **Memory slug** now matches Claude Code's real project-dir encoding (all
  non-alphanumerics → `-`), so cross-session memory loads for project paths that
  contain spaces or other punctuation. Single shared sanitizer across the scripts.

### Added
- Four writing skills, genericised from the source system:
  `/cover-letter`, `/revision-response`, `/peer-review`, `/literature-scan`.
  These make the drafting → submission phases of the pipeline real.

### Changed
- Docs are honest about what ships: `/qc-team` and `/figure` are labelled
  **planned** (not live pipeline steps); removed the dead `qc_suite` /
  `figure_suite` / `librarian` config flags that nothing consumed.
- Made the external-sync wording in `paper:status` provider-neutral (the sync
  folder is optional; it previously named one cloud provider).

## [0.1.0] — 2026-08-01

Initial public release. A generic, agentic research assistant for Claude Code,
extracted and genericised from a disaster-risk-finance research system with all
domain content, identity, hosting choices, and secrets stripped.

### Added
- **`npm create research-assistant` scaffolder** — copies the kit into a new project
  directory, prompts for the handful of fields that make it yours, writes
  `research-config.yml`, then renders templates + installs hooks via the Python renderer.
- **Config-driven templating** — `research-config.yml` drives `CLAUDE.md` /
  `CLAUDE_REFERENCE.md` / `.mcp.json` rendering; conditional MCP blocks per the
  chosen data and reference backends.
- **Paper workflow** — Markdown⇄Word build/extract engine, per-paper `STATUS.md`,
  and the `paper:*` npm scripts.
- **Corpus-memory tier** (`tiers.research_memory`) — a two-layer episodic + semantic
  memory over your literature and projects, with:
  - `memory:bootstrap` — idempotent scaffolder/repair for the memory tree.
  - `memory:audit` — offline health/completeness check (JSON log + severity findings).
- **Behavior rules, hooks, and skills** — the rigor/tooling/one-at-a-time rule set,
  session hooks, and the core skills (paper, draft, gold-standard, research-memory,
  research, retro).
- **Pluggable backends** — database (files / SQLite / DuckDB / local Directus / managed)
  and reference manager (BibTeX / Zotero / Mendeley) selected at setup.
- **Safety** — a secret-scrub gate (`setup:scrub-check`) and protected-write-path guards.

### Requirements
- Node.js ≥ 18 (scaffolder is zero-dependency).
- Python ≥ 3.9 on PATH (template renderer; auto-installs PyYAML on first run).

### Not yet shipped (see `ROADMAP.md`)
- Automated corpus-memory ingestion (the Zotero-coupled nightly engine).
- Scheduled headless jobs, the QC/figure/peer-review agent suites, and a local database tier.
