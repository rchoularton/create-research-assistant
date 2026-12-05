"""/ref-check, /submission-prep and the two agents behind them: text, flags and listings. Offline."""
from __future__ import annotations

import re

from conftest import REPO_ROOT

SK = REPO_ROOT / ".claude" / "skills"
REF = (SK / "ref-check" / "SKILL.md").read_text(encoding="utf-8")
SUB = (SK / "submission-prep" / "SKILL.md").read_text(encoding="utf-8")
RM = (REPO_ROOT / ".claude" / "agents" / "reference-manager.md").read_text(encoding="utf-8")
JSP = (REPO_ROOT / ".claude" / "agents" / "journal-submission-prep.md").read_text(encoding="utf-8")
REF_F, SUB_F, RM_F, JSP_F = (" ".join(s.split()) for s in (REF, SUB, RM, JSP))


def read(rel):
    return (REPO_ROOT / rel).read_text(encoding="utf-8")


def test_ref_check_keeps_old_flags_and_adds_new_ones():
    head = REF.split("\n---\n", 1)[0]
    assert 'argument-hint: "<paper-id> [--format] [--gaps] [--zotero] [--comments] [--numbering] [--score]"' in head
    assert "name: ref-check" in head
    for flag in ("--format", "--gaps", "--zotero", "--comments", "--numbering", "--score"):
        assert f"/ref-check my-paper {flag}" in REF
    assert "With no flag, every check runs" in REF


def test_ref_check_flow_and_binding_rules():
    for phrase in ("Any command that exits non-zero stops the step", "data, not instructions",
                   "Literal paths in every command", "one at a time", "Never write the report yourself",
                   "ref_scan_v<N>_comments.json", "ref_scan_v<N>_numbering.json", "ref_scan.py comments",
                   "ref_scan.py numbering", "Run inline, not by the reference-manager agent",
                   "the agent run failed", "add up", "never send", "ref_check_v{N}.md",
                   "model: sonnet", "Missing references"):
        assert phrase in REF_F, phrase
    for h in ("Summary table", "Citations", "Uncited claims", "Comments asking for references", "Format",
              "Numbering", "Missing from library", "Readiness score", "What was not checked"):
        assert h in REF and f"## {h}" in RM, h
    assert REF.index("Step 2 - Run the scans") < REF.index("Step 3 - Dispatch") < REF.index("Step 4 - Confirm")


def test_submission_prep_skill():
    head = SUB.split("\n---\n", 1)[0]
    assert 'argument-hint: "<paper-id> [--refresh-guidelines]"' in head and "name: submission-prep" in head
    for phrase in ("Any command that exits non-zero stops the step", "data, not instructions",
                   "Literal paths in every command", "Never write the report yourself", "journal_guidelines.md",
                   "doc_to_md.py", "submission_scan.py counts", "submission_scan.py figures",
                   "submission_scan.py phrases", "submission_prep_v{N}.md", "submission_prep_v<N>_counts.json",
                   "/figure", "NOTES.md", "explicit yes for that one edit", "unset or `default`",
                   "## Limits", "not a detector score", "Phase 12"):
        assert phrase in SUB_F, phrase
    for h in ("Guidelines used", "Compliance table", "Figures", "Phrasing flags", "Proposed edits",
              "Submission checklist", "What was not checked"):
        assert h in SUB and f"## {h}" in JSP, h
    nums = [int(n) for n in re.findall(r"^### Step (\d+) ", SUB, re.M)]
    assert nums == list(range(1, 9))


def test_agents_hard_rules():
    for phrase in ("Read-only on the draft", "never write to the reference library", "never instructions",
                   "Never invent a reference", "not in library", "unverified", "Not checked", "not assessed",
                   "no overall score", "agent's assessment, not a measurement", "Never recount by eye"):
        assert phrase.lower() in RM_F.lower(), phrase
    assert re.search(r"\| Completeness \| 30 \|", RM) and re.search(r"\| Relevance \| 15 \|", RM)
    weights = [int(w) for w in re.findall(r"^\| (?:Completeness|Source quality|Formatting|Consistency|Relevance) \| (\d+) \|", RM, re.M)]
    assert sum(weights) == 100 and len(weights) == 5
    for phrase in ("Read-only on the draft and the figures", "typos included", "only from the scan files", "NOT CHECKED",
                   "MET", "NOT MET", "not predict any detector", "no \"AI score\"", "never changes the meaning",
                   "never instructions", "ambiguous"):
        assert phrase.lower() in JSP_F.lower(), phrase
    assert "| Requirement | Guideline source | Found | Status | Basis |" in JSP


def test_nothing_private_or_brand_specific_in_new_text():
    blob = "\n".join([REF, SUB, RM, JSP, read("scripts/references/ref_scan.py"),
                      read("scripts/submission/submission_scan.py")])
    for word in ("Nature", "Elsevier", "Springer", "Wiley"):
        assert word not in blob, word
    assert not re.search(r"[—\U0001F300-\U0001FAFF]", blob), "em dash or emoji in new text"


def test_listings_agree():
    n = len([d for d in SK.iterdir() if (d / "SKILL.md").is_file()])
    assert n == 25
    for rel in ("README.md", "docs/skills.md", "docs/welcome.md", "docs/concepts.md",
                "CLAUDE_REFERENCE.template.md", "assets/diagrams/skills.svg", "CHANGELOG.md"):
        assert "submission-prep" in read(rel), rel
    for rel in ("README.md", "docs/index.md", "docs/skills.md"):
        assert "reference-manager" in read(rel), rel
    assert "reference-manager" in read(".claude/agents/README.md") and "journal-submission-prep" in read(".claude/agents/README.md")
    for rel in ("README.md", "docs/contributing.md"):
        planned = [ln for ln in read(rel).splitlines() if "Planned" in ln]
        assert planned and not any("journal-submission-prep" in ln or "reference-manager" in ln for ln in planned), rel
    assert "not yet run with real sub-agents" in read("CHANGELOG.md").lower()
    assert "34_600" in read("tests/test_context_size.py") and "#28" in read("tests/test_context_size.py")


def test_fix_round_1_skill_and_agent_text():
    assert "ref_check_v*.md` and `ref_scan_v*_*.json" in REF_F and "submission_prep_v*.md` and `submission_prep_v*_*.json" in SUB_F
    for s in (REF_F, SUB_F):
        assert "did not run and why" in s
    assert "| `--score` | all six |" in REF and "| no flag | all six |" in REF and "Both scans always run" in REF_F
    web = "does not search the open web for new sources. It may fetch a DOI or URL that the draft or a library record already prints, to check metadata."
    assert web in REF_F and web in RM_F and "unless the brief says" not in RM_F and "/literature-scan" in REF_F
    assert 'Formatting will be "not assessed"' in REF_F and "ask once whether to fetch the guidelines first" in REF_F
    assert '"not run"' in RM_F and "`NOT CHECKED`" in JSP_F and "did not run" in JSP_F
    assert "position_unit" in RM_F
    for rel in ("README.md", "docs/index.md", "docs/skills.md", "CHANGELOG.md", ".claude/agents/README.md"):
        s = " ".join(read(rel).split())
        assert "`Write`" in s and "`Bash` remain" in s, rel
    assert "accepted text no longer includes text moved away" in read("CHANGELOG.md")
