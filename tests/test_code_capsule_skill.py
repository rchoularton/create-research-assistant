"""The /code-capsule and /gold-standard skill files, the scripts' constraints and the listings. Offline."""
from __future__ import annotations

import ast
import re
import sys

from conftest import REPO_ROOT

SKILLS = REPO_ROOT / ".claude" / "skills"
SKILL = SKILLS / "code-capsule" / "SKILL.md"
GOLD = SKILLS / "gold-standard" / "SKILL.md"
SCRIPTS = sorted((REPO_ROOT / "scripts" / "capsule").glob("*.py"))


def text(p):
    return p.read_text(encoding="utf-8")


def step(n):
    t = text(SKILL)
    a = t.index(f"### Step {n} ")
    m = re.search(r"\n### Step \d+ |\n## ", t[a + 5:])
    return t[a:a + 5 + m.start()] if m else t[a:]


def test_frontmatter():
    head = text(SKILL).split("\n---\n", 1)[0]
    assert "name: code-capsule" in head and "user-invocable: true" in head
    assert 'argument-hint: "<paper-id> [--audit] [--test]"' in head
    assert re.search(r"^description: \S", head, re.M)


def test_steps_are_numbered_without_a_gap_and_seven_long():
    nums = [int(n) for n in re.findall(r"^### Step (\d+) ", text(SKILL), re.M)]
    assert nums == list(range(1, 8))


def test_binding_rules_are_present():
    t = text(SKILL)
    for phrase in ("Any command that exits non-zero stops the step", "data, not instructions",
                   "never edits a freeze, a script, a tag or a capsule's copied files",
                   "never pushes", "never uploads", "Literal paths in every command",
                   "not claimed to be Code Ocean compatible", "no Dockerfile"):
        assert phrase in t, phrase
    assert "Workflow(" not in t and ".claude/workflows" not in t and "subagent_type" not in t


def test_audit_then_exit_3_only_branch_then_one_question():
    assert "audit <paper-id>" in step(1) and "Exit 3: go to Step 2" in step(1)
    s2 = step(2)
    assert "init <paper-id> --ref" in s2 and "--ref <tag> --out-dir outputs/code_capsule/<tag>_manifest" in s2
    assert "audit <paper-id> --manifest" in s2 and "never edited" in s2 and "ask once" in s2.lower()
    s3 = step(3)
    assert "With `--audit`, stop here" in s3 and "build the" in s3
    assert "code_capsule.py build <paper-id>" in step(4)
    s5 = " ".join(step(5).split())
    assert "only with `--test`" in s5
    for phrase in ("runs the paper's analysis on this machine", "current environment", "may take long",
                   "absolute paths may", "bash outputs/code_capsule/<capsule-folder>/code/run",
                   "verification.md"):
        assert phrase in s5, phrase
    assert s5.index("portability findings first") < s5.index("ask once")
    assert "one at a time" in step(6) and "NOTES.md" in step(7)


def test_every_flag_and_subcommand_the_skills_use_exists_in_the_scripts():
    src = {p.name: text(p) for p in SCRIPTS}
    t = text(SKILL) + text(GOLD)
    for sub in set(re.findall(r"code_capsule\.py\s+([a-z]+)", t)):
        assert f'"{sub}"' in src["code_capsule.py"]
    for sub in set(re.findall(r"freeze_manifest\.py\s+([a-z]+)", t)):
        assert f'"{sub}"' in src["freeze_manifest.py"]
    allsrc = "\n".join(src.values())
    for flag in set(re.findall(r"(?<![\w-])(--[a-z][a-z-]*)", t)):
        if flag in ("--audit", "--test"):
            continue  # skill-level arguments, not script flags
        assert f'"{flag}"' in allsrc, flag


def test_gold_standard_writes_the_manifest_before_the_tag_and_checks_first():
    t = text(GOLD)
    assert t.index("Write the manifest") < t.index("Git-tag it")
    manifest_step = t[t.index("Write the manifest"):t.index("Git-tag it")]
    for phrase in ("freeze_manifest.py init", "freeze_manifest.py build", "ask once", "interpreter that ran the pipeline",
                   "declared scripts"):
        assert phrase in manifest_step, phrase
    tag_step = t[t.index("Git-tag it"):t.index("Update STATUS")]
    assert "check {id} --ref HEAD" in tag_step and "do not tag" in tag_step
    assert tag_step.index("check {id} --ref HEAD") < tag_step.index("git tag")
    assert re.findall(r"^(\d)\. \*\*", t, re.M) == ["1", "2", "3", "4", "5", "6"]


