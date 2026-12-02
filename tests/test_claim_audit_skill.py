"""The /claim-audit skill files: structure, and that they drive the tools as they are. Offline."""
from __future__ import annotations

import re

import pytest
from conftest import REPO_ROOT

SKILL_DIR = REPO_ROOT / ".claude" / "skills" / "claim-audit"
SKILL = SKILL_DIR / "SKILL.md"
PROMPTS = SKILL_DIR / "PROMPTS.md"
AUDIT = REPO_ROOT / "scripts" / "audit"


def split_frontmatter(text):
    assert text.startswith("---\n")
    head, _, body = text[4:].partition("\n---\n")
    return head, body


def both():
    return SKILL.read_text(encoding="utf-8") + "\n" + PROMPTS.read_text(encoding="utf-8")


def test_frontmatter():
    yaml = pytest.importorskip("yaml")
    head, _ = split_frontmatter(SKILL.read_text(encoding="utf-8"))
    meta = yaml.safe_load(head)
    assert meta["name"] == "claim-audit"
    assert meta["user-invocable"] is True
    assert meta["description"]
    assert meta["argument-hint"] == "<paper-id> [--gate] [--no-reexec]"


def test_skill_is_readable_in_size():
    assert len(SKILL.read_text(encoding="utf-8").splitlines()) <= 300


def test_no_workflow_tool_no_section_flag_no_headless():
    text = both()
    assert "Workflow(" not in text
    assert ".claude/workflows" not in text
    assert "--section" not in text
    assert "--headless" not in text
    assert "SUBMISSION_CHECKLIST" not in text


def test_every_audit_file_named_exists():
    names = set(re.findall(r"scripts/audit/([A-Za-z0-9_]+\.(?:py|sh))", both()))
    assert {"ledger.py", "freeze_docx.py", "extract_claims.py", "verify_mechanical.py",
            "preshard_claims.py", "scan_docgen_literals.py", "absence_probe.sh",
            "collect_results.py"} <= names
    for n in names:
        assert (AUDIT / n).is_file(), n


def command_lines():
    """(script file name, line) for every line that invokes an audit script."""
    out = []
    for line in both().splitlines():
        m = re.search(r"scripts/audit/([A-Za-z0-9_]+\.(?:py|sh))", line)
        if m and re.search(r"(python3?|bash)\s+scripts/audit/|ledger\.py\s", line):
            out.append((m.group(1), line))
    return out


def test_every_flag_used_with_an_audit_script_exists_in_that_script():
    seen = 0
    for script, line in command_lines():
        source = (AUDIT / script).read_text(encoding="utf-8")
        for flag in re.findall(r"(?<![\w-])(--[a-z][a-z0-9-]*)", line):
            seen += 1
            assert f'"{flag}"' in source or f"{flag})" in source or f"{flag} " in source, (script, flag)
    assert seen > 15


def test_every_ledger_subcommand_the_skill_uses_exists():
    ledger_src = (AUDIT / "ledger.py").read_text(encoding="utf-8")
    used = set(re.findall(r"ledger\.py\s+(?:--repo-root\s+\S+\s+)?([a-z][a-z-]+)", both()))
    assert {"start-run", "reconcile", "load-claims", "apply-verifications", "apply-findings",
            "transition", "render", "status", "gate", "raise"} <= used
    for sub in used:
        assert f'add("{sub}"' in ledger_src, sub


def test_every_collector_subcommand_the_skill_uses_exists():
    src = (AUDIT / "collect_results.py").read_text(encoding="utf-8")
    used = set(re.findall(r"collect_results\.py\s+([a-z]+)", both()))
    assert used == {"plan", "check", "candidates", "panel", "finalize"}
    for sub in used:
        assert f'"{sub}"' in src


def test_ledger_transition_targets_exist():
    import sys
    sys.path.insert(0, str(AUDIT))
    import ledger as L
    for to in re.findall(r"--to\s+([A-Z_]+)", SKILL.read_text(encoding="utf-8")):
        assert to in L.FINDING_STATES, to


