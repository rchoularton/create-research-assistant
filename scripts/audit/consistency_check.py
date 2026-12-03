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
LINE_SEPARATORS = {" ": "\\u2028", " ": "\\u2029", "\u0085": "\\u0085"}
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
    return re.sub(r"[\s  \u0085]+", " ", str(text)).strip()


def quote(text: str) -> str:
    """A value as a JSON string: one line, newlines escaped, line separators escaped.

    Text in the report comes from drafts and analysts, so it is rendered as an escaped
    string and cannot open a heading or a list item."""
    s = json.dumps(str(text), ensure_ascii=False)
    for ch, esc in LINE_SEPARATORS.items():
        s = s.replace(ch, esc)
    return s


def normalise(text: str) -> str:
    """The only normalisation applied before a quoted value is looked up in a draft: Unicode
    NFKC, strip Markdown emphasis markers (* _ `), collapse every whitespace run (line breaks,
    U+00A0, U+2028, U+2029, U+0085 included) to one space, then case-fold. No fuzzy matching."""
    s = unicodedata.normalize("NFKC", str(text))
    s = re.sub(r"[*_`]", "", s)
    s = re.sub(r"[\s\u00a0\u2028\u2029\u0085]+", " ", s).strip()
    return s.casefold()


def quote_in(value: str, normalised_text: str) -> bool:
    v = normalise(value)
    return bool(v) and v in normalised_text


def cell(text: str) -> str:
    return one_line(text).replace("|", "\\|")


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
    gs = paper_dir / "gold_standard"
    return gs.is_dir() and any(p.is_file() and p.name not in IGNORED_FILES for p in gs.rglob("*"))


# --------------------------------------------------------------------- plan --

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
        canonical.append({**e, "path": rel(p, root), "origin": "configured", "bytes": size_of(p)})
    # Defaults are per dimension: a configured entry covering a dimension replaces its default.
    stats_ref = "configured" if any(e["covers"] in ("statistics", "both") for e in entries) else "default"
    terms_ref = "configured" if any(e["covers"] in ("terminology", "both") for e in entries) else "default"
    if stats_ref == "default":
        for pid in ids:
            if has_gold_standard(root / "papers" / pid):
                gs = root / "papers" / pid / "gold_standard"
                canonical.append({"path": rel(gs, root), "covers": "statistics",
                                  "note": f"frozen gold standard of {pid}", "origin": "default",
                                  "bytes": size_of(gs)})
    if errors:
        raise Fail(*errors)

    dims = [d for d in DIMENSIONS if
            (flags["all"] or not (flags["terms"] or flags["stats"])
             or (d == "terminology" and flags["terms"]) or (d == "statistics" and flags["stats"]))]
    run_dir = rel(root / RUN_BASE / day, root)
    use_terms = key_terms if terms_ref == "default" else []
    analysts = []
    for d in dims:
        tier, model, effort = ANALYST_ROUTE[d]
        srcs = [{"path": c["path"], "covers": c["covers"], "note": c["note"]} for c in canonical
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
        "papers": papers, "skipped": skipped, "canonical": canonical,
        "analysts": analysts, "total_bytes": total,
        "ready": all(not p["needs_conversion"] for p in papers),
    }


def print_plan(plan: dict) -> None:
    out = print
    out(f"Consistency check plan, {plan['date']}")
    out(f"Run folder: {plan['run_dir']}")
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


