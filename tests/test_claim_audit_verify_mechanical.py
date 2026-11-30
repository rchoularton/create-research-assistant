"""scripts/audit/verify_mechanical.py: deterministic pre-verifier.

The critical property is NO FALSE AUTO-VERIFY: a distinctive value present in
the source data is corroborated; a trivial small integer is never auto-matched
(it would match by coincidence) and stays in the residual for an agent.
"""
from __future__ import annotations

import json
import sys

import pytest

from conftest import REPO_ROOT

sys.path.insert(0, str(REPO_ROOT / "scripts" / "audit"))
import verify_mechanical as VM  # noqa: E402


@pytest.fixture
def run_dir(tmp_path):
    def make(claims, source_rows, captions=None, n_refs=0):
        d = tmp_path / "run"
        (d / "source_data").mkdir(parents=True)
        with (d / "source_data" / "s.csv").open("w", encoding="utf-8") as fh:
            for row in source_rows:
                fh.write(",".join(str(x) for x in row) + "\n")
        (d / "tables.json").write_text("[]", encoding="utf-8")
        (d / "captions.json").write_text(json.dumps(captions or []), encoding="utf-8")
        (d / "references.json").write_text(json.dumps({"n_entries": n_refs}),
                                           encoding="utf-8")
        (d / "claims.jsonl").write_text(
            "".join(json.dumps(c) + "\n" for c in claims), encoding="utf-8")
        return d
    return make


def _claim(value, context, route="recompute", ctype="NUM", structural=""):
    return {"claim_id": f"NUM-{value}-{hash(context) & 0xffff}", "type": ctype,
            "value": value, "context": context, "structural": structural,
            "verify_route": route}


def _verifications(d):
    text = (d / "mechanical_verifications.jsonl").read_text(encoding="utf-8")
    return [json.loads(l) for l in text.splitlines()]


def test_distinctive_value_in_source_is_corroborated(run_dir):
    d = run_dir(
        claims=[_claim("0.37", "the ratio was 0.37 across sites")],
        source_rows=[["label", "0.37", "999"]])
    VM.run(d)
    v = _verifications(d)
    assert len(v) == 1
    assert v[0]["state"] == "VERIFIED_CORROBORATED"
    assert v[0]["method"] == "data_match"


def test_scale_word_match(run_dir):
    """'10.7 million' matches the raw 10,722,751 within tolerance."""
    d = run_dir(
        claims=[_claim("10.7", "the loss reached 10.7 million USD")],
        source_rows=[["x", "10722751.6"]])
    VM.run(d)
    v = _verifications(d)
    assert len(v) == 1 and v[0]["method"] == "data_match"


def test_trivial_small_int_is_never_auto_matched(run_dir):
    """'3' must NOT be auto-verified even though 3 is in the source; it would
    match by coincidence. It stays residual for an agent."""
    d = run_dir(
        claims=[_claim("3", "there were 3 arms")],
        source_rows=[["x", "3", "3.0"]])
    VM.run(d)
    assert (d / "mechanical_verifications.jsonl").read_text(encoding="utf-8").strip() == ""
    residual = (d / "claims_for_agents.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(residual) == 1


def test_no_false_positive_for_distinctive_absent_value(run_dir):
    """A distinctive value NOT in the source stays residual; no invented match."""
    d = run_dir(
        claims=[_claim("8675.309", "the index stood at 8675.309")],
        source_rows=[["x", "0.37", "42"]])
    VM.run(d)
    assert (d / "mechanical_verifications.jsonl").read_text(encoding="utf-8").strip() == ""


def test_xref_figure_resolves_against_captions(run_dir):
    d = run_dir(
        claims=[_claim("3", "as shown in Figure 3 above", route="xref")],
        source_rows=[["x", "1"]],
        captions=[{"text": "Figure 3. The trend over time."}])
    VM.run(d)
    v = _verifications(d)
    assert len(v) == 1 and v[0]["method"] == "structural_xref"
    assert v[0]["state"] == "VERIFIED_RECOMPUTED"


def test_xref_missing_referent_stays_residual(run_dir):
    d = run_dir(
        claims=[_claim("9", "as shown in Figure 9 above", route="xref")],
        source_rows=[["x", "1"]],
        captions=[{"text": "Figure 3. Only figure three exists."}])
    VM.run(d)
    assert (d / "mechanical_verifications.jsonl").read_text(encoding="utf-8").strip() == ""


def test_percentage_matches_fraction_in_source(run_dir):
    """57.3% may be stored as 0.573 in the source data."""
    d = run_dir(
        claims=[_claim("57.3%", "coverage was 57.3% of households")],
        source_rows=[["x", "0.573"]])
    VM.run(d)
    v = _verifications(d)
    assert len(v) == 1 and v[0]["method"] == "data_match"
