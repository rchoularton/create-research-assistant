"""Fix round 2 changes to the part 1 audit tools.

1. JSON Lines are written with ASCII-only escapes and read by splitting on "\\n"
   only, so U+2028, U+2029 and U+0085 inside a value never split a record.
   Ledgers written the old way (raw characters) must still load.
2. `apply-findings` respects a finding's existing state instead of resetting it.
"""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

from conftest import REPO_ROOT

sys.path.insert(0, str(REPO_ROOT / "scripts" / "audit"))
import ledger as L  # noqa: E402

AUDIT = REPO_ROOT / "scripts" / "audit"
PAPER = "example-paper"
SEPS = "  \u0085"


def run(script, *args):
    return subprocess.run([sys.executable, str(AUDIT / script), *map(str, args)],
                          capture_output=True, text=True, timeout=60)


@pytest.fixture
def root(tmp_path):
    d = tmp_path / "my project"
    (d / "papers" / PAPER).mkdir(parents=True)
    return d


# --------------------------------------------------------------------------- #
# 1. separators
# --------------------------------------------------------------------------- #

def test_ledger_writes_ascii_only_and_reads_the_value_back_intact(root):
    L.append_event(PAPER, {"event": "run.started", "run_id": "r1", "note": f"a{SEPS}b é"}, root)
    text = L.ledger_path(PAPER, root).read_text(encoding="utf-8")
    assert text.isascii() and len(text.splitlines()) == 1
    assert L.read_events(PAPER, root)[0]["note"] == f"a{SEPS}b é"


def test_a_ledger_written_the_old_way_still_loads(root):
    """Old events hold the raw characters (ensure_ascii=False); reading splits on \\n only."""
    p = L.ledger_path(PAPER, root)
    p.parent.mkdir(parents=True)
    events = [{"event": "run.started", "run_id": "r1", "ts": "t"},
              {"event": "claim.extracted", "claim_id": "C1", "anchor_id": "A1", "type": "NUM",
               "value": "5.5", "context": f"we saw 5.5{SEPS}cases", "run_id": "r1"},
              {"event": "claim.verified", "claim_id": "C1", "state": "VERIFIED_CORROBORATED",
               "method": "corroborated", "evidence": f"x{SEPS}y"}]
    p.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events), encoding="utf-8")
    assert len(p.read_text(encoding="utf-8").splitlines()) > len(events)    # the old format is split by splitlines
    got = L.read_events(PAPER, root)
    assert [e["event"] for e in got] == ["run.started", "claim.extracted", "claim.verified"]
    st = L.load_state(PAPER, root)
    assert st.claims["C1"].context == f"we saw 5.5{SEPS}cases" and st.claims["C1"].evidence == f"x{SEPS}y"
    r = run("ledger.py", "--repo-root", root, "status", PAPER)
    assert r.returncode == 0, r.stderr
    # appending after an old-style line keeps the file readable
    L.append_event(PAPER, {"event": "claim.verified", "claim_id": "C1", "state": "DISPUTED",
                           "evidence": f"n{SEPS}m"}, root)
    assert L.load_state(PAPER, root).claims["C1"].evidence == f"n{SEPS}m"


def test_load_claims_reads_a_claims_file_written_the_old_way(root):
    f = root / "claims.jsonl"
    rec = {"claim_id": "C1", "anchor_id": "A1", "type": "NUM", "value": "5.5",
           "context": f"we saw 5.5{SEPS}cases", "section": "", "structural": ""}
    f.write_text(json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")
    r = run("ledger.py", "--repo-root", root, "load-claims", PAPER, "--run", "r1", "--file", f)
    assert r.returncode == 0, r.stderr
    assert L.load_state(PAPER, root).claims["C1"].context == f"we saw 5.5{SEPS}cases"


def test_verify_mechanical_reads_old_files_and_writes_single_line_records(tmp_path):
    rd = tmp_path / "run"
    (rd / "source_data").mkdir(parents=True)
    (rd / "source_data" / "t.csv").write_text("n\n312.5\n", encoding="utf-8")
    claims = [{"claim_id": "C1", "type": "NUM", "value": "312.5", "context": f"n = 312.5{SEPS}here",
               "verify_route": "recompute"},
              {"claim_id": "C2", "type": "NUM", "value": "9.9", "context": f"x 9.9{SEPS}y",
               "verify_route": "recompute"}]
    (rd / "claims.jsonl").write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in claims),
                                     encoding="utf-8")
    r = run("verify_mechanical.py", "--run-dir", rd)
    assert r.returncode == 0, r.stderr
    for name in ("mechanical_verifications.jsonl", "claims_for_agents.jsonl"):
        t = (rd / name).read_text(encoding="utf-8")
        assert t.isascii() and len(t.splitlines()) == len(t.split("\n")) - 1, name
    residual = json.loads((rd / "claims_for_agents.jsonl").read_text(encoding="utf-8").split("\n")[0])
    assert residual["context"] == f"x 9.9{SEPS}y"


