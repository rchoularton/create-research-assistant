"""scripts/audit/preshard_claims.py: split the residual claims into shards.

New in Wren (the source had no tests). Runs the script as a subprocess, the
way the /claim-audit skill calls it.
"""
from __future__ import annotations

import json
import subprocess
import sys

from conftest import REPO_ROOT

sys.path.insert(0, str(REPO_ROOT / "scripts" / "audit"))
import preshard_claims as P  # noqa: E402

PRESHARD = REPO_ROOT / "scripts" / "audit" / "preshard_claims.py"


def _run(run_dir):
    return subprocess.run([sys.executable, str(PRESHARD), "--run-dir", str(run_dir)],
                          capture_output=True, text=True, timeout=30)


def _write_jsonl(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def _claim(i, ctype="NUM", value="3", context="there were 3 arms"):
    return {"claim_id": f"C{i:04d}", "type": ctype, "value": value, "context": context}


def test_tier_of_routes_each_claim_type():
    assert P.tier_of(_claim(0, "REFERENCE")) == "refcheck"
    assert P.tier_of(_claim(0, "CITATION")) == "refcheck"
    assert P.tier_of(_claim(0, "FIGURE-DESCRIPTION")) == "figure"
    assert P.tier_of(_claim(0, value="0.37", context="ratio 0.37")) == "stat"
    assert P.tier_of(_claim(0, value="10,404", context="n = 10,404")) == "stat"
    assert P.tier_of(_claim(0, value="9", context="9 million people")) == "stat"
    assert P.tier_of(_claim(0)) == "cheap"


def test_normal_split(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    claims = ([_claim(i, value=f"{i}.5", context=f"value {i}.5") for i in range(30)]   # stat
              + [_claim(100 + i, "FIGURE-DESCRIPTION", "x", "x") for i in range(9)]     # figure
              + [_claim(200 + i, "REFERENCE", "r", "r") for i in range(3)]              # refcheck
              + [_claim(300 + i) for i in range(5)])                                    # cheap
    _write_jsonl(run / "claims_for_agents.jsonl", claims)
    _write_jsonl(run / "sentences_for_model.jsonl",
                 [{"index": i, "sentence": f"sentence {i}"} for i in range(31)])

    r = _run(run)
    assert r.returncode == 0, r.stderr
    out = run / "agent_shards"
    index = json.loads((out / "index.json").read_text(encoding="utf-8"))

    assert index["totals"] == {"claims": 47, "sentences": 31}
    shards = index["verifyShards"]
    # stat: 30 -> 25 + 5 ; figure: 9 -> 8 + 1 ; refcheck: 3 ; cheap: 5
    assert [(s["tier"], s["size"]) for s in shards] == [
        ("stat", 25), ("stat", 5), ("figure", 8), ("figure", 1),
        ("refcheck", 3), ("cheap", 5)]
    assert [s["file"].rsplit("/", 1)[-1] for s in shards][:2] == [
        "verify_001_stat.jsonl", "verify_002_stat.jsonl"]
    assert shards[4]["model"] == "haiku" and shards[4]["effort"] == "low"
    assert shards[0]["model"] is None and shards[0]["effort"] == "high"
    # Every claim lands in exactly one shard, and the shard files hold them.
    ids = [cid for s in shards for cid in s["claim_ids"]]
    assert sorted(ids) == sorted(c["claim_id"] for c in claims)
    for s in shards:
        lines = (out / s["file"].rsplit("/", 1)[-1]).read_text(encoding="utf-8").splitlines()
        assert [json.loads(l)["claim_id"] for l in lines] == s["claim_ids"]
    # Sentences chunk at 30.
    assert [(m["count"], m["indices"][0]) for m in index["methodShards"]] == [(30, 0), (1, 30)]


def test_empty_residual(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    (run / "claims_for_agents.jsonl").write_text("", encoding="utf-8")
    # no sentences_for_model.jsonl at all: treated as zero sentences
    r = _run(run)
    assert r.returncode == 0, r.stderr
    index = json.loads((run / "agent_shards" / "index.json").read_text(encoding="utf-8"))
    assert index == {"verifyShards": [], "methodShards": [],
                     "totals": {"claims": 0, "sentences": 0}}
    assert sorted(p.name for p in (run / "agent_shards").iterdir()) == ["index.json"]


def test_rerun_replaces_stale_shards(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    _write_jsonl(run / "claims_for_agents.jsonl", [_claim(i) for i in range(3)])
    assert _run(run).returncode == 0
    stale = run / "agent_shards" / "verify_099_stat.jsonl"
    stale.write_text("old\n", encoding="utf-8")
    assert _run(run).returncode == 0
    assert not stale.exists()


def test_malformed_run_dir_missing_claims_fails(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    r = _run(run)
    assert r.returncode != 0
    assert "claims_for_agents.jsonl" in r.stderr
    assert not (run / "agent_shards").exists()


def test_malformed_claims_line_fails(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    (run / "claims_for_agents.jsonl").write_text('{"claim_id": "C1", "type": "NUM"\n',
                                                 encoding="utf-8")
    r = _run(run)
    assert r.returncode != 0
    assert "JSONDecodeError" in r.stderr
    assert not (run / "agent_shards").exists()


def test_non_ascii_claims_under_a_c_locale(tmp_path):
    """Files are read and written as UTF-8 whatever the locale (the source used
    the locale default and crashed on non-ASCII text under a C locale)."""
    import os
    run = tmp_path / "run"
    run.mkdir()
    claims = [_claim(1, value="0.37", context="Kölner Stichprobe: ratio 0.37 — n≈312"),
              _claim(2, "REFERENCE", "Müller, J. (2020) Über Daten", "Müller")]
    _write_jsonl(run / "claims_for_agents.jsonl", claims)
    (run / "sentences_for_model.jsonl").write_text(
        json.dumps({"index": 0, "sentence": "Wir haben 312 Personen befragt — ±5%."},
                   ensure_ascii=False) + "\n", encoding="utf-8")
    env = {**os.environ, "LC_ALL": "C", "LANG": "C",
           "PYTHONCOERCECLOCALE": "0", "PYTHONUTF8": "0"}
    env.pop("PYTHONIOENCODING", None)
    r = subprocess.run([sys.executable, str(PRESHARD), "--run-dir", str(run)],
                       capture_output=True, text=True, timeout=30, env=env)
    assert r.returncode == 0, r.stderr
    shard = run / "agent_shards" / "verify_001_stat.jsonl"
    assert "Kölner" in shard.read_text(encoding="utf-8")
    index = json.loads((run / "agent_shards" / "index.json").read_text(encoding="utf-8"))
    assert index["totals"] == {"claims": 2, "sentences": 1}