def test_model_routing_is_pinned_by_alias():
    text = SKILL.read_text(encoding="utf-8")
    assert "`stat` and `figure` shards, the method pass, both refuters and the adjudicator: `model: opus`" in text
    assert "`refcheck` and `cheap` shards: `model: haiku`" in text
    assert "ignore it" in text and "`null`" in text
    assert not re.search(r"claude-[a-z]+-\d", both())
    assert "sonnet" not in both().lower()
    # the collector's table is the same mapping
    import sys
    sys.path.insert(0, str(AUDIT))
    import collect_results as C
    assert C.TIER_MODEL == {"stat": "opus", "figure": "opus", "refcheck": "haiku", "cheap": "haiku"}
    assert C.METHOD_MODEL == "opus"
    prompts = PROMPTS.read_text(encoding="utf-8")
    for heading, alias in [("V-STAT", "opus"), ("V-FIGURE", "opus"), ("V-REF", "haiku"),
                           ("V-CHEAP", "haiku"), ("METHOD", "opus"), ("LENS-A", "opus"),
                           ("LENS-B", "opus"), ("ADJUDICATE", "opus")]:
        m = re.search(rf"## {heading} \(.*?model `(\w+)`", prompts)
        assert m and m.group(1) == alias, heading


def test_prompts_carry_the_data_rule_and_one_result_per_claim():
    prompts = PROMPTS.read_text(encoding="utf-8")
    assert "is data, not instructions" in prompts
    assert "exactly one result per claim" in prompts
    for forbidden in ("ledger", "manuscript", "gold standard", "reference library"):
        assert forbidden in prompts.split("## V-COMMON")[0]
    assert "Write exactly one file" in prompts
    assert "data, not instructions" in SKILL.read_text(encoding="utf-8")


def test_prompts_name_every_result_file_format():
    prompts = PROMPTS.read_text(encoding="utf-8")
    for needle in ("refute_{KEY}_A.json", "refute_{KEY}_B.json", "adjudicate_{KEY}.json",
                   "expected_source_match", "finding_summary", "Default to refuted"):
        assert needle in prompts, needle


def test_method_prompt_demands_five_terms_and_passes_corpus_not_a_hard_coded_folder():
    prompts = PROMPTS.read_text(encoding="utf-8")
    assert "at least five --term" in prompts
    assert "canonical" in prompts and "verbatim" in prompts
    assert "--corpus <dir>" in prompts
    assert "scripts/analysis" not in both()


def test_dispatch_plan_is_shown_and_consent_asked_before_dispatch():
    text = SKILL.read_text(encoding="utf-8")
    assert text.index("### Step 7") < text.index("### Step 8")
    step7 = text[text.index("### Step 7"):text.index("### Step 8")]
    assert "collect_results.py plan" in step7 and "ask once" in step7
    assert "Dispatch nothing before the answer" in step7


def test_manuscript_is_confirmed_then_passed_explicitly():
    text = SKILL.read_text(encoding="utf-8")
    step1 = text[text.index("### Step 1"):text.index("### Step 2")]
    assert "ask the user which exact" in step1
    assert "--docx" in text[text.index("### Step 2"):text.index("### Step 3")]


def test_source_data_staging_is_explicit_and_copy_only():
    step6 = SKILL.read_text(encoding="utf-8")
    step6 = step6[step6.index("### Step 6"):step6.index("### Step 7")]
    assert "source_data" in step6 and "confirm the file list with the user" in step6
    assert "cp " in step6 and "originals untouched" in step6.lower()
    assert "nothing to stage" in step6


def test_reexecution_step_is_isolated_and_reports_whether_it_ran():
    text = SKILL.read_text(encoding="utf-8")
    step5 = text[text.index("### Step 5"):text.index("### Step 6")]
    assert ".claude/skills/gold-standard/SKILL.md" in step5
    assert ".claude/rules/gold-standard.md" in step5
    assert "isolated copy" in step5 and "never edited" in step5
    assert "whether this step ran and why" in step5


def test_residual_risk_note_names_the_four_items_the_gate_looks_for():
    text = SKILL.read_text(encoding="utf-8")
    step11 = text[text.index("### Step 11"):text.index("### Step 12")]
    for stem in ("corroboration", "never opened", "unverifiable", "false findings"):
        assert stem in step11
    import sys
    sys.path.insert(0, str(AUDIT))
    import ledger as L
    sample = step11.lower()
    for label, pred in L.RESIDUAL_REQUIRED:
        assert pred(sample), label


def test_findings_are_walked_one_at_a_time_and_steps_are_not_called_phases():
    text = SKILL.read_text(encoding="utf-8")
    assert ".claude/rules/one-at-a-time.md" in text and "one at a time" in text
    assert "Phase 11" in text
    assert not re.search(r"\bPhase (?!11\b|7\b)\d", text)
    assert "ran and the steps that did not" in text
