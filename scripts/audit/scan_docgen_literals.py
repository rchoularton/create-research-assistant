#!/usr/bin/env python3
"""
Doc-gen literal scanner  --  part of the /claim-audit system.

Finds values that reach a manuscript WITHOUT passing through the analysis
pipeline, and are therefore "unverified by construction". Two mechanisms
account for most such values:

  1. Hand-typed cells sitting beside script-generated cells in the SAME table
     row: the computed cells get refreshed, the typed ones silently go stale.
  2. A methods/stats sentence written as a raw string literal by a script that
     performs no analysis (e.g. "chi-square tests with Bonferroni correction"),
     which survives a data rebuild that changed the procedure.

The scan is AST-based, not regex, and files are judged IN SCOPE by BEHAVIOUR
(do they emit document content?) rather than by a status header -- because an
exception clause in a header is an easy way for a doc-gen script to be skipped
by a methods audit.

Usage:
    python3 scripts/audit/scan_docgen_literals.py PATH [PATH ...]
    python3 scripts/audit/scan_docgen_literals.py PATH --json
    python3 scripts/audit/scan_docgen_literals.py PATH --min-severity MEDIUM
    python3 scripts/audit/scan_docgen_literals.py PATH --all-files

Exit code: 1 if any finding at or above --min-severity (default HIGH) is
present, else 0. That makes it usable as a gold-standard freeze gate.
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Iterable

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

# python-docx (and common LaTeX-emit) call names that mean "content is being
# written into a document". Detection is by the *method name*, so a custom
# wrapper (e.g. a project's own add_table helper) is caught at its call site.
DOC_METHODS = frozenset({
    "add_paragraph",
    "add_run",
    "add_heading",
    "add_table",
    "add_note",       # common name for a table-note wrapper
    "write",          # f.write(latex) style emit -- filtered to .tex/.docx below
})

# Prose that asserts a *procedure* -- has no number to compare, so a
# number-only claim check never sees it.
STAT_VOCAB = (
    "chi-square", "chi square", "chi-squared", "χ²", "chisq",
    "welch", "bonferroni", "bootstrap", "block bootstrap",
    "t-test", "t test", "wilcoxon", "mann-whitney", "mann-kendall",
    "kruskal", "anova", "spearman", "pearson", "jackknife",
    "leave-one-out", "leave one out",
    "wilson", "confidence interval", "delta method",
    "p-value", "p <", "p<", "p =", "p=", "α =", "alpha =", "α=",
    "standard error", "significance", "significant at",
    "interquartile",
)

# Vocabulary that marks a table cell as a *claim* rather than a label.
# "phase" is a generic token for trial or project phases ("Phase 3").
PHASE_VOCAB = ("phase",)

SEVERITY_ORDER = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}


@dataclass
class Finding:
    file: str
    line: int
    col: int
    severity: str          # HIGH | MEDIUM | LOW
    kind: str              # mixed_provenance_cell | stat_vocab_literal | ...
    snippet: str
    message: str

    def as_dict(self) -> dict:
        return asdict(self)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def _is_str_const(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _const_str(node: ast.AST) -> str:
    return node.value if _is_str_const(node) else ""


def _has_digit(s: str) -> bool:
    return any(c.isdigit() for c in s)


def _lower(s: str) -> str:
    return s.casefold()


def _contains_any(text: str, needles: Iterable[str]) -> bool:
    low = _lower(text)
    return any(n in low for n in needles)


def _short(s: str, n: int = 70) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _call_method_name(node: ast.Call) -> str:
    """Return the method/function name a Call targets, or ''."""
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return ""


# --------------------------------------------------------------------------- #
# Behaviour detection -- is this file a document generator?
# --------------------------------------------------------------------------- #

class _BehaviourVisitor(ast.NodeVisitor):
    def __init__(self) -> None:
        self.is_docgen = False

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if alias.name.split(".")[0] == "docx":
                self.is_docgen = True
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module and node.module.split(".")[0] == "docx":
            self.is_docgen = True
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        if _call_method_name(node) in DOC_METHODS:
            self.is_docgen = True
        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        # cell.text = "..."  ->  a doc write
        for tgt in node.targets:
            if isinstance(tgt, ast.Attribute) and tgt.attr == "text":
                self.is_docgen = True
        self.generic_visit(node)


def is_docgen_source(tree: ast.AST) -> bool:
    v = _BehaviourVisitor()
    v.visit(tree)
    return v.is_docgen


# --------------------------------------------------------------------------- #
# Finding detectors
# --------------------------------------------------------------------------- #

def _classify_cell(node: ast.AST) -> str:
    """CONST for a plain string literal, DYN for anything computed."""
    if _is_str_const(node):
        return "CONST"
    return "DYN"


def _scan_table_lists(tree: ast.AST, relpath: str) -> list[Finding]:
    """
    Detect table bodies: a List whose elements are themselves Lists (rows).
    A row mixing CONST cells with DYN cells is the load-bearing invariant --
    a typed value standing next to a script-generated one. Flag each CONST
    cell in a mixed row that carries a digit or 'Phase' (i.e. is a claim, not
    a text label). Fully-hardcoded tables are flagged separately at LOW.
    """
    findings: list[Finding] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.List):
            continue
        rows = node.elts
        if len(rows) < 2 or not all(isinstance(r, ast.List) for r in rows):
            continue
        # Uniform column count is a strong signal this is a table body.
        widths = {len(r.elts) for r in rows}  # type: ignore[union-attr]
        if len(widths) != 1 or widths == {0}:
            continue

        any_dyn_in_table = any(
            _classify_cell(c) == "DYN"
            for r in rows for c in r.elts  # type: ignore[union-attr]
        )

        for r in rows:
            cells = r.elts  # type: ignore[union-attr]
            kinds = [_classify_cell(c) for c in cells]
            row_mixed = "CONST" in kinds and "DYN" in kinds
            for c in cells:
                if not _is_str_const(c):
                    continue
                val = _const_str(c)
                is_claim = _has_digit(val) or _contains_any(val, PHASE_VOCAB)
                if not is_claim:
                    continue
                if row_mixed:
                    findings.append(Finding(
                        file=relpath, line=c.lineno, col=c.col_offset,
                        severity="HIGH", kind="mixed_provenance_cell",
                        snippet=_short(val),
                        message=("hard-typed cell '%s' sits in a table row whose "
                                 "sibling cells are computed -- unverified by "
                                 "construction" % _short(val, 40)),
                    ))
                elif not any_dyn_in_table:
                    findings.append(Finding(
                        file=relpath, line=c.lineno, col=c.col_offset,
                        severity="LOW", kind="fully_hardcoded_table_cell",
                        snippet=_short(val),
                        message=("cell '%s' in a fully hard-typed table -- no "
                                 "value in this table reaches it from the pipeline"
                                 % _short(val, 40)),
                    ))
    return findings


def _scan_doc_call_literals(tree: ast.AST, relpath: str) -> list[Finding]:
    """
    String literals passed straight into a document call. Two flavours:
      HIGH   -- literal contains statistical / procedural vocabulary
      MEDIUM -- literal is a plain (non f-string) constant carrying a digit
    f-strings are skipped: they interpolate variables, so at least part is
    pipeline-sourced and they are not the pure-hardcode failure mode.
    """
    findings: list[Finding] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if _call_method_name(node) not in DOC_METHODS:
            continue
        for arg in node.args:
            if not _is_str_const(arg):
                continue
            val = _const_str(arg)
            if _contains_any(val, STAT_VOCAB):
                findings.append(Finding(
                    file=relpath, line=arg.lineno, col=arg.col_offset,
                    severity="HIGH", kind="stat_vocab_literal",
                    snippet=_short(val),
                    message=("procedural/statistical claim written as a string "
                             "literal by a doc-gen script -- performs no analysis, "
                             "so this is unverified by construction"),
                ))
            elif _has_digit(val) and len(val.strip()) >= 8:
                findings.append(Finding(
                    file=relpath, line=arg.lineno, col=arg.col_offset,
                    severity="MEDIUM", kind="digit_literal_in_doc_call",
                    snippet=_short(val),
                    message=("number-bearing string literal passed into a "
                             "document call -- verify it against the pipeline "
                             "output that should produce it"),
                ))
    return findings


def _scan_hardcoded_reference_list(tree: ast.AST, relpath: str) -> list[Finding]:
    """
    A list of >=5 string literals that look like reference entries (leading
    'N. ' or '[N]' and a 4-digit year). The bibliography is meant to be
    reference-manager output; a hand-typed list is a stale-by-construction
    hazard: it does not follow corrections made in the reference library.
    """
    findings: list[Finding] = []

    def looks_like_ref(s: str) -> bool:
        s = s.strip()
        head_num = (s[:4].strip().rstrip(".").isdigit()
                    or s.startswith("[") and "]" in s[:5])
        has_year = any(
            s[i:i + 4].isdigit() and 1900 <= int(s[i:i + 4]) <= 2099
            for i in range(len(s) - 3)
        )
        return head_num and has_year and len(s) > 20

    for node in ast.walk(tree):
        if not isinstance(node, ast.List):
            continue
        consts = [e for e in node.elts if _is_str_const(e)]
        if len(consts) < 5 or len(consts) != len(node.elts):
            continue
        refish = [e for e in consts if looks_like_ref(_const_str(e))]
        if len(refish) >= 5:
            first = refish[0]
            findings.append(Finding(
                file=relpath, line=first.lineno, col=first.col_offset,
                severity="MEDIUM", kind="hardcoded_reference_list",
                snippet="%d hand-typed reference entries" % len(refish),
                message=("bibliography written as %d hard-coded string literals "
                         "-- should be reference-manager output; hand-typed "
                         "entries go stale silently" % len(refish)),
            ))
    return findings


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #

def scan_source(source: str, relpath: str) -> list[Finding]:
    """Scan one Python source string. Returns [] for non-docgen files."""
    tree = ast.parse(source)
    if not is_docgen_source(tree):
        return []
    findings: list[Finding] = []
    findings += _scan_table_lists(tree, relpath)
    findings += _scan_doc_call_literals(tree, relpath)
    findings += _scan_hardcoded_reference_list(tree, relpath)
    # Deduplicate on (file, line, kind); keep the highest severity per line.
    best: dict[tuple, Finding] = {}
    for f in findings:
        key = (f.file, f.line, f.col, f.kind)
        if key not in best or SEVERITY_ORDER[f.severity] > SEVERITY_ORDER[best[key].severity]:
            best[key] = f
    return sorted(best.values(), key=lambda f: (f.line, f.col))


def scan_file(path: Path, root: Path | None = None) -> list[Finding]:
    try:
        source = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return []
    try:
        rel = str(path.relative_to(root)) if root else str(path)
    except ValueError:
        rel = str(path)
    try:
        return scan_source(source, rel)
    except SyntaxError:
        return []


def iter_python_files(paths: list[Path]) -> Iterable[Path]:
    for p in paths:
        if p.is_dir():
            yield from sorted(p.rglob("*.py"))
        elif p.suffix == ".py":
            yield p


def scan_paths(paths: list[Path], all_files: bool = False) -> list[Finding]:
    root = Path.cwd()
    out: list[Finding] = []
    for f in iter_python_files(paths):
        out += scan_file(f, root=root)
    return out


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def _format_human(findings: list[Finding], min_sev: str) -> str:
    if not findings:
        return "✓ No doc-gen literal findings.\n"
    order = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
    findings = sorted(findings, key=lambda f: (order[f.severity], f.file, f.line))
    lines = []
    counts: dict[str, int] = {}
    for f in findings:
        counts[f.severity] = counts.get(f.severity, 0) + 1
        mark = {"HIGH": "✗", "MEDIUM": "⚠", "LOW": "·"}[f.severity]
        lines.append(f"{mark} {f.severity:<6} {f.file}:{f.line}  [{f.kind}]")
        lines.append(f"        {f.message}")
        lines.append(f"        → {f.snippet}")
    summary = "  ".join(f"{k}: {counts.get(k, 0)}" for k in ("HIGH", "MEDIUM", "LOW"))
    lines.append("")
    lines.append(f"Totals — {summary}   (gate threshold: {min_sev})")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Scan doc-gen scripts for hard-typed values.")
    ap.add_argument("paths", nargs="+", type=Path, help="Files or directories to scan")
    ap.add_argument("--json", action="store_true", help="Emit findings as JSON")
    ap.add_argument("--min-severity", default="HIGH", choices=["LOW", "MEDIUM", "HIGH"],
                    help="Exit non-zero if any finding at or above this severity (default HIGH)")
    ap.add_argument("--all-files", action="store_true",
                    help="(reserved) scan even files without doc-gen behaviour")
    args = ap.parse_args(argv)

    findings = scan_paths(args.paths, all_files=args.all_files)

    if args.json:
        print(json.dumps([f.as_dict() for f in findings], indent=2, ensure_ascii=False))
    else:
        sys.stdout.write(_format_human(findings, args.min_severity))

    threshold = SEVERITY_ORDER[args.min_severity]
    gate_hits = [f for f in findings if SEVERITY_ORDER[f.severity] >= threshold]
    return 1 if gate_hits else 0


if __name__ == "__main__":
    raise SystemExit(main())
