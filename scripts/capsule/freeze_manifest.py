#!/usr/bin/env python3
"""
Freeze manifest: what a freeze holds and how it was produced.

A manifest records every frozen file with its SHA-256, the scripts that make them (in run
order), the local modules those scripts import, the inputs they read, and the environment
they need. /gold-standard writes it into the freeze before the tag; /code-capsule reads it.
The tool reads files and git objects, calls no model and rewrites no script.

  init    Write a spec skeleton that lists every frozen file with empty fields. Never overwrites.
  build   At freeze (no --ref): read the working tree, write papers/<id>/gold_standard/MANIFEST.json
          and MANIFEST.md. Refused once tag <id>-gold-v<N> exists.
          After the freeze (--ref TAG --out-dir DIR): read the frozen files, scripts and modules
          from the tag and write the two files into DIR, never inside a gold_standard folder.
  check   Validate a manifest as untrusted data, then compare every frozen file, script, module
          and included input found in REF with its recorded hash. Exit 0 clean, 1 on a mismatch
          (one line each), 2 when the manifest or the ref is unusable.

Dependency analysis covers Python scripts only (ast). Dynamic imports and data files a script
reads are not detected.

Usage:
    python3 scripts/capsule/freeze_manifest.py [--root ROOT] init PAPER_ID --out SPEC [--ref TAG]
    python3 scripts/capsule/freeze_manifest.py [--root ROOT] build PAPER_ID --version N --spec SPEC
    python3 scripts/capsule/freeze_manifest.py [--root ROOT] build PAPER_ID --version N --spec SPEC --ref TAG --out-dir DIR
    python3 scripts/capsule/freeze_manifest.py [--root ROOT] check PAPER_ID --ref REF [--manifest PATH]
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import platform
import posixpath
import re
import subprocess
import sys
import sysconfig
import tempfile
import unicodedata
from datetime import date
from pathlib import Path

DEFAULT_ROOT = Path(__file__).resolve().parent.parent.parent
SCHEMA = 1
CHUNK = 1 << 20
MAX_JSON_BYTES = 8 * 1024 * 1024
MAX_TEXT = 20000
EXCLUDED_NAMES = {"FREEZE_NOTES.md", "MANIFEST.json", "MANIFEST.md"}
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
SAFE_REF = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._/@^~{}-]*$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
PACKAGE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*==[A-Za-z0-9][A-Za-z0-9._+!-]*$")
REGULAR_MODES = ("100644", "100755")
RUNNERS = {".py": "python3", ".r": "Rscript", ".sh": "bash"}
WHENS = ("at_freeze", "after_freeze")
ACCESS = ("included", "external")
ROLES = ("output", "notes")
ORIGINS = ("installed", "declared")


class Fail(Exception):
    """A problem to report; `lines` are printed one per line on stderr, then exit `code`."""

    def __init__(self, *lines, code=2):
        super().__init__("; ".join(str(x) for x in lines))
        self.lines = [str(x) for x in lines]
        self.code = code


# ------------------------------------------------------------------ text --

def one_line(text) -> str:
    return re.sub(r"[\s\u2028\u2029\u0085]+", " ", str(text)).strip()


_MD_SPECIAL = set("`*_[]")


def md(text) -> str:
    """Free text as inert text in Markdown: one line; backslash, backtick, `*`, `_`, `[`, `]`
    backslash-escaped; `<` as `&lt;`, `&` as `&amp;`. Links, images, tags and emphasis do not
    render, while full stops, brackets and digits stay readable."""
    out = []
    for ch in one_line(text):
        if ch == "\\":
            out.append("\\\\")
        elif ch == "<":
            out.append("&lt;")
        elif ch == "&":
            out.append("&amp;")
        elif ch in _MD_SPECIAL:
            out.append("\\" + ch)
        else:
            out.append(ch)
    return "".join(out)


def join_text(*parts) -> str:
    return "; ".join(p.strip() for p in parts if p and p.strip())


def code(text) -> str:
    s = one_line(text)
    return md(s) if "`" in s else "`" + s.replace("|", "\\|") + "`"


def cell(text) -> str:
    return md(text).replace("|", "\\|")


def dumps(obj) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=True) + "\n"


# ----------------------------------------------------------------- paths --

def bad_path(s, allow_dot=False):
    """Why `s` is not a repo-relative POSIX path, or None when it is."""
    if not isinstance(s, str):
        return "is not a string"
    if s == "":
        return "is empty"
    if allow_dot and s == ".":
        return None
    try:
        s.encode("utf-8")
    except UnicodeEncodeError:
        return "is not valid text (lone surrogate)"
    if any(unicodedata.category(c) == "Cc" for c in s):
        return "contains a control character"
    if "\\" in s:
        return "contains a backslash"
    if s.startswith("/") or re.match(r"^[A-Za-z]:", s):
        return "is an absolute path"
    if s.startswith("-"):
        return "starts with '-'"
    parts = s.split("/")
    if any(p == "" for p in parts):
        return "has an empty path component"
    if any(p == ".." for p in parts):
        return "contains '..'"
    if any(p == "." for p in parts):
        return "contains '.'"
    if any(p.lower() == ".git" for p in parts):
        return "is inside .git"
    return None


def runner_for(path: str):
    return RUNNERS.get(posixpath.splitext(path)[1].lower())


def gold_dir(paper_id: str) -> str:
    return f"papers/{paper_id}/gold_standard"


def tag_name(paper_id: str, version: int) -> str:
    return f"{paper_id}-gold-v{version}"


def check_id(paper_id) -> str:
    if not isinstance(paper_id, str) or not SAFE_ID.match(paper_id):
        raise Fail(f"paper id {paper_id!r} is not a plain name (letters, digits, '.', '_', '-')")
    return paper_id


def rp(root: Path, text: str) -> Path:
    """A command-line path: absolute as given, else relative to the project root."""
    p = Path(text)
    return p if p.is_absolute() else root / p


def is_frozen_name(rel: str) -> bool:
    """Whether a path relative to gold_standard/ is a frozen file the manifest must list."""
    parts = rel.split("/")
    if any(p.startswith(".") or p == "__pycache__" for p in parts):
        return False
    return not (len(parts) == 1 and parts[0] in EXCLUDED_NAMES)


# ------------------------------------------------------------------- git --

def git(root: Path, *args, check=True):
    try:
        p = subprocess.run(["git", *args], cwd=str(root), stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    except OSError as e:
        raise Fail(f"git could not be run: {e}")
    if check and p.returncode != 0:
        raise Fail(f"git {args[0]} failed: {p.stderr.decode('utf-8', 'replace').strip()}")
    return p


def tag_exists(root: Path, tag: str) -> bool:
    return git(root, "rev-parse", "-q", "--verify", f"refs/tags/{tag}", check=False).returncode == 0


def check_ref(root: Path, ref: str) -> None:
    if not isinstance(ref, str) or not SAFE_REF.match(ref):
        raise Fail(f"ref {ref!r} is not a plain git ref")
    if git(root, "rev-parse", "-q", "--verify", f"{ref}^{{commit}}", check=False).returncode != 0:
        raise Fail(f"ref {ref!r} does not name a commit in this repository")


def head_commit(root: Path):
    p = git(root, "rev-parse", "-q", "--verify", "HEAD", check=False)
    return p.stdout.decode().strip() if p.returncode == 0 else None


def ls_tree(root: Path, ref: str) -> dict:
    """path -> (mode, oid) for every entry of the tree at ref."""
    out = git(root, "ls-tree", "-r", "-z", ref).stdout
    tree = {}
    for rec in out.split(b"\0"):
        if not rec:
            continue
        meta, _, path = rec.partition(b"\t")
        bits = meta.split()
        if len(bits) != 3:
            continue
        try:
            tree[path.decode("utf-8")] = (bits[0].decode(), bits[2].decode())
        except UnicodeDecodeError:
            continue
    return tree


def blob_chunks(root: Path, oid: str):
    try:
        proc = subprocess.Popen(["git", "cat-file", "blob", oid], cwd=str(root),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as e:
        raise Fail(f"git could not be run: {e}")
    try:
        while True:
            chunk = proc.stdout.read(CHUNK)
            if not chunk:
                break
            yield chunk
    finally:
        proc.stdout.close()
        err = proc.stderr.read()
        proc.stderr.close()
        rc = proc.wait()
    if rc != 0:
        raise Fail(f"git cat-file failed for {oid}: {err.decode('utf-8', 'replace').strip()}")


def hash_chunks(chunks):
    h = hashlib.sha256()
    n = 0
    for c in chunks:
        h.update(c)
        n += len(c)
    return h.hexdigest(), n


# --------------------------------------------------------------- sources --

class WorkTree:
    """Files read from the working tree. Symlinks and special files are never regular."""
    kind = "working_tree"

    def __init__(self, root: Path):
        self.root = root

    def _abs(self, rel: str) -> Path:
        return self.root if rel in ("", ".") else self.root / rel

    def _linked(self, rel: str) -> bool:
        cur = self.root
        for part in ([] if rel in ("", ".") else rel.split("/")):
            cur = cur / part
            if os.path.islink(cur):
                return True
        return False

    def is_file(self, rel: str) -> bool:
        p = self._abs(rel)
        return not self._linked(rel) and p.is_file()

    def is_dir(self, rel: str) -> bool:
        p = self._abs(rel)
        return not self._linked(rel) and p.is_dir()

    def exists_any(self, rel: str) -> bool:
        return os.path.lexists(self._abs(rel))

    def files_under(self, rel: str):
        """(sorted regular files as repo paths, problems) for the directory rel."""
        found, problems = [], []
        top = self._abs(rel)
        for dirpath, dirnames, filenames in os.walk(top, followlinks=False):
            d = Path(dirpath)
            for name in list(dirnames):
                if os.path.islink(d / name):
                    problems.append(f"{(d / name).relative_to(self.root).as_posix()} is a symlink")
                    dirnames.remove(name)
            for name in filenames:
                f = d / name
                r = f.relative_to(self.root).as_posix()
                if os.path.islink(f) or not f.is_file():
                    problems.append(f"{r} is a symlink or not a regular file")
                else:
                    found.append(r)
        return sorted(found), problems

    def chunks(self, rel: str):
        with open(self._abs(rel), "rb") as fh:
            while True:
                c = fh.read(CHUNK)
                if not c:
                    return
                yield c

    def read(self, rel: str) -> bytes:
        return self._abs(rel).read_bytes()


class GitTree:
    """Files read from a git ref. Only regular blobs count as files."""
    kind = "tag"

    def __init__(self, root: Path, ref: str):
        self.root, self.ref = root, ref
        self.tree = ls_tree(root, ref)

    def is_file(self, rel: str) -> bool:
        e = self.tree.get(rel)
        return e is not None and e[0] in REGULAR_MODES

    def is_dir(self, rel: str) -> bool:
        if rel in ("", "."):
            return True
        pre = rel + "/"
        return any(k.startswith(pre) for k in self.tree)

    def exists_any(self, rel: str) -> bool:
        return rel in self.tree or self.is_dir(rel)

    def files_under(self, rel: str):
        pre = "" if rel in ("", ".") else rel + "/"
        found, problems = [], []
        for k, (mode, _) in sorted(self.tree.items()):
            if not k.startswith(pre):
                continue
            if mode in REGULAR_MODES:
                found.append(k)
            else:
                problems.append(f"{k} is a symlink or not a regular file")
        return found, problems

    def chunks(self, rel: str):
        return blob_chunks(self.root, self.tree[rel][1])

    def read(self, rel: str) -> bytes:
        return b"".join(self.chunks(rel))


# ------------------------------------------------------- type validators --

def _text_problem(v):
    if not isinstance(v, str):
        return "is not a string"
    try:
        v.encode("utf-8")
    except UnicodeEncodeError:
        return "is not valid text (lone surrogate)"
    if any(unicodedata.category(c) == "Cc" for c in v):
        return "contains a control character"
    if len(v) > MAX_TEXT:
        return f"is longer than {MAX_TEXT} characters"
    return None


def t_text(v, where, pb) -> None:
    p = _text_problem(v)
    if p:
        pb.append(f"{where}: {p}")


def t_path(v, where, pb, allow_dot=False) -> None:
    p = bad_path(v, allow_dot)
    if p:
        pb.append(f"{where}: {p} (a repo-relative POSIX path is required)")


def t_enum(v, where, pb, values) -> None:
    if v not in values or not isinstance(v, str):
        pb.append(f"{where}: must be one of {', '.join(values)}")


def t_int(v, where, pb) -> None:
    if not isinstance(v, int) or isinstance(v, bool) or v < 0:
        pb.append(f"{where}: must be a non-negative integer")


def t_hex(v, where, pb) -> None:
    if not isinstance(v, str) or not HEX64.match(v):
        pb.append(f"{where}: must be a 64-character lowercase SHA-256 hex string")


def t_list(v, where, pb, item=None, **kw) -> None:
    if not isinstance(v, list):
        pb.append(f"{where}: must be a list")
        return
    if item:
        for i, x in enumerate(v):
            item(x, f"{where}[{i}]", pb, **kw)


def t_nullable(v, where, pb, item, **kw) -> None:
    if v is not None:
        item(v, where, pb, **kw)


def t_obj(v, where, pb, required=(), optional=()) -> bool:
    if not isinstance(v, dict):
        pb.append(f"{where}: must be an object")
        return False
    allowed = set(required) | set(optional)
    for k in v:
        if not isinstance(k, str) or k not in allowed:
            pb.append(f"{where}: unknown field {k!r}")
    for k in required:
        if k not in v:
            pb.append(f"{where}: missing field {k!r}")
    return True


# ------------------------------------------------------------------ spec --

OUTPUT_FIELDS = ("file", "source_script", "produced_at", "description", "note")
SCRIPT_FIELDS = ("path", "args", "cwd", "description")
INPUT_FIELDS = ("path", "access", "how_to_obtain", "description")
ENV_FIELDS = ("packages", "python_path", "system")


def load_json_file(path: Path, what: str):
    """Parse a JSON file as untrusted data; Fail(2) on anything unusable."""
    try:
        if path.is_symlink() or not path.is_file():
            raise Fail(f"{what} {path} is not a regular file")
        if path.stat().st_size > MAX_JSON_BYTES:
            raise Fail(f"{what} {path} is larger than {MAX_JSON_BYTES} bytes")
        data = path.read_bytes()
    except OSError as e:
        raise Fail(f"{what} {path} cannot be read: {e}")
    return parse_json(data, f"{what} {path}")


def parse_json(data: bytes, what: str):
    def no_const(c):
        raise ValueError(f"constant {c} is not allowed")
    try:
        return json.loads(data.decode("utf-8"), parse_constant=no_const)
    except (UnicodeDecodeError, ValueError) as e:
        raise Fail(f"{what} is not valid JSON text: {e}")
    except RecursionError:
        raise Fail(f"{what} is nested too deeply")


def spec_types(spec, pb) -> None:
    if not t_obj(spec, "spec", pb, required=("schema", "outputs"),
                 optional=("scripts", "inputs", "environment")):
        return
    if "schema" in spec and (spec["schema"] != SCHEMA or isinstance(spec["schema"], bool)):
        pb.append(f"spec.schema: must be {SCHEMA}")
    t_list(spec.get("outputs", []), "outputs", pb)
    for i, o in enumerate(spec.get("outputs", []) if isinstance(spec.get("outputs"), list) else []):
        w = f"outputs[{i}]"
        if not t_obj(o, w, pb, required=("file",), optional=OUTPUT_FIELDS[1:]):
            continue
        t_path(o.get("file"), f"{w}.file", pb)
        t_nullable(o.get("source_script"), f"{w}.source_script", pb, t_path)
        t_nullable(o.get("produced_at"), f"{w}.produced_at", pb, t_path)
        t_text(o.get("description", ""), f"{w}.description", pb)
        t_text(o.get("note", ""), f"{w}.note", pb)
    t_list(spec.get("scripts", []), "scripts", pb)
    for i, s in enumerate(spec.get("scripts", []) if isinstance(spec.get("scripts"), list) else []):
        w = f"scripts[{i}]"
        if not t_obj(s, w, pb, required=("path",), optional=SCRIPT_FIELDS[1:]):
            continue
        t_path(s.get("path"), f"{w}.path", pb)
        t_list(s.get("args", []), f"{w}.args", pb, t_text)
        t_path(s.get("cwd", "."), f"{w}.cwd", pb, allow_dot=True)
        t_text(s.get("description", ""), f"{w}.description", pb)
    t_list(spec.get("inputs", []), "inputs", pb)
    for i, x in enumerate(spec.get("inputs", []) if isinstance(spec.get("inputs"), list) else []):
        w = f"inputs[{i}]"
        if not t_obj(x, w, pb, required=("path", "access"), optional=INPUT_FIELDS[2:]):
            continue
        t_path(x.get("path"), f"{w}.path", pb)
        t_enum(x.get("access"), f"{w}.access", pb, ACCESS)
        t_text(x.get("how_to_obtain", ""), f"{w}.how_to_obtain", pb)
        t_text(x.get("description", ""), f"{w}.description", pb)
    env = spec.get("environment", {})
    if t_obj(env, "environment", pb, optional=ENV_FIELDS):
        t_list(env.get("packages", []), "environment.packages", pb, t_text)
        for j, p in enumerate(env.get("packages", []) if isinstance(env.get("packages"), list) else []):
            if isinstance(p, str) and not PACKAGE.match(p):
                pb.append(f"environment.packages[{j}]: must look like name==version")
        t_list(env.get("python_path", []), "environment.python_path", pb, t_path, allow_dot=True)
        for j, p in enumerate(env.get("python_path", []) if isinstance(env.get("python_path"), list) else []):
            if isinstance(p, str) and ":" in p:
                pb.append(f"environment.python_path[{j}]: must not contain ':'")
        t_list(env.get("system", []), "environment.system", pb, t_text)


def normalise_spec(spec: dict) -> dict:
    """Fill defaults on a spec that passed the type checks."""
    out = {"schema": SCHEMA, "outputs": [], "scripts": [], "inputs": [], "environment": {}}
    for o in spec["outputs"]:
        out["outputs"].append({"file": o["file"], "source_script": o.get("source_script"),
                               "produced_at": o.get("produced_at"),
                               "description": o.get("description", ""), "note": o.get("note", "")})
    for s in spec.get("scripts", []):
        out["scripts"].append({"path": s["path"], "args": list(s.get("args", [])),
                               "cwd": s.get("cwd", "."), "description": s.get("description", "")})
    for x in spec.get("inputs", []):
        out["inputs"].append({"path": x["path"], "access": x["access"],
                              "how_to_obtain": x.get("how_to_obtain", ""),
                              "description": x.get("description", "")})
    env = spec.get("environment", {})
    out["environment"] = {"packages": list(env.get("packages", [])),
                          "python_path": list(env.get("python_path", [])),
                          "system": list(env.get("system", []))}
    return out


def validate_spec(spec, frozen_files, script_src, input_src):
    """Check a spec against the frozen files and the files it names.

    `script_src` serves scripts, cwd and python_path directories; `input_src(path)` returns
    (source, kind) for an included input, where source may be None when nothing holds it.
    Returns (spec with defaults, expanded inputs, problems); problems empty means usable."""
    pb = []
    spec_types(spec, pb)
    if pb:
        return None, None, pb
    spec = normalise_spec(spec)

    frozen = set(frozen_files)
    seen = {}
    for i, o in enumerate(spec["outputs"]):
        w = f"outputs[{i}]"
        f = o["file"]
        if f in seen:
            pb.append(f"{w}.file: {f!r} is listed more than once (also outputs[{seen[f]}])")
        seen.setdefault(f, i)
        if f not in frozen:
            pb.append(f"{w}.file: {f!r} is not a frozen file in gold_standard/")
        if not is_frozen_name(f):
            pb.append(f"{w}.file: {f!r} is a name the manifest does not list")
    for f in sorted(frozen - set(seen)):
        pb.append(f"outputs: frozen file {f!r} has no entry")

    script_paths = [s["path"] for s in spec["scripts"]]
    seen_s = {}
    for i, s in enumerate(spec["scripts"]):
        w = f"scripts[{i}]"
        if s["path"] in seen_s:
            pb.append(f"{w}.path: {s['path']!r} is listed more than once (also scripts[{seen_s[s['path']]}])")
        seen_s.setdefault(s["path"], i)
        if not script_src.is_file(s["path"]):
            pb.append(f"{w}.path: {s['path']!r} is not a regular file (missing, a directory or a symlink)")
        if not script_src.is_dir(s["cwd"] if s["cwd"] != "." else "."):
            pb.append(f"{w}.cwd: {s['cwd']!r} is not a directory in the repository")
    produced = {}
    for i, o in enumerate(spec["outputs"]):
        w = f"outputs[{i}]"
        src, pa = o["source_script"], o["produced_at"]
        if src is None:
            if pa is not None:
                pb.append(f"{w}.produced_at: must be null when source_script is null")
            if not o["note"].strip():
                pb.append(f"{w}.note: required when source_script is null (say why there is none)")
        else:
            if src not in script_paths:
                pb.append(f"{w}.source_script: {src!r} is not listed in scripts")
            if pa is None and not o["note"].strip():
                pb.append(f"{w}.note: required when produced_at is null")
        if pa is not None:
            if pa in produced:
                pb.append(f"{w}.produced_at: {pa!r} is already used by outputs[{produced[pa]}]")
            produced.setdefault(pa, i)

    expanded = []
    seen_files = {}
    for i, x in enumerate(spec["inputs"]):
        w = f"inputs[{i}]"
        if x["access"] == "external":
            if not x["how_to_obtain"].strip():
                pb.append(f"{w}.how_to_obtain: required for an external input")
            continue
        src, kind = input_src(x["path"])
        if src is None:
            pb.append(f"{w}.path: {x['path']!r} does not exist (included inputs must exist)")
            continue
        if src.is_file(x["path"]):
            files, probs = [x["path"]], []
        elif src.is_dir(x["path"]):
            files, probs = src.files_under(x["path"])
        else:
            files, probs = [], [f"{x['path']} is a symlink or not a regular file or directory"]
        for p in probs:
            pb.append(f"{w}.path: {p} (symlinks and special files are refused)")
        if not files and not probs:
            pb.append(f"{w}.path: {x['path']!r} holds no regular files")
        for f in files:
            e = bad_path(f)
            if e:
                pb.append(f"{w}.path: {f!r} {e}")
                continue
            if f in seen_files:
                pb.append(f"{w}.path: {f!r} is already covered by inputs[{seen_files[f]}]")
                continue
            seen_files[f] = i
            expanded.append({"declared_path": x["path"], "path": f, "src": src, "from": kind,
                             "description": x["description"]})
    protected = set(script_paths) | {e["path"] for e in expanded}
    for i, o in enumerate(spec["outputs"]):
        if o["produced_at"] in protected:
            pb.append(f"outputs[{i}].produced_at: {o['produced_at']!r} is a script or an included input "
                      f"(the capsule clears produced_at files before a run)")
    for j, p in enumerate(spec["environment"]["python_path"]):
        if not script_src.is_dir(p):
            pb.append(f"environment.python_path[{j}]: {p!r} is not a directory in the repository")
    return (spec, expanded, pb) if not pb else (None, None, pb)


# ------------------------------------------------- dependency analysis --

def norm_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


class SystemResolver:
    """Standard-library and installed-distribution lookups on the running interpreter."""

    def __init__(self):
        self._map = None

    def is_stdlib(self, top: str) -> bool:
        names = getattr(sys, "stdlib_module_names", None)
        if top in sys.builtin_module_names or (names is not None and top in names):
            return True
        if names is not None:
            return False
        try:
            import importlib.util
            spec = importlib.util.find_spec(top)
        except Exception:
            return False
        if spec is None or not spec.origin:
            return False
        if spec.origin in ("built-in", "frozen"):
            return True
        origin = os.path.realpath(spec.origin)
        stdlib = os.path.realpath(sysconfig.get_paths()["stdlib"])
        return (origin.startswith(stdlib + os.sep)
                and "site-packages" not in origin and "dist-packages" not in origin)

    def _build(self) -> dict:
        import importlib.metadata as md_
        by_top, seen = {}, set()
        for dist in md_.distributions():
            try:
                name = dist.metadata["Name"]
                version = dist.version
                if not name or not version:
                    continue
                key = norm_name(name)
                if key in seen:
                    continue
                seen.add(key)
                tops = set()
                txt = dist.read_text("top_level.txt")
                if txt:
                    tops = {ln.strip() for ln in txt.splitlines() if ln.strip()}
                else:
                    for f in (dist.files or []):
                        parts = f.parts
                        first = parts[0]
                        if first.endswith((".dist-info", ".egg-info", ".data")) or first in ("__pycache__", ".."):
                            continue
                        tops.add(first if len(parts) > 1 else first.split(".")[0])
                for t in tops:
                    by_top.setdefault(t, []).append((name, version))
            except Exception:
                continue
        return by_top

    def distributions(self, top: str) -> list:
        if self._map is None:
            self._map = self._build()
        return sorted(set(self._map.get(top, [])))


def _read_source(src, rel):
    try:
        return src.read(rel)
    except (OSError, Fail):
        return None


def _parse(data: bytes):
    try:
        return ast.parse(data), None
    except SyntaxError as e:
        return None, f"syntax error at line {e.lineno}"
    except (ValueError, RecursionError, MemoryError) as e:
        return None, f"could not be parsed ({type(e).__name__})"


def _imports(tree):
    """Yield (level, module or None, [names]) for every import in the tree."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                yield 0, a.name, []
        elif isinstance(node, ast.ImportFrom):
            yield node.level or 0, node.module, [a.name for a in node.names]


