#!/usr/bin/env python3
"""
Compare what a capsule's scripts wrote with the frozen files. Standard library only.

Reads capsule.json (one folder above this file's folder, or --capsule DIR). For each output that
names a `produced_at` it hashes code/project/<produced_at> and reports MATCH, DIFFERENT or
MISSING against the frozen file's SHA-256. Outputs without a `produced_at` are listed as not
reproduced. DIFFERENT means the bytes differ; this script does not judge why.

Writes results/verification.md and results/verification.json. Exit 0 only when at least one
output was checked and every checked output is MATCH; otherwise 1. Exit 2 when capsule.json
cannot be used.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path


def md(text) -> str:
    out = []
    for ch in " ".join(str(text).split()):
        if ch in "\\`*_[]":
            out.append("\\" + ch)
        elif ch == "<":
            out.append("&lt;")
        elif ch == "&":
            out.append("&amp;")
        elif ch == "|":
            out.append("\\|")
        else:
            out.append(ch)
    return "".join(out)


def safe_rel(p) -> bool:
    if not isinstance(p, str) or not p or p.startswith(("/", "-")) or "\\" in p or ":" in p[:2]:
        return False
    if any(ord(c) < 32 or ord(c) == 127 for c in p):
        return False
    return all(part not in ("", ".", "..") for part in p.split("/"))


def sha256_of(path: Path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def text_ok(v) -> bool:
    if not isinstance(v, str):
        return False
    try:
        v.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def load_outputs(cap: Path) -> list:
    """The validated outputs of capsule.json; ValueError when the file is not usable."""
    data = json.loads((cap / "capsule.json").read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("outputs"), list):
        raise ValueError("it must be an object with an outputs list")
    for o in data["outputs"]:
        if not isinstance(o, dict) or not text_ok(o.get("file")) or not text_ok(o.get("sha256")):
            raise ValueError("an output entry needs text values for file and sha256")
        pa = o.get("produced_at")
        if pa is not None and not text_ok(pa):
            raise ValueError("produced_at must be text or null")
    return data["outputs"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Verify a capsule's outputs against the frozen files.")
    ap.add_argument("--capsule", type=Path, default=Path(__file__).resolve().parent.parent)
    args = ap.parse_args(argv)
    cap = args.capsule.resolve()
    try:
        outputs = load_outputs(cap)
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as e:
        print(f"error: capsule.json cannot be used: {e}", file=sys.stderr)
        return 2

    rows, not_reproduced = [], []
    for o in outputs:
        pa = o.get("produced_at")
        if pa is None:
            not_reproduced.append(o["file"])
            continue
        status, got = "MISSING", None
        if safe_rel(pa):
            f = cap / "code" / "project" / pa
            if f.is_file() and not f.is_symlink():
                got = sha256_of(f)
                status = "MATCH" if got == o["sha256"] else "DIFFERENT"
        rows.append({"file": o["file"], "produced_at": pa, "status": status,
                     "expected_sha256": o["sha256"], "actual_sha256": got})

    ok = bool(rows) and all(r["status"] == "MATCH" for r in rows)
    summary = {"checked": len(rows), "match": sum(r["status"] == "MATCH" for r in rows),
               "different": sum(r["status"] == "DIFFERENT" for r in rows),
               "missing": sum(r["status"] == "MISSING" for r in rows),
               "not_reproduced": len(not_reproduced)}
    jtext = json.dumps({"summary": summary, "outputs": rows, "not_reproduced": sorted(not_reproduced)},
                       indent=2, ensure_ascii=True) + "\n"
    lines = ["# Capsule verification", "",
             "DIFFERENT means the bytes of the produced file differ from the frozen file. "
             "This check does not judge why.", ""]
    if not rows:
        lines += ["Nothing was checked: no output names a `produced_at`.", ""]
    else:
        lines += ["| Frozen file | Produced at | Result |", "|---|---|---|"]
        lines += [f"| {md(r['file'])} | {md(r['produced_at'])} | {r['status']} |" for r in rows]
        lines.append("")
        lines.append(f"{summary['match']} of {summary['checked']} checked outputs match.")
        lines.append("")
    if not_reproduced:
        lines.append("Not reproduced by this capsule (no `produced_at`):")
        lines += [f"- {md(f)}" for f in sorted(not_reproduced)]
        lines.append("")
    mtext = "\n".join(lines) + "\n"
    try:
        jb, mb = jtext.encode("utf-8"), mtext.encode("utf-8")
        res = cap / "results"
        res.mkdir(exist_ok=True)
        (res / "verification.json").write_bytes(jb)
        (res / "verification.md").write_bytes(mb)
    except (OSError, UnicodeError) as e:
        print(f"error: results cannot be written: {e}", file=sys.stderr)
        return 2
    print(f"verification: {summary['match']} of {summary['checked']} checked outputs match "
          f"({summary['different']} different, {summary['missing']} missing, "
          f"{summary['not_reproduced']} not reproduced)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