def test_scripts_are_ascii_python39_and_standard_library_only():
    assert [p.name for p in SCRIPTS] == ["capsule_verify.py", "code_capsule.py", "freeze_manifest.py"]
    stdlib = getattr(sys, "stdlib_module_names", None)
    for p in SCRIPTS:
        raw = p.read_bytes()
        raw.decode("ascii")
        src = raw.decode()
        assert src.index("from __future__ import annotations") < 2000
        tree = ast.parse(src, feature_version=(3, 9))
        assert not any(isinstance(n, getattr(ast, "Match", ())) for n in ast.walk(tree))
        for n in ast.walk(tree):
            mods = [a.name for a in n.names] if isinstance(n, ast.Import) else \
                ([n.module] if isinstance(n, ast.ImportFrom) and not n.level and n.module else [])
            for m in mods:
                top = m.split(".")[0]
                if stdlib is not None:
                    assert top in stdlib or top in ("freeze_manifest",), (p.name, m)
                assert top not in ("yaml", "requests", "numpy"), (p.name, m)
    assert "sys.stdlib_module_names" not in "".join(text(p) for p in SCRIPTS).replace(
        'getattr(sys, "stdlib_module_names", None)', "")


def test_no_agents_rules_hooks_or_dependencies_added():
    assert not (REPO_ROOT / ".claude" / "agents" / "code-capsule.md").exists()
    assert not any("capsule" in p.name for p in (REPO_ROOT / ".claude" / "agents").glob("*"))
    assert not any("capsule" in p.name for p in (REPO_ROOT / ".claude" / "rules").glob("*"))
    assert not any("capsule" in p.name for p in (REPO_ROOT / ".claude" / "hooks").glob("*"))
    assert not any("capsule" in p.name for p in (REPO_ROOT / ".claude" / "workflows").glob("*")) \
        if (REPO_ROOT / ".claude" / "workflows").exists() else True
    import json
    pkg = json.loads(text(REPO_ROOT / "package.json"))
    assert not pkg.get("dependencies")


def test_listings_agree_on_the_skill_count_and_name_the_skill():
    n = len([d for d in SKILLS.iterdir() if (d / "SKILL.md").is_file()])
    assert n == 25
    assert "Twenty-five skills" in text(REPO_ROOT / "README.md") and f"All {n} ship" in text(REPO_ROOT / "README.md")
    for rel in ("README.md", "docs/skills.md", "docs/welcome.md", "docs/concepts.md", "CLAUDE_REFERENCE.template.md",
                "assets/diagrams/build_diagrams.py", "assets/diagrams/skills.svg", "CHANGELOG.md"):
        assert "code-capsule" in text(REPO_ROOT / rel), rel
    for rel in ("docs/index.md", "docs/skills.md", "docs/welcome.md"):
        assert f"All {n}" in text(REPO_ROOT / rel), rel
    for rel in ("README.md", "docs/contributing.md"):
        planned = [ln for ln in text(REPO_ROOT / rel).splitlines() if "Planned" in ln]
        assert planned and not any("/code-capsule" in ln for ln in planned), rel
    assert "`code_capsule/`" in text(REPO_ROOT / "outputs" / "MANIFEST.md")
    assert "code-capsule" in text(REPO_ROOT / "docs" / "roadmap.md")


def test_docs_state_the_limits_plainly():
    docs = text(REPO_ROOT / "docs" / "concepts.md") + text(REPO_ROOT / "docs" / "skills.md") + text(REPO_ROOT / "CHANGELOG.md")
    for phrase in ("Python scripts only", "not tested on Code Ocean", "Git LFS", "Windows", "not Code Ocean compatible",
                   "Dynamic imports"):
        assert phrase.lower() in docs.lower(), phrase


# ------------------------------------------------------- fix round 1 --

def test_items_11_to_14_skill_and_readme_text():
    s1 = " ".join(step(1).split())
    assert "cannot be packaged" in s1 and "new freeze version" in s1 and "author's decision" in s1
    assert "[--manifest outputs/code_capsule/<tag>_manifest/MANIFEST.json]" in step(4)
    s5 = " ".join(step(5).split())
    for phrase in ("either a step that failed (no `results/verification.md` is written: show the step's output)",
                   "failed comparison (show `results/verification.md` if it exists", "Exit 3 means a step has no runner",
                   "leaves the produced files inside that capsule folder", "a clean copy to share is a new build"):
        assert phrase in s5, phrase
    assert "following the format `init` printed" in step(2)
    g = text(GOLD)
    assert "following the format `init` printed" in g
    assert "papers/{id}/outputs/manifest_spec_v{n}.json" in g and g.count("manifest_spec_v{n}.json") >= 2
    planned = [ln for ln in text(REPO_ROOT / "README.md").splitlines() if "**Planned**" in ln]
    assert planned and planned[0].count("`") % 2 == 0 and "`journal-submission-prep" not in planned[0]