def analyse(src, scripts, python_path, resolver):
    """Follow local imports of the Python scripts. Returns modules, third-party names, notes."""
    modules, tp, not_analysed, relative_gaps = {}, {}, [], []
    py_scripts = [s for s in scripts if runner_for(s) == "python3"]
    parsed = {}

    def find_exact(parts, roots):
        for r in roots:
            base = posixpath.join(r, *parts) if r else posixpath.join(*parts)
            for cand in (base + "/__init__.py", base + ".py"):
                if src.is_file(cand):
                    return r, cand
        return None

    def with_parents(r, parts, found):
        files = []
        for j in range(1, len(parts)):
            base = posixpath.join(r, *parts[:j]) if r else posixpath.join(*parts[:j])
            init = base + "/__init__.py"
            if src.is_file(init):
                files.append(init)
        files.append(found)
        return files

    def resolve_abs(parts, roots, floor=1):
        for k in range(len(parts), floor - 1, -1):
            hit = find_exact(parts[:k], roots)
            if hit:
                return with_parents(hit[0], parts[:k], hit[1])
        return None

    for script in sorted(py_scripts):
        sdir = posixpath.dirname(script)
        roots = []
        for r in [sdir, ""] + [("" if p == "." else p) for p in python_path]:
            if r not in roots:
                roots.append(r)
        queue, done = [script], set()
        while queue:
            f = queue.pop(0)
            if f in done:
                continue
            done.add(f)
            if f not in parsed:
                data = _read_source(src, f)
                tree, why = (None, "could not be read") if data is None else _parse(data)
                parsed[f] = tree
                if tree is None:
                    not_analysed.append({"path": f, "reason": why})
            tree = parsed[f]
            if tree is None:
                continue
            fdir = posixpath.dirname(f)

            def add_local(files):
                for lf in files:
                    if lf != script:
                        modules.setdefault(lf, set()).add(f)
                    if lf not in done and lf not in queue and lf != script:
                        queue.append(lf)

            for level, module, names in _imports(tree):
                if level > 0:
                    base = fdir.split("/") if fdir else []
                    if level - 1 > len(base):
                        continue
                    base = base[:len(base) - (level - 1)]
                    parts = base + (module.split(".") if module else [])
                    files = []
                    if module:
                        hit = resolve_abs(parts, [""], floor=len(base) + 1)
                        if hit:
                            files += hit
                        else:
                            relative_gaps.append({"import": "." * level + module, "imported_by": f})
                    else:
                        init = "/".join(base + ["__init__.py"])
                        if src.is_file(init):
                            files.append(init)
                    for n in names:
                        hit = find_exact(parts + [n], [""])
                        if hit:
                            files += with_parents("", parts + [n], hit[1])
                        elif (module is None and n != "*"
                              and not src.is_file("/".join(base + ["__init__.py"]))):
                            relative_gaps.append({"import": "." * level + n, "imported_by": f})
                    add_local(files)
                    continue
                if not module:
                    continue
                parts = module.split(".")
                hit = resolve_abs(parts, roots)
                files = list(hit) if hit else []
                for n in names:
                    h2 = find_exact(parts + [n], roots)
                    if h2:
                        files += with_parents(h2[0], parts + [n], h2[1])
                if files:
                    add_local(files)
                else:
                    top = parts[0]
                    if not resolver.is_stdlib(top):
                        tp.setdefault(top, set()).add(f)
    return ({m: sorted(v) for m, v in modules.items()}, {t: sorted(v) for t, v in tp.items()},
            not_analysed, relative_gaps)


