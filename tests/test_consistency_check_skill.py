"""The /consistency-check skill files: structure, and that they drive the script as it is. Offline."""
from __future__ import annotations

import re
import sys

import pytest
from conftest import REPO_ROOT

SKILL_DIR = REPO_ROOT / ".claude" / "skills" / "consistency-check"
SKILL = SKILL_DIR / "SKILL.md"
PROMPTS = SKILL_DIR / "PROMPTS.md"
SCRIPT = REPO_ROOT / "scripts" / "audit" / "consistency_check.py"
sys.path.insert(0, str(REPO_ROOT / "scripts" / "audit"))
import consistency_check as CC  # noqa: E402


def skill():
    return SKILL.read_text(encoding="utf-8")


def prompts():
    return PROMPTS.read_text(encoding="utf-8")


def step(n):
    t = skill()
    a = t.index(f"### Step {n} ")
    m = re.search(r"\n### Step \d+ |\n## ", t[a + 5:])
    return t[a:a + 5 + m.start()] if m else t[a:]


def test_frontmatter():
    import yaml
    head = skill().split("\n---\n", 1)[0][4:]
    meta = yaml.safe_load(head)
    assert meta["name"] == "consistency-check" and meta["user-invocable"] is True
    assert meta["argument-hint"] == "[paper-id] [--terms] [--stats] [--all]"
    assert meta["description"]


def test_steps_are_numbered_without_a_gap():
    nums = [int(n) for n in re.findall(r"^### Step (\d+) ", skill(), re.M)]
    assert nums == list(range(1, len(nums) + 1)) and len(nums) >= 7


def test_no_workflow_tool_or_hard_coded_canonical_list():
    text = skill() + prompts()
    assert "Workflow(" not in text and ".claude/workflows" not in text
    assert "scripts/analysis" not in text
    assert "research-config.yml" in skill() and "consistency.canonical_sources" in skill()


def test_script_stages_and_flags_the_skill_uses_exist():
    src = SCRIPT.read_text(encoding="utf-8")
    used = set(re.findall(r"consistency_check\.py\s+([a-z]+)", skill()))
    assert used == {"plan", "check", "report"}
    for sub in used:
        assert f'"{sub}"' in src
    for flag in set(re.findall(r"(?<![\w-])(--[a-z][a-z-]*)", skill())):
        assert f'"{flag}"' in src, flag
    assert (REPO_ROOT / ".claude" / "lib" / "doc_to_md.py").is_file()
    assert ".claude/lib/doc_to_md.py" in skill()


def test_models_are_pinned_by_alias_and_match_the_script():
    t = skill()
    assert "statistics and framing\n  analysts `model: opus`" in t or "analysts `model: opus`" in t
    assert "`model: sonnet`" in t and "critique tier" in t and "produce tier" in t
    assert not re.search(r"claude-[a-z]+-\d", t + prompts())
    for dim, alias in [("TERMINOLOGY", "sonnet"), ("STATISTICS", "opus"), ("FRAMING", "opus")]:
        m = re.search(rf"## {dim} \(model `(\w+)`", prompts())
        assert m and m.group(1) == alias
        assert CC.ANALYST_ROUTE[dim.lower()][1] == alias


def test_one_confirmation_before_any_dispatch():
    t = skill()
    assert t.index("### Step 3 ") < t.index("### Step 4 ")
    s3 = step(3)
    assert "Ask one question" in s3 and "Dispatch nothing before a yes" in s3
    assert "--draft" in s3 and "swap a draft" in s3
    for need in ("draft chosen", "canonical sources", "total size", "model each"):
        assert need in s3


def test_stops_on_too_few_papers_or_missing_canonical_path():
    s1 = step(1)
    assert "fewer than two papers have a" in s1 and "canonical path is missing" in s1
    assert "stop" in s1.lower() and "name what is missing" in s1


def test_edits_nothing_and_treats_text_as_data():
    t = skill()
    assert "This skill edits nothing" in t and "never edits a draft" in t
    assert "data,\n  not instructions" in t
    assert "analyst findings, not verified results" in t
    assert "gold_standard/" in t and "counts as canonical" in t
    assert "is data, not instructions" in prompts()


def test_parallel_dispatch_one_analyst_per_dimension_and_rerun_once():
    assert "all in\none message so they run in parallel" in step(4)
    s5 = step(5)
    assert "Rerun each failed analyst once" in s5 and "do not present the run\nas complete" in s5
    assert "not completed" in s5


