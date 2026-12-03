#!/usr/bin/env python3
"""
Deterministic half of /consistency-check: scope, result validation and the report.

The skill dispatches one analyst sub-agent per dimension (terminology, statistics,
framing). This script, not a model, resolves what is in scope, checks what the
analysts wrote and renders the report. It calls no model and never writes to a draft,
a gold standard or the reference library.

  plan     Resolve papers, drafts, canonical sources and dimensions, verify every path,
           write <run_dir>/plan.json and print a readable summary. Exit 2 on any input
           problem (fewer than two papers with drafts, unknown paper id, missing path,
           malformed config entry). Clears the run folder's earlier plan, results and
           findings first.
  check    Confirm each quoted value appears in the draft it is attributed to (flagged, never dropped),
           validate every expected result file, each one whole or not at all, and write
           <run_dir>/findings.json. Exit 1 if any expected dimension is missing or invalid.
           The findings file still holds the dimensions that did pass, and names the others
           as not run. Clears its own earlier output first.
  report   Render the Markdown report from findings.json to papers/consistency_check_<date>.md
           and, with --focus, a copy filtered to one paper under papers/<id>/reviews/. An
           existing report is never overwritten: -2, -3 ... is appended.

Run folder: outputs/consistency_check/<YYYY-MM-DD>/  (plan.json, results/<dimension>.json,
findings.json). Config: research-config.yml, key `consistency.canonical_sources`.

Usage:
    python3 scripts/audit/consistency_check.py plan [paper-id] [--terms] [--stats] [--all]
        [--draft paper-id=path ...] [--converted paper-id=path ...] [--date YYYY-MM-DD]
    python3 scripts/audit/consistency_check.py check --run-dir <run_dir>
    python3 scripts/audit/consistency_check.py report --run-dir <run_dir> [--focus paper-id] [--date YYYY-MM-DD]
All take --root DIR (project root; default: two levels above this file).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import unicodedata
from datetime import date
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - PyYAML is in requirements.txt
    yaml = None

DEFAULT_ROOT = Path(__file__).resolve().parent.parent.parent
CONFIG_NAME = "research-config.yml"
RUN_BASE = Path("outputs") / "consistency_check"

DIMENSIONS = ("terminology", "statistics", "framing")
COVERS = ("terminology", "statistics", "both")
SEVERITIES = ("high", "medium", "low")
SEVERITY_RANK = {s: i for i, s in enumerate(SEVERITIES)}
DRAFT_EXTS = (".md", ".docx", ".pdf")
ID_PREFIX = {"terminology": "T", "statistics": "S", "framing": "F"}
# tier, model alias, effort: the same mapping as .claude/lib/model-policy.mjs (a test compares).
ANALYST_ROUTE = {
    "terminology": ("produce", "sonnet", "medium"),
    "statistics": ("critique", "opus", "high"),
    "framing": ("critique", "opus", "high"),
}
IGNORED_FILES = {".gitkeep", ".DS_Store"}
KEY_TERMS_SOURCE = "domain.key_terms"
LINE_SEPARATORS = {"\u2028": "\\u2028", "\u2029": "\\u2029", "\u0085": "\\u0085"}
LIMIT_NOTE = ("Known limit: each analyst reads every draft in one pass; there is no chunking. "
              "A portfolio too large for one pass is not handled.")


class Fail(Exception):
    """A problem to report; `lines` are printed one per line, then exit `code`."""

    def __init__(self, *lines, code=2):
        super().__init__("; ".join(lines))
        self.lines = list(lines)
        self.code = code


# ------------------------------------------------------------------ helpers --

def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")


def rel(path: Path, root: Path) -> str:
    """Root-relative POSIX path when the file is under the root, else the absolute path."""
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def size_of(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def one_line(text: str) -> str:
    """Collapse any whitespace run, including U+2028/2029/0085, to one space."""
    return re.sub(r"[\s\u2028\u2029\u0085]+", " ", str(text)).strip()


def quote(text: str) -> str:
    """A value as a JSON string: one line, newlines escaped, line separators escaped.

    Text in the report comes from drafts and analysts, so it is rendered as an escaped
    string and cannot open a heading or a list item."""
    s = json.dumps(str(text), ensure_ascii=False)
    for ch, esc in LINE_SEPARATORS.items():
        s = s.replace(ch, esc)
    return s


NORMALISATION_TEXT = (
    "Unicode NFKC; soft hyphens removed; curly single and double quotes made straight; the dash and "
    "minus family (U+2010 to U+2015, U+2212) made `-`; footnote references of the form `[^label]` removed; "
    "a backslash escaping a punctuation character removed; `*`, `_` and backticks removed; every whitespace "
    "run (line breaks, U+00A0, U+2028, U+2029, U+0085 included) collapsed to one space; case-folded. "
    "A value matches only as whole text: the character before and after it may not continue a word or "
    "number, and a digit run may not be the middle of a longer number such as 1,204 or 0.051. "
    "No fuzzy matching, no thousands-separator folding, no de-hyphenation across line breaks, no table parsing.")

_QUOTES = {"\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'",
           "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u201f": '"'}
_DASHES = {chr(c): "-" for c in (*range(0x2010, 0x2016), 0x2212)}
_FOLD = str.maketrans({**_QUOTES, **_DASHES, "\u00ad": None})


def normalise(text: str) -> str:
    """The only normalisation applied, on both sides, before a quoted value is looked up in a draft.

    Unicode NFKC; soft hyphens removed; curly quotes to straight; the dash and minus family
    (U+2010 to U+2015, U+2212) to `-`; footnote references `[^label]` removed; a backslash that
    escapes a punctuation character removed; `*`, `_` and backticks removed; every whitespace run
    (line breaks, U+00A0, U+2028, U+2029, U+0085 included) collapsed to one space; case-folded.
    Nothing else: no thousands-separator folding, no de-hyphenation, no table parsing, no fuzzy match."""
    s = unicodedata.normalize("NFKC", str(text)).translate(_FOLD)
    s = re.sub(r"\[\^[^\]\s]+\]", "", s)
    s = re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", s)
    s = re.sub(r"[*_`]", "", s)
    s = re.sub(r"[\s\u00a0\u2028\u2029\u0085]+", " ", s).strip()
    return s.casefold()


def quote_in(value: str, normalised_text: str) -> bool:
    """Whole-text match of the normalised value in the normalised draft text, at any occurrence.

    A value that starts or ends with a letter or digit must not continue a word or number on that
    side; a digit run may not sit inside a longer number (1,204 or 0.051). A full stop after the
    value still matches."""
    v = normalise(value)
    if not v:
        return False
    t, n, i = normalised_text, len(v), normalised_text.find(v)
    while i != -1:
        j = i + n
        ok = True
        if v[0].isalnum() and i > 0 and t[i - 1].isalnum():
            ok = False
        if ok and v[-1].isalnum() and j < len(t) and t[j].isalnum():
            ok = False
        if ok and v[0].isdigit() and i >= 2 and t[i - 1] in ".," and t[i - 2].isdigit():
            ok = False
        if ok and v[-1].isdigit() and j + 1 < len(t) and t[j] in ".," and t[j + 1].isdigit():
            ok = False
        if ok:
            return True
        i = t.find(v, i + 1)
    return False


_MD_SPECIAL = set("`*_[]")


def md(text: str) -> str:
    """Free text as inert text in Markdown, for fields rendered inline after a fixed prefix: one
    line; backslash, backtick, `*`, `_`, `[` and `]` backslash-escaped; `<` as `&lt;`, `&` as
    `&amp;`. So links, images, tags, emphasis and code do not render, while full stops, brackets,
    hyphens and digits stay readable. `|` is escaped by `cell`, for table cells."""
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


def code(text: str) -> str:
    """Identifiers and paths: a code span, or escaped text when the text itself holds a backtick."""
    s = one_line(text)
    return md(s) if "`" in s else "`" + s.replace("|", "\\|") + "`"


def cell(text: str) -> str:
    return md(text).replace("|", "\\|")


def parse_date(text: str | None) -> str:
    if text is None:
        return date.today().isoformat()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        raise Fail(f"--date must be YYYY-MM-DD, got {text!r}")
    try:
        date.fromisoformat(text)
    except ValueError:
        raise Fail(f"--date is not a real date: {text!r}")
    return text


def pair(text: str, flag: str) -> tuple[str, str]:
    pid, sep, value = text.partition("=")
    if not sep or not pid.strip() or not value.strip():
        raise Fail(f"{flag} needs paper-id=path, got {text!r}")
    return pid.strip(), value.strip()


def resolve_path(root: Path, text: str) -> Path:
    p = Path(os.path.expanduser(text))
    return p if p.is_absolute() else root / p


# ------------------------------------------------------------------- config --

def load_config(root: Path) -> tuple[dict, bool]:
    """(config mapping, file found). A missing file is an empty config."""
    path = root / CONFIG_NAME
    if not path.is_file():
        return {}, False
    if yaml is None:
        raise Fail("PyYAML is not installed (pip install -r requirements.txt)")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError) as e:
        raise Fail(f"{CONFIG_NAME} cannot be read: {one_line(e)}")
    if data is None:
        return {}, True
    if not isinstance(data, dict):
        raise Fail(f"{CONFIG_NAME} must be a mapping at the top level")
    return data, True


def parse_canonical(cfg: dict) -> tuple[list[dict], list[str]]:
    """The configured canonical-source entries (path text, covers, note) and any errors."""
    errors: list[str] = []
    block = cfg.get("consistency")
    if block is None:
        return [], errors
    if not isinstance(block, dict):
        return [], ["consistency must be a mapping with a canonical_sources list"]
    for key in block:
        if key != "canonical_sources":
            errors.append(f"consistency.{key} is not a known key (only canonical_sources)")
    raw = block.get("canonical_sources")
    if raw is None:
        return [], errors
    if not isinstance(raw, list):
        return [], errors + ["consistency.canonical_sources must be a list"]
    entries = []
    for i, item in enumerate(raw, 1):
        where = f"consistency.canonical_sources[{i}]"
        if isinstance(item, str):
            if not item.strip():
                errors.append(f"{where}: empty path")
                continue
            entries.append({"path": item.strip(), "covers": "both", "note": ""})
        elif isinstance(item, dict):
            bad = sorted(str(k) for k in item if k not in ("path", "covers", "note"))
            if bad:
                errors.append(f"{where}: unknown key(s) {', '.join(bad)} (allowed: path, covers, note)")
            path = item.get("path")
            if not isinstance(path, str) or not path.strip():
                errors.append(f"{where}: path is required and must be a non-empty string")
                continue
            covers = item.get("covers", "both")
            covers_n = covers.strip().lower() if isinstance(covers, str) else None
            if covers_n not in COVERS:
                errors.append(f"{where}: covers must be one of {', '.join(COVERS)}, got {covers!r}")
                continue
            note = item.get("note", "")
            if note is None:
                note = ""
            if not isinstance(note, str):
                errors.append(f"{where}: note must be a string")
                continue
            if not bad:
                entries.append({"path": path.strip(), "covers": covers_n, "note": note.strip()})
        else:
            errors.append(f"{where}: must be a path string or a mapping, got {type(item).__name__}")
    return entries, errors


def parse_key_terms(cfg: dict) -> tuple[list[str], list[str]]:
    domain = cfg.get("domain")
    if domain is None:
        return [], []
    if not isinstance(domain, dict):
        return [], ["domain must be a mapping"]
    raw = domain.get("key_terms")
    if raw is None:
        return [], []
    if not isinstance(raw, list) or not all(isinstance(t, str) for t in raw):
        return [], ["domain.key_terms must be a list of strings"]
    return [t.strip() for t in raw if t.strip()], []


# ------------------------------------------------------------------- papers --

def list_papers(root: Path) -> list[str]:
    papers = root / "papers"
    if not papers.is_dir():
        raise Fail(f"no papers/ folder under {root}")
    return sorted(d.name for d in papers.iterdir() if d.is_dir() and (d / "STATUS.md").is_file())


def draft_files(paper_dir: Path) -> list[Path]:
    drafts = paper_dir / "drafts"
    if not drafts.is_dir():
        return []
    out = []
    for p in drafts.iterdir():
        if (p.is_file() and not p.name.startswith(("~$", ".")) and p.suffix.lower() in DRAFT_EXTS
                and p.stat().st_size > 0):
            out.append(p)
    return out


def newest(files: list[Path]) -> Path:
    """Newest modification time; a tie goes to the later file name. Version numbers in file
    names are not parsed: the author can swap the draft at the confirmation."""
    return max(files, key=lambda p: (p.stat().st_mtime_ns, p.name))


def choose_draft(files: list[Path]) -> Path | None:
    md = [p for p in files if p.suffix.lower() == ".md"]
    if md:
        return newest(md)
    other = [p for p in files if p.suffix.lower() in (".docx", ".pdf")]
    return newest(other) if other else None


def has_gold_standard(paper_dir: Path) -> bool:
    """A non-empty gold_standard/: at least one file that is not a placeholder, a dotfile or cache."""
    gs = paper_dir / "gold_standard"
    if not gs.is_dir():
        return False
    for p in gs.rglob("*"):
        parts = p.relative_to(gs).parts
        if p.is_file() and p.name not in IGNORED_FILES and not any(x.startswith(".") or x == "__pycache__" for x in parts):
            return True
    return False


# --------------------------------------------------------------------- plan --

def has_results(d: Path) -> bool:
    res = d / "results"
    return (d / "findings.json").exists() or (res.is_dir() and any(res.glob("*.json")))


def choose_run_dir(root: Path, day: str) -> tuple[str, str]:
    """The dated run folder, or the next free <date>-2, <date>-3 ... when the dated one already
    holds analyst results or a findings file (an earlier run is never overwritten). A folder with
    only plan.json is reused and cleared."""
    for n in range(1, 1000):
        name = day if n == 1 else f"{day}-{n}"
        d = root / RUN_BASE / name
        if not has_results(d):
            if n == 1:
                return rel(d, root), (f"{name} is new or holds only an earlier plan, so it is used (and cleared)"
                                      if d.exists() else f"{name} is new")
            return rel(d, root), (f"{day} already holds results or findings from an earlier run; "
                                  f"using {name} so they are kept")
    raise Fail(f"no free run folder for {day} under {RUN_BASE.as_posix()}/")


def build_plan(root: Path, focus: str | None, flags: dict, overrides: list[str],
               converted: list[str], day: str) -> dict:
    errors: list[str] = []
    cfg, cfg_found = load_config(root)
    entries, cerrs = parse_canonical(cfg)
    key_terms, kerrs = parse_key_terms(cfg)
    errors += cerrs + kerrs

    ids = list_papers(root)
    if focus is not None and focus not in ids:
        errors.append(f"unknown paper id {focus!r} (papers with a STATUS.md: {', '.join(ids) or 'none'})")

    over: dict[str, Path] = {}
    for text in overrides:
        pid, path = pair(text, "--draft")
        if pid not in ids:
            errors.append(f"--draft: unknown paper id {pid!r}")
            continue
        p = resolve_path(root, path)
        if not p.is_file():
            errors.append(f"--draft {pid}: file not found: {path}")
        elif p.suffix.lower() not in DRAFT_EXTS:
            errors.append(f"--draft {pid}: must be .md, .docx or .pdf: {path}")
        else:
            over[pid] = p
    conv: dict[str, Path] = {}
    for text in converted:
        pid, path = pair(text, "--converted")
        if pid not in ids:
            errors.append(f"--converted: unknown paper id {pid!r}")
            continue
        p = resolve_path(root, path)
        if not p.is_file():
            errors.append(f"--converted {pid}: file not found: {path}")
        elif p.suffix.lower() != ".md":
            errors.append(f"--converted {pid}: must be the Markdown file doc_to_md.py printed: {path}")
        else:
            conv[pid] = p

    papers, skipped = [], []
    for pid in ids:
        pdir = root / "papers" / pid
        files = draft_files(pdir)
        chosen = over.get(pid) or choose_draft(files)
        if chosen is None:
            skipped.append({"paper_id": pid, "reason": "no draft in drafts/ (.md, .docx or .pdf)"})
            continue
        needs = chosen.suffix.lower() != ".md"
        if pid in conv and not needs:
            errors.append(f"--converted {pid}: the draft is already Markdown")
        read = chosen if not needs else conv.get(pid)
        newer = sorted(p.name for p in files if p != chosen and p.stat().st_mtime_ns > chosen.stat().st_mtime_ns)
        papers.append({
            "paper_id": pid, "draft": rel(chosen, root), "read_path": rel(read, root) if read else None,
            "read_sha256": sha256_file(read) if read else None,
            "needs_conversion": needs and read is None, "chosen_by": "override" if pid in over else "newest",
            "candidates": sorted(p.name for p in files), "newer_not_chosen": newer,
        })
    for pid in conv:
        if pid not in {p["paper_id"] for p in papers}:
            errors.append(f"--converted {pid}: that paper has no draft")

    if focus in ids and focus not in {p["paper_id"] for p in papers}:
        errors.append(f"paper {focus!r} has no draft to check")
    if len(papers) < 2:
        why = "; ".join(f"{s['paper_id']}: {s['reason']}" for s in skipped) or "none listed"
        errors.append(f"/consistency-check needs two or more papers with a draft; found {len(papers)}"
                      f" (skipped: {why})")

    # canonical sources
    canonical = []
    for e in entries:
        p = resolve_path(root, e["path"])
        if not p.exists():
            errors.append(f"canonical source not found: {e['path']}")
            continue
        canonical.append({**e, "path": rel(p, root), "origin": "configured", "paper_id": None, "bytes": size_of(p)})
    # Defaults are per dimension: a configured entry covering a dimension replaces its default.
    stats_ref = "configured" if any(e["covers"] in ("statistics", "both") for e in entries) else "default"
    terms_ref = "configured" if any(e["covers"] in ("terminology", "both") for e in entries) else "default"
    not_used = []
    for pid in ids:
        if has_gold_standard(root / "papers" / pid):
            gs = root / "papers" / pid / "gold_standard"
            if stats_ref == "default":
                canonical.append({"path": rel(gs, root), "covers": "statistics",
                                  "note": f"frozen gold standard of {pid}", "origin": "default",
                                  "paper_id": pid, "bytes": size_of(gs)})
            else:
                not_used.append({"path": rel(gs, root),
                                 "reason": "a configured source covers statistics, so the default is not used"})
    if terms_ref == "configured" and key_terms:
        not_used.append({"path": "domain.key_terms",
                         "reason": "a configured source covers terminology, so the default is not used"})
    if errors:
        raise Fail(*errors)

    dims = [d for d in DIMENSIONS if
            (flags["all"] or not (flags["terms"] or flags["stats"])
             or (d == "terminology" and flags["terms"]) or (d == "statistics" and flags["stats"]))]
    run_dir, run_note = choose_run_dir(root, day)
    use_terms = key_terms if terms_ref == "default" else []
    analysts = []
    for d in dims:
        tier, model, effort = ANALYST_ROUTE[d]
        srcs = [{"path": c["path"], "covers": c["covers"], "note": c["note"], "origin": c["origin"],
                 "paper_id": c["paper_id"]} for c in canonical
                if d != "framing" and c["covers"] in (d, "both")]
        inputs = {"dimension": d,
                  "papers": [{"paper_id": p["paper_id"], "read_path": p["read_path"]} for p in papers],
                  "canonical_sources": srcs,
                  "key_terms": use_terms if d == "terminology" else []}
        analysts.append({"dimension": d, "tier": tier, "model": model, "effort": effort,
                         "result_file": f"{run_dir}/results/{d}.json", "inputs": inputs})

    sizes = []
    for p in papers:
        f = root / (p["read_path"] or p["draft"])
        sizes.append(f.stat().st_size)
    used = {s["path"] for a in analysts for s in a["inputs"]["canonical_sources"]}
    total = sum(sizes) + sum(c["bytes"] for c in canonical if c["path"] in used)
    return {
        "schema": 1, "date": day, "run_dir": run_dir, "focus": focus,
        "dimensions": dims,
        "config": {"file": CONFIG_NAME, "found": cfg_found, "statistics_reference": stats_ref,
                   "terminology_reference": terms_ref,
                   "configured_entries": len(entries), "key_terms": len(key_terms)},
        "run_folder_note": run_note, "defaults_not_used": not_used,
        "papers": papers, "skipped": skipped, "canonical": canonical,
        "analysts": analysts, "total_bytes": total,
        "ready": all(not p["needs_conversion"] for p in papers),
    }


def print_plan(plan: dict) -> None:
    out = print
    out(f"Consistency check plan, {plan['date']}")
    out(f"Run folder: {plan['run_dir']} ({plan['run_folder_note']})")
    cfg = plan["config"]
    if not cfg["found"]:
        out(f"Config: no {CONFIG_NAME}; treated as an empty canonical-source list.")
    else:
        out(f"Config: {cfg['configured_entries']} canonical source(s) in {CONFIG_NAME}.")
    out(f"Statistics reference: {cfg['statistics_reference']}"
        + (" (each paper's non-empty gold_standard/)" if cfg["statistics_reference"] == "default" else ""))
    out(f"Terminology reference: {cfg['terminology_reference']}"
        + (" (domain.key_terms)" if cfg["terminology_reference"] == "default" else ""))
    out("Scope: " + (f"{plan['focus']} against all other papers (all papers are read; findings kept for {plan['focus']})"
                     if plan["focus"] else "all papers against each other"))
    out("\nPapers and the draft chosen:")
    for p in plan["papers"]:
        how = "override" if p["chosen_by"] == "override" else "newest"
        line = f"  {p['paper_id']}: {p['draft']} ({how})"
        if p["needs_conversion"]:
            line += "  [NEEDS CONVERSION: run .claude/lib/doc_to_md.py, then plan again with --converted]"
        elif p["read_path"] != p["draft"]:
            line += f"  [read as {p['read_path']}]"
        out(line)
        if p["newer_not_chosen"]:
            out(f"      note: newer file(s) not chosen: {', '.join(p['newer_not_chosen'])}")
    for s in plan["skipped"]:
        out(f"  skipped {s['paper_id']}: {s['reason']}")
    for u in plan["defaults_not_used"]:
        out(f"Default not used: {u['path']} ({u['reason']})")
    out("\nCanonical sources:")
    if not plan["canonical"]:
        out("  none: disagreements are reported with no canonical value")
    # (each line below ends with [configured] or [default])
    for c in plan["canonical"]:
        note = f" ({c['note']})" if c["note"] else ""
        out(f"  {c['path']}  covers {c['covers']}  [{c['origin']}]{note}")
    for a in plan["analysts"]:
        d = a["dimension"]
        if d == "terminology" and plan["config"]["terminology_reference"] == "default":
            n = len(a["inputs"]["key_terms"])
            out(f"  terminology reference: domain.key_terms ({n} term(s))" if n else
                "  terminology reference: none (domain.key_terms is empty)")
    out("\nAnalysts (one general-purpose sub-agent each, run in parallel):")
    for a in plan["analysts"]:
        out(f"  {a['dimension']}: model {a['model']}, effort {a['effort']} ({a['tier']} tier) -> {a['result_file']}")
    out(f"\nTotal size to read: {plan['total_bytes']:,} bytes (drafts as read, plus the canonical sources used)")
    out(LIMIT_NOTE)
    out("Ready to dispatch: " + ("yes" if plan["ready"] else "NO, a draft still needs conversion"))


def clear_run(root: Path, run_dir: Path) -> None:
    """A stage that reruns deletes its own earlier outputs (and every later stage's)."""
    base = (root / RUN_BASE).resolve()
    if base not in run_dir.resolve().parents:
        raise Fail(f"run folder must be under {RUN_BASE.as_posix()}/: {run_dir}")
    for name in ("plan.json", "findings.json"):
        (run_dir / name).unlink(missing_ok=True)
    shutil.rmtree(run_dir / "results", ignore_errors=True)


def cmd_plan(args, root: Path) -> int:
    day = parse_date(args.date)
    flags = {"terms": args.terms, "stats": args.stats, "all": args.all}
    plan = build_plan(root, args.paper_id, flags, args.draft, args.converted, day)
    run_dir = root / plan["run_dir"]
    clear_run(root, run_dir)
    (run_dir / "results").mkdir(parents=True, exist_ok=True)
    write_json(run_dir / "plan.json", plan)
    print_plan(plan)
    return 0


# -------------------------------------------------------------------- check --

def load_plan(root: Path, run_dir: Path) -> dict:
    path = run_dir / "plan.json"
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(plan, dict) or plan.get("schema") != 1
                or not isinstance(plan.get("analysts"), list) or not isinstance(plan.get("papers"), list)):
            raise ValueError("not a plan this script wrote")
    except (OSError, ValueError) as e:
        raise Fail(f"{path} is missing or invalid ({one_line(e)}); run the plan stage first", code=1)
    return plan