def build_environment(spec_env, tp, relative_gaps, resolver):
    packages, unresolved = {}, []
    declared = {}
    for entry in spec_env["packages"]:
        name, _, version = entry.partition("==")
        declared[norm_name(name)] = (name, version)
    for top in sorted(tp):
        if norm_name(top) in declared:
            continue
        dists = resolver.distributions(top)
        if len(dists) == 1:
            name, version = dists[0]
            key = norm_name(name)
            e = packages.setdefault(key, {"name": name, "version": version,
                                          "origin": "installed", "imports": []})
            e["imports"].append(top)
        else:
            unresolved.append({
                "import": top,
                "reason": ("no installed distribution provides this name" if not dists
                           else "several installed distributions provide this name"),
                "candidates": [f"{n}=={v}" for n, v in dists],
                "imported_by": tp[top]})
    for g in relative_gaps:
        unresolved.append({"import": g["import"],
                           "reason": "relative import does not resolve to a file in the repository",
                           "candidates": [], "imported_by": [g["imported_by"]]})
    for key, (name, version) in declared.items():
        imports = packages[key]["imports"] if key in packages else []
        packages[key] = {"name": name, "version": version, "origin": "declared", "imports": imports}
    return ([packages[k] for k in sorted(packages)],
            sorted(unresolved, key=lambda u: (u["import"], u["imported_by"])))