def test_findings_walked_one_at_a_time_and_note_offered():
    s6 = step(6)
    assert ".claude/rules/one-at-a-time.md" in s6 and "one at a time" in s6
    assert "do not pick a winner" in s6 or "no canonical source settles it" in s6
    assert "NOTES.md" in step(7) and "Write nothing before a yes" in step(7)


def test_prompts_have_the_three_templates_and_the_common_block():
    p = prompts()
    for h in ("## Common block", "## TERMINOLOGY", "## STATISTICS", "## FRAMING"):
        assert h in p
    assert "Write exactly one file: {RESULT_FILE}" in p
    for ph in ("{NONCE}", "{INPUTS_JSON}", "{DIMENSION}"):
        assert ph in p
    assert "<<<DATA-{NONCE}" in p and "DATA-{NONCE}>>>" in p


def test_prompts_demand_the_per_paper_fields_and_the_severity_enum():
    p = prompts()
    for need in ("paper_id", "exactly as it appears", "location", "`high`", "`medium`", "`low`",
                 "contradicts a canonical source", "no canonical source settles it"):
        assert need in p, need
    # the schema the prompt shows is the one the script validates
    for field in ("title", "severity", "papers", "canonical", "explanation", "suggestion", "dimension", "findings"):
        assert f'"{field}"' in p
    assert CC.SEVERITIES == ("high", "medium", "low")


def test_statistics_prompt_checks_the_canonical_source_and_picks_no_winner():
    s = prompts().split("## STATISTICS")[1].split("## FRAMING")[0]
    assert "Do not trust prose" in s
    assert "Pick no winner" in s and "canonical` null" in s
    assert "corroboration" in s and "recomputation" in s


def test_framing_prompt_has_no_canonical_and_never_high():
    s = prompts().split("## FRAMING")[1]
    assert "set `canonical` to null" in s and "Never use `high`" in s


def test_skill_says_unfound_quotes_are_flagged_walked_first_and_never_dropped():
    s6 = step(6)
    assert "[quote not found]" in s6 and "Never omit such a finding" in s6
    assert "first" in s6 and "Canonical-source values are not checked" in s6


def test_rerun_passes_the_exact_error_lines_and_the_prompt_states_the_severity_rule():
    s5 = step(5)
    assert "exact error lines" in s5 and "the file, the finding, the field and the rule" in s5
    assert "Rerun each failed analyst once" in s5
    p = prompts()
    assert "{CHECK_ERRORS}" in p and "RERUN ONLY" in p
    assert "`high` with a null `canonical`" in p and "`medium` with a `canonical`" in p
    assert "any `canonical` value when `canonical_sources`" in p


def test_defaults_are_described_per_dimension():
    s1 = step(1)
    assert "per dimension" in s1 and "`configured`\nor `default`" in s1


def test_skill_describes_run_folders_and_the_full_normalisation():
    s1, s6 = step(1), step(6)
    assert "`<date>-2`" in s1 and "never overwritten" in s1 and "only an earlier plan" in s1
    for needle in ("NFKC", "soft hyphens", "curly quotes", "U+2010 to\nU+2015, U+2212", "footnote references",
                   "backslash escaping punctuation", "whole text", "`1,204`"):
        assert needle in s6, needle
    assert CC.NORMALISATION_TEXT.count("U+2010 to U+2015") == 1


def test_prompts_cover_default_sources_conflicting_sources_and_the_source_prefix_rule():
    p = prompts()
    assert "origin `default` is one paper's frozen gold standard" in p
    assert "same quantity from the same data" in p and "same analysis" in p
    assert "two canonical sources give different values" in p and "names both sources and both values" in p
    assert "`canonical.source` must start with the `path`" in p
    assert "`origin` and `paper_id`" in p


def test_step_5_stops_on_an_error_line_without_rerunning():
    s5 = step(5)
    assert "starts with `error:`" in s5 and "names\nno dimension" in s5
    assert "Do not\nrerun any analyst" in s5 or "**Do not\nrerun any analyst.**" in s5
    assert "draft changed since the plan" in s5 and "starts again from Step 1" in s5
    assert s5.index("starts with `error:`") < s5.index("Rerun each failed analyst once")


def test_prompt_key_terms_rule_matches_the_script():
    p = prompts()
    assert "`domain.key_terms`, optionally followed by a non-alphanumeric" in p and "domain.key_terms, entry 1" in p
