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
    assert len(SKILL.read_text(encoding="utf-8").splitlines()) <= 470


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
    text = both().replace("never calls `ledger.py raise`", "")
    used = set(re.findall(r"ledger\.py\s+(?:--repo-root\s+\S+\s+)?([a-z][a-z-]+)", text))
    assert {"start-run", "reconcile", "load-claims", "apply-verifications", "apply-findings",
            "transition", "render", "status", "gate"} <= used
    assert "raise" not in used
    for sub in used:
        assert f'add("{sub}"' in ledger_src, sub


def test_every_collector_subcommand_the_skill_uses_exists():
    src = (AUDIT / "collect_results.py").read_text(encoding="utf-8")
    used = set(re.findall(r"collect_results\.py\s+([a-z]+)", both()))
    assert used == {"plan", "check", "candidates", "panel", "finalize", "carried", "leftover"}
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
    step11 = text[text.index("### Step 13"):text.index("### Step 14")]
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


def step(n):
    text = SKILL.read_text(encoding="utf-8")
    start = text.index(f"### Step {n} ")
    nxt = text.find(f"### Step {n + 1} ", start)
    return " ".join(text[start:nxt if nxt != -1 else text.index("## Rules of the method")].split())


def test_the_skill_never_raises_findings_directly_and_leads_go_through_the_panel():
    text = SKILL.read_text(encoding="utf-8")
    assert "ledger.py raise" not in text.replace("never calls `ledger.py raise`", "")
    assert "leads.jsonl" in step(5) and "never calls `ledger.py raise`" in step(5)
    assert '"origin": "scanner" or "reexec"' in step(5)
    assert "no manuscript claim carries it" in step(5) and "RESIDUAL_RISK.md" in step(5)
    assert "leads.jsonl" in step(9)


def test_a_non_zero_exit_rule_sits_in_the_rules_at_the_top():
    text = SKILL.read_text(encoding="utf-8")
    rules = text[text.index("## Rules that bind this skill"):text.index("## Tools this skill drives")]
    assert "Any command that exits non-zero stops the step. Report it. Never continue past it." in rules
    assert "Only the orchestrator (this session) writes to the ledger" in rules


def test_ledger_ingest_applies_findings_before_verifications():
    s10 = step(10)
    assert s10.index("apply-findings") < s10.index("apply-verifications")
    assert "finalize" in s10 and s10.index("finalize") < s10.index("apply-findings")


def test_reconcile_runs_right_after_start_run_and_is_described_truthfully():
    s2, s4 = step(2), step(4)
    assert s2.index("start-run") < s2.index("reconcile {id}") < s2.index("freeze_docx.py")
    assert "reconcile" not in s4
    assert "carryforward.jsonl" in s2 and "does not check anchors" in s2 and "re-checks nothing" in s2
    s12 = step(12)
    assert "collect_results.py carried" in s12 and "ANCHOR_ABSENT" in s12


def test_carried_step_names_the_three_words_and_the_transitions():
    s12 = step(12)
    for word in ("ELIGIBLE_TO_CLOSE", "ANCHOR_ABSENT", "KEEP_OPEN"):
        assert word in s12, word
    assert "REOPEN" not in SKILL.read_text(encoding="utf-8")
    assert "one at a time" in s12 and "what was and was not re-checked" in s12
    assert "does not show the defect is gone" in s12 and "not already `ORPHANED`" in s12
    assert "Never `CLOSED_VERIFIED` and never `UPHELD` on this path" in s12
    assert "stays `ORPHANED` and blocks the gate" in s12
    assert "Nothing else may close a carried finding" in s12
    assert "never moves a finding to `UPHELD`" in s12 and "never proposes a ledger state" in s12
    assert "exits 1 if this run's candidates, findings or method files are missing" in s12


def test_the_skill_never_transitions_a_finding_to_upheld_by_hand():
    text = SKILL.read_text(encoding="utf-8")
    assert not re.search(r"transition[^\n]*--to\s+UPHELD", text)
    assert not re.search(r"--to\s+`?UPHELD", text)
    assert "never moves a finding to `UPHELD` by hand" in step(10)


def test_the_apply_findings_behaviour_and_accepted_risk_are_stated():
    s10, s14 = step(10), step(14)
    assert "keeps its earlier history and decision" in s10 and "detected again" in s10
    assert "ACCEPTED_RISK` with a\ndated decision".replace("\n", " ") in s10
    assert "comes back as `REPORTED` with its earlier decision shown" in s14
    assert "is already `REPORTED`; the note below is never put on it" in s14