# -------------------------------------------------------------- manifest --

def build_manifest(root, paper_id, version, spec, expanded, frozen_src, script_src,
                   when, resolver=None, skipped=()):
    """Assemble the manifest object. All files are read from the given sources."""
    resolver = resolver or SystemResolver()
    gdir = gold_dir(paper_id)
    out_by_file = {o["file"]: o for o in spec["outputs"]}
    names = sorted(set(out_by_file) | ({"FREEZE_NOTES.md"} if frozen_src.is_file(f"{gdir}/FREEZE_NOTES.md") else set()))
    frozen = []
    for f in names:
        digest, n = hash_chunks(frozen_src.chunks(f"{gdir}/{f}"))
        o = out_by_file.get(f)
        frozen.append({"file": f, "sha256": digest, "bytes": n,
                       "role": "output" if o else "notes",
                       "source_script": o["source_script"] if o else None,
                       "produced_at": o["produced_at"] if o else None,
                       "description": o["description"] if o else "",
                       "note": o["note"] if o else ""})
    scripts = []
    for s in spec["scripts"]:
        digest, n = hash_chunks(script_src.chunks(s["path"]))
        scripts.append({"path": s["path"], "sha256": digest, "bytes": n, "args": s["args"],
                        "cwd": s["cwd"], "runner": runner_for(s["path"]),
                        "description": s["description"]})
    script_paths = [s["path"] for s in spec["scripts"]]
    mods, tp, not_analysed, rel_gaps = analyse(script_src, script_paths,
                                               spec["environment"]["python_path"], resolver)
    modules = []
    for m in sorted(mods):
        digest, n = hash_chunks(script_src.chunks(m))
        modules.append({"path": m, "sha256": digest, "bytes": n, "imported_by": mods[m]})
    for o in spec["outputs"]:
        if o["produced_at"] in mods:
            raise Fail(f"outputs {o['file']!r}: produced_at {o['produced_at']!r} is a module a script imports "
                       f"(the capsule clears produced_at files before a run)")
    inputs = []
    for e in expanded:
        digest, n = hash_chunks(e["src"].chunks(e["path"]))
        inputs.append({"declared_path": e["declared_path"], "path": e["path"], "access": "included",
                       "sha256": digest, "bytes": n, "from": e["from"], "description": e["description"]})
    for x in spec["inputs"]:
        if x["access"] == "external":
            inputs.append({"declared_path": x["path"], "path": x["path"], "access": "external",
                           "how_to_obtain": x["how_to_obtain"], "description": x["description"]})
    pkgs, unresolved = build_environment(spec["environment"], tp, rel_gaps, resolver)
    return {
        "schema": SCHEMA, "paper_id": paper_id, "version": version, "tag": tag_name(paper_id, version),
        "built": {"date": date.today().isoformat(), "when": when,
                  "python": platform.python_version(),
                  "head_commit": head_commit(root)},
        "frozen_files": frozen, "skipped_files": sorted(skipped), "scripts": scripts, "modules": modules, "inputs": inputs,
        "environment": {"packages": pkgs, "python_path": spec["environment"]["python_path"],
                        "system": spec["environment"]["system"], "unresolved_imports": unresolved},
        "analysis": {"not_analysed": sorted(not_analysed, key=lambda x: x["path"]),
                     "non_python_scripts": sorted(s for s in script_paths if runner_for(s) != "python3")},
    }


