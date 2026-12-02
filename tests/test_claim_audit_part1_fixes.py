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


ALL_STATES = ["none", "RAISED", "UPHELD", "REPORTED", "DECIDED", "APPLIED", "DEFERRED", "ORPHANED",
              "REFUTED", "CLOSED_VERIFIED", "CANCELLED", "ACCEPTED_RISK"]
RERAISE = ("REFUTED", "CLOSED_VERIFIED", "CANCELLED")


def expected_events(existing, verdict):
    """The events appended, as tokens ('raised' or the state moved to); [] = left."""
    if verdict == "REFUTED":
        return ["raised", "REFUTED"] if existing == "none" else ["REFUTED"] if existing == "RAISED" else []
    if verdict == "UNRESOLVED":
        if existing == "RAISED":
            return ["DEFERRED"]                     # finishes a row interrupted after finding.raised
        return ["raised", "DEFERRED"] if existing == "none" or existing in RERAISE else []
    if existing == "none" or existing in RERAISE:
        return ["raised", "UPHELD", "REPORTED"]
    return {"RAISED": ["UPHELD", "REPORTED"], "UPHELD": ["REPORTED"], "APPLIED": ["UPHELD", "REPORTED"],
            "DEFERRED": ["UPHELD", "REPORTED"], "ORPHANED": ["UPHELD", "REPORTED"]}.get(existing, [])


FINAL = {"UPHELD": "REPORTED", "REFUTED": "REFUTED", "UNRESOLVED": "DEFERRED"}


@pytest.mark.parametrize("verdict", ["UPHELD", "REFUTED", "UNRESOLVED"])
@pytest.mark.parametrize("existing", ALL_STATES)
def test_apply_finding_by_existing_state(root, existing, verdict):
    fid = make_state(root, existing)
    before = L.read_events(PAPER, root)
    old = L.load_state(PAPER, root).findings.get(fid)
    got_fid, unchanged, note = L.apply_finding_checked(PAPER, ANCHOR, SUMMARY, verdict, "r2", repo_root=root)
    assert got_fid == fid
    new_events = L.read_events(PAPER, root)[len(before):]
    tokens = ["raised" if e["event"] == "finding.raised" else e["to"] for e in new_events]
    want = expected_events(existing, verdict)
    assert tokens == want
    after = L.load_state(PAPER, root).findings.get(fid)
    if not want:
        assert unchanged == existing and note == ""
        assert after.state == old.state and after.history == old.history and after.decision == old.decision
    else:
        assert unchanged is None
        assert after.state == FINAL[verdict]
        for e in new_events:
            if e["event"] == "finding.state":
                assert "run r2" in e["note"] and f"panel verdict {verdict}" in e["note"]
        assert (note == "") == (existing == "none")


def test_accepted_risk_keeps_its_decision_whatever_the_panel_says(root):
    fid = make_state(root, "ACCEPTED_RISK")
    for verdict in ("UPHELD", "REFUTED", "UNRESOLVED"):
        L.apply_finding_checked(PAPER, ANCHOR, SUMMARY, verdict, "r2", repo_root=root)
    f = L.load_state(PAPER, root).findings[fid]
    assert f.state == "ACCEPTED_RISK" and f.decision == "2026-12-01 the author accepts this defect"
    assert not f.prior_passes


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
    assert "was closed verified before; moved by this run's panel verdict UPHELD" in r.stdout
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


# --------------------------------------------------------------------------- #
# A re-raise keeps what came before (fold, status, render)
# --------------------------------------------------------------------------- #

def cancelled_with_decision(root):
    """Records decisions the way the skill does: --decision on DECIDED and CANCELLED, notes for mechanics."""
    fid = L.apply_finding(PAPER, ANCHOR, SUMMARY, "UPHELD", "r1", repo_root=root)
    L.transition_finding(PAPER, fid, "DECIDED", note="author decided", decision="2026-11-29 fix agreed",
                         decided_on="2026-11-29", repo_root=root)
    L.transition_finding(PAPER, fid, "CANCELLED", note="not a defect", decision="2026-11-30 not a defect",
                         decided_on="2026-11-30", repo_root=root)
    return fid