def test_literal_run_ids_and_empty_run_id_stop():
    text = SKILL.read_text(encoding="utf-8")
    assert "Shell variables do not persist between Bash calls" in text
    assert "Stop if it is empty" in text
    assert "$RUN" not in text and "$RUN_DIR" not in text


def test_runs_are_never_resumed_and_leftovers_are_cleared_after_asking():
    text = SKILL.read_text(encoding="utf-8")
    s2, s7, s11 = step(2), step(7), step(11)
    assert "A run is never resumed" in s2 and "starts a new run" in s2
    assert "resume" not in text.lower().replace("never resumed", "").replace("not resumed", "")
    assert "gate fails until a later run is completed **and** Step 11 clears" in s7
    assert "collect_results.py leftover" in s11 and "ask the user once" in s11
    assert "--state SUPERSEDED" in s11 and "not in the manuscript audited in run" in s11


def test_reexecution_asks_hashes_and_stops_on_a_change():
    s5 = step(5)
    assert "Skip with `--no-reexec`. Otherwise ask the user" in s5.replace("**", "")
    assert "they may decline" in s5 and "commit" not in s5.split("If it runs")[0]
    assert "gold_hashes_before.txt" in s5 and "gold_hashes_after.txt" in s5
    assert "Any difference stops the" in s5
    assert "timestamps" in s5 and "row order" in s5 and "reexec_diff.md" in s5


def test_questions_are_asked_one_at_a_time():
    text = SKILL.read_text(encoding="utf-8")
    assert "Ask questions one at a time" in text
    assert "That is the only question in this message" in step(1)
    s6 = step(6)
    assert "Ask each of these as its own message" in s6
    assert "Ask which folders hold the scripts that write the manuscript" in s6
    assert "Ask which folders hold the paper's analysis code" in s6
    assert "analysis code" not in step(1)


def test_old_agent_results_are_set_aside_if_sharding_is_repeated():
    s6 = step(6)
    assert "agent_results_archived_" in s6 and "Never reuse the old folder" in s6


def test_effort_is_passed_with_the_model():
    text = SKILL.read_text(encoding="utf-8")
    assert "`effort: high` with `opus`" in text and "`effort: low` with `haiku`" in text


def test_lens_re_dispatch_and_downgrade_are_stated():
    s9 = step(9)
    assert "re-dispatched once" in s9
    assert "downgraded to `UNRESOLVED`" in s9


def test_prompts_enumerate_the_method_pass_and_quote_relayed_text_as_data():
    prompts = PROMPTS.read_text(encoding="utf-8")
    assert "NO_CLAIM" in prompts and "every sentence" in prompts.lower()
    assert prompts.count("<<<DATA-{NONCE}") == 3 and prompts.count("DATA-{NONCE}>>>") == 3
    assert "<<<DATA\n" not in prompts and "DATA>>>" not in prompts
    assert prompts.count("written by other agents") == 3
    assert "{CANDIDATE_JSON}" in prompts and "pasted as JSON exactly as the files hold them" in prompts
    assert "fresh random token" in prompts and "never reused" in prompts
    assert "{SUMMARY}" not in prompts and "{EVIDENCE}" not in prompts and "{ANCHOR}" not in prompts


def test_the_skill_tells_the_orchestrator_to_use_a_fresh_nonce_per_dispatch():
    s9 = step(9)
    assert s9.count("fresh `{NONCE}`") == 1 and "fresh nonce" in s9


def test_prompts_require_evidence_and_a_reason():
    prompts = PROMPTS.read_text(encoding="utf-8")
    assert "non-empty `evidence`" in prompts
    assert prompts.count("`reason` is required and must not be empty") == 3


def test_ref_variant_for_bibtex_marks_library_keyed_claims_unreachable():
    prompts = PROMPTS.read_text(encoding="utf-8")
    assert "Paste only the variant for `{PROVIDER}`" in prompts
    bib = prompts[prompts.index("[bibtex]"):prompts.index("[any other provider")]
    assert "UNREACHABLE" in bib and "Do not mark it DISPUTED" in bib