def nonempty_str(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


def encodable(s: str) -> bool:
    try:
        s.encode("utf-8")
        return True
    except UnicodeEncodeError:
        return False


def text_rule(v, required: bool = True) -> str | None:
    """None when v is a usable string, else the rule it breaks (checked before anything else
    touches the value, so a wrong type can never raise)."""
    if not isinstance(v, str):
        return "must be a string"
    if required and not v.strip():
        return "is required and must be a non-empty string"
    if not encodable(v):
        return "contains a lone surrogate, which is not valid UTF-8 text"
    return None


def allowed_sources(inputs: dict, dimension: str) -> list[str]:
    """What `canonical.source` may begin with for an analyst: the path of a canonical source it was
    given (a file under a listed folder qualifies), or exactly domain.key_terms for terminology
    when the key terms were passed to it."""
    srcs = [s["path"] for s in inputs["canonical_sources"]]
    if dimension == "terminology" and inputs.get("key_terms"):
        srcs.append(KEY_TERMS_SOURCE)
    return srcs


def source_ok(source: str, allowed: list[str]) -> bool:
    for a in allowed:
        if a == KEY_TERMS_SOURCE:
            s = source.strip()
            if s == a or (s.startswith(a) and not s[len(a)].isalnum() and s[len(a)] != "_"):
                return True
        elif source.startswith(a):
            rest = source[len(a):]
            if rest == "" or rest[0] in "/:#,;( [":
                return True
    return False


def validate_result(data, dimension: str, paper_ids: set[str], allowed: list[str],
                    fname: str = "") -> tuple[list[dict], list[str]]:
    """The findings of one result file and the errors; one error rejects the whole file.

    Each error is one line naming the file, the finding index, the field and the rule, so the
    skill can hand those exact lines to the analyst on its one rerun. Every value is type-checked
    before it is compared with anything."""
    errors: list[str] = []

    def err(where: str, field: str, rule: str) -> None:
        errors.append(f"{fname}, {where}, field {field}: {rule}")

    if not isinstance(data, dict):
        return [], [f"{fname}, top level, field (the whole file): must be a JSON object"]
    extra = sorted(str(k) for k in data if k not in ("dimension", "findings"))
    if extra:
        err("top level", ", ".join(extra), "unknown top-level field(s)")
    if data.get("dimension") != dimension:
        err("top level", "dimension", f"must be {dimension!r}, got {str(data.get('dimension'))[:40]!r}")
    raw = data.get("findings")
    if not isinstance(raw, list):
        err("top level", "findings", "must be a list")
        return [], errors
    if allowed:
        names = ", ".join(allowed)
        no_source_rule = (f"must begin with the path of a canonical source given to this analyst "
                          f"({names}), then the line, row or field")
    else:
        no_source_rule = (f"must be null: the plan lists no canonical source covering {dimension}"
                          + (" and domain.key_terms is empty" if dimension == "terminology" else ""))
    clean = []
    for i, f in enumerate(raw, 1):
        w = f"finding {i}"
        if not isinstance(f, dict):
            err(w, "(the finding)", "must be an object")
            continue
        extra = sorted(str(k) for k in f if k not in ("title", "severity", "papers", "canonical", "explanation", "suggestion"))
        if extra:
            err(w, ", ".join(extra), "unknown field(s)")
        for k in ("title", "explanation"):
            r = text_rule(f.get(k))
            if r:
                err(w, k, r)
        sug = f.get("suggestion", "")
        r = text_rule(sug, required=False)
        if r:
            err(w, "suggestion", r)
            sug = ""
        sev = f.get("severity")
        if not isinstance(sev, str) or sev not in SEVERITIES:
            err(w, "severity", f"must be one of {', '.join(SEVERITIES)}, got {str(sev)[:40]!r}")
        entries = f.get("papers")
        ok_entries, seen = [], set()
        if not isinstance(entries, list) or not entries:
            err(w, "papers", "must be a non-empty list")
        else:
            for j, e in enumerate(entries, 1):
                ew = f"{w}, papers[{j}]"
                if not isinstance(e, dict):
                    err(ew, "(the entry)", "must be an object")
                    continue
                extra = sorted(str(k) for k in e if k not in ("paper_id", "value", "location"))
                if extra:
                    err(ew, ", ".join(extra), "unknown field(s)")
                pid = e.get("paper_id")
                if not isinstance(pid, str):
                    err(ew, "paper_id", "must be a string")
                elif pid not in paper_ids:
                    err(ew, "paper_id", f"{pid[:60]!r} is not a paper in the plan")
                else:
                    seen.add(pid)
                bad = False
                for k in ("value", "location"):
                    r = text_rule(e.get(k))
                    if r:
                        err(ew, k, r)
                        bad = True
                if not bad and isinstance(pid, str) and pid in paper_ids:
                    ok_entries.append({"paper_id": pid, "value": e["value"], "location": e["location"]})
        canon = f.get("canonical")
        canon_ok = None
        if canon is not None:
            if not isinstance(canon, dict) or set(canon) != {"source", "value"}:
                err(w, "canonical", "must be null or an object with exactly value and source")
            else:
                rv, rs = text_rule(canon["value"]), text_rule(canon["source"])
                if rv:
                    err(w, "canonical.value", rv)
                if rs:
                    err(w, "canonical.source", rs)
                if not rv and not rs:
                    if not source_ok(canon["source"], allowed):
                        err(w, "canonical.source" if allowed else "canonical", no_source_rule)
                    else:
                        canon_ok = {"value": canon["value"], "source": canon["source"]}
        if len(seen) < 2 and canon is None and isinstance(entries, list) and entries:
            err(w, "papers", "needs at least two papers, or one paper and a canonical value")
        if sev == "high" and canon is None:
            err(w, "severity", "high means it contradicts a canonical source, so canonical must hold a value; "
                "use medium if no source settles it")
        if sev == "medium" and canon is not None:
            err(w, "severity", "medium means no canonical source settles it, so canonical must be null; "
                "use high if it contradicts the canonical value")
        clean.append({"title": f.get("title"), "severity": sev, "papers": ok_entries, "canonical": canon_ok,
                      "explanation": f.get("explanation"), "suggestion": sug})
    return ([] if errors else clean), errors


def read_drafts(root: Path, plan: dict) -> dict[str, str]:
    """Normalised text of each paper's draft as read (the converted Markdown for Word or PDF).
    A draft that changed since the plan is refused: the analysts read the earlier text."""
    texts, errors = {}, []
    for p in plan["papers"]:
        rp = p.get("read_path")
        if not rp:
            errors.append(f"{p['paper_id']}: no Markdown to read (the draft {p['draft']} was never converted)")
            continue
        path = resolve_path(root, rp)
        try:
            raw = path.read_bytes()
        except OSError:
            errors.append(f"{p['paper_id']}: draft not found or unreadable at check time: {rp}")
            continue
        if hashlib.sha256(raw).hexdigest() != p.get("read_sha256"):
            errors.append(f"{p['paper_id']}: the draft changed since the plan ({rp}); run the plan again")
            continue
        texts[p["paper_id"]] = normalise(raw.decode("utf-8", errors="replace"))
    if errors:
        raise Fail(*errors, code=1)
    return texts


def mark_quotes(findings: list[dict], texts: dict[str, str]) -> None:
    for f in findings:
        for e in f["papers"]:
            e["quote_found"] = quote_in(e["value"], texts[e["paper_id"]])
        n = sum(e["quote_found"] for e in f["papers"])
        f["quote_check"] = "all_found" if n == len(f["papers"]) else "none_found" if n == 0 else "some_missing"


def invalid(d: str, errors: list[str]) -> dict:
    return {"status": "not_run", "reason": "invalid", "errors": errors}


def cmd_check(args, root: Path) -> int:
    run_dir = resolve_path(root, args.run_dir)
    (run_dir / "findings.json").unlink(missing_ok=True)
    plan = load_plan(root, run_dir)
    texts = read_drafts(root, plan)
    paper_ids = {p["paper_id"] for p in plan["papers"]}
    result: dict[str, dict] = {}
    failures = 0
    for a in plan["analysts"]:
        d = a["dimension"]
        rf = a["result_file"]
        path = resolve_path(root, rf)
        allowed = allowed_sources(a["inputs"], d)
        if not path.is_file():
            result[d] = {"status": "not_run", "reason": "missing", "errors": [f"no result file at {rf}"]}
            failures += 1
            continue
        pre = f"{rf}, top level, field (the whole file)"
        try:
            raw = path.read_bytes()
            data = json.loads(raw.decode("utf-8-sig"))
        except OSError as e:
            result[d] = invalid(d, [f"{pre}: cannot be read: {one_line(e.strerror or type(e).__name__)}"])
            failures += 1
            continue
        except RecursionError:
            result[d] = invalid(d, [f"{pre}: nested too deeply to read"])
            failures += 1
            continue
        except ValueError as e:
            result[d] = invalid(d, [f"{pre}: not valid JSON: {one_line(e)}"])
            failures += 1
            continue
        try:
            findings, errors = validate_result(data, d, paper_ids, allowed, rf)
        except Exception as e:  # a result file must never crash the stage
            findings, errors = [], [f"{pre}: could not be validated ({type(e).__name__})"]
        if errors:
            result[d] = invalid(d, errors)
            failures += 1
            continue
        mark_quotes(findings, texts)
        for n, f in enumerate(findings, 1):
            f["id"] = f"{ID_PREFIX[d]}{n}"
        result[d] = {"status": "ran", "result_sha256": hashlib.sha256(raw).hexdigest(), "findings": findings}
    out = {"schema": 1, "plan_sha256": sha256_file(run_dir / "plan.json"), "dimensions": result}
    write_json(run_dir / "findings.json", out)
    for d, r in result.items():
        if r["status"] == "ran":
            miss = [f for f in r["findings"] if f["quote_check"] != "all_found"]
            nq = sum(1 for f in miss for e in f["papers"] if not e["quote_found"])
            extra = f"; {len(miss)} finding(s) with a quote not found in the draft ({nq} quote(s))" if miss else ""
            print(f"{d}: ok, {len(r['findings'])} finding(s){extra}")
        else:
            print(f"{d}: NOT COMPLETED ({r['reason']})")
            for e in r["errors"][:60]:
                print(f"  - {e}")
            if len(r["errors"]) > 60:
                print(f"  - ... and {len(r['errors']) - 60} more")
    if failures:
        print(f"\n{failures} of {len(result)} dimension(s) not completed. Rerun those analysts once, "
              "passing them the error lines above; if still failing, report the dimension as not run.")
        return 1
    print(f"\nAll {len(result)} dimension(s) valid. Wrote {rel(run_dir / 'findings.json', root)}")
    return 0


# ------------------------------------------------------------------- report --

def publish(base: Path, day: str, data: bytes) -> Path:
    """Create the report with exclusive creation, so a report is never overwritten. The bytes are
    complete before the file is opened, and a failed write removes the partial file. The free-name
    search uses lexists, so a dangling symlink counts as taken, and is bounded."""
    base.mkdir(parents=True, exist_ok=True)
    for n in range(1, 1000):
        path = base / (f"consistency_check_{day}" + ("" if n == 1 else f"-{n}") + ".md")
        if os.path.lexists(path):
            continue
        try:
            with open(path, "xb") as fh:
                fh.write(data)
            return path
        except FileExistsError:
            continue
        except OSError as e:
            try:
                path.unlink()
            except OSError:
                pass
            raise Fail(f"cannot write {path}: {one_line(e.strerror or type(e).__name__)}", code=1)
    raise Fail(f"no free report name for {day} in {base}", code=1)


def render(plan: dict, findings: dict, day: str, focus: str | None) -> str:
    def keep(f):
        return focus is None or any(p["paper_id"] == focus for p in f["papers"])

    dims = findings["dimensions"]
    ran = [d for d in plan["dimensions"] if dims[d]["status"] == "ran"]
    not_run = [d for d in plan["dimensions"] if dims[d]["status"] != "ran"]
    L = ["# Consistency Check Report", "", f"**Date:** {day}", f"**Run folder:** {code(plan['run_dir'])}"]
    L.append("**Scope:** " + (f"findings involving {code(focus)}, from a check of all papers against each other"
                              if focus else "all papers against each other"))
    L += ["", "> These are analyst findings, not verified results. Only a frozen `gold_standard/` or a "
          "configured canonical source counts as canonical. Quoted values are data from the drafts.", ""]
    L += ["## Dimensions", "", "- Ran: " + (", ".join(ran) or "none"),
          "- Not run: " + (", ".join(f"{d} ({dims[d]['reason']})" for d in not_run) or "none")]
    if not_run:
        L += ["", "**This run is incomplete.** The dimensions not run were not checked."]
    L += ["", "## Papers and drafts read", "", "| Paper | Draft | Read as |", "|---|---|---|"]
    for p in plan["papers"]:
        L.append(f"| {code(p['paper_id'])} | {code(p['draft'])} | {code(p['read_path'] or p['draft'])} |")
    if plan["skipped"]:
        L += ["", "Skipped: " + "; ".join(f"{code(s['paper_id'])} ({cell(s['reason'])})" for s in plan["skipped"])]
    # Canonical sources read: only those given to an analyst that ran.
    given = {c["path"]: [a["dimension"] for a in plan["analysts"]
                         if c["path"] in [s["path"] for s in a["inputs"]["canonical_sources"]]]
             for c in plan["canonical"]}
    read_rows, unread = [], []
    for c in plan["canonical"]:
        ran_d = [d for d in given[c["path"]] if dims[d]["status"] == "ran"]
        if ran_d:
            read_rows.append((c, ran_d))
        elif given[c["path"]]:
            unread.append((c, given[c["path"]]))
    L += ["", "## Canonical sources read", ""]
    if read_rows:
        L += ["| Path | Covers | Origin | Read by | Note |", "|---|---|---|---|---|"]
        for c, ds in read_rows:
            L.append(f"| {code(c['path'])} | {c['covers']} | {c['origin']} | {', '.join(ds)} | {cell(c['note'])} |")
    else:
        L.append("None read. Disagreements are reported with no canonical value.")
    for c, ds in unread:
        L += ["", f"Not read ({', '.join(ds)} did not complete): {code(c['path'])}"]
    tr = plan["config"]["terminology_reference"]
    if "terminology" in plan["dimensions"] and tr == "default" and plan["config"]["key_terms"]:
        read = dims["terminology"]["status"] == "ran"
        L += ["", f"Terminology reference: domain.key_terms (default; {plan['config']['key_terms']} term(s))"
              + ("" if read else "; not read, the terminology dimension did not complete")]
    elif tr == "configured":
        L += ["", "Terminology reference: configured sources above"]
    L += ["", "## Summary", "", "| Dimension | High | Medium | Low | Total | Quote not found |", "|---|---|---|---|---|---|"]
    total_all = miss_all = 0
    for d in plan["dimensions"]:
        if dims[d]["status"] != "ran":
            L.append(f"| {d} | not run | not run | not run | not run | not run |")
            continue
        fs = [f for f in dims[d]["findings"] if keep(f)]
        counts = [sum(1 for f in fs if f["severity"] == s) for s in SEVERITIES]
        total_all += len(fs)
        qn = sum(f["quote_check"] != "all_found" for f in fs)
        miss_all += qn
        L.append(f"| {d} | {counts[0]} | {counts[1]} | {counts[2]} | {len(fs)} | {qn} |")
    L.append(f"| **all** | | | | **{total_all}** | **{miss_all}** |")
    if miss_all:
        L += ["", f"**{miss_all} finding(s) quote text the script could not find in the draft** "
              "(marked `[quote not found]` below). Check these first: the quote may be mistyped or "
              "paraphrased, or the analyst may have misread the draft."]
    for d in plan["dimensions"]:
        L += ["", f"## {d.capitalize()} findings", ""]
        r = dims[d]
        if r["status"] != "ran":
            L.append(f"Not run ({r['reason']}).")
            continue
        fs = sorted((f for f in r["findings"] if keep(f)), key=lambda f: SEVERITY_RANK[f["severity"]])
        if not fs:
            L.append("No findings." if focus is None else f"No findings involving {code(focus)}.")
            continue
        for f in fs:
            L += [f"### {f['id']} [{f['severity']}] {md(f['title'])}", ""]
            for p in f["papers"]:
                mark = "" if p["quote_found"] else " **[quote not found]**"
                L.append(f"- {code(p['paper_id'])}: {quote(p['value'])} ({md(p['location'])}){mark}")
            if f["canonical"]:
                L.append(f"- Canonical: {quote(f['canonical']['value'])} (source: {md(f['canonical']['source'])})")
            else:
                L.append("- Canonical: none; no canonical source settles this, and no value is preferred.")
            L.append(f"- Issue: {md(f['explanation'])}")
            if f["suggestion"].strip():
                L.append(f"- Suggested fix (a suggestion only; no draft was edited): {md(f['suggestion'])}")
            L.append("")
    L += ["", "---", "", "How quoted paper values are looked up in each draft: " + NORMALISATION_TEXT,
          "", "Canonical-source values are not checked this way, since a source may be a data file or a folder."]
    return "\n".join(L).rstrip("\n") + "\n"


def cmd_report(args, root: Path) -> int:
    day = parse_date(args.date)
    run_dir = resolve_path(root, args.run_dir)
    plan = load_plan(root, run_dir)
    fpath = run_dir / "findings.json"
    try:
        findings = json.loads(fpath.read_text(encoding="utf-8"))
        assert isinstance(findings.get("dimensions"), dict)
    except (OSError, ValueError, RecursionError, AssertionError, AttributeError):
        raise Fail(f"{fpath} is missing or invalid; run the check stage first", code=1)
    try:
        plan_hash = sha256_file(run_dir / "plan.json")
    except OSError:
        raise Fail(f"{run_dir / 'plan.json'} cannot be read", code=1)
    if findings.get("plan_sha256") != plan_hash:
        raise Fail("findings.json was made from a different plan; run the plan, analyst and check stages again", code=1)
    for a in plan["analysts"]:
        r = findings["dimensions"].get(a["dimension"])
        if not isinstance(r, dict) or r.get("status") not in ("ran", "not_run"):
            raise Fail(f"findings.json has no entry for {a['dimension']}; run the check stage again", code=1)
        if r["status"] == "ran":
            rf = resolve_path(root, a["result_file"])
            try:
                same = sha256_file(rf) == r.get("result_sha256")
            except OSError:
                same = False
            if not same:
                raise Fail(f"{a['result_file']} changed after the check stage; run the check stage again", code=1)
    if not any(r["status"] == "ran" for r in findings["dimensions"].values()):
        raise Fail("no dimension completed; there is nothing to report", code=1)
    focus = args.focus
    if focus is not None and focus not in {p["paper_id"] for p in plan["papers"]}:
        raise Fail(f"--focus: {focus!r} is not a paper in the plan", code=1)
    if plan.get("focus") and focus != plan["focus"]:
        raise Fail(f"this run was planned for {plan['focus']!r}; pass --focus {plan['focus']}", code=1)
    # Render and encode everything first: a failure here leaves no file, empty or partial.
    try:
        full = render(plan, findings, day, None).encode("utf-8")
        mine = render(plan, findings, day, focus).encode("utf-8") if focus else None
    except UnicodeEncodeError:
        raise Fail("a finding holds text that is not valid UTF-8; run the check stage again", code=1)
    path = publish(root / "papers", day, full)
    print(f"Wrote {rel(path, root)}")
    if mine is not None:
        path2 = publish(root / "papers" / focus / "reviews", day, mine)
        print(f"Wrote {rel(path2, root)}")
    return 0


# --------------------------------------------------------------------- main --

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Cross-paper consistency check: plan, check, report.")
    ap.add_argument("--root", type=Path, default=DEFAULT_ROOT, help="project root (default: this repository)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan", help="resolve scope and write plan.json")
    p.add_argument("paper_id", nargs="?", default=None)
    p.add_argument("--terms", action="store_true", help="terminology only")
    p.add_argument("--stats", action="store_true", help="statistics only")
    p.add_argument("--all", action="store_true", help="terminology, statistics and framing (the default)")
    p.add_argument("--draft", action="append", default=[], metavar="ID=PATH", help="use this draft for a paper")
    p.add_argument("--converted", action="append", default=[], metavar="ID=PATH",
                   help="the Markdown made from a .docx or .pdf draft")
    p.add_argument("--date", default=None, help="YYYY-MM-DD (default: today)")
    c = sub.add_parser("check", help="validate the analysts' result files")
    c.add_argument("--run-dir", required=True)
    r = sub.add_parser("report", help="render the Markdown report")
    r.add_argument("--run-dir", required=True)
    r.add_argument("--focus", default=None, metavar="PAPER_ID")
    r.add_argument("--date", default=None, help="YYYY-MM-DD (default: today)")
    args = ap.parse_args(argv)
    root = args.root.resolve()
    try:
        return {"plan": cmd_plan, "check": cmd_check, "report": cmd_report}[args.cmd](args, root)
    except Fail as e:
        for line in e.lines:
            print(f"error: {line}", file=sys.stderr)
        return e.code


if __name__ == "__main__":
    sys.exit(main())