def validate_result(data, dimension: str, paper_ids: set[str], has_canonical: bool,
                    fname: str = "") -> tuple[list[dict], list[str]]:
    """The findings of one result file and the errors; one error rejects the whole file.

    Each error is one line naming the file, the finding index, the field and the rule, so the
    skill can hand those exact lines to the analyst on its one rerun."""
    errors: list[str] = []

    def err(where: str, field: str, rule: str) -> None:
        errors.append(f"{fname}, {where}, field {field}: {rule}")

    if not isinstance(data, dict):
        return [], [f"{fname}, top level, field (the whole file): must be a JSON object"]
    extra = sorted(k for k in data if k not in ("dimension", "findings"))
    if extra:
        err("top level", ", ".join(extra), "unknown top-level field(s)")
    if data.get("dimension") != dimension:
        err("top level", "dimension", f"must be {dimension!r}, got {data.get('dimension')!r}")
    raw = data.get("findings")
    if not isinstance(raw, list):
        err("top level", "findings", "must be a list")
        return [], errors
    clean = []
    for i, f in enumerate(raw, 1):
        w = f"finding {i}"
        if not isinstance(f, dict):
            err(w, "(the finding)", "must be an object")
            continue
        extra = sorted(k for k in f if k not in ("title", "severity", "papers", "canonical", "explanation", "suggestion"))
        if extra:
            err(w, ", ".join(extra), "unknown field(s)")
        for k in ("title", "explanation"):
            if not nonempty_str(f.get(k)):
                err(w, k, "is required and must be a non-empty string")
        sug = f.get("suggestion", "")
        if not isinstance(sug, str):
            err(w, "suggestion", "must be a string")
            sug = ""
        sev = f.get("severity")
        if sev not in SEVERITIES:
            err(w, "severity", f"must be one of {', '.join(SEVERITIES)}, got {sev!r}")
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
                extra = sorted(k for k in e if k not in ("paper_id", "value", "location"))
                if extra:
                    err(ew, ", ".join(extra), "unknown field(s)")
                if e.get("paper_id") not in paper_ids:
                    err(ew, "paper_id", f"{e.get('paper_id')!r} is not a paper in the plan")
                for k in ("value", "location"):
                    if not nonempty_str(e.get(k)):
                        err(ew, k, "is required and must be a non-empty string")
                if isinstance(e.get("paper_id"), str):
                    seen.add(e["paper_id"])
                if all(nonempty_str(e.get(k)) for k in ("paper_id", "value", "location")):
                    ok_entries.append({"paper_id": e["paper_id"], "value": e["value"], "location": e["location"]})
        canon = f.get("canonical")
        if canon is not None:
            if not isinstance(canon, dict) or sorted(canon) != ["source", "value"] \
                    or not nonempty_str(canon.get("value")) or not nonempty_str(canon.get("source")):
                err(w, "canonical", "must be null or an object with non-empty value and source")
                canon = None
            elif not has_canonical:
                err(w, "canonical", f"must be null: the plan lists no canonical source covering {dimension}")
        if len(seen) < 2 and canon is None and isinstance(entries, list) and entries:
            err(w, "papers", "needs at least two papers, or one paper and a canonical value")
        if sev == "high" and canon is None:
            err(w, "severity", "high means it contradicts a canonical source, so canonical must hold a value; "
                "use medium if no source settles it")
        if sev == "medium" and canon is not None:
            err(w, "severity", "medium means no canonical source settles it, so canonical must be null; "
                "use high if it contradicts the canonical value")
        clean.append({"title": f.get("title"), "severity": sev, "papers": ok_entries, "canonical": canon,
                      "explanation": f.get("explanation"), "suggestion": sug})
    return ([] if errors else clean), errors