@pytest.mark.parametrize("terminal", ["REFUTED", "CLOSED_VERIFIED", "CANCELLED"])
def test_a_re_raised_finding_keeps_its_earlier_history_and_decision(root, terminal):
    fid = make_state(root, terminal) if terminal != "CANCELLED" else cancelled_with_decision(root)
    L.apply_finding(PAPER, ANCHOR, SUMMARY, "UPHELD", "r2", repo_root=root)
    f = L.load_state(PAPER, root).findings[fid]
    assert f.state == "REPORTED" and f.reraised_from == terminal
    assert [h["to"] for h in f.history] == ["UPHELD", "REPORTED"]            # the current pass only
    assert len(f.prior_passes) >= 1 and f.prior_passes[-1]["ended_in"] == terminal
    assert f.prior_passes[-1]["history"], "the earlier moves are kept"
    md = L.render_markdown(PAPER, root)
    status = run("ledger.py", "--repo-root", root, "status", PAPER).stdout
    assert f"detected again after {terminal}" in md and "earlier pass 1" in md and f"ended {terminal}" in md
    assert f"detected again after {terminal}" in status and "earlier pass 1" in status
    if terminal == "CANCELLED":
        assert f.decision == ""                                               # the current pass has none
        assert f.prior_passes[-1]["decision"] == "2026-11-30 not a defect"
        assert L.earlier_decision(f) == "2026-11-30 not a defect (on 2026-11-30)"
        for text in (md, status):                                             # moves with notes and decisions
            assert 'DECIDED [author decided] decision "2026-11-29 fix agreed" (2026-11-29)' in text
            assert 'CANCELLED [not a defect] decision "2026-11-30 not a defect" (2026-11-30)' in text
            assert "earlier decision: 2026-11-30 not a defect (on 2026-11-30)" in text


def test_a_finding_raised_once_folds_exactly_as_before(root):
    fid = L.apply_finding(PAPER, ANCHOR, SUMMARY, "UPHELD", "r1", repo_root=root)
    f = L.load_state(PAPER, root).findings[fid]
    assert f.prior_passes == [] and f.reraised_from == ""
    md = L.render_markdown(PAPER, root)
    assert "detected again" not in md and "earlier pass" not in md


def test_two_re_raises_keep_both_earlier_passes(root):
    fid = make_state(root, "REFUTED")
    L.apply_finding(PAPER, ANCHOR, SUMMARY, "UPHELD", "r2", repo_root=root)
    L.transition_finding(PAPER, fid, "CANCELLED", note="no", decision="2026-12-02 no", repo_root=root)
    L.apply_finding(PAPER, ANCHOR, SUMMARY, "UPHELD", "r3", repo_root=root)
    f = L.load_state(PAPER, root).findings[fid]
    assert [p["ended_in"] for p in f.prior_passes] == ["REFUTED", "CANCELLED"]
    assert f.reraised_from == "CANCELLED"


# --------------------------------------------------------------------------- #
# verify and apply-verifications refuse claim ids the ledger does not hold
# --------------------------------------------------------------------------- #

def seed_claim(root):
    L.append_event(PAPER, {"event": "run.started", "run_id": "r1"}, root)
    L.append_event(PAPER, {"event": "claim.extracted", "claim_id": "C1", "anchor_id": "A1", "type": "NUM",
                           "value": "5", "context": "five", "run_id": "r1"}, root)


@pytest.mark.parametrize("claim", ["", "NOPE"])
def test_verify_on_an_unknown_or_empty_claim_exits_2_and_appends_nothing(root, claim):
    seed_claim(root)
    before = L.ledger_path(PAPER, root).read_bytes()
    r = run("ledger.py", "--repo-root", root, "verify", PAPER, "--claim", claim, "--state", "SUPERSEDED")
    assert r.returncode == 2 and "holds no claim" in r.stderr
    assert L.ledger_path(PAPER, root).read_bytes() == before


def test_verify_on_a_known_claim_still_works(root):
    seed_claim(root)
    r = run("ledger.py", "--repo-root", root, "verify", PAPER, "--claim", "C1", "--state", "SUPERSEDED")
    assert r.returncode == 0 and L.load_state(PAPER, root).claims["C1"].state == "SUPERSEDED"


def test_apply_verifications_skips_prints_counts_and_exits_1_on_unknown_ids(root, tmp_path):
    seed_claim(root)
    f = tmp_path / "v.jsonl"
    f.write_text("".join(json.dumps(r) + "\n" for r in [
        {"claim_id": "C1", "state": "VERIFIED_CORROBORATED", "method": "corroborated", "evidence": "e"},
        {"claim_id": "GHOST", "state": "VERIFIED_CORROBORATED", "evidence": "e"},
        {"claim_id": "", "state": "UNREACHABLE", "evidence": "e"}]), encoding="utf-8")
    r = run("ledger.py", "--repo-root", root, "apply-verifications", PAPER, "--file", f)
    assert r.returncode == 1
    assert "applied 1, unknown 2" in r.stdout and "'GHOST'" in r.stderr and "''" in r.stderr
    events = [e for e in L.read_events(PAPER, root) if e["event"] == "claim.verified"]
    assert [e["claim_id"] for e in events] == ["C1"]


def test_apply_verifications_with_only_known_ids_exits_0(root, tmp_path):
    seed_claim(root)
    f = tmp_path / "v.jsonl"
    f.write_text(json.dumps({"claim_id": "C1", "state": "UNREACHABLE", "evidence": "e"}) + "\n", encoding="utf-8")
    r = run("ledger.py", "--repo-root", root, "apply-verifications", PAPER, "--file", f)
    assert r.returncode == 0 and "applied 1, unknown 0" in r.stdout