def test_preshard_escapes_the_separators_and_keeps_other_text_readable(tmp_path):
    rd = tmp_path / "run"
    rd.mkdir()
    c = {"claim_id": "C1", "type": "NUM", "value": "0.37", "context": f"Kölner{SEPS} ratio 0.37"}
    (rd / "claims_for_agents.jsonl").write_text(json.dumps(c, ensure_ascii=False) + "\n", encoding="utf-8")
    (rd / "sentences_for_model.jsonl").write_text(
        json.dumps({"index": 0, "sentence": f"s{SEPS}t"}, ensure_ascii=False) + "\n", encoding="utf-8")
    assert run("preshard_claims.py", "--run-dir", rd).returncode == 0
    for f in (rd / "agent_shards").glob("*.jsonl"):
        t = f.read_text(encoding="utf-8")
        assert len(t.splitlines()) == len(t.split("\n")) - 1 and not any(ch in t for ch in SEPS)
    shard = (rd / "agent_shards" / "verify_001_stat.jsonl").read_text(encoding="utf-8")
    assert "Kölner" in shard and json.loads(shard.split("\n")[0])["context"] == f"Kölner{SEPS} ratio 0.37"


def test_extract_claims_output_survives_a_separator_next_to_a_number(tmp_path):
    fd = tmp_path / "freeze"
    fd.mkdir()
    (fd / "text_accepted.txt").write_text(f"We enrolled 312.5{SEPS}people. Then 14.2 days passed.\n", encoding="utf-8")
    (fd / "tables.json").write_text("[]", encoding="utf-8")
    (fd / "captions.json").write_text("[]", encoding="utf-8")
    (fd / "references.json").write_text(json.dumps({"entries": [], "n_entries": 0, "zotero_item_keys": [],
                                                     "n_field_codes": 0}), encoding="utf-8")
    r = run("extract_claims.py", "--freeze", fd)
    assert r.returncode == 0, r.stderr
    for name in ("claims.jsonl", "sentences_for_model.jsonl"):
        t = (fd / name).read_text(encoding="utf-8")
        assert t.isascii() and len(t.splitlines()) == len(t.split("\n")) - 1, name
    r = run("ledger.py", "--repo-root", tmp_path, "load-claims", PAPER, "--run", "r1", "--file", fd / "claims.jsonl")
    assert r.returncode == 0, r.stderr


# --------------------------------------------------------------------------- #
# 2. apply-findings respects the existing state
# --------------------------------------------------------------------------- #

ANCHOR, SUMMARY = "A1", "off by three"


def make_state(root, state):
    """Bring the finding (ANCHOR, SUMMARY) to `state` and return its id (None for 'none')."""
    if state == "none":
        return f"F-{ANCHOR}-{L._sha1(SUMMARY)[:6]}"
    t = lambda fid, to, **kw: L.transition_finding(PAPER, fid, to, repo_root=root, **kw)  # noqa: E731
    if state in ("RAISED", "UPHELD", "ORPHANED", "CANCELLED"):
        fid = L.raise_finding(PAPER, ANCHOR, SUMMARY, "r1", repo_root=root)
        if state != "RAISED":
            t(fid, state)
        return fid
    if state == "REFUTED":
        return L.apply_finding(PAPER, ANCHOR, SUMMARY, "REFUTED", "r1", repo_root=root)
    if state == "DEFERRED":
        return L.apply_finding(PAPER, ANCHOR, SUMMARY, "UNRESOLVED", "r1", repo_root=root)
    fid = L.apply_finding(PAPER, ANCHOR, SUMMARY, "UPHELD", "r1", repo_root=root)   # REPORTED
    if state == "REPORTED":
        return fid
    if state == "ACCEPTED_RISK":
        t(fid, "ACCEPTED_RISK", decision="2026-12-01 the author accepts this defect")
        return fid
    t(fid, "DECIDED")
    if state != "DECIDED":
        t(fid, "APPLIED")
    if state == "CLOSED_VERIFIED":
        t(fid, "CLOSED_VERIFIED")
    return fid


OPEN = ["RAISED", "UPHELD", "REPORTED", "DECIDED", "APPLIED", "DEFERRED", "ORPHANED"]
APPLY_RESULT = {"UPHELD": "REPORTED", "REFUTED": "REFUTED", "UNRESOLVED": "DEFERRED"}

MATRIX = []
for verdict in ("UPHELD", "REFUTED", "UNRESOLVED"):
    MATRIX.append(("none", verdict, APPLY_RESULT[verdict]))
    MATRIX.append(("REFUTED", verdict, None if verdict == "REFUTED" else APPLY_RESULT[verdict]))
    for st in ("CLOSED_VERIFIED", "CANCELLED"):
        MATRIX.append((st, verdict, None if verdict == "REFUTED" else APPLY_RESULT[verdict]))
    MATRIX.append(("ACCEPTED_RISK", verdict, None))
    for st in OPEN:
        MATRIX.append((st, verdict, None))