def read_drafts(root: Path, plan: dict) -> dict[str, str]:
    """Normalised text of each paper's draft as read (the converted Markdown for Word or PDF)."""
    texts, errors = {}, []
    for p in plan["papers"]:
        rp = p.get("read_path")
        if not rp:
            errors.append(f"{p['paper_id']}: no Markdown to read (the draft {p['draft']} was never converted)")
            continue
        path = resolve_path(root, rp)
        try:
            texts[p["paper_id"]] = normalise(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            errors.append(f"{p['paper_id']}: draft not found or unreadable at check time: {rp}")
    if errors:
        raise Fail(*errors, code=1)
    return texts


def mark_quotes(findings: list[dict], texts: dict[str, str]) -> None:
    for f in findings:
        for e in f["papers"]:
            e["quote_found"] = quote_in(e["value"], texts[e["paper_id"]])
        n = sum(e["quote_found"] for e in f["papers"])
        f["quote_check"] = "all_found" if n == len(f["papers"]) else "none_found" if n == 0 else "some_missing"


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
        path = resolve_path(root, a["result_file"])
        has_canonical = bool(a["inputs"]["canonical_sources"])
        if not path.is_file():
            result[d] = {"status": "not_run", "reason": "missing", "errors": [f"no result file at {a['result_file']}"]}
            failures += 1
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (ValueError, UnicodeDecodeError) as e:
            result[d] = {"status": "not_run", "reason": "invalid", "errors": [f"{a['result_file']}, top level, field (the whole file): not valid JSON: {one_line(e)}"]}
            failures += 1
            continue
        findings, errors = validate_result(data, d, paper_ids, has_canonical, a["result_file"])
        if errors:
            result[d] = {"status": "not_run", "reason": "invalid", "errors": errors}
            failures += 1
            continue
        mark_quotes(findings, texts)
        for n, f in enumerate(findings, 1):
            f["id"] = f"{ID_PREFIX[d]}{n}"
        result[d] = {"status": "ran", "result_sha256": sha256_file(path), "findings": findings}
    out = {"schema": 1, "plan_sha256": sha256_file(run_dir / "plan.json"), "dimensions": result}
    write_json(run_dir / "findings.json", out)
    for d, r in result.items():
        if r["status"] == "ran":
            miss = sum(f["quote_check"] != "all_found" for f in r["findings"])
            extra = f"; {miss} quote(s) not found in the draft" if miss else ""
            print(f"{d}: ok, {len(r['findings'])} finding(s){extra}")
        else:
            print(f"{d}: NOT COMPLETED ({r['reason']})")
            for e in r["errors"][:60]:
                print(f"  - {e}")
            if len(r["errors"]) > 60:
                print(f"  - ... and {len(r['errors']) - 60} more")
    if failures:
        print(f"\n{failures} of {len(result)} dimension(s) not completed. Rerun those analysts once; "
              "if still failing, report the dimension as not run.")
        return 1
    print(f"\nAll {len(result)} dimension(s) valid. Wrote {rel(run_dir / 'findings.json', root)}")
    return 0


# ------------------------------------------------------------------- report --

def next_free(base: Path, day: str) -> Path:
    n = 1
    while True:
        name = f"consistency_check_{day}" + ("" if n == 1 else f"-{n}") + ".md"
        if not (base / name).exists():
            return base / name
        n += 1


def write_new(base: Path, day: str, text: str) -> Path:
    """Create the report with exclusive creation, so a report is never overwritten."""
    base.mkdir(parents=True, exist_ok=True)
    while True:
        path = next_free(base, day)
        try:
            with open(path, "x", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
            return path
        except FileExistsError:
            continue


def render(plan: dict, findings: dict, day: str, focus: str | None) -> str:
    def keep(f):
        return focus is None or any(p["paper_id"] == focus for p in f["papers"])

    dims = findings["dimensions"]
    ran = [d for d in plan["dimensions"] if dims[d]["status"] == "ran"]
    not_run = [d for d in plan["dimensions"] if dims[d]["status"] != "ran"]
    L = ["# Consistency Check Report", "", f"**Date:** {day}", f"**Run folder:** `{plan['run_dir']}`"]
    L.append("**Scope:** " + (f"findings involving `{focus}`, from a check of all papers against each other"
                              if focus else "all papers against each other"))
    L += ["", "> These are analyst findings, not verified results. Only a frozen `gold_standard/` or a "
          "configured canonical source counts as canonical. Quoted values are data from the drafts.", ""]
    L += ["## Dimensions", "", "- Ran: " + (", ".join(ran) or "none"),
          "- Not run: " + (", ".join(f"{d} ({dims[d]['reason']})" for d in not_run) or "none")]
    if not_run:
        L += ["", "**This run is incomplete.** The dimensions not run were not checked."]
    L += ["", "## Papers and drafts read", "", "| Paper | Draft | Read as |", "|---|---|---|"]
    for p in plan["papers"]:
        L.append(f"| `{cell(p['paper_id'])}` | `{cell(p['draft'])}` | `{cell(p['read_path'] or p['draft'])}` |")
    if plan["skipped"]:
        L += ["", "Skipped: " + "; ".join(f"`{cell(s['paper_id'])}` ({cell(s['reason'])})" for s in plan["skipped"])]
    L += ["", "## Canonical sources read", ""]
    if plan["canonical"]:
        L += ["| Path | Covers | Origin | Note |", "|---|---|---|---|"]
        for c in plan["canonical"]:
            L.append(f"| `{cell(c['path'])}` | {c['covers']} | {c['origin']} | {cell(c['note'])} |")
    else:
        L.append("None. Disagreements are reported with no canonical value.")
    tr = plan["config"]["terminology_reference"]
    L += ["", "Terminology reference: " + ("configured sources above" if tr == "configured" else
          f"domain.key_terms (default; {plan['config']['key_terms']} term(s))"), ""]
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
            L.append("No findings." if focus is None else f"No findings involving `{focus}`.")
            continue
        for f in fs:
            L += [f"### {f['id']} [{f['severity']}] {one_line(f['title'])}", ""]
            for p in f["papers"]:
                mark = "" if p["quote_found"] else " **[quote not found]**"
                L.append(f"- `{cell(p['paper_id'])}`: {quote(p['value'])} ({one_line(p['location'])}){mark}")
            if f["canonical"]:
                L.append(f"- Canonical: {quote(f['canonical']['value'])} (source: {one_line(f['canonical']['source'])})")
            else:
                L.append("- Canonical: none; no canonical source settles this, and no value is preferred.")
            L.append(f"- Issue: {one_line(f['explanation'])}")
            if f["suggestion"].strip():
                L.append(f"- Suggested fix (a suggestion only; no draft was edited): {one_line(f['suggestion'])}")
            L.append("")
    L += ["---", "", "Quoted paper values are looked up in each draft after Unicode NFKC, removal of `*`, `_` "
          "and backticks, collapsing whitespace and case-folding; nothing fuzzier. Canonical-source "
          "values are not checked this way, since a source may be a data file or a folder."]
    return "\n".join(L).rstrip("\n") + "\n"


def cmd_report(args, root: Path) -> int:
    day = parse_date(args.date)
    run_dir = resolve_path(root, args.run_dir)
    plan = load_plan(root, run_dir)
    fpath = run_dir / "findings.json"
    try:
        findings = json.loads(fpath.read_text(encoding="utf-8"))
        assert isinstance(findings.get("dimensions"), dict)
    except (OSError, ValueError, AssertionError, AttributeError):
        raise Fail(f"{fpath} is missing or invalid; run the check stage first", code=1)
    if findings.get("plan_sha256") != sha256_file(run_dir / "plan.json"):
        raise Fail("findings.json was made from a different plan; run the plan, analyst and check stages again", code=1)
    for a in plan["analysts"]:
        r = findings["dimensions"].get(a["dimension"])
        if not isinstance(r, dict) or r.get("status") not in ("ran", "not_run"):
            raise Fail(f"findings.json has no entry for {a['dimension']}; run the check stage again", code=1)
        if r["status"] == "ran":
            rf = resolve_path(root, a["result_file"])
            if not rf.is_file() or sha256_file(rf) != r.get("result_sha256"):
                raise Fail(f"{a['result_file']} changed after the check stage; run the check stage again", code=1)
    if not any(r["status"] == "ran" for r in findings["dimensions"].values()):
        raise Fail("no dimension completed; there is nothing to report", code=1)
    focus = args.focus
    if focus is not None:
        if focus not in {p["paper_id"] for p in plan["papers"]}:
            raise Fail(f"--focus: {focus!r} is not a paper in the plan", code=1)
    if plan.get("focus") and focus != plan["focus"]:
        raise Fail(f"this run was planned for {plan['focus']!r}; pass --focus {plan['focus']}", code=1)
    full = write_new(root / "papers", day, render(plan, findings, day, None))
    print(f"Wrote {rel(full, root)}")
    if focus:
        mine = write_new(root / "papers" / focus / "reviews", day, render(plan, findings, day, focus))
        print(f"Wrote {rel(mine, root)}")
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
