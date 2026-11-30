#!/usr/bin/env python3
"""
Freeze / extract  --  Component 3, Phase 0 of the /claim-audit system.

Hashes the manuscript AS SUBMITTED and extracts its text/tables/captions/
references from the raw WordprocessingML, NOT from python-docx's para.text.
Rationale (the freeze step of the /claim-audit skill,
.claude/skills/claim-audit/SKILL.md): an audit that works from a markdown
extract instead of the submitted file can check a figure render that differs
from the embedded image. Everything downstream must read the bytes a referee
reads.

Why not reuse scripts/paper_utils/extract.py: it goes through python-docx's
`para.text`, which handles deleted runs inconsistently and drops table
structure entirely. A .docx is a zip; we read word/document.xml directly.

What it emits, under papers/{paper_id}/audit/runs/{run_id}/ (or --out DIR):
    FREEZE.json        SHA256 of the .docx and every word/media/*, git commit,
                       Python + package versions, timestamps.
    document.xml       the raw part, frozen.
    text_accepted.txt  <w:delText> (deletions) stripped, <w:t> (kept text +
                       insertions) retained  ->  the accepted text a referee sees.
    tables.json        every table, cells addressed by structural (row,col) key.
    captions.json      figure/table caption paragraphs, split into clauses.
    references.json     rendered reference entries AND Zotero field codes
                       (w:instrText) -- because a reference list can render
                       correctly while pointing at a deleted record.
    media/             every embedded image, copied out for visual inspection.

Read-only w.r.t. the source: the .docx is opened 'rb' and never written. All
output lands in the repo.

Usage:
    python3 scripts/audit/freeze_docx.py --paper example-paper --run 2026-07-26_v1
    python3 scripts/audit/freeze_docx.py --paper example-paper --run 2026-07-26_v1 \
        --docx papers/example-paper/drafts/manuscript.docx
    python3 scripts/audit/freeze_docx.py --docx path/to/file.docx --out path/to/frz

Without --docx, the manuscript is taken from the paper's own drafts/ folder
(see resolve_submitted_docx). No cloud-folder layout is assumed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ledger as L  # noqa: E402  (reuse sha256_file, path helpers, event append)

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


# --------------------------------------------------------------------------- #
# WordML parsing (accepted-text aware)
# --------------------------------------------------------------------------- #

def _para_text_accepted(p: ET.Element) -> str:
    """
    Text of one paragraph with tracked changes RESOLVED to 'accepted':
    keep <w:t> (unchanged + inserted runs), drop <w:delText> (deletions).
    ElementTree gives us every descendant, so runs nested in <w:ins>/<w:del>
    are handled by which text element they carry.
    """
    parts = []
    for node in p.iter():
        if node.tag == f"{W}t" and node.text:
            parts.append(node.text)
        elif node.tag == f"{W}tab":
            parts.append("\t")
        elif node.tag in (f"{W}br", f"{W}cr"):
            parts.append(" ")
    return "".join(parts)


def _para_style(p: ET.Element) -> str:
    pPr = p.find(f"{W}pPr")
    if pPr is None:
        return ""
    st = pPr.find(f"{W}pStyle")
    return st.get(f"{W}val", "") if st is not None else ""


def _iter_body_paragraphs(root: ET.Element):
    body = root.find(f"{W}body")
    if body is None:
        return
    # Direct-child paragraphs only (table paragraphs handled separately).
    for child in body:
        if child.tag == f"{W}p":
            yield child


def extract_text_accepted(root: ET.Element) -> str:
    lines = [_para_text_accepted(p) for p in _iter_body_paragraphs(root)]
    return "\n".join(lines)


def extract_tables(root: ET.Element) -> list[dict]:
    tables = []
    body = root.find(f"{W}body")
    if body is None:
        return tables
    for t_idx, tbl in enumerate(body.iter(f"{W}tbl")):
        rows = []
        for r_idx, tr in enumerate(tbl.findall(f"{W}tr")):
            cells = []
            for c_idx, tc in enumerate(tr.findall(f"{W}tc")):
                text = " ".join(
                    _para_text_accepted(p) for p in tc.findall(f"{W}p")
                ).strip()
                cells.append({
                    "row": r_idx, "col": c_idx, "text": text,
                    "structural": f"TBL:{t_idx}:r{r_idx}:c{c_idx}",
                })
            rows.append(cells)
        tables.append({"table_index": t_idx, "n_rows": len(rows), "rows": rows})
    return tables


_CLAUSE = re.compile(r"[.;]\s+")
_CAPTION_RE = re.compile(r"^\s*(figure|fig\.?|table|extended data|supplementary)\b",
                         re.IGNORECASE)


def extract_captions(root: ET.Element) -> list[dict]:
    caps = []
    for idx, p in enumerate(_iter_body_paragraphs(root)):
        text = _para_text_accepted(p).strip()
        style = _para_style(p)
        looks_caption = bool(_CAPTION_RE.match(text)) or "caption" in style.lower()
        if looks_caption and len(text) > 12:
            clauses = [c.strip() for c in _CLAUSE.split(text) if c.strip()]
            caps.append({
                "para_index": idx, "style": style, "text": text,
                "clauses": [
                    {"clause_index": i, "text": c,
                     "structural": f"CAP:{idx}:cl{i}"}
                    for i, c in enumerate(clauses)
                ],
            })
    return caps


_REF_HEAD = re.compile(r"^\s*(references|bibliography)\s*$", re.IGNORECASE)
_REF_ENTRY = re.compile(r"^\s*(\d{1,3})[.)]\s+\S")


def extract_references(root: ET.Element, raw_xml: bytes) -> dict:
    """Rendered reference entries + Zotero field codes (the load-bearing part)."""
    entries, in_refs = [], False
    for p in _iter_body_paragraphs(root):
        text = _para_text_accepted(p).strip()
        if _REF_HEAD.match(text):
            in_refs = True
            continue
        if in_refs and text:
            entries.append(text)
        elif in_refs and not text:
            continue
    # If no explicit heading, fall back to numbered-entry heuristic anywhere.
    if not entries:
        for p in _iter_body_paragraphs(root):
            text = _para_text_accepted(p).strip()
            if _REF_ENTRY.match(text):
                entries.append(text)

    # Zotero / citation field codes live in <w:instrText>. Read from raw XML so
    # we never depend on python-docx exposing them.
    field_codes = []
    try:
        froot = ET.fromstring(raw_xml)
        for instr in froot.iter(f"{W}instrText"):
            if instr.text and ("ZOTERO" in instr.text or "CSL_CITATION" in instr.text
                               or "ADDIN" in instr.text):
                field_codes.append(instr.text.strip())
    except ET.ParseError:
        pass
    # Pull the Zotero item keys out of the CSL JSON blobs, for ref-check.
    item_keys = sorted(set(re.findall(r'"uris?":\s*\[\s*"[^"]*/items/([A-Z0-9]{8})"',
                                      " ".join(field_codes))))
    return {"n_entries": len(entries), "entries": entries,
            "n_field_codes": len(field_codes), "field_codes": field_codes,
            "zotero_item_keys": item_keys}


# --------------------------------------------------------------------------- #
# Freeze
# --------------------------------------------------------------------------- #

def _pkg_versions() -> dict:
    out = {}
    for mod in ("docx", "lxml", "pandas", "numpy", "scipy"):
        try:
            m = __import__(mod)
            out[mod] = getattr(m, "__version__", "unknown")
        except Exception:  # noqa: BLE001
            out[mod] = "absent"
    return out


def _git_commit(repo_root: Path) -> str:
    try:
        return subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True).stdout.strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def freeze(docx_path: Path, out_dir: Path, repo_root: Optional[Path] = None,
           paper_id: str = "", run_id: str = "") -> dict:
    if not docx_path.exists():
        raise FileNotFoundError(f"manuscript not found: {docx_path}")
    out_dir.mkdir(parents=True, exist_ok=True)
    media_dir = out_dir / "media"
    media_dir.mkdir(exist_ok=True)

    docx_sha = L.sha256_file(docx_path)
    media_hashes: dict[str, str] = {}
    document_xml = b""

    with zipfile.ZipFile(docx_path, "r") as z:
        document_xml = z.read("word/document.xml")
        (out_dir / "document.xml").write_bytes(document_xml)
        for name in z.namelist():
            if name.startswith("word/media/") and not name.endswith("/"):
                data = z.read(name)
                media_hashes[Path(name).name] = hashlib.sha256(data).hexdigest()
                (media_dir / Path(name).name).write_bytes(data)

    root = ET.fromstring(document_xml)
    text_accepted = extract_text_accepted(root)
    tables = extract_tables(root)
    captions = extract_captions(root)
    references = extract_references(root, document_xml)

    (out_dir / "text_accepted.txt").write_text(text_accepted, encoding="utf-8")
    (out_dir / "tables.json").write_text(
        json.dumps(tables, indent=2, ensure_ascii=False), encoding="utf-8")
    (out_dir / "captions.json").write_text(
        json.dumps(captions, indent=2, ensure_ascii=False), encoding="utf-8")
    (out_dir / "references.json").write_text(
        json.dumps(references, indent=2, ensure_ascii=False), encoding="utf-8")

    freeze_meta = {
        "created": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "paper_id": paper_id, "run_id": run_id,
        "docx": {
            "path": str(docx_path), "sha256": docx_sha,
            "size_bytes": docx_path.stat().st_size,
        },
        "media": media_hashes,
        "counts": {
            "chars_accepted": len(text_accepted),
            "tables": len(tables),
            "captions": len(captions),
            "reference_entries": references["n_entries"],
            "zotero_field_codes": references["n_field_codes"],
            "zotero_item_keys": len(references["zotero_item_keys"]),
            "media_files": len(media_hashes),
        },
        "environment": {
            "python": platform.python_version(),
            "packages": _pkg_versions(),
        },
        "git": {"repo_commit": _git_commit(repo_root or Path.cwd())},
    }
    (out_dir / "FREEZE.json").write_text(
        json.dumps(freeze_meta, indent=2, ensure_ascii=False), encoding="utf-8")

    # Wire the frozen hash into the ledger so the submission gate can compare
    # 'these exact bytes' against what is submitted.
    if paper_id and run_id:
        L.append_event(paper_id, {"event": "run.frozen", "run_id": run_id,
                                  "docx_sha256": docx_sha,
                                  "docx_path": str(docx_path)}, repo_root)
    return freeze_meta


# --------------------------------------------------------------------------- #
# Path resolution
# --------------------------------------------------------------------------- #

def resolve_submitted_docx(paper_id: str, repo_root: Optional[Path]) -> Path:
    """Resolve a paper's submitted .docx from its own drafts/ folder. Read-only.

    If the paper's config.json names a `current_draft`, that file under
    papers/{paper_id}/drafts/ is used. Otherwise drafts/ must hold exactly one
    .docx; with none or several, this refuses to guess (freezing the wrong file
    would audit the wrong manuscript) and asks for an explicit --docx.
    """
    root = repo_root or Path(__file__).resolve().parents[2]
    paper_dir = root / "papers" / paper_id
    drafts = paper_dir / "drafts"
    cfg_path = paper_dir / "config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else {}
    draft = cfg.get("current_draft")
    if draft:
        return drafts / draft
    found = sorted(p for p in drafts.glob("*.docx")
                   if not p.name.startswith("~$")) if drafts.is_dir() else []
    if len(found) == 1:
        return found[0]
    if not found:
        raise FileNotFoundError(
            f"no .docx in {drafts}; pass --docx PATH")
    raise FileNotFoundError(
        f"{len(found)} .docx files in {drafts} and no current_draft in "
        f"{paper_id}/config.json; pass --docx PATH")


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Freeze a submitted manuscript.")
    ap.add_argument("--paper", default="")
    ap.add_argument("--run", default="")
    ap.add_argument("--docx", type=Path, default=None,
                    help="explicit .docx (overrides paper config resolution)")
    ap.add_argument("--out", type=Path, default=None,
                    help="output dir (default: papers/{paper}/audit/runs/{run}/)")
    ap.add_argument("--repo-root", type=Path, default=None)
    args = ap.parse_args(argv)
    rr = args.repo_root or Path(__file__).resolve().parents[2]

    if args.docx:
        docx_path = args.docx
    elif args.paper:
        docx_path = resolve_submitted_docx(args.paper, rr)
    else:
        ap.error("give --docx or --paper")

    if args.out:
        out_dir = args.out
    elif args.paper and args.run:
        out_dir = L.audit_dir(args.paper, rr) / "runs" / args.run
    else:
        ap.error("give --out, or both --paper and --run")

    meta = freeze(docx_path, out_dir, repo_root=rr,
                  paper_id=args.paper, run_id=args.run)
    print(f"froze {docx_path.name}  sha256={meta['docx']['sha256'][:16]}…")
    for k, v in meta["counts"].items():
        print(f"  {k}: {v}")
    print(f"  -> {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