def validate_manifest(m, paper_id) -> list:
    """Problems with a manifest read from disk (untrusted data); empty means usable."""
    pb = []
    req = ("schema", "paper_id", "version", "tag", "built", "frozen_files", "skipped_files", "scripts", "modules",
           "inputs", "environment", "analysis")
    if not t_obj(m, "manifest", pb, required=req):
        return pb
    if m.get("schema") != SCHEMA or isinstance(m.get("schema"), bool):
        pb.append(f"manifest.schema: must be {SCHEMA}")
    if m.get("paper_id") != paper_id:
        pb.append(f"manifest.paper_id: is {m.get('paper_id')!r}, expected {paper_id!r}")
    ver = m.get("version")
    if not isinstance(ver, int) or isinstance(ver, bool) or ver < 1:
        pb.append("manifest.version: must be an integer of 1 or more")
    elif m.get("tag") != tag_name(paper_id, ver):
        pb.append(f"manifest.tag: must be {tag_name(paper_id, ver)!r}")
    b = m.get("built")
    if t_obj(b, "built", pb, required=("date", "when", "python", "head_commit")):
        t_text(b.get("date"), "built.date", pb)
        t_enum(b.get("when"), "built.when", pb, WHENS)
        t_text(b.get("python"), "built.python", pb)
        t_nullable(b.get("head_commit"), "built.head_commit", pb, t_text)
    t_list(m.get("frozen_files"), "frozen_files", pb)
    for i, f in enumerate(m["frozen_files"] if isinstance(m.get("frozen_files"), list) else []):
        w = f"frozen_files[{i}]"
        if t_obj(f, w, pb, required=("file", "sha256", "bytes", "role", "source_script", "produced_at",
                                     "description", "note")):
            t_path(f.get("file"), f"{w}.file", pb)
            t_hex(f.get("sha256"), f"{w}.sha256", pb)
            t_int(f.get("bytes"), f"{w}.bytes", pb)
            t_enum(f.get("role"), f"{w}.role", pb, ROLES)
            t_nullable(f.get("source_script"), f"{w}.source_script", pb, t_path)
            t_nullable(f.get("produced_at"), f"{w}.produced_at", pb, t_path)
            t_text(f.get("description"), f"{w}.description", pb)
            t_text(f.get("note"), f"{w}.note", pb)
    t_list(m.get("skipped_files"), "skipped_files", pb, t_text)
    t_list(m.get("scripts"), "scripts", pb)
    for i, s in enumerate(m["scripts"] if isinstance(m.get("scripts"), list) else []):
        w = f"scripts[{i}]"
        if t_obj(s, w, pb, required=("path", "sha256", "bytes", "args", "cwd", "runner", "description")):
            t_path(s.get("path"), f"{w}.path", pb)
            t_hex(s.get("sha256"), f"{w}.sha256", pb)
            t_int(s.get("bytes"), f"{w}.bytes", pb)
            t_list(s.get("args"), f"{w}.args", pb, t_text)
            t_path(s.get("cwd"), f"{w}.cwd", pb, allow_dot=True)
            if s.get("runner") not in (None, "python3", "Rscript", "bash"):
                pb.append(f"{w}.runner: must be python3, Rscript, bash or null")
            t_text(s.get("description"), f"{w}.description", pb)
    t_list(m.get("modules"), "modules", pb)
    for i, s in enumerate(m["modules"] if isinstance(m.get("modules"), list) else []):
        w = f"modules[{i}]"
        if t_obj(s, w, pb, required=("path", "sha256", "bytes", "imported_by")):
            t_path(s.get("path"), f"{w}.path", pb)
            t_hex(s.get("sha256"), f"{w}.sha256", pb)
            t_int(s.get("bytes"), f"{w}.bytes", pb)
            t_list(s.get("imported_by"), f"{w}.imported_by", pb, t_path)
    t_list(m.get("inputs"), "inputs", pb)
    for i, x in enumerate(m["inputs"] if isinstance(m.get("inputs"), list) else []):
        w = f"inputs[{i}]"
        if not isinstance(x, dict):
            pb.append(f"{w}: must be an object")
            continue
        if x.get("access") == "included":
            ok = t_obj(x, w, pb, required=("declared_path", "path", "access", "sha256", "bytes", "from",
                                           "description"))
            if ok:
                t_hex(x.get("sha256"), f"{w}.sha256", pb)
                t_int(x.get("bytes"), f"{w}.bytes", pb)
                t_enum(x.get("from"), f"{w}.from", pb, ("tag", "working_tree"))
        elif x.get("access") == "external":
            ok = t_obj(x, w, pb, required=("declared_path", "path", "access", "how_to_obtain", "description"))
            if ok:
                t_text(x.get("how_to_obtain"), f"{w}.how_to_obtain", pb)
        else:
            pb.append(f"{w}.access: must be one of {', '.join(ACCESS)}")
            continue
        if ok:
            t_path(x.get("declared_path"), f"{w}.declared_path", pb)
            t_path(x.get("path"), f"{w}.path", pb)
            t_text(x.get("description"), f"{w}.description", pb)
    if not pb:
        protected = ({s["path"] for s in m["scripts"]} | {x["path"] for x in m["modules"]}
                     | {x["path"] for x in m["inputs"] if x["access"] == "included"})
        for i, f in enumerate(m["frozen_files"]):
            if f["produced_at"] in protected:
                pb.append(f"frozen_files[{i}].produced_at: {f['produced_at']!r} is a script, module or "
                          f"included input")
    env = m.get("environment")
    if t_obj(env, "environment", pb, required=("packages", "python_path", "system", "unresolved_imports")):
        t_list(env.get("packages"), "environment.packages", pb)
        for i, p in enumerate(env["packages"] if isinstance(env.get("packages"), list) else []):
            w = f"environment.packages[{i}]"
            if t_obj(p, w, pb, required=("name", "version", "origin", "imports")):
                t_text(p.get("name"), f"{w}.name", pb)
                t_text(p.get("version"), f"{w}.version", pb)
                t_enum(p.get("origin"), f"{w}.origin", pb, ORIGINS)
                t_list(p.get("imports"), f"{w}.imports", pb, t_text)
                if isinstance(p.get("name"), str) and isinstance(p.get("version"), str) \
                        and not PACKAGE.match(f"{p['name']}=={p['version']}"):
                    pb.append(f"{w}: name and version do not form name==version")
        t_list(env.get("python_path"), "environment.python_path", pb, t_path, allow_dot=True)
        t_list(env.get("system"), "environment.system", pb, t_text)
        t_list(env.get("unresolved_imports"), "environment.unresolved_imports", pb)
        for i, u in enumerate(env["unresolved_imports"] if isinstance(env.get("unresolved_imports"), list) else []):
            w = f"environment.unresolved_imports[{i}]"
            if t_obj(u, w, pb, required=("import", "reason", "candidates", "imported_by")):
                t_text(u.get("import"), f"{w}.import", pb)
                t_text(u.get("reason"), f"{w}.reason", pb)
                t_list(u.get("candidates"), f"{w}.candidates", pb, t_text)
                t_list(u.get("imported_by"), f"{w}.imported_by", pb, t_path)
    an = m.get("analysis")
    if t_obj(an, "analysis", pb, required=("not_analysed", "non_python_scripts")):
        t_list(an.get("not_analysed"), "analysis.not_analysed", pb)
        for i, x in enumerate(an["not_analysed"] if isinstance(an.get("not_analysed"), list) else []):
            w = f"analysis.not_analysed[{i}]"
            if t_obj(x, w, pb, required=("path", "reason")):
                t_path(x.get("path"), f"{w}.path", pb)
                t_text(x.get("reason"), f"{w}.reason", pb)
        t_list(an.get("non_python_scripts"), "analysis.non_python_scripts", pb, t_path)
    return pb