def test_deferred_findings_are_never_recorded_as_upheld_by_the_skill():
    s14 = step(14)
    assert "act on a `DEFERRED` finding, move it to `REPORTED`" in s14 and "not upheld by the panel" in s14
    assert "Only the panel sets `UPHELD`" in s14
    assert "`DEFERRED` finding goes to `UPHELD`" not in s14


def test_step_9_says_what_a_change_requires():
    s9 = step(9)
    assert "delete its invalid file first" in s9 or "delete its invalid" in s9
    assert "re-running `check`" in s9 and "then `candidates`" in s9
    assert "A change to a refuter file only means re-running `panel`" in s9
    assert "if any result changes after" not in s9.lower()


def test_old_results_archive_name_includes_the_time():
    s6 = step(6)
    assert "agent_results_archived_<YYYY-MM-DD>" in s6 and ".claude/rules/outputs.md" in s6 and "numeric suffix" in s6


def test_the_tool_table_lists_leftover_and_step_9_names_changed_candidates_only():
    text = SKILL.read_text(encoding="utf-8")
    assert "leftover claims |" in text
    assert "Only a candidate whose content changed gets a new key" in step(9)
    assert "the candidate keys change" not in step(9)


def test_carried_and_leftover_take_no_run_dir():
    text = SKILL.read_text(encoding="utf-8")
    for line in text.splitlines():
        if "collect_results.py carried" in line or "collect_results.py leftover" in line:
            assert "--run-dir" not in line


def test_the_method_template_states_what_check_enforces():
    prompts = PROMPTS.read_text(encoding="utf-8")
    assert "Every verdict other than NO_CLAIM needs non-empty" in prompts
    assert "either one NO_CLAIM row or one or more other rows, never both" in prompts


def test_every_transition_command_lists_exactly_the_states_the_ledger_accepts_it_from():
    import sys
    sys.path.insert(0, str(AUDIT))
    import ledger as L
    seen = set()
    for line in SKILL.read_text(encoding="utf-8").splitlines():
        m = re.search(r"ledger\.py transition \{id\} --finding F-\.\.\. --to ([A-Z_]+).*#\s*from ([^(]+)", line)
        if not m:
            continue
        to = m.group(1)
        seen.add(to)
        listed = {x.strip() for x in m.group(2).split(",") if x.strip()}
        allowed = {frm for frm, tos in L.FINDING_TRANSITIONS.items() if to in tos}
        if to == "CLOSED_VERIFIED":
            assert listed == {"APPLIED"} and allowed == {"APPLIED", "ORPHANED"}   # the skill closes only APPLIED
        else:
            assert listed == allowed, (to, listed, allowed)
    assert seen == {"DECIDED", "APPLIED", "CLOSED_VERIFIED", "ACCEPTED_RISK", "CANCELLED", "ORPHANED", "REPORTED"}


def test_the_walk_gives_a_route_for_every_state_and_never_an_illegal_one():
    s14 = step(14)
    for state in ("REPORTED", "DECIDED", "APPLIED", "DEFERRED", "ORPHANED", "RAISED"):
        assert f"- `{state}`" in s14 or f"`{state}` or `UPHELD`" in s14, state
    assert "It cannot go to `CANCELLED`" in s14
    assert 'decision "fix applied and could not be re-verified"' in s14
    assert "--decision" in s14 and "on `DECIDED`" in s14 and "`CANCELLED` and `ACCEPTED_RISK`" in s14
    import sys
    sys.path.insert(0, str(AUDIT))
    import ledger as L
    assert "CANCELLED" not in L.FINDING_TRANSITIONS["APPLIED"] and "ACCEPTED_RISK" in L.FINDING_TRANSITIONS["APPLIED"]


def test_steps_run_json_is_written_and_used_for_lead_eligibility():
    s5, s6, s12 = step(5), step(6), step(12)
    assert "steps_run.json" in s5 and '{"reexec": true}' in s5 and '{"reexec": false}' in s5
    assert "steps_run.json" in s6 and "`scanner` entry" in s6
    assert "steps_run.json" in s12 and "repeated in this run" in s12
    assert "before this run started" in s12 and "marked `APPLIED` during this run" in s12
    assert "audit the revised manuscript in a new run" in s12
    assert "ACCEPTED_RISK" in s12


def test_the_archive_command_does_not_change_the_callers_directory():
    s6 = step(6)
    assert "(cd <run_dir> &&" in s6 and 'mv agent_results "$n")' in s6
    assert "subshell" in s6
