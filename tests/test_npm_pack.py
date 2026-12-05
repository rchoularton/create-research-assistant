"""Guard the published tarball: contributor-only files stay out, core files stay in."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.skipif(shutil.which("npm") is None, reason="npm not on PATH")
def test_pack_contents():
    out = subprocess.run(
        ["npm", "pack", "--dry-run", "--json"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    ).stdout
    paths = {f["path"] for f in json.loads(out)[0]["files"]}

    bad = sorted(
        p for p in paths
        if p.startswith(("tests/", ".github/", ".pytest_cache/"))
        or p in ("requirements-dev.txt", "mkdocs.yml")
    )
    assert not bad, f"excluded paths in tarball: {bad}"

    for required in (
        "bin/create-wren.mjs",
        ".claude/settings.json",
        "papers/example-paper/STATUS.md",
        "scripts/audit/ledger.py",
        "scripts/audit/freeze_docx.py",
        "scripts/audit/extract_claims.py",
        "scripts/audit/verify_mechanical.py",
        "scripts/audit/preshard_claims.py",
        "scripts/audit/scan_docgen_literals.py",
        "scripts/audit/absence_probe.sh",
        "scripts/audit/collect_results.py",
        ".claude/skills/claim-audit/SKILL.md",
        ".claude/skills/claim-audit/PROMPTS.md",
        "scripts/audit/consistency_check.py",
        ".claude/skills/consistency-check/SKILL.md",
        ".claude/skills/consistency-check/PROMPTS.md",
        "scripts/capsule/freeze_manifest.py",
        "scripts/capsule/code_capsule.py",
        "scripts/capsule/capsule_verify.py",
        ".claude/skills/code-capsule/SKILL.md",
        "scripts/references/ref_scan.py",
        "scripts/submission/submission_scan.py",
        ".claude/agents/reference-manager.md",
        ".claude/agents/journal-submission-prep.md",
        ".claude/skills/submission-prep/SKILL.md",
    ):
        assert required in paths, f"missing from tarball: {required}"