@pytest.mark.parametrize("existing,verdict,expected", MATRIX)
def test_apply_finding_by_existing_state(root, existing, verdict, expected):
    """expected None means 'left unchanged': no event appended, state as before."""
    fid = make_state(root, existing)
    before_events = len(L.read_events(PAPER, root))
    before = L.load_state(PAPER, root).findings.get(fid)
    got_fid, unchanged, note = L.apply_finding_checked(PAPER, ANCHOR, SUMMARY, verdict, "r2", repo_root=root)
    assert got_fid == fid
    after = L.load_state(PAPER, root).findings[fid] if expected else L.load_state(PAPER, root).findings.get(fid)
    if expected is None:
        assert unchanged == existing
        assert len(L.read_events(PAPER, root)) == before_events
        assert after.state == before.state and after.history == before.history
        if existing == "ACCEPTED_RISK":
            assert after.decision == "2026-12-01 the author accepts this defect"
    else:
        assert unchanged is None
        assert after.state == expected
        if existing in ("CLOSED_VERIFIED", "CANCELLED") and verdict != "REFUTED":
            assert note == f"was {existing.lower().replace('_', ' ')} before"
        else:
            assert note == ""


def test_apply_finding_still_returns_the_finding_id(root):
    fid = L.apply_finding(PAPER, ANCHOR, SUMMARY, "UPHELD", "r1", repo_root=root)
    assert fid == f"F-{ANCHOR}-{L._sha1(SUMMARY)[:6]}"


def test_the_prior_refutation_warning_still_applies_when_a_refuted_finding_is_upheld(root):
    make_state(root, "REFUTED")
    L.apply_finding(PAPER, ANCHOR, SUMMARY, "UPHELD", "r2", repo_root=root)
    raised = [e for e in L.read_events(PAPER, root) if e["event"] == "finding.raised"]
    assert raised[-1]["prior_refutation"] is True


def write_findings(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def test_accepted_risk_survives_a_later_refuted_verdict_through_the_cli(root, tmp_path):
    fid = make_state(root, "ACCEPTED_RISK")
    f = tmp_path / "findings.jsonl"
    write_findings(f, [{"anchor_id": ANCHOR, "summary": SUMMARY, "verdict": "REFUTED", "detail": "d"}])
    r = run("ledger.py", "--repo-root", root, "apply-findings", PAPER, "--run", "r2", "--file", f)
    assert r.returncode == 0, r.stderr
    assert f"unchanged {fid} [ACCEPTED_RISK] this run: REFUTED" in r.stdout
    assert "left unchanged 1" in r.stdout and "refuted 0" in r.stdout
    st = L.load_state(PAPER, root).findings[fid]
    assert st.state == "ACCEPTED_RISK" and st.decision


def test_cli_notes_a_defect_detected_again_and_counts(root, tmp_path):
    make_state(root, "CLOSED_VERIFIED")
    f = tmp_path / "findings.jsonl"
    write_findings(f, [{"anchor_id": ANCHOR, "summary": SUMMARY, "verdict": "UPHELD", "detail": "d"},
                       {"anchor_id": "A2", "summary": "new one", "verdict": "UNRESOLVED", "detail": "d"}])
    r = run("ledger.py", "--repo-root", root, "apply-findings", PAPER, "--run", "r2", "--file", f)
    assert "detected again, was closed verified before" in r.stdout
    assert "upheld 1" in r.stdout and "unresolved 1" in r.stdout and "left unchanged 0" in r.stdout


def test_running_apply_findings_twice_leaves_the_ledger_as_after_the_first_run(root, tmp_path):
    f = tmp_path / "findings.jsonl"
    write_findings(f, [{"anchor_id": "A1", "summary": "one", "verdict": "UPHELD", "detail": "d"},
                       {"anchor_id": "A2", "summary": "two", "verdict": "REFUTED", "detail": "d"},
                       {"anchor_id": "A3", "summary": "three", "verdict": "UNRESOLVED", "detail": "d"}])
    args = ("ledger.py", "--repo-root", root, "apply-findings", PAPER, "--run", "r1", "--file", f)
    assert run(*args).returncode == 0
    after_first = L.ledger_path(PAPER, root).read_bytes()
    r = run(*args)
    assert r.returncode == 0 and "left unchanged 3" in r.stdout
    assert L.ledger_path(PAPER, root).read_bytes() == after_first


def test_the_plain_raise_subcommand_is_unchanged(root):
    make_state(root, "REPORTED")
    before = len(L.read_events(PAPER, root))
    r = run("ledger.py", "--repo-root", root, "raise", PAPER, "--anchor", ANCHOR, "--summary", SUMMARY)
    assert r.returncode == 0
    assert len(L.read_events(PAPER, root)) == before + 1       # raise still appends
