#!/usr/bin/env python3
"""Deterministic pre-pass for /ref-check. Standard library only, Python 3.9.

Two commands. Both print JSON to stdout, or write it with --out PATH.

  comments DRAFT    every comment in a .docx (id, author, date, text, the text
                    the comment is anchored to, the paragraph it sits in) or
                    every inline reference marker in a .md/.txt draft.
  numbering DRAFT   the numeric citations in the text against the numbered
                    reference list: missing, uncited, duplicate, gaps, order.

Nothing here judges a reference. The only classification is the flag
`mentions_reference` on a comment (see MENTION_WORDS).

Rules (documented because tests pin them)

  Comments (.docx): word/comments.xml gives the comments; word/document.xml
  gives the commentRangeStart/End pairs. `anchor_text` is the accepted text
  between the pair (deleted text and text moved away are excluded); text from
  different paragraphs is joined with one space. `paragraph` is the accepted
  text of the paragraph holding the range start (the first paragraph inside
  the range when the range starts between paragraphs). A range with no end has
  range_closed=false and its anchor_text stops at the end of its first
  paragraph. A comment with no range at all has anchored=false. Replies are
  separate comments; the link between a reply and its parent is not read.
  A part holding a DOCTYPE or ENTITY declaration is refused.

  Comments (.md/.txt): inline markers from MARKER_RE, one record per marker,
  with the 1-based line number and the full text of that line.

  Numbering: a citation is a bracket holding numbers or ranges, [3], [3,4],
  [5-7] (hyphen or en dash), and two single brackets joined by a dash, [2]-[4],
  are the range 2..4. Every bracket counts, including adjacent ones, [1][2].
  Excluded, and each listed under `ignored` with its reason: a bracket followed
  by "(" (a link), a bracket at the start of a line followed by ":" (a link
  definition), a bracket containing 0 (an interval), a bracket directly after
  CI, and a lone four-digit number from 1500 to 2199 larger than the last list
  number (read as a year). Code blocks, inline code and [^n] marks are not
  scanned. Reference list: the last heading named References, Bibliography or
  Works Cited (an optional number and bold or italics are allowed), to the
  next heading of the same or higher level, or to a line numbered 1 after an
  entry numbered 2 or more (which starts a new list). A candidate entry whose
  number is a four-digit year from 1500 to 2199 more than 1 above the previous
  entry is a wrapped line, listed under `unparsed_lines`.

  Positions are lines for text drafts and body-paragraph indices for .docx;
  the output says which in `position_unit`.

Exit codes: 0 ok, 2 unusable input (one line on stderr, no traceback).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "audit"))
import freeze_docx as FD  # noqa: E402  (reuse the accepted-text helpers)

W = FD.W
MC_FALLBACK = FD.MC_FALLBACK
MAX_PART_BYTES = 200 * 1024 * 1024
MAX_RANGE_SPAN = 500
EN, EM = chr(0x2013), chr(0x2014)
DASHES = "-" + EN + EM
DASH_CLASS = "[" + re.escape(DASHES) + "]"

MENTION_WORDS = ["ref", "refs", "reference", "references", "cite", "cites", "cited",
                 "citing", "citation", "citations", "source", "sources"]
MENTION_RE = re.compile(r"\b(?:" + "|".join(MENTION_WORDS) + r")\b", re.IGNORECASE)

MARKERS = ["citation needed", "cite needed", "cite", "ref needed", "ref",
           "reference needed", "source needed", "needs citation", "needs ref"]
MARKER_RE = re.compile(r"\[ ?(" + "|".join(re.escape(m) for m in MARKERS) + r") ?\]", re.IGNORECASE)

REF_NAMES = ("references", "bibliography", "works cited")
ENTRY_RE = re.compile(r"^ ?(?:\[(\d{1,4})\]|(\d{1,4})[.)]) \S")
FENCE_RE = re.compile(r"^ {0,3}(```|~~~)")
CODE_SPAN_RE = re.compile(r"`[^`]*`")
_NUM = r"\d{1,4}"
_ITEM = _NUM + "(?: ?" + DASH_CLASS + " ?" + _NUM + ")?"
CITE_RE = re.compile(r"\[ ?(" + _ITEM + r"(?: ?[,;] ?" + _ITEM + r")*) ?\]")
BRACKET_RANGE_RE = re.compile(r"\[(" + _NUM + r")\] ?" + DASH_CLASS + r" ?\[(" + _NUM + r")\]")
CI_RE = re.compile(r"\bci ?$", re.IGNORECASE)

NOT_COVERED = [
    "superscript citations",
    "author-year citations",
    "citations stored only as field codes or footnotes",
    "bracketed numbers inside tables (.docx)",
    "whether any entry is correct or supports its claim",
    "numeric intervals written in square brackets may be read as citations",
]


class ScanError(Exception):
    """Unusable input; the message is printed as one line."""


# ------------------------------------------------------------------ io ----

def squash(s):
    """Collapse runs of blanks so no pattern meets a long whitespace run."""
    return re.sub(r"[ \t\r\f\v]{2,}", " ", s)


def heading_parts(line):
    """(level, name) for a line that could be a heading, else (0, name). The name has
    emphasis marks, a leading number and a trailing colon removed, and is lower case."""
    s = line.strip()
    level = 0
    while level < len(s) and s[level] == "#":
        level += 1
    if level > 6 or (level and level < len(s) and not s[level].isspace()):
        return 0, ""
    name = s[level:].strip().strip("*_").strip()
    k = 0
    while k < len(name) and name[k].isdigit():
        k += 1
    if 0 < k < len(name) and name[k] in ".)":
        k += 1
    if k and k < len(name) and (name[k - 1] in ".)" or name[k].isspace()):
        name = name[k:].strip()
    name = name.strip("*_").strip().rstrip(":").strip()
    return level, name.lower()


def resolve(root, p):
    path = Path(p)
    if not path.is_absolute():
        path = Path(root) / path
    return path


def read_text(path):
    """(text, warnings). Refuses binary content."""
    try:
        raw = path.read_bytes()
    except OSError as e:
        raise ScanError("cannot read %s: %s" % (path, e.strerror or e.__class__.__name__))
    if b"\x00" in raw or raw[:2] == b"PK" or raw[:4] == b"%PDF":
        raise ScanError("%s looks like a binary file, not text; refusing to read it" % path.name)
    try:
        return raw.decode("utf-8-sig"), []
    except UnicodeDecodeError:
        text = raw.decode("utf-8-sig", errors="replace")
        return text, ["undecodable bytes were replaced (%d replacement characters in the text)"
                      % text.count(chr(0xFFFD))]


def read_part(zf, name, required):
    try:
        info = zf.getinfo(name)
    except KeyError:
        if required:
            raise ScanError("not a Word document: %s is missing" % name)
        return None
    if info.file_size > MAX_PART_BYTES:
        raise ScanError("%s is larger than %d MB; refusing to read it" % (name, MAX_PART_BYTES // 1048576))
    try:
        return zf.read(info)
    except (zipfile.BadZipFile, OSError, RuntimeError, EOFError, zipfile.LargeZipFile) as e:
        raise ScanError("cannot read %s from the zip: %s" % (name, e))


def parse_xml(raw, name):
    flat = raw.replace(b"\x00", b"").lower()
    if b"<!doctype" in flat or b"<!entity" in flat:
        raise ScanError("%s contains a DOCTYPE or ENTITY declaration; refusing to parse it" % name)
    try:
        return ET.fromstring(raw)
    except ET.ParseError as e:
        raise ScanError("malformed XML in %s: %s" % (name, e))


def open_docx(path):
    try:
        return zipfile.ZipFile(str(path))
    except zipfile.BadZipFile:
        raise ScanError("%s is not a valid .docx (corrupt or not a zip file)" % path.name)
    except OSError as e:
        raise ScanError("cannot open %s: %s" % (path, e.strerror or e.__class__.__name__))


def draft_kind(path):
    ext = path.suffix.lower()
    if ext == ".docx":
        return "docx"
    if ext in (".md", ".markdown", ".txt"):
        return "text"
    raise ScanError("unsupported draft type %r (use .docx, .md or .txt)" % path.suffix)


def emit(obj, root, out):
    text = json.dumps(obj, indent=2, ensure_ascii=True) + "\n"
    if not out:
        sys.stdout.write(text)
        return
    root_r = Path(root).resolve()
    target = resolve(root, out).resolve()
    try:
        rel = target.relative_to(root_r)
    except ValueError:
        raise ScanError("--out %s is outside --root %s" % (out, root))
    for part in rel.parts:
        low = part.casefold()
        if low == ".git":
            raise ScanError("--out must not be inside .git")
        if low.startswith("gold_standard"):
            raise ScanError("--out must not be inside a gold_standard folder (frozen or archived)")
    if target.exists():
        raise ScanError("--out %s already exists; never overwritten" % out)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(str(target), "x", encoding="utf-8") as fh:
            fh.write(text)
    except OSError as e:
        raise ScanError("cannot write %s: %s" % (out, e.strerror or e.__class__.__name__))
    sys.stdout.write("wrote %s\n" % target)


# ------------------------------------------------------------ comments ----

def _walk_ranges(body):
    """Walk document.xml in order. Returns {comment_id: range record}."""
    ranges = {}
    st = {"pid": 0, "in_para": 0, "para_text": "", "skip": 0}

    def add_text(s):
        if st["skip"]:
            return
        for r in ranges.values():
            if r["open"]:
                r["cur"].append(s)

    def flush():
        for r in ranges.values():
            if r["open"]:
                piece = "".join(r["cur"]).strip()
                if piece:
                    r["pieces"].append((st["pid"], piece))
                r["cur"] = []

    def walk(node):
        for child in node:
            tag = child.tag
            if tag == MC_FALLBACK:
                continue
            if tag == W + "commentRangeStart":
                cid = child.get(W + "id")
                if cid is not None and cid not in ranges:
                    inside = bool(st["in_para"])
                    ranges[cid] = {"paragraph": st["para_text"] if inside else None,
                                   "start_pid": st["pid"] if inside else None,
                                   "pieces": [], "cur": [], "open": True, "closed": False}
            elif tag == W + "commentRangeEnd":
                r = ranges.get(child.get(W + "id"))
                if r is not None and r["open"]:
                    piece = "".join(r["cur"]).strip()
                    if piece:
                        r["pieces"].append((st["pid"], piece))
                    r["cur"] = []
                    r["open"] = False
                    r["closed"] = True
            elif tag == W + "moveFrom":
                st["skip"] += 1
                walk(child)
                st["skip"] -= 1
            elif tag == W + "t":
                if child.text:
                    add_text(child.text)
            elif tag == W + "tab":
                add_text("\t")
            elif tag in (W + "br", W + "cr"):
                add_text(" ")
            elif tag == W + "p":
                if st["in_para"]:           # text-box paragraph inside a paragraph
                    add_text(" ")
                    walk(child)
                    add_text(" ")
                else:
                    st["pid"] += 1
                    st["in_para"] = 1
                    st["para_text"] = FD._para_text_accepted(child)
                    for r in ranges.values():
                        if r["open"] and r["paragraph"] is None:
                            r["paragraph"], r["start_pid"] = st["para_text"], st["pid"]
                    walk(child)
                    flush()
                    st["in_para"] = 0
                    st["para_text"] = ""
            else:
                walk(child)

    walk(body)
    flush()
    return ranges


def docx_comments(path):
    zf = open_docx(path)
    with zf:
        doc_raw = read_part(zf, "word/document.xml", True)
        com_raw = read_part(zf, "word/comments.xml", False)
        doc = parse_xml(doc_raw, "word/document.xml")
        com = parse_xml(com_raw, "word/comments.xml") if com_raw is not None else None
    if com is None:
        return [], False
    try:
        ranges = _walk_ranges(doc)
    except RecursionError:
        raise ScanError("word/document.xml is nested too deeply to read")
    out = []
    for c in com.iter(W + "comment"):
        cid = c.get(W + "id")
        text = "\n".join(FD._para_text_accepted(p) for p in FD._shallow(c, W + "p")).strip()
        r = ranges.get(cid)
        if r is None:
            anchor, para, closed = "", "", None
        else:
            keep = r["pieces"] if r["closed"] else [x for x in r["pieces"] if x[0] == r["start_pid"]]
            anchor, para, closed = " ".join(p for _, p in keep), r["paragraph"] or "", r["closed"]
        out.append({
            "id": cid,
            "author": c.get(W + "author"),
            "date": c.get(W + "date"),
            "text": text,
            "anchored": r is not None,
            "range_closed": closed,
            "anchor_text": anchor,
            "paragraph": para,
            "mentions_reference": bool(MENTION_RE.search(text)),
        })
    return out, True


def text_markers(text):
    out = []
    for i, line in enumerate(text.splitlines(), 1):
        sq = squash(line)
        for m in MARKER_RE.finditer(sq):
            out.append({"line": i, "marker": m.group(0), "text": sq.strip()})
    return out


def cmd_comments(path):
    kind = draft_kind(path)
    res = {"tool": "ref_scan", "command": "comments", "draft": str(path), "format": kind,
           "mention_words": MENTION_WORDS, "marker_list": ["[%s]" % m for m in MARKERS],
           "comments": [], "markers": [], "warnings": []}
    if kind == "docx":
        res["comments"], res["has_comments_part"] = docx_comments(path)
    else:
        text, res["warnings"] = read_text(path)
        res["markers"] = text_markers(text)
        res["position_unit"] = "line"
    res["count"] = len(res["comments"]) + len(res["markers"])
    res["note"] = ("Every comment is listed. Only mentions_reference is computed (a whole-word, "
                   "case-insensitive match on mention_words); nothing else is classified.")
    return res


# ----------------------------------------------------------- numbering ----

def docx_accepted_lines(path):
    zf = open_docx(path)
    with zf:
        raw = read_part(zf, "word/document.xml", True)
    root = parse_xml(raw, "word/document.xml")
    try:
        return FD.extract_text_accepted(root).split("\n")
    except RecursionError:
        raise ScanError("word/document.xml is nested too deeply to read")


def _expand(token, line, warnings):
    """Numbers named by one bracket item; token is 'n' or 'a-b'."""
    parts = re.split(DASH_CLASS, token)
    if len(parts) == 1:
        return [int(parts[0])]
    a, b = int(parts[0]), int(parts[1])
    if b < a:
        warnings.append("line %d: reversed range %r not counted" % (line, token))
        return []
    if b - a > MAX_RANGE_SPAN:
        warnings.append("line %d: range %r spans more than %d numbers and is not counted"
                        % (line, token, MAX_RANGE_SPAN))
        return []
    return list(range(a, b + 1))


def numbering_report(lines, unit="line"):
    # 1. code blocks: blank them so positions stay stable; collapse blank runs
    in_fence, clean = False, []
    for ln in lines:
        if FENCE_RE.match(squash(ln)):
            in_fence = not in_fence
            clean.append("")
        elif in_fence:
            clean.append("")
        else:
            clean.append(CODE_SPAN_RE.sub(" ", squash(ln)))

    # 2. reference list region: the LAST heading named References, Bibliography or Works Cited
    head_idx = head_level = None
    for i, ln in enumerate(clean):
        if len(ln) < 200:
            level, name = heading_parts(ln)
            if name in REF_NAMES:
                head_idx, head_level = i, level
    warnings, ignored, marks, entries, unparsed = [], [], [], [], []
    start = end = None
    if head_idx is not None:
        start, end = head_idx + 1, len(clean)
        if head_level:
            for j in range(start, len(clean)):
                s = clean[j].strip()
                lvl = len(s) - len(s.lstrip("#"))
                if 1 <= lvl <= head_level and len(s) > lvl and s[lvl].isspace():
                    end = j
                    break
        prev = None
        for j in range(start, end):
            m = ENTRY_RE.match(clean[j])
            if not m:
                continue
            n = int(m.group(1) or m.group(2))
            if prev is not None and n == 1 and prev >= 2:
                warnings.append("line %d: an entry numbered 1 after entry %d ends the reference list" % (j + 1, prev))
                end = j
                break
            if prev is not None and 1500 <= n <= 2199 and n - prev > 1:
                unparsed.append({"line": j + 1, "text": clean[j].strip()[:80],
                                 "reason": "year-like number more than 1 above the previous entry: read as a wrapped line"})
                continue
            entries.append({"number": n, "line": j + 1})
            prev = n
    list_nums = [e["number"] for e in entries]
    max_list = max(list_nums) if list_nums else 0

    # 3. citations in everything outside the list region
    for i, ln in enumerate(clean):
        if start is not None and start - 1 <= i < end:
            continue
        line_no = i + 1
        work = ln
        for m in BRACKET_RANGE_RE.finditer(ln):
            a, b = int(m.group(1)), int(m.group(2))
            if a == 0 or b == 0:
                ignored.append({"line": line_no, "text": m.group(0), "reason": "contains 0 (an interval, not citations)"})
            else:
                nums = _expand("%d-%d" % (a, b), line_no, warnings)
                if nums:
                    marks.append({"line": line_no, "text": m.group(0), "numbers": nums})
            work = work[:m.start()] + " " * (m.end() - m.start()) + work[m.end():]
        for m in CITE_RE.finditer(work):
            body, text = m.group(1), m.group(0)
            before, after = work[:m.start()], work[m.end():m.end() + 1]
            if after == "(":
                ignored.append({"line": line_no, "text": text, "reason": "markdown link"})
                continue
            if after == ":" and not before.strip():
                ignored.append({"line": line_no, "text": text, "reason": "markdown link definition"})
                continue
            if CI_RE.search(before):
                ignored.append({"line": line_no, "text": text, "reason": "interval after CI"})
                continue
            items = [t.strip() for t in re.split(r"[,;]", body)]
            toks = [int(x) for x in re.findall(r"\d+", body)]
            if 0 in toks:
                ignored.append({"line": line_no, "text": text, "reason": "contains 0 (an interval, not citations)"})
                continue
            if len(items) == 1 and not re.search(DASH_CLASS, items[0]):
                n = int(items[0])
                if len(items[0]) == 4 and 1500 <= n <= 2199 and n > max_list:
                    ignored.append({"line": line_no, "text": text,
                                    "reason": "year-like number larger than the last list number"})
                    continue
            nums = []
            for t in items:
                nums.extend(_expand(re.sub(r" ", "", t), line_no, warnings))
            if nums:
                marks.append({"line": line_no, "text": text, "numbers": nums})
    marks.sort(key=lambda mk: mk["line"])

    res = {"tool": "ref_scan", "command": "numbering", "position_unit": unit, "not_covered": NOT_COVERED,
           "rules": {"citation": "every bracket holding numbers or ranges, e.g. [3], [3,4], [5-7] (hyphen or en dash); "
                                 "[2]-[4] is the range 2..4",
                     "reference_list": "the last heading named References, Bibliography or Works Cited, to the next "
                                       "heading of the same or higher level (markdown), a line numbered 1 after an "
                                       "entry numbered 2 or more, or the end of the text",
                     "list_entry": "a line starting 1., [1] or 1)",
                     "ignored": "brackets followed by '(' or at a line start followed by ':', containing 0, after CI, "
                                "or a lone year-like number (1500 to 2199) larger than the last list number; "
                                "each is listed under ignored with its reason"}}
    if not marks and not entries:
        res.update({"style": "not_numbered",
                    "claim": "no numeric citation and no numbered reference list were found; nothing else is claimed",
                    "ignored": ignored, "warnings": warnings, "unparsed_lines": unparsed})
        return res

    cited_order = []
    for mk in marks:
        for n in mk["numbers"]:
            if n not in cited_order:
                cited_order.append(n)
    cited = set(cited_order)
    violations, seen = [], 0
    first_line = {}
    for mk in marks:
        for n in mk["numbers"]:
            if n not in first_line:
                first_line[n] = mk["line"]
                seen += 1
                if n != seen:
                    violations.append({"number": n, "line": mk["line"], "expected": seen})

    res["style"] = "numbered"
    res["citation_marks"] = len(marks)
    res["cited_numbers"] = sorted(cited)
    res["first_mention_order"] = cited_order
    res["order_violations"] = violations
    res["order_note"] = ("Order is checked against first-mention numbering (1, 2, 3, ...). A list numbered "
                         "another way, for example alphabetically, will show violations that are not errors.")
    res["ignored"] = ignored
    res["warnings"] = warnings
    res["unparsed_lines"] = unparsed
    if head_idx is None:
        res["reference_list"] = {"found": False}
        why = "no reference list heading was found, so list comparisons are not made"
    elif not entries:
        res["reference_list"] = {"found": True, "heading_line": head_idx + 1, "entries": None}
        why = ("the reference list has no typed numbers (Word may generate them), so list comparisons are "
               "not made")
    else:
        counts = {}
        for e in entries:
            counts.setdefault(e["number"], []).append(e["line"])
        res["reference_list"] = {"found": True, "heading_line": head_idx + 1, "entries": len(entries),
                                 "highest_number": max_list}
        res["cited_without_entry"] = sorted(cited - set(list_nums))
        res["list_never_cited"] = sorted(set(list_nums) - cited)
        res["duplicate_list_numbers"] = [{"number": n, "lines": ls} for n, ls in sorted(counts.items()) if len(ls) > 1]
        res["gaps_in_list"] = [n for n in range(1, max_list + 1) if n not in counts]
        return res
    for k in ("cited_without_entry", "list_never_cited", "duplicate_list_numbers", "gaps_in_list"):
        res[k] = None
    res["not_computed"] = why
    return res


def cmd_numbering(path):
    kind = draft_kind(path)
    warnings = []
    if kind == "docx":
        lines, unit = docx_accepted_lines(path), "paragraph"
    else:
        text, warnings = read_text(path)
        lines, unit = text.splitlines(), "line"
    res = numbering_report(lines, unit)
    res["warnings"] = warnings + res["warnings"]
    res["draft"] = str(path)
    res["format"] = kind
    return res


# ---------------------------------------------------------------- main ----

def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--root", default=".", help="project root; --out must resolve inside it "
                        "(default: current directory). A relative DRAFT or --out is read from here.")
    common.add_argument("--out", default=None, help="write the JSON here instead of stdout; never overwrites")
    ap = argparse.ArgumentParser(description="Deterministic pre-pass for /ref-check.")
    sub = ap.add_subparsers(dest="command", required=True)
    for name, hlp in (("comments", "list comments or inline reference markers"),
                      ("numbering", "check numeric citations against the numbered list")):
        p = sub.add_parser(name, parents=[common], help=hlp)
        p.add_argument("draft", help=".docx, .md or .txt")
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        path = resolve(args.root, args.draft)
        res = cmd_comments(path) if args.command == "comments" else cmd_numbering(path)
        emit(res, args.root, args.out)
    except ScanError as e:
        sys.stderr.write("ref_scan: %s\n" % e)
        return 2
    except (OSError, UnicodeError, RecursionError, MemoryError, zipfile.BadZipFile) as e:
        sys.stderr.write("ref_scan: cannot process the input (%s)\n" % e.__class__.__name__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
