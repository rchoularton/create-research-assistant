# Roadmap

Where Wren is headed. Each release below is a GitHub **milestone** — follow the links to
see its issues and live progress. Versions follow [semantic versioning](maintaining.md#versioning-in-one-paragraph):
while Wren is pre-1.0, every release that adds a tool is a MINOR bump.

## Shipped

- **0.13.0** — submission-grade audit: `/claim-audit` (every claim enumerated and verified, a refuter panel, a submission gate), `/consistency-check` across papers, `/code-capsule` with a freeze manifest written by `/gold-standard`, `/submission-prep`, and `/ref-check` run by a reference-manager agent.
- **0.12.0** — library automation: a dependency-free Zotero client, `/pdf-fill`, and `/librarian-team` (cataloguer and scout agents, duplicate scan, approval queue, weekly scheduled run confined by a fail-closed hook).
- **0.11.0** — `/research` front door with a deterministic status report (`npm run status`), `next:` line and generated papers table; opt-in session capture + `/recall` with a sandboxed summariser.
- **0.10.0** — context diet with a size guard; always-run-the-check, Wren voice, and gold-standard versioning rules; document-to-Markdown cache (`npm run doc:md`); tighter npm tarball.
- **0.9.0** — `/peer-review` agent suite; read-only reviewers, critique-tier pin, model-ID drift check; review-stage gate, post-compaction re-pin, and model-advisory hooks; pytest harness in CI.
- **0.8.0** — `/lit-digest` + the scheduled-jobs/email tier (launchd/cron).
- **0.7.0** — `/qc-team`, `/figure` (the sub-agent tier); model-routing tiers + a token-usage report.
- **0.6.0** — `/methods-audit`, `/ref-check`, `/zotero-audit`.
- **0.5.0** — the wren logo across the docs, README, and the terminal.
- **0.4.0** — guided onboarding (`/setup wren`): a tour, an interview, tool setup, first paper.
- **0.3.0** — renamed to **Wren**; published to npm as `create-wren`.

## Planned

Wren is extracted from a private research system that keeps evolving. Each release below
ports the generic part of what that system learned, in the order that pays off soonest:
first what is already built, then what makes the harness *enforce* rigor instead of asking
for it, then the bigger skills.

| Release | Theme | What ships |
|---|---|---|
| **1.0** | Stable release | a light test suite, polish, docs, announcement |
| **1.1** | Parallel sessions (opt-in) | one branch per unit of work and one worktree per session: a branch-discipline rule, `/branch`, `/sessions`, `/wrap-up`, guard hooks, tests; robot worktrees with a scheduled auto-merge for background jobs. Desktop-app aware, off by default |
| **1.2** | Second brain | opt-in Obsidian/wikilink lens on your memory — a map-of-content + graph and an optional vault; your files and the terminal stay primary |
| **1.3** | Collaboration | multi-author paper work — share via a git repo or a OneDrive/Google Drive folder, a shared author roster, shared references, draft/freeze conventions; `/filing` and an append-only guard for the shared folder |

Track live progress on the [milestones](https://github.com/rchoularton/wren/milestones) and
the [project board](https://github.com/rchoularton/wren/projects). Want something sooner, or
have an idea? [Open an issue](https://github.com/rchoularton/wren/issues/new/choose) or 👍 an
existing one — see [Contributing](contributing.md).

---

*Maintainer note: this page is Wren's own roadmap. The `ROADMAP.md` in a scaffolded project
is **your** research-project roadmap, a separate thing.*
