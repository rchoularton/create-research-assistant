#!/usr/bin/env python3
"""
Freeze / extract  --  the freeze step of the /claim-audit system.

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

Without --docx, the manuscript is resolved from the paper's drafts/ folder and
its optional external sync folder (config.json `onedrive_path`); see
resolve_submitted_docx. The resolved path is printed to stderr.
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

# Markup Compatibility: a text box or shape is stored twice, once under
# mc:Choice (modern) and once under mc:Fallback (legacy VML). Read the Choice
# and never the Fallback, or its text is extracted twice.
MC_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"


def _shallow(elem: ET.Element, tag: str, stop: tuple = ()):
    """Yield descendants with `tag` in document order, without descending into
    a match, into mc:Fallback, or into any element whose tag is in `stop`.
    Wrappers such as content controls (w:sdt / w:sdtContent), w:customXml and
    w:smartTag are walked through, so their paragraphs, rows and cells count."""
    for child in elem:
        if child.tag == tag:
            yield child
        elif child.tag == MC_FALLBACK or child.tag in stop:
            continue
        else:
            yield from _shallow(child, tag, stop)


def _para_text_accepted(p: ET.Element) -> str:
    """
    Text of one paragraph with tracked changes RESOLVED to 'accepted':
    keep <w:t> (unchanged + inserted runs), drop <w:delText> (deletions) and
    <w:moveFrom> content (text moved away; its destination <w:moveTo> is kept).
    Runs nested in <w:ins>/<w:del> are handled by which text element they
    carry. Text-box paragraphs anchored in this paragraph are included inline
    (space-separated); mc:Fallback copies and nested tables (extracted as
    tables in their own right) are skipped.
    """
    parts: list[str] = []

    def walk(node: ET.Element) -> None:
        for child in node:
            tag = child.tag
            if tag == MC_FALLBACK or tag == f"{W}tbl" or tag == f"{W}moveFrom":
                continue      # moveFrom: text moved away (carried by w:t); moveTo is kept
            if tag == f"{W}t":
                if child.text:
                    parts.append(child.text)
            elif tag == f"{W}tab":
                parts.append("\t")
            elif tag in (f"{W}br", f"{W}cr"):
                parts.append(" ")
            elif tag == f"{W}p":          # a text-box paragraph inside this one
                parts.append(" ")
                walk(child)
                parts.append(" ")
            else:
                walk(child)

    walk(p)
    return "".join(parts)


def _para_style(p: ET.Element) -> str:
    pPr = p.find(f"{W}pPr")
    if pPr is None:
        return ""
    st = pPr.find(f"{W}pStyle")
    return st.get(f"{W}val", "") if st is not None else ""


def _iter_body_paragraphs(root: ET.Element):
    """Every body paragraph outside a table, in document order, including those
    inside content controls. Table paragraphs go to extract_tables instead."""
    body = root.find(f"{W}body")
    if body is None:
        return
    yield from _shallow(body, f"{W}p", stop=(f"{W}tbl",))


def extract_text_accepted(root: ET.Element) -> str:
    lines = [_para_text_accepted(p) for p in _iter_body_paragraphs(root)]
    return "\n".join(lines)


def _iter_tables(elem: ET.Element):
    """Every table in document order (pre-order, so an outer table precedes the
    tables nested in it), skipping mc:Fallback copies."""
    for child in elem:
        if child.tag == MC_FALLBACK:
            continue
        if child.tag == f"{W}tbl":
            yield child
        yield from _iter_tables(child)


def extract_tables(root: ET.Element) -> list[dict]:
    tables = []
    body = root.find(f"{W}body")
    if body is None:
        return tables
    stop = (f"{W}tbl",)   # a nested table's rows/cells/text belong to it alone
    for t_idx, tbl in enumerate(_iter_tables(body)):
        rows = []
        for r_idx, tr in enumerate(_shallow(tbl, f"{W}tr", stop)):
            cells = []
            for c_idx, tc in enumerate(_shallow(tr, f"{W}tc", stop)):
                text = " ".join(
                    _para_text_accepted(p) for p in _shallow(tc, f"{W}p", stop)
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

def _candidate_folders(paper_id: str, root: Path) -> tuple[list[Path], dict]:
    """papers/{id}/drafts/, then the paper's optional external sync folder
    (config.json `onedrive_path`, used only when it is a non-empty string)."""
    paper_dir = root / "papers" / paper_id
    cfg_path = paper_dir / "config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else {}
    folders = [paper_dir / "drafts"]
    ext = cfg.get("onedrive_path")
    if isinstance(ext, str) and ext.strip():
        ext_dir = Path(ext).expanduser()
        if not ext_dir.is_absolute():
            ext_dir = root / ext_dir
        if ext_dir.resolve() != folders[0].resolve():
            folders.append(ext_dir)
    return folders, cfg


def resolve_submitted_docx(paper_id: str, repo_root: Optional[Path]) -> Path:
    """Resolve a paper's submitted .docx when no --docx is given. Read-only.

    Candidate folders: papers/{paper_id}/drafts/, then the external sync
    folder named by config.json `onedrive_path` when that is a non-empty string.

    * `current_draft` set: the file of that name must exist in exactly one
      candidate folder; if it exists in both, the two copies must be
      byte-identical (same SHA256), otherwise this raises naming both paths.
    * `current_draft` not set: exactly one .docx across the candidate folders
      (Word's `~$` lock files ignored) is used; none or several raises.

    It never chooses by modification time: freezing the wrong file would audit
    the wrong manuscript, so an ambiguous case asks for an explicit --docx.
    """
    root = repo_root or Path(__file__).resolve().parents[2]
    folders, cfg = _candidate_folders(paper_id, root)
    searched = ", ".join(str(f) for f in folders)
    draft = cfg.get("current_draft")
    if draft:
        hits = [f / draft for f in folders if (f / draft).is_file()]
        if not hits:
            raise FileNotFoundError(
                f"current_draft {draft!r} not found in: {searched}; pass --docx PATH")
        if len(hits) > 1 and len({L.sha256_file(h) for h in hits}) > 1:
            raise FileNotFoundError(
                f"current_draft {draft!r} differs between {hits[0]} and {hits[1]} "
                f"(different SHA256); pass --docx PATH")
        return hits[0]
    found = [p for f in folders if f.is_dir()
             for p in sorted(f.glob("*.docx")) if not p.name.startswith("~$")]
    if len(found) == 1:
        return found[0]
    if not found:
        raise FileNotFoundError(f"no .docx in: {searched}; pass --docx PATH")
    raise FileNotFoundError(
        f"{len(found)} .docx files and no current_draft in {paper_id}/config.json: "
        + ", ".join(str(p) for p in found) + "; pass --docx PATH")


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
        print(f"resolved manuscript: {docx_path}", file=sys.stderr)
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