def test_a_ledger_that_already_holds_a_stray_verification_still_loads(root):
    seed_claim(root)
    L.append_event(PAPER, {"event": "claim.verified", "claim_id": "GHOST", "state": "SUPERSEDED"}, root)
    st = L.load_state(PAPER, root)
    assert "GHOST" not in st.claims and st.claims["C1"].state == "EXTRACTED"
    assert run("ledger.py", "--repo-root", root, "status", PAPER).returncode == 0


# --------------------------------------------------------------------------- #
# Round 4: APPLIED has a way out; whole-file validation
# --------------------------------------------------------------------------- #

def test_an_applied_finding_can_be_accepted_as_a_risk_with_a_dated_decision(root):
    fid = make_state(root, "APPLIED")
    with pytest.raises(L.LedgerError):
        L.transition_finding(PAPER, fid, "ACCEPTED_RISK", repo_root=root)       # needs a decision
    L.transition_finding(PAPER, fid, "ACCEPTED_RISK", decision="2026-12-02 fix applied, not re-verified",
                         repo_root=root)
    f = L.load_state(PAPER, root).findings[fid]
    assert f.state == "ACCEPTED_RISK" and f.decision.startswith("2026-12-02")
    assert "ACCEPTED_RISK" in L.FINDING_TRANSITIONS["APPLIED"]
    assert "ORPHANED" in L.FINDING_TRANSITIONS["APPLIED"] and "CLOSED_VERIFIED" in L.FINDING_TRANSITIONS["ORPHANED"]


def rows_file(tmp_path, rows):
    f = tmp_path / "rows.jsonl"
    f.write_text("".join((json.dumps(r) if not isinstance(r, str) else r) + "\n" for r in rows), encoding="utf-8")
    return f


@pytest.mark.parametrize("bad,needle", [
    ({"summary": "s", "verdict": "UPHELD"}, "row 2: no anchor_id"),
    ({"anchor_id": "A9", "summary": "  ", "verdict": "UPHELD"}, "row 2: empty summary"),
    ({"anchor_id": "A9", "summary": "s", "verdict": "MAYBE"}, "row 2: verdict 'MAYBE'"),
    ({"anchor_id": "A9", "summary": "s"}, "row 2: verdict None"),
    ("{not json", "row 2: not a JSON object"),
])
def test_apply_findings_validates_the_whole_file_before_applying_anything(root, tmp_path, bad, needle):
    f = rows_file(tmp_path, [{"anchor_id": "A1", "summary": "good", "verdict": "UPHELD"}, bad])
    before = L.ledger_path(PAPER, root).read_bytes() if L.ledger_path(PAPER, root).exists() else b""
    r = run("ledger.py", "--repo-root", root, "apply-findings", PAPER, "--run", "r1", "--file", f)
    assert r.returncode == 1 and "nothing was applied" in r.stderr and needle in r.stderr
    after = L.ledger_path(PAPER, root).read_bytes() if L.ledger_path(PAPER, root).exists() else b""
    assert after == before                                                       # not even the good row


def test_apply_verifications_rejects_an_invalid_state_and_applies_nothing(root, tmp_path):
    L.append_event(PAPER, {"event": "claim.extracted", "claim_id": "C1", "anchor_id": "A1", "type": "NUM",
                           "value": "5", "context": "five", "run_id": "r1"}, root)
    f = rows_file(tmp_path, [{"claim_id": "C1", "state": "UNREACHABLE", "evidence": "e"},
                             {"claim_id": "C1", "state": "FINE", "evidence": "e"}])
    before = L.ledger_path(PAPER, root).read_bytes()
    r = run("ledger.py", "--repo-root", root, "apply-verifications", PAPER, "--file", f)
    assert r.returncode == 1 and "row 2: state 'FINE'" in r.stderr and "nothing was applied" in r.stderr
    assert L.ledger_path(PAPER, root).read_bytes() == before


def test_a_row_interrupted_after_the_raise_completes_on_the_second_apply(root, tmp_path):
    for verdict, final in (("REFUTED", "REFUTED"), ("UNRESOLVED", "DEFERRED")):
        anchor = f"A-{verdict}"
        L.raise_finding(PAPER, anchor, "s", "r1", repo_root=root)                # the interruption
        f = rows_file(tmp_path, [{"anchor_id": anchor, "summary": "s", "verdict": verdict}])
        r = run("ledger.py", "--repo-root", root, "apply-findings", PAPER, "--run", "r2", "--file", f)
        assert r.returncode == 0, r.stderr
        fid = f"F-{anchor}-{L._sha1('s')[:6]}"
        assert L.load_state(PAPER, root).findings[fid].state == final
        again = L.ledger_path(PAPER, root).read_bytes()
        assert run("ledger.py", "--repo-root", root, "apply-findings", PAPER, "--run", "r2", "--file", f).returncode == 0
        assert L.ledger_path(PAPER, root).read_bytes() == again                   # and it is idempotent
