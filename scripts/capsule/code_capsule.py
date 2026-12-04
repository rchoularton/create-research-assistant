#!/usr/bin/env python3
"""
Package a paper's frozen analysis as a reproducibility capsule.

The capsule is laid out with the top-level folders a Code Ocean capsule uses (code, data,
environment, results). It is not claimed to be Code Ocean compatible: there is no Dockerfile,
no metadata.yml and no upload. It is assembled, never run, by this script.

Scripts, modules and frozen files come from the freeze tag <id>-gold-v<N>, never from the
working tree, and are copied byte for byte. Nothing rewrites a script. Path and portability
problems are reported, not fixed.

  audit  Print what a capsule would hold and what it could not: frozen files, steps, modules,
         inputs, environment, portability findings, gaps. Writes nothing.
  build  Write outputs/code_capsule/<tag>/ (<tag>-2, -3 when that folder is not empty), then
         re-hash every file written.

Both first run `check` against the tag (freeze_manifest.py). A mismatch is exit 1 and nothing
is built. Exit 2: unusable input or the paper is not frozen. Exit 3: the freeze has no
manifest and --manifest was not given.

Usage:
    python3 scripts/capsule/code_capsule.py [--root ROOT] audit PAPER_ID [--version N] [--manifest PATH]
    python3 scripts/capsule/code_capsule.py [--root ROOT] build PAPER_ID [--version N] [--manifest PATH]
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import shlex
import shutil
import tempfile
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import freeze_manifest as FM  # noqa: E402
from freeze_manifest import Fail, code, cell, md  # noqa: E402

DEFAULT_ROOT = Path(__file__).resolve().parent.parent.parent
CAPSULE_BASE = Path("outputs") / "code_capsule"
PATH_PREFIXES = ("/Users/", "/home/", "/Volumes/", "/mnt/", "/media/", "/tmp/", "/var/", "/opt/", "~/")
DRIVE = re.compile(r"^[A-Za-z]:[\\/]")
NETWORK_MODULES = ("requests", "urllib.request", "urllib3", "httpx", "aiohttp", "http.client", "socket",
                   "ftplib", "boto3", "paramiko")
LIMITS = ("Python-only dependency analysis; dynamic imports and data files a script reads are not "
          "detected; no script is rewritten; not tested on Code Ocean; Git LFS and Windows untested.")


# ------------------------------------------------------------ resolution --

def resolve_tag(root: Path, pid: str, version):
    rx = re.compile(r"^" + re.escape(pid) + r"-gold-v([1-9][0-9]*)$")
    found = []
    for name in FM.git(root, "tag", "--list", f"{pid}-gold-v*").stdout.decode("utf-8", "replace").split("\n"):
        m = rx.match(name.strip())
        if m:
            found.append(int(m.group(1)))
    if version is not None:
        if version < 1 or version not in found:
            raise Fail(f"tag {FM.tag_name(pid, version)} does not exist: the paper is not frozen at version {version}")
        return FM.tag_name(pid, version), version
    if not found:
        raise Fail(f"no tag {pid}-gold-v<N> exists: the paper is not frozen")
    return FM.tag_name(pid, max(found)), max(found)


def load_manifest(root: Path, pid: str, tag: str, version: int, manifest_arg):
    tree = FM.GitTree(root, tag)
    path = f"{FM.gold_dir(pid)}/MANIFEST.json"
    if tree.is_file(path):
        if manifest_arg:
            raise Fail(f"the freeze {tag} has its own manifest; --manifest is refused")
        raw, source = tree.read(path), "freeze"
    elif manifest_arg is None:
        raise Fail(f"the freeze {tag} has no manifest and is never edited. Build one outside it: "
                   f"freeze_manifest.py init --ref {tag}, then build --ref {tag} --out-dir DIR, "
                   f"then pass --manifest DIR/MANIFEST.json", code=3)
    else:
        p = FM.rp(root, manifest_arg)
        FM.load_json_file(p, "manifest")
        raw, source = p.read_bytes(), "external"
    m = FM.parse_json(raw, "manifest")
    problems = FM.validate_manifest(m, pid)
    if problems:
        raise Fail(*[f"manifest: {p}" for p in problems])
    if m["version"] != version or m["tag"] != tag:
        raise Fail(f"manifest is for {m['tag']}, not {tag}")
    if source == "external" and m["built"]["when"] != "after_freeze":
        raise Fail("a manifest given with --manifest must have built.when after_freeze")
    return m, raw, source


# ----------------------------------------------------------- portability --

def scan_portability(path: str, data: bytes) -> list:
    tree, _ = FM._parse(data)
    if tree is None:
        return []
    found = []

    def add(node, kind, text):
        found.append({"path": path, "line": getattr(node, "lineno", 0), "kind": kind,
                      "text": FM.one_line(text)[:120]})

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            v = node.value
            if v.startswith(PATH_PREFIXES) or DRIVE.match(v):
                add(node, "absolute_path", v)
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) \
                and node.value.id == "os" and node.attr in ("environ", "getenv"):
            add(node, "environment", f"os.{node.attr}")
        elif isinstance(node, ast.Import):
            for a in node.names:
                if any(a.name == n or a.name.startswith(n + ".") for n in NETWORK_MODULES):
                    add(node, "network_import", f"import {a.name}")
        elif isinstance(node, ast.ImportFrom) and not node.level:
            mod = node.module or ""
            if mod == "os":
                for a in node.names:
                    if a.name in ("environ", "getenv"):
                        add(node, "environment", f"from os import {a.name}")
            names = [mod] + [f"{mod}.{a.name}" for a in node.names]
            for n in names:
                if any(n == k or n.startswith(k + ".") for k in NETWORK_MODULES):
                    add(node, "network_import", f"from {mod} import " + ", ".join(a.name for a in node.names))
                    break
    return sorted(found, key=lambda f: (f["path"], f["line"], f["kind"], f["text"]))


# ------------------------------------------------------------------ plan --

def make_plan(root: Path, pid: str, tag: str, m: dict, source: str) -> dict:
    tree, work = FM.GitTree(root, tag), FM.WorkTree(root)
    gdir = FM.gold_dir(pid)
    copies, gaps, findings = {}, [], []

    def add_copy(dest, src, path, sha, n, kind):
        if dest in copies:
            if copies[dest]["sha256"] != sha:
                raise Fail(f"{path} is declared twice with different content")
            return
        copies[dest] = {"dest": dest, "src": src, "path": path, "sha256": sha, "bytes": n, "kind": kind}

    for s in m["scripts"]:
        add_copy(f"code/project/{s['path']}", tree, s["path"], s["sha256"], s["bytes"], "script")
    for x in m["modules"]:
        add_copy(f"code/project/{x['path']}", tree, x["path"], x["sha256"], x["bytes"], "module")
    for f in m["frozen_files"]:
        add_copy(f"expected/{f['file']}", tree, f"{gdir}/{f['file']}", f["sha256"], f["bytes"], "expected")
    included, external = [], []
    for x in m["inputs"]:
        if x["access"] == "external":
            external.append(x)
            continue
        p = x["path"]
        where = None
        if tree.is_file(p):
            where = tree
        elif work.is_file(p):
            got, _ = FM.hash_chunks(work.chunks(p))
            if got == x["sha256"]:
                where = work
            else:
                reason = "the working-tree copy differs from the manifest hash"
        else:
            reason = "missing from the tag and the working tree"
        if where is None:
            gaps.append({"kind": "input_left_out", "subject": p, "detail": f"left out: {reason}"})
            included.append(dict(x, location=None))
        else:
            add_copy(f"code/project/{p}", where, p, x["sha256"], x["bytes"], "input")
            included.append(dict(x, location=f"code/project/{p}"))
    for s in list(m["scripts"]) + list(m["modules"]):
        if FM.runner_for(s["path"]) == "python3":
            findings += scan_portability(s["path"], tree.read(s["path"]))
    findings.sort(key=lambda f: (f["path"], f["line"], f["kind"], f["text"]))
    for f in m["frozen_files"]:
        if f["role"] != "output":
            continue
        if f["source_script"] is None:
            gaps.append({"kind": "output_without_source_script", "subject": f["file"],
                         "detail": "no source script: this output is not reproduced"})
        elif f["produced_at"] is None:
            gaps.append({"kind": "output_without_produced_at", "subject": f["file"],
                         "detail": "no produced_at: this output is not compared"})
    for u in m["environment"]["unresolved_imports"]:
        gaps.append({"kind": "unresolved_import", "subject": u["import"], "detail": u["reason"]})
    for x in m["analysis"]["not_analysed"]:
        gaps.append({"kind": "script_not_analysed", "subject": x["path"], "detail": x["reason"]})
    for s in m["scripts"]:
        if s["runner"] != "python3":
            gaps.append({"kind": "non_python_script", "subject": s["path"],
                         "detail": "dependencies not analysed (not a Python script)"})
        if s["runner"] is None:
            gaps.append({"kind": "step_without_runner", "subject": s["path"],
                         "detail": "no runner for this file type: code/run stops here with exit 3"})
    if m["built"]["when"] == "after_freeze":
        gaps.append({"kind": "manifest_after_freeze", "subject": m["tag"],
                     "detail": f"the manifest was built after the freeze, on {m['built']['date']}: inputs not "
                               f"in the tag were hashed after the freeze and package versions are those "
                               f"installed on that date"})
    total = sum(c["bytes"] for c in copies.values())
    return {"copies": [copies[k] for k in sorted(copies)], "gaps": gaps, "findings": findings,
            "included": included, "external": external, "total_bytes": total, "source": source}


def prepare(args, root: Path):
    pid = FM.check_id(args.paper_id)
    tag, version = resolve_tag(root, pid, args.version)
    m, raw, source = load_manifest(root, pid, tag, version, args.manifest)
    lines = FM.compare_to_ref(root, tag, pid, m)
    if lines:
        for ln in lines:
            print(ln)
        raise Fail(f"the freeze at {tag} does not match its manifest; nothing is built", code=1)
    return pid, tag, version, m, raw, source, make_plan(root, pid, tag, m, source)


# ----------------------------------------------------------------- audit --

def cmd_audit(args, root: Path) -> int:
    pid, tag, version, m, raw, source, plan = prepare(args, root)
    p = print
    p(f"Audit of {tag} (manifest from the {'freeze' if source == 'freeze' else 'file given with --manifest'}, "
      f"built {m['built']['when']}). Nothing is written.")
    p("")
    p(f"Frozen files ({len(m['frozen_files'])}):")
    for f in m["frozen_files"]:
        p(f"  {f['file']}  {f['bytes']} bytes  {f['role']}")
    p(f"Skipped files, not frozen files ({len(m['skipped_files'])}): " + ", ".join(m["skipped_files"]))
    p("")
    p(f"Steps in run order ({len(m['scripts'])}):")
    for i, s in enumerate(m["scripts"], 1):
        p(f"  {i}. {s['path']}  runner {s['runner'] or 'none'}  cwd {s['cwd']}  args {s['args']}")
    p("")
    p(f"Local modules ({len(m['modules'])}):")
    for x in m["modules"]:
        p(f"  {x['path']}  imported by {', '.join(x['imported_by'])}")
    p("")
    p(f"Included inputs ({len(plan['included'])}):")
    for x in plan["included"]:
        p(f"  {x['path']}  {x['bytes']} bytes  {'copied' if x['location'] else 'LEFT OUT'}")
    p(f"External inputs ({len(plan['external'])}):")
    for x in plan["external"]:
        p(f"  {x['path']}  how to obtain: {FM.one_line(x['how_to_obtain'])}")
    p("")
    p("Environment:")
    for k in m["environment"]["packages"]:
        p(f"  {k['name']}=={k['version']} ({k['origin']})")
    for k in m["environment"]["python_path"]:
        p(f"  python path: {k}")
    for k in m["environment"]["system"]:
        p(f"  system: {FM.one_line(k)}")
    p(f"  built with Python {m['built']['python']}")
    p("")
    p(f"Portability findings ({len(plan['findings'])}):")
    for f in plan["findings"]:
        p(f"  {f['path']}:{f['line']}  {f['kind']}  {f['text']}")
    p("")
    p(f"Gaps ({len(plan['gaps'])}):")
    for g in plan["gaps"]:
        p(f"  [{g['kind']}] {g['subject']}: {FM.one_line(g['detail'])}")
    p("")
    p(f"Total size of the files that would be copied: {plan['total_bytes']} bytes.")
    p(LIMITS)
    return 0


# ----------------------------------------------------------------- build --

def bash_run(m: dict) -> str:
    q = shlex.quote
    n = len(m["scripts"])
    L = ["#!/usr/bin/env bash",
         "# Generated by code_capsule.py. Runs the capsule's steps in order, then verify.py.",
         "set -euo pipefail",
         'HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"',
         'PROJECT="$HERE/project"',
         'PP="$PROJECT"']
    for d in m["environment"]["python_path"]:
        if d != ".":
            L.append(f'PP="$PP:$PROJECT"/{q(d)}')
    L.append('export PYTHONPATH="$PP${PYTHONPATH:+:$PYTHONPATH}"')
    L.append("export PYTHONDONTWRITEBYTECODE=1")
    cleared = sorted({f["produced_at"] for f in m["frozen_files"] if f["produced_at"]})
    for pa in cleared:
        L.append(f'rm -f -- "$PROJECT"/{q(pa)}')
    for i, s in enumerate(m["scripts"], 1):
        L.append(f"printf 'Step %s of %s: %s\\n' {i} {n} {q(s['path'])}")
        if s["runner"] is None:
            L.append(f"printf 'No runner for %s: this capsule cannot run it.\\n' {q(s['path'])} >&2")
            L.append("exit 3")
            continue
        cwd = '"$PROJECT"' if s["cwd"] == "." else f'"$PROJECT"/{q(s["cwd"])}'
        args = "".join(" " + q(a) for a in s["args"])
        L.append(f'( cd {cwd} && {s["runner"]} "$PROJECT"/{q(s["path"])}{args} )')
    L.append('python3 "$HERE/verify.py"')
    return "\n".join(L) + "\n"


def data_readme(plan: dict) -> str:
    L = ["# Data", "",
         "Every input the manifest declares. Included inputs are copied under `code/project/` at their "
         "repository paths. Place any other input at the path shown, relative to `code/project/`.", ""]
    L.append("## Included")
    L.append("")
    inc = [x for x in plan["included"] if x["location"]]
    if inc:
        L.append("| Path | Location in the capsule | SHA-256 | Bytes |")
        L.append("|---|---|---|---|")
        for x in inc:
            L.append(f"| {cell(x['path'])} | {cell(x['location'])} | `{x['sha256']}` | {x['bytes']} |")
    else:
        L.append("None.")
    L.append("")
    L.append("## Left out (a gap)")
    L.append("")
    out = [x for x in plan["included"] if not x["location"]]
    if out:
        L.extend(f"- {code(x['path'])}: place it at {code('code/project/' + x['path'])}; "
                 f"expected SHA-256 `{x['sha256']}`." for x in out)
    else:
        L.append("None.")
    L.append("")
    L.append("## External")
    L.append("")
    if plan["external"]:
        for x in plan["external"]:
            extra = f" Description: {md(x['description'])}" if x["description"].strip() else ""
            L.append(f"- {code(x['path'])}: {md(x['how_to_obtain'])}. Place it at "
                     f"{code('code/project/' + x['path'])}.{extra}")
    else:
        L.append("None.")
    return "\n".join(L) + "\n"


def env_files(m: dict):
    reqs = ["# Generated from the manifest. The origin is installed (found on the machine that built "
            "the manifest) or declared (stated by the author)."]
    reqs += [f"{p['name']}=={p['version']}" for p in m["environment"]["packages"]]
    L = ["# Environment", "",
         f"Built with Python {md(m['built']['python'])}. Package versions are in `requirements.txt`.", ""]
    L.append("## System notes")
    L.append("")
    L.extend([f"- {md(s)}" for s in m["environment"]["system"]] or ["None declared."])
    L.append("")
    L.append("## Imports with no single installed distribution")
    L.append("")
    un = m["environment"]["unresolved_imports"]
    if un:
        for u in un:
            c = f" Candidates: {md(', '.join(u['candidates']))}." if u["candidates"] else ""
            L.append(f"- {code(u['import'])}: {md(u['reason'])}.{c}")
    else:
        L.append("None.")
    return "\n".join(reqs) + "\n", "\n".join(L) + "\n"


def reproducing(m: dict, plan: dict, source: str) -> str:
    L = [f"# Reproducing {md(m['paper_id'])} v{m['version']}", "",
         f"**This capsule was assembled, not run.** It holds the files of freeze {code(m['tag'])}. "
         "No script in it has been executed by the tool that built it.", "",
         "Layout follows the folder names of a Code Ocean capsule (`code`, `data`, `environment`, "
         "`results`). It is not claimed to be Code Ocean compatible: there is no Dockerfile, no "
         "`metadata.yml` and nothing is uploaded.", "",
         "## Run", "",
         "Install the packages in `environment/requirements.txt`, place any external or left-out "
         "inputs as described in `data/README.md`, then:", "",
         "```bash", "bash code/run", "```", "",
         "`code/run` runs each step in order from its working directory, then `code/verify.py`, "
         "which hashes each file a script was declared to write and compares it with the frozen "
         "copy in `expected/`. Results go to `results/verification.md` and `results/verification.json`. "
         "DIFFERENT means the bytes differ; it does not say why. Scripts with absolute paths may "
         "write outside the capsule (see the findings in `capsule.json`).", "",
         "## Gaps", ""]
    L.extend([f"- [{g['kind']}] {code(g['subject'])}: {md(g['detail'])}" for g in plan["gaps"]] or ["None."])
    L.append("")
    L.append("## Portability findings")
    L.append("")
    L.extend([f"- {code(f['path'])}:{f['line']} {f['kind']}: {md(f['text'])}" for f in plan["findings"]] or ["None."])
    L.append("")
    L.append("## Limits")
    L.append("")
    L.append(LIMITS)
    return "\n".join(L) + "\n"


def make_temp_dir(root: Path) -> Path:
    base = root / CAPSULE_BASE
    if os.path.islink(root / "outputs") or os.path.islink(base):
        raise Fail("outputs/ or outputs/code_capsule is a symlink; refusing to write through it")
    base.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(dir=str(base), prefix=".tmp-capsule-"))


def finalize_dir(root: Path, tmp: Path, tag: str) -> Path:
    """Rename the finished temporary folder to <tag>, <tag>-2, ... never onto a non-empty folder."""
    base = root / CAPSULE_BASE
    n = 1
    while True:
        d = base / (tag if n == 1 else f"{tag}-{n}")
        if not os.path.lexists(d) or (d.is_dir() and not d.is_symlink() and not any(d.iterdir())):
            try:
                os.rename(tmp, d)
                return d
            except OSError:
                if not os.path.lexists(d):
                    raise
        n += 1


def cmd_build(args, root: Path) -> int:
    pid, tag, version, m, raw, source, plan = prepare(args, root)
    cap = make_temp_dir(root)
    try:
        return build_into(args, root, cap, pid, tag, version, m, raw, source, plan)
    except BaseException:
        shutil.rmtree(cap, ignore_errors=True)
        raise


def build_into(args, root, cap, pid, tag, version, m, raw, source, plan) -> int:
    written = {}

    def dest_path(rel: str) -> Path:
        p = cap / rel
        if not str(p.resolve()).startswith(str(cap.resolve()) + os.sep):
            raise Fail(f"refusing to write outside the capsule: {rel}")
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def put(rel: str, data: bytes):
        with open(dest_path(rel), "xb") as fh:
            fh.write(data)
        written[rel] = (hashlib.sha256(data).hexdigest(), len(data))

    for c in plan["copies"]:
        h, n = hashlib.sha256(), 0
        with open(dest_path(c["dest"]), "xb") as fh:
            for chunk in c["src"].chunks(c["path"]):
                fh.write(chunk)
                h.update(chunk)
                n += len(chunk)
        if h.hexdigest() != c["sha256"]:
            raise Fail(f"{c['path']} changed while it was copied (hash differs from the manifest)", code=1)
        written[c["dest"]] = (h.hexdigest(), n)
    for s in m["scripts"]:
        (cap / "code" / "project" / s["cwd"]).mkdir(parents=True, exist_ok=True)
    put("MANIFEST.json", raw)
    put("MANIFEST.md", FM.render_md(m).encode("utf-8"))
    put("code/run", bash_run(m).encode("utf-8"))
    os.chmod(cap / "code" / "run", 0o755)
    put("code/verify.py", (Path(__file__).resolve().parent / "capsule_verify.py").read_bytes())
    put("data/README.md", data_readme(plan).encode("utf-8"))
    reqs, envr = env_files(m)
    put("environment/requirements.txt", reqs.encode("utf-8"))
    put("environment/README.md", envr.encode("utf-8"))
    put("REPRODUCING.md", reproducing(m, plan, source).encode("utf-8"))
    (cap / "results").mkdir(exist_ok=True)

    produced = {f["file"]: f for f in m["frozen_files"]}
    info = {
        "schema": 1, "paper_id": pid, "version": version, "tag": tag, "assembled_not_run": True,
        "manifest_source": source, "manifest_built": m["built"],
        "steps": [{"n": i, "path": s["path"], "args": s["args"], "cwd": s["cwd"], "runner": s["runner"]}
                  for i, s in enumerate(m["scripts"], 1)],
        "outputs": [{"file": f["file"], "expected": f"expected/{f['file']}", "sha256": f["sha256"],
                     "source_script": f["source_script"], "produced_at": f["produced_at"]}
                    for f in produced.values() if f["role"] == "output"],
        "gaps": plan["gaps"], "portability_findings": plan["findings"],
        "external_inputs": [{"path": x["path"], "how_to_obtain": x["how_to_obtain"]} for x in plan["external"]],
        "files": [{"path": k, "sha256": v[0], "bytes": v[1]} for k, v in sorted(written.items())],
        "limits": LIMITS,
    }
    cj = FM.dumps(info).encode("ascii")
    with open(cap / "capsule.json", "xb") as fh:
        fh.write(cj)
    bad = []
    for rel, (sha, _) in sorted(written.items()):
        got, _ = FM.hash_chunks(FM.WorkTree(cap).chunks(rel)) if (cap / rel).is_file() else (None, 0)
        if got != sha:
            bad.append(f"{rel}: written hash {sha[:12]}, on disk {str(got)[:12]}")
    if (cap / "capsule.json").read_bytes() != cj:
        bad.append("capsule.json: differs on disk")
    if bad:
        raise Fail(*(["re-hash after writing found a mismatch:"] + bad), code=1)
    final = finalize_dir(root, cap, tag)
    print(f"capsule written: {final.relative_to(root).as_posix()}")
    print(f"{len(written) + 1} files, {plan['total_bytes']} bytes copied; every file re-hashed and matched")
    print(f"gaps ({len(plan['gaps'])}):")
    for g in plan["gaps"]:
        print(f"  [{g['kind']}] {g['subject']}: {FM.one_line(g['detail'])}")
    print(f"portability findings: {len(plan['findings'])}")
    print("The capsule was assembled, not run.")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Code capsule: audit, build.")
    ap.add_argument("--root", type=Path, default=DEFAULT_ROOT, help="project root (default: this repository)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("audit", "build"):
        s = sub.add_parser(name)
        s.add_argument("paper_id")
        s.add_argument("--version", type=int, default=None)
        s.add_argument("--manifest", default=None)
    args = ap.parse_args(argv)
    root = args.root.resolve()
    try:
        return {"audit": cmd_audit, "build": cmd_build}[args.cmd](args, root)
    except Fail as e:
        for line in e.lines:
            print(f"error: {line}", file=sys.stderr)
        return e.code
    except OSError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
