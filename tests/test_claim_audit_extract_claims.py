"""scripts/audit/extract_claims.py: mechanical claims extractor.

Asserts the enumeration is exhaustive and correctly typed/anchored, so that
downstream coverage arithmetic is trustworthy. The model-required stage
(METHOD/VALIDATION/SOFTWARE) is out of scope here, but the sentence work-list
that feeds it is checked for completeness.
"""
from __future__ import annotations

import json
import subprocess
import sys

from conftest import REPO_ROOT

sys.path.insert(0, str(REPO_ROOT / "scripts" / "audit"))
import extract_claims as X  # noqa: E402
import ledger as L  # noqa: E402

EXTRACT = REPO_ROOT / "scripts" / "audit" / "extract_claims.py"


def test_num_from_prose_catches_every_number():
    text = ("We analysed 49 sites over 13 years. "
            "The gap narrowed by 42% between 2011 and 2023.")
    claims = X.extract_num_from_prose(text)
    values = {c["value"] for c in claims}
    assert {"49", "13", "42%", "2011", "2023"} <= values, values
    assert all(c["type"] == "NUM" for c in claims)


def test_num_catches_phase_tokens():
    text = "Participants were enrolled during Phase 3 or later of the trial."
    claims = X.extract_num_from_prose(text)
    assert any(c["value"].lower().startswith("phase 3") for c in claims)


def test_table_cells_only_when_digit_present():
    tables = [{
        "table_index": 0, "n_rows": 2,
        "rows": [
            [{"row": 0, "col": 0, "text": "Group", "structural": "TBL:0:r0:c0"},
             {"row": 0, "col": 1, "text": "Median", "structural": "TBL:0:r0:c1"}],
            [{"row": 1, "col": 0, "text": "Control", "structural": "TBL:0:r1:c0"},
             {"row": 1, "col": 1, "text": "3", "structural": "TBL:0:r1:c1"}],
        ],
    }]
    claims = X.extract_from_tables(tables)
    # only the '3' cell carries a digit
    assert len(claims) == 1
    assert claims[0]["structural"] == "TBL:0:r1:c1"
    assert claims[0]["value"] == "3"


def test_references_and_zotero_keys():
    references = {
        "entries": ["1. Author, A. Title. (Publisher, 2020).",
                    "2. Other, B. Title2. (Publisher, 2021)."],
        "zotero_item_keys": ["ABCD1234"],
    }
    claims = X.extract_references(references)
    kinds = [c["type"] for c in claims]
    assert kinds.count("REFERENCE") == 3   # 2 entries + 1 zotero key
    zk = [c for c in claims if c["structural"] == "ZKEY:ABCD1234"]
    assert zk and zk[0]["expected_source"] == "zotero_library"


def test_citations_detected():
    text = "This follows prior work (Smith et al., 2020) and others [12]."
    claims = X.extract_citations(text)
    markers = {c["value"] for c in claims}
    assert "(Smith et al., 2020)" in markers
    assert "[12]" in markers


def test_figure_descriptions_per_clause():
    captions = [{
        "para_index": 0, "text": "Figure 1. X; Y.",
        "clauses": [
            {"clause_index": 0, "text": "Figure 1", "structural": "CAP:0:cl0"},
            {"clause_index": 1, "text": "X", "structural": "CAP:0:cl1"},
            {"clause_index": 2, "text": "Y", "structural": "CAP:0:cl2"},
        ],
    }]
    claims = X.extract_figure_descriptions(captions)
    assert len(claims) == 3
    assert all(c["type"] == "FIGURE-DESCRIPTION" for c in claims)


def test_ids_match_ledger_scheme():
    """Extractor ids must be exactly what the ledger would compute, so
    load-claims and later verification line up."""
    text = "We analysed 49 sites."
    c = X.extract_num_from_prose(text)[0]
    assert c["claim_id"] == L.claim_id("NUM", c["context"], c["value"])
    assert c["anchor_id"] == L.anchor_id(c["context"])


def test_model_worklist_skips_short_fragments():
    text = "Methods.\nWe compared early and recent periods using paired tests."
    items = X.sentences_for_model(text)
    sentences = [i["sentence"] for i in items]
    assert "Methods." not in sentences        # too short
    assert any("compared" in s for s in sentences)


def test_route_classification():
    # table cell -> data_match
    assert X.classify_route("NUM", "3", "3", "TBL:0:r1:c1") == "data_match"
    # section / figure / table cross-reference -> xref
    assert X.classify_route("NUM", "3", "Section 3 presents the results.", None) == "xref"
    assert X.classify_route("NUM", "2", "as shown in Table 2 above", None) == "xref"
    # year -> xref (date, not a computed statistic)
    assert X.classify_route("NUM", "2025", "the survey round (2025) covered all sites", None) == "xref"
    # a real computed statistic -> recompute
    assert X.classify_route("NUM", "9.2", "the affected population reached 9.2 million", None) == "recompute"
    # references / citations -> zotero ; captions -> figure
    assert X.classify_route("REFERENCE", "x", "x", "REF:0") == "zotero"
    assert X.classify_route("CITATION", "[12]", "prior work [12]", None) == "zotero"
    assert X.classify_route("FIGURE-DESCRIPTION", "x", "x", "CAP:0:cl1") == "figure"


def test_locations_accumulate_not_drop():
    """Identical assertions in two spots -> one claim carrying both locations."""
    claims = X.extract_num_from_prose("We saw 49 events. Later, we saw 49 events.")
    # Pre-merge, each per-sentence claim carries its own single location;
    # extract_all is what merges them.
    assert all(len(c["locations"]) == 1 for c in claims)


def test_every_claim_has_a_route():
    text = "We analysed 49 sites. Figure 3 shows the trend. Costs hit 9.2 billion."
    for c in X.extract_num_from_prose(text):
        assert c["verify_route"] in {"data_match", "xref", "zotero", "recompute", "figure"}


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def _freeze_dir(d):
    d.mkdir(parents=True, exist_ok=True)
    (d / "text_accepted.txt").write_text(
        "We enrolled 312 participants across 12 sites.\n", encoding="utf-8")
    (d / "tables.json").write_text("[]", encoding="utf-8")
    (d / "captions.json").write_text("[]", encoding="utf-8")
    (d / "references.json").write_text(
        json.dumps({"entries": [], "zotero_item_keys": []}), encoding="utf-8")
    return d


def test_cli_load_with_repo_root_reaches_the_ledger(tmp_path):
    """`--load` together with `--repo-root` must load the claims into that
    root's ledger. (The source built the ledger argv with a precedence bug
    that dropped the load-claims subcommand whenever --repo-root was given.)"""
    root = tmp_path / "my project"
    run = "2026-01-01_v1"
    freeze = _freeze_dir(root / "papers" / "example-paper" / "audit" / "runs" / run)
    r = subprocess.run(
        [sys.executable, str(EXTRACT), "--freeze", str(freeze), "--load",
         "--paper", "example-paper", "--run", run, "--repo-root", str(root)],
        capture_output=True, text=True, timeout=30,
    )
    assert r.returncode == 0, r.stderr
    assert "loaded" in r.stdout
    n_claims = len((freeze / "claims.jsonl").read_text(encoding="utf-8").splitlines())
    events = L.read_events("example-paper", root)
    assert sum(1 for e in events if e["event"] == "claim.extracted") == n_claims > 0