# -------------------------------------------------------------- rendering --

def render_md(m: dict) -> str:
    L = []
    when = m["built"]["when"]
    L.append(f"# Freeze manifest: {md(m['paper_id'])} v{m['version']}")
    L.append("")
    L.append(f"Tag: {code(m['tag'])}. Built {md(m['built']['date'])} "
             f"({'at the freeze' if when == 'at_freeze' else 'after the freeze, outside it'}) "
             f"with Python {md(m['built']['python'])}. Source of truth: `MANIFEST.json`.")
    L.append("")
    L.append("## Frozen files")
    L.append("")
    L.append("| File | Role | SHA-256 | Bytes | Source script | Produced at | Description / note |")
    L.append("|---|---|---|---|---|---|---|")
    for f in m["frozen_files"]:
        extra = " / ".join(x for x in (f["description"], f["note"]) if x)
        L.append(f"| {cell(f['file'])} | {f['role']} | `{f['sha256']}` | {f['bytes']} | "
                 f"{cell(f['source_script'] or '-')} | {cell(f['produced_at'] or '-')} | {cell(extra)} |")
    L.append("")
    L.append("## Skipped files")
    L.append("")
    L.append("Dotfiles and `__pycache__` are not frozen files and are not listed above."
             + ("" if m["skipped_files"] else " None were found."))
    L.extend(f"- {code(x)}" for x in m["skipped_files"])
    L.append("")
    L.append("## Scripts (run order)")
    L.append("")
    if m["scripts"]:
        L.append("| # | Script | Runner | Args | Working directory | SHA-256 | Description |")
        L.append("|---|---|---|---|---|---|---|")
        for i, s in enumerate(m["scripts"], 1):
            args = " ".join(s["args"])
            L.append(f"| {i} | {cell(s['path'])} | {s['runner'] or 'none'} | {cell(args)} | "
                     f"{cell(s['cwd'])} | `{s['sha256']}` | {cell(s['description'])} |")
    else:
        L.append("None declared.")
    L.append("")
    L.append("## Local modules imported by the scripts")
    L.append("")
    if m["modules"]:
        L.append("| Module | SHA-256 | Imported by |")
        L.append("|---|---|---|")
        for x in m["modules"]:
            L.append(f"| {cell(x['path'])} | `{x['sha256']}` | {cell(', '.join(x['imported_by']))} |")
    else:
        L.append("None found.")
    L.append("")
    L.append("## Inputs")
    L.append("")
    if m["inputs"]:
        L.append("| Path | Access | From | SHA-256 | Bytes | How to obtain / description |")
        L.append("|---|---|---|---|---|---|")
        for x in m["inputs"]:
            if x["access"] == "included":
                L.append(f"| {cell(x['path'])} | included | {x['from']} | `{x['sha256']}` | {x['bytes']} | "
                         f"{cell(x['description'])} |")
            else:
                L.append(f"| {cell(x['path'])} | external | - | - | - | "
                         f"{cell(join_text(x['how_to_obtain'], x['description']))} |")
    else:
        L.append("None declared.")
    L.append("")
    L.append("## Environment")
    L.append("")
    env = m["environment"]
    if env["packages"]:
        for p in env["packages"]:
            L.append(f"- {code(p['name'] + '==' + p['version'])} ({p['origin']})")
    else:
        L.append("- No third-party packages recorded.")
    for p in env["python_path"]:
        L.append(f"- Python path: {code(p)}")
    for s in env["system"]:
        L.append(f"- System: {md(s)}")
    L.append("")
    L.append("## Gaps in the analysis")
    L.append("")
    an = m["analysis"]
    gaps = []
    for u in env["unresolved_imports"]:
        cand = f" Candidates: {md(', '.join(u['candidates']))}." if u["candidates"] else ""
        gaps.append(f"Unresolved import {code(u['import'])}: {md(u['reason'])}.{cand}")
    for x in an["not_analysed"]:
        gaps.append(f"Not analysed: {code(x['path'])} ({md(x['reason'])}).")
    for x in an["non_python_scripts"]:
        gaps.append(f"Dependencies of {code(x)} are not analysed (not a Python script).")
    L.extend(f"- {g}" for g in gaps) if gaps else L.append("None recorded.")
    L.append("")
    L.append("Dynamic imports and data files a script reads are not detected.")
    return "\n".join(L) + "\n"


