# Skills

Type these as slash commands in Claude Code once your project is open. All 25 ship in the box, grouped by what they do.

## Orient & manage

| Skill | What it does |
|---|---|
| `/research` | Prints `npm run status` (papers by tier with their `next:` step, scheduled-job verdicts) verbatim, then offers Papers, Library and Memory. |
| `/paper` `[paper-id]` | Paper portfolio management — resume a paper at its `next:` step, keep `next:` and `status` honest, start a new paper. |
| `/setup` | Configure or reconfigure the research assistant — explains and runs the setup renderer in plain language. |

## Write & submit

| Skill | What it does |
|---|---|
| `/draft` `[paper-id] [section]` | Turn frozen analysis outputs into paper sections — journal mode or working-paper mode. |
| `/cover-letter` `[paper-id]` | Draft a journal-specific cover letter from a paper's frozen findings. |
| `/revision-response` `[paper-id]` | Structure a point-by-point response to peer reviewer comments for a journal revision. |
| `/ref-check` `[paper-id] [--format] [--gaps] [--zotero] [--comments] [--numbering] [--score]` | Validate a draft's citations against your library, find uncited claims, answer comments that ask for a reference, check numeric citation numbering and journal formatting, and score readiness. Two scripts count and a `reference-manager` agent (`Edit` and `NotebookEdit` disallowed; `Write` and `Bash` remain) judges and writes the report; the score is the agent's assessment, not a measurement. Bracketed numeric citations only: superscript and author-year styles are not analysed. Not yet run with the real agent or on a real paper. |
| `/submission-prep` `<paper-id> [--refresh-guidelines]` | Phase 12 check of a draft and its figures against the target journal's guidelines (reuses the `/peer-review` guidelines cache). Scripts measure word counts, figure pixels and dpi (only where the file records it) and count formulaic phrases; the `journal-submission-prep` agent (`Edit` and `NotebookEdit` disallowed; `Write` and `Bash` remain) writes a compliance table with `MET`, `NOT MET` and `NOT CHECKED`, and proposes edits you approve one at a time. Counts may differ from the journal's own; the phrase count is not an AI-detector score. Not yet run with the real agent or on a real paper. |
| `/peer-review` `[paper-id] [--journal "Journal Name"] [--skip-examples] [--section "name"]` | Simulated journal review — three independent referee agents (methods, significance, presentation) + a handling editor evaluate a paper against its target journal and issue a decision with a prioritized action list. |
| `/figure` `[paper-id] [--figure N] [--all] [--score-only]` | Designer → Critic loop that iterates a figure to publication quality (8-dimension scoring, journal compliance). |

## Discover

| Skill | What it does |
|---|---|
| `/literature-scan` `[topic-or-paper-id]` | Search recent publications on a topic — flag scooping risks, find citation gaps. |
| `/zotero-audit` `[--collection <name>] [--since <date>] [--fix]` | Scan your Zotero library for items missing metadata, tags, PDFs, or collections; auto-complete from Crossref. Needs the `zotero` provider. |
| `/pdf-fill` `<paper-id> [--keys K1,K2] [--only unpaywall\|openalex\|sniff]` | Attach missing PDFs to a paper's Zotero collection from Unpaywall, OpenAlex and publisher meta tags; dry run first, then `--apply`; leftovers go to a manual list. Needs the `zotero` provider. |
| `/librarian-team` `[--review] [--approve-all] [--headless] [--paper <id>] [--since <date>]` | Weekly Zotero audit and discovery: a cataloguer and a scout propose fixes and new papers, a duplicate scan adds merges, and everything goes to an approval queue you review. `--headless` runs unattended and proposes only. Needs the `zotero` provider. See [Library automation](guides/library-automation.md). |
| `/lit-digest` `[--since N] [--paper <id>]` | Fast cross-paper sweep for new publications → one digest + an optional Gmail draft. Runs headless on a schedule. See [Scheduled jobs](guides/scheduled-jobs.md). |

## Rigor & memory

| Skill | What it does |
|---|---|
| `/gold-standard` `[paper-id]` | Freeze an analysis as canonical — verify outputs, write a manifest of the scripts, inputs and environment, git-tag, and archive as the paper's gold standard (Phase 7 gate). See [Concepts](concepts.md#the-14-phase-paper-pipeline). |
| `/rigor-check` | Mid-task self-audit against the research rigor rules — catches context drift, shortcuts, and unjustified assumptions during long sessions. |
| `/methods-audit` `[paper-id] [--fix]` | Audit a paper's analysis scripts for exploration artifacts, stale values, and reproducibility gaps before you freeze. |
| `/qc-team` `[paper-id] [--skeptic-only]` | Three-agent adversarial QC (Skeptic → Responder → Team Leader) — verifies stats against source data, produces a Must-Fix / Should-Fix verdict. |
| `/claim-audit` `<paper-id> [--gate] [--no-reexec]` | Pre-submission audit of a finished manuscript (Phase 11, beside `/qc-team`): enumerates every claim, verifies each against source data, code and figures, has two refuters attack every finding, and ends in a binary submission gate. See [Claim audit](guides/claim-audit.md). |
| `/consistency-check` `[paper-id] [--terms] [--stats] [--all]` | Cross-paper audit (Phase 11) for two or more papers: analyst agents compare terminology, statistics and framing across the drafts and against canonical sources from `consistency.canonical_sources` in `research-config.yml`, a script validates their findings, and you walk them one at a time. Edits nothing. See [Configuration](configuration.md#consistency). |
| `/code-capsule` `<paper-id> [--audit] [--test]` | Package a paper's frozen analysis (Phase 14) into a reproducibility capsule built from the freeze tag: scripts, local modules, included inputs, a requirements list, the frozen files as expected outputs, and `code/run` plus `code/verify.py` to compare what a re-run writes with them. It audits first, copies byte for byte and rewrites nothing, and lists gaps and portability findings. The folders are named as in a Code Ocean capsule, but it is not Code Ocean compatible and was not tested there. Dependency analysis covers Python only. See [Concepts](concepts.md#the-freeze-manifest). |
| `/research-memory` `[status\|recall <topic>\|log <artifact> "<note>"\|inspect <artifact>]` | Query and update the corpus memory — recall findings, log notes, check status across your literature and projects. See [Corpus memory](guides/corpus-memory.md). |
| `/recall` `<topic>` | Search the opt-in session logs and answer with dates and session headings. Needs `tiers.session_capture: true`. See [Session memory](guides/session-memory.md). |
| `/retro` `[quick\|full]` | Quick session retrospective — capture process improvements, research insights, and system feedback into cross-session memory. |

All shipped skills are available today. Future work is on the [roadmap](roadmap.md).