def write_atomic(path: Path, data: bytes) -> None:
    if path.is_symlink():
        raise Fail(f"{path} is a symlink; refusing to write through it")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-manifest-")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# --------------------------------------------------------- frozen listing --

def frozen_listing(src, paper_id):
    """Relative frozen files under papers/<id>/gold_standard in a source; Fail when unusable."""
    gdir = gold_dir(paper_id)
    if not src.is_dir(gdir) or not src.exists_any(gdir):
        raise Fail(f"{gdir} does not exist in the {src.kind.replace('_', ' ')}")
    files, probs = src.files_under(gdir)
    if probs:
        raise Fail(*[f"{gdir}: {p}" for p in probs])
    rels = [f[len(gdir) + 1:] for f in files]
    return ([r for r in rels if is_frozen_name(r)],
            sorted(r for r in rels if r not in EXCLUDED_NAMES and not is_frozen_name(r)))


def say_skipped(skipped) -> None:
    if skipped:
        print(f"skipped (dotfiles and __pycache__ are not frozen files): {len(skipped)}: " + ", ".join(skipped))


# ---------------------------------------------------------------- commands --

def read_version(args) -> int:
    if args.version < 1:
        raise Fail("--version must be 1 or more")
    return args.version


def check_out_path(root: Path, text: str, flag: str) -> Path:
    """A path to write to: inside the project root, never in .git or in any gold_standard* folder."""
    raw = rp(root, text)
    try:
        resolved = raw.resolve()
        rel_parts = resolved.relative_to(root.resolve()).parts
    except ValueError:
        raise Fail(f"{flag} must be inside the project root")
    except (OSError, RuntimeError) as e:
        raise Fail(f"{flag} cannot be resolved: {e}")
    for part in list(rel_parts) + list(Path(text).parts):
        low = part.casefold()
        if low == ".git":
            raise Fail(f"{flag} must not be inside .git")
        if low.startswith("gold_standard"):
            raise Fail(f"{flag} must not be inside a gold_standard folder (frozen or archived)")
    return resolved


SPEC_FORMAT = """Spec format (JSON; follow it exactly, unknown fields are rejected):
  schema        1
  outputs       one entry per frozen file, and no other entries
    file          path relative to papers/<id>/gold_standard/
    source_script a path listed in scripts, or null (then note is required and produced_at is null)
    produced_at   repo path the script writes, or null (then note is required); unique; not a script
                  or an included input
    description   text; note   text
  scripts       in run order; each path unique, a regular file in the repo
    path          repo path;  args  list of strings (default [])
    cwd           repo directory the step runs in (default ".");  description  text
  inputs        files and directories the scripts read
    path          repo file or directory
    access        "included" (must exist; a directory is expanded to its files) or "external"
    how_to_obtain required and non-empty when access is "external";  description  text
  environment
    packages      list of "name==version";  python_path  list of repo directories (no ':')
    system        list of free-text notes
Every path is repo-relative POSIX: no absolute path, no "..", no backslash, nothing in .git, no
leading "-", no symlink. No string may hold a control character.
Dotfiles and __pycache__ in the freeze are skipped and recorded under skipped_files."""


def cmd_init(args, root: Path) -> int:
    pid = check_id(args.paper_id)
    if args.ref:
        check_ref(root, args.ref)
        src = GitTree(root, args.ref)
    else:
        src = WorkTree(root)
    rels, skipped = frozen_listing(src, pid)
    out = check_out_path(root, args.out, "--out")
    skeleton = {"schema": SCHEMA,
                "outputs": [{"file": r, "source_script": None, "produced_at": None,
                             "description": "", "note": ""} for r in sorted(rels)],
                "scripts": [], "inputs": [],
                "environment": {"packages": [], "python_path": [], "system": []}}
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError:
        raise Fail(f"{out} already exists; init never overwrites")
    except OSError as e:
        raise Fail(f"{out} cannot be created: {e}")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(dumps(skeleton))
    print(f"wrote spec skeleton: {out} ({len(rels)} frozen files listed)")
    say_skipped(skipped)
    print(SPEC_FORMAT)
    return 0


def cmd_build(args, root: Path, resolver=None) -> int:
    pid = check_id(args.paper_id)
    version = read_version(args)
    tag = tag_name(pid, version)
    spec_raw = load_json_file(rp(root, args.spec), "spec")
    after = args.ref is not None
    if after:
        if not args.out_dir:
            raise Fail("--ref needs --out-dir")
        if args.ref != tag:
            raise Fail(f"--ref must be the freeze tag {tag}")
        check_ref(root, args.ref)
        out_dir = check_out_path(root, args.out_dir, "--out-dir")
        tree = GitTree(root, args.ref)
        work = WorkTree(root)

        def input_src(path):
            if tree.exists_any(path):
                return tree, "tag"
            return (work, "working_tree") if work.exists_any(path) else (None, None)
        frozen_src = script_src = tree
    else:
        if args.out_dir:
            raise Fail("--out-dir is only for the after-freeze mode (with --ref)")
        if tag_exists(root, tag):
            raise Fail(f"tag {tag} already exists: that version is frozen and its freeze is never edited. "
                       f"Build outside it with --ref {tag} --out-dir DIR")
        work = WorkTree(root)

        def input_src(path):
            return (work, "working_tree") if work.exists_any(path) else (None, None)
        frozen_src = script_src = work
    rels, skipped = frozen_listing(frozen_src, pid)
    spec, expanded, problems = validate_spec(spec_raw, rels, script_src, input_src)
    if problems:
        raise Fail(*problems)
    gdir = gold_dir(pid)
    if not after:
        for o in spec["outputs"]:
            pa = o["produced_at"]
            if pa and work.is_file(pa):
                a, _ = hash_chunks(work.chunks(pa))
                b, _ = hash_chunks(work.chunks(f"{gdir}/{o['file']}"))
                if a != b:
                    problems.append(f"outputs {o['file']!r}: produced_at {pa!r} in the working tree differs "
                                    f"from the frozen copy (re-run the pipeline, or fix produced_at)")
        if problems:
            raise Fail(*problems)
    m = build_manifest(root, pid, version, spec, expanded, frozen_src, script_src,
                       "after_freeze" if after else "at_freeze", resolver, skipped)
    problems = validate_manifest(m, pid)
    if problems:
        raise Fail("the manifest built from this spec is not valid:", *problems)
    jtext, mtext = dumps(m).encode("ascii"), render_md(m).encode("utf-8")
    if after:
        target = out_dir
    else:
        target = root / gdir
    write_atomic(target / "MANIFEST.json", jtext)
    write_atomic(target / "MANIFEST.md", mtext)
    print(f"wrote {target / 'MANIFEST.json'}")
    print(f"wrote {target / 'MANIFEST.md'}")
    say_skipped(skipped)
    print(f"{len(m['frozen_files'])} frozen files, {len(m['scripts'])} scripts, {len(m['modules'])} modules, "
          f"{len(m['inputs'])} inputs, {len(m['environment']['unresolved_imports'])} unresolved imports")
    if not after:
        declared = [s["path"] for s in m["scripts"]] + [x["path"] for x in m["modules"]]
        p = git(root, "status", "--porcelain", "-z", "--untracked-files=all", "--", *declared, check=False)
        if p.returncode == 0:
            dirty = sorted({rec[3:].decode("utf-8", "replace") for rec in p.stdout.split(b"\0") if len(rec) > 3})
            for d in dirty:
                print(f"not committed: {d} (add it to the freeze commit)")
    return 0


def compare_to_ref(root: Path, ref: str, paper_id: str, m: dict) -> list:
    """One line per mismatch between a validated manifest and the files at ref."""
    tree = GitTree(root, ref)
    gdir = gold_dir(paper_id)
    lines = []

    def cmp(label, path, want):
        if path not in tree.tree:
            lines.append(f"{label} {path}: missing in {ref}")
            return
        if not tree.is_file(path):
            lines.append(f"{label} {path}: not a regular file in {ref}")
            return
        got, _ = hash_chunks(tree.chunks(path))
        if got != want:
            lines.append(f"{label} {path}: sha256 differs (manifest {want[:12]}, {ref} {got[:12]})")

    listed = set()
    for f in m["frozen_files"]:
        listed.add(f["file"])
        cmp("frozen file", f"{gdir}/{f['file']}", f["sha256"])
    prefix = gdir + "/"
    for k in sorted(tree.tree):
        if k.startswith(prefix) and is_frozen_name(k[len(prefix):]) and k[len(prefix):] not in listed:
            lines.append(f"frozen file {k}: in {ref} but not in the manifest")
    for s in m["scripts"]:
        cmp("script", s["path"], s["sha256"])
    for x in m["modules"]:
        cmp("module", x["path"], x["sha256"])
    for x in m["inputs"]:
        if x["access"] == "included" and x["path"] in tree.tree:
            cmp("input", x["path"], x["sha256"])
    return lines


def load_manifest_at(root: Path, ref: str, paper_id: str):
    tree = GitTree(root, ref)
    path = f"{gold_dir(paper_id)}/MANIFEST.json"
    if not tree.is_file(path):
        return None
    return parse_json(tree.read(path), f"{path} at {ref}")


def cmd_check(args, root: Path) -> int:
    pid = check_id(args.paper_id)
    check_ref(root, args.ref)
    if args.manifest:
        m = load_json_file(rp(root, args.manifest), "manifest")
    else:
        m = load_manifest_at(root, args.ref, pid)
        if m is None:
            raise Fail(f"no {gold_dir(pid)}/MANIFEST.json at {args.ref}")
    problems = validate_manifest(m, pid)
    if problems:
        raise Fail(*[f"manifest: {p}" for p in problems])
    lines = compare_to_ref(root, args.ref, pid, m)
    if lines:
        for ln in lines:
            print(ln)
        return 1
    print(f"check: ok ({len(m['frozen_files'])} frozen files, {len(m['scripts'])} scripts, "
          f"{len(m['modules'])} modules match {args.ref})")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Freeze manifest: init, build, check.")
    ap.add_argument("--root", type=Path, default=DEFAULT_ROOT, help="project root (default: this repository)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init", help="write a spec skeleton", epilog=SPEC_FORMAT,
                       formatter_class=argparse.RawDescriptionHelpFormatter)
    i.add_argument("paper_id")
    i.add_argument("--out", required=True)
    i.add_argument("--ref", default=None)
    b = sub.add_parser("build", help="write MANIFEST.json and MANIFEST.md")
    b.add_argument("paper_id")
    b.add_argument("--version", type=int, required=True)
    b.add_argument("--spec", required=True)
    b.add_argument("--ref", default=None)
    b.add_argument("--out-dir", default=None)
    c = sub.add_parser("check", help="compare a manifest with a ref")
    c.add_argument("paper_id")
    c.add_argument("--ref", required=True)
    c.add_argument("--manifest", default=None)
    args = ap.parse_args(argv)
    root = args.root.resolve()
    try:
        return {"init": cmd_init, "build": cmd_build, "check": cmd_check}[args.cmd](args, root)
    except Fail as e:
        for line in e.lines:
            print(f"error: {line}", file=sys.stderr)
        return e.code
    except OSError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
