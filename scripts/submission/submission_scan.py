#!/usr/bin/env python3
"""Deterministic pre-pass for /submission-prep. Standard library only, Python 3.9.

Three commands. All print JSON to stdout, or write it with --out PATH.

  counts DRAFT.md    words per top-level section, the abstract, the main text and
                     the reference list, plus the figure and table labels mentioned.
  figures PATH...    per file: format (from magic bytes), bytes, pixel size and
                     resolution where the file itself records them.
  phrases DRAFT.md   counts and line numbers of a fixed list of formulaic phrases.

Word-count rule: strip Markdown markup, split on whitespace, and drop tokens with
no letter or digit. Underscores inside a word are kept and bracketed citation
markers count as words. A journal may count differently (hyphenated words,
numbers, equations, headings); the output says so. Setext headings are not
recognised. Only .md, .markdown and .txt drafts are read; binary files are refused.

Exclusions in `counts`: the YAML front matter, HTML comments, fenced code blocks,
heading text, image lines, pipe-table rows and caption paragraphs are not counted
in a section, and a Keywords line inside the Abstract is reported as keywords_words,
not in abstract_words. The Abstract and reference list are reported separately and are not
part of the main text. Acknowledgements, data statements and other back matter
are NOT excluded; a journal may exclude them.

Top-level section: the shallowest heading level. When that level has exactly one
heading and deeper headings exist, that heading is the title and the next level
down is the top level.

Caption paragraph: a line starting with Figure N, Fig. N or Table N (N a number),
optionally in bold or italics, followed by . : | or a dash, and the non-blank
lines after it. "Figure 2 shows ..." is body text, not a caption.

Figure files: width, height and dpi are read from the file's own headers only
(PNG IHDR and pHYs, JPEG SOF, JFIF and EXIF, TIFF IFD0). Never inferred. Any
value not read is null with a reason under `not_measured`. PDF, SVG, EPS and
other formats report format and size only.

Exit codes: 0 ok, 2 unusable input (one line on stderr, no traceback).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import struct
import sys
from pathlib import Path

EN, EM = chr(0x2013), chr(0x2014)
DASH_CLASS = "[\\-" + EN + EM + "]"
FENCE_RE = re.compile(r"^ {0,3}(```|~~~)")
CAPTION_RE = re.compile(r"^[*_]{0,2}(Figure|Fig\.?|Table) (\d{1,4})[*_]{0,2} ?[.:|" + "\\-" + EN + EM + "]",
                        re.IGNORECASE)
_SEP = r"(?: ?, ?(?:and |& ?)?| (?:and|&) | ?" + DASH_CLASS + r" ?)"
LABEL_RE = re.compile(r"\b(Figures?|Figs?\.?|Tables?) ?(\d{1,4}(?:" + _SEP + r"\d{1,4}){0,60})", re.IGNORECASE)
MAX_LABEL_SPAN = 50
REF_NAMES = ("references", "bibliography", "works cited")
ABSTRACT_NAMES = ("abstract",)
KEYWORDS_RE = re.compile(r"^[*_]{0,2}key ?words?[*_]{0,2} ?:", re.IGNORECASE)
ENTRY_RE = re.compile(r"^ ?(?:\[(\d{1,4})\]|(\d{1,4})[.)]) \S")
BULLET_RE = re.compile(r"^ ?[-*+] \S")

WORD_RULE = ("whitespace-separated tokens after stripping Markdown markup; tokens with no letter or "
             "digit are dropped; underscores inside a word are kept; bracketed citation markers such as [3] "
             "are counted as words")
COUNT_CAVEAT = "A journal may count differently, for example hyphenated words, numbers, equations or headings."

PHRASES = {
    "formulaic connective": [
        "moreover", "furthermore", "additionally", "in addition", "consequently",
        "in conclusion", "in summary", "to summarize", "to summarise", "overall",
        "notably", "importantly", "crucially", "interestingly", "ultimately",
    ],
    "filler": [
        "it is important to note that", "it is worth noting that", "it should be noted that",
        "it is worth mentioning", "in order to", "due to the fact that", "a wide range of",
        "a growing body of", "in recent years", "in today's world",
    ],
    "stock phrase": [
        "plays a crucial role", "plays a pivotal role", "plays a vital role", "delve into",
        "delves into", "shed light on", "sheds light on", "in the realm of",
        "navigate the complexities", "a testament to", "underscores the importance",
        "highlights the importance", "paves the way", "rich tapestry", "multifaceted",
        "leverage", "leveraging", "utilize", "utilise",
    ],
}
MAX_LINES_PER_PHRASE = 50
READ_CAP = 64 * 1024 * 1024
TEXT_SUFFIXES = (".md", ".markdown", ".txt")


class ScanError(Exception):
    """Unusable input; the message is printed as one line."""


# ------------------------------------------------------------------ io ----

def squash(s):
    """Collapse runs of blanks so no pattern meets a long whitespace run."""
    return re.sub(r"[ \t\r\f\v]{2,}", " ", s)


def resolve(root, p):
    path = Path(p)
    if not path.is_absolute():
        path = Path(root) / path
    return path


def read_text(path):
    """(text, warnings). Refuses non-text suffixes and binary content."""
    if path.suffix.lower() not in TEXT_SUFFIXES:
        raise ScanError("unsupported draft type %r (use .md, .markdown or .txt)" % path.suffix)
    try:
        if path.stat().st_size > READ_CAP:
            raise ScanError("%s is larger than %d MB" % (path.name, READ_CAP // 1048576))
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


# --------------------------------------------------------------- words ----

def parse_heading(line):
    """(level, text) for an ATX heading, else None. A closing run of # counts only
    when a space precedes it, so 'Using C#' keeps its #."""
    s = line.strip()
    n = 0
    while n < len(s) and s[n] == "#":
        n += 1
    if n == 0 or n > 6 or n >= len(s) or not s[n].isspace():
        return None
    text = s[n:].strip()
    k = len(text.rstrip("#"))
    if 0 < k < len(text) and text[k - 1].isspace():
        text = text[:k].rstrip()
    return n, text


def norm_name(text):
    """Lower-case heading name without emphasis marks, a leading number or a colon."""
    name = text.strip().strip("*_").strip()
    k = 0
    while k < len(name) and name[k].isdigit():
        k += 1
    if 0 < k < len(name) and name[k] in ".)":
        k += 1
    if k and k < len(name) and (name[k - 1] in ".)" or name[k].isspace()):
        name = name[k:].strip()
    return name.strip("*_").strip().rstrip(":").strip().lower()


def strip_markup(line):
    s = re.sub(r"<!--.{0,2000}?-->", " ", line)
    s = re.sub(r"!\[[^\]]{0,500}\]\([^)]{0,500}\)", " ", s)
    s = re.sub(r"\[([^\]]{0,500})\]\([^)]{0,500}\)", r"\1", s)
    s = re.sub(r"</?[A-Za-z][^>]{0,500}>", " ", s)
    s = re.sub(r"^ ?(?:> ?)+", "", s)
    s = re.sub(r"^ ?(?:[-*+]|\d+[.)]) ", "", s)
    s = re.sub(r"(?<!\w)_+|_+(?!\w)", " ", s)
    s = re.sub(r"[`*~|#]", " ", s)
    return s


def count_words(text):
    return sum(1 for t in strip_markup(text).split() if re.search(r"\w", t))


def clean_lines(text):
    """(line_number, text, kind) with kind in text|heading|caption|keywords|table|skip."""
    lines = text.splitlines()
    i, n = 0, len(lines)
    if n and lines[0].strip() == "---":
        for j in range(1, n):
            if lines[j].strip() in ("---", "..."):
                i = j + 1
                break
    out, in_fence, in_comment, in_caption, in_kw = [], False, False, False, False
    for k in range(i):
        out.append((k + 1, "", "skip"))
    while i < n:
        ln = squash(lines[i])
        s = ln.strip()
        kind = "text"
        if FENCE_RE.match(ln):
            in_fence = not in_fence
            kind = "skip"
        elif in_fence:
            kind = "skip"
        elif in_comment or s.startswith("<!--"):
            kind = "skip"
            in_comment = "-->" not in s
        elif not s:
            in_caption = in_kw = False
        elif parse_heading(ln):
            kind = "heading"
            in_caption = in_kw = False
        elif s.startswith("!["):
            kind = "skip"
        elif CAPTION_RE.match(s):
            kind = "caption"
            in_caption = True
        elif in_caption:
            kind = "caption"
        elif KEYWORDS_RE.match(s) or in_kw:
            kind = "keywords"
            in_kw = True
        elif s.startswith("|"):
            kind = "table"
        out.append((i + 1, ln, kind))
        i += 1
    return out


def split_sections(cl):
    heads = []
    for no, ln, kind in cl:
        if kind == "heading":
            lvl, name = parse_heading(ln)
            heads.append((no, lvl, name))
    if not heads:
        return None, None, [], 10 ** 9
    top = min(h[1] for h in heads)
    title = None
    if sum(1 for h in heads if h[1] == top) == 1 and any(h[1] > top for h in heads):
        title = [h for h in heads if h[1] == top][0]
        top = min(h[1] for h in heads if h[1] > top)
    secs = []
    for no, lvl, name in heads:
        if lvl == top:
            secs.append({"name": name, "heading_line": no, "level": lvl, "end": None})
        elif lvl < top:
            if secs and secs[-1]["end"] is None:
                secs[-1]["end"] = no
    for a, b in zip(secs, secs[1:]):
        if a["end"] is None or a["end"] > b["heading_line"]:
            a["end"] = b["heading_line"]
    first = secs[0]["heading_line"] if secs else 10 ** 9
    return top, title, secs, first


def section_range(cl, names):
    """(first_line, end_line) of the last heading whose name is in names, to the next
    heading of the same or higher level; None when there is none."""
    found = None
    for no, ln, kind in cl:
        if kind == "heading":
            lvl, name = parse_heading(ln)
            if norm_name(name) in names:
                found = (no, lvl)
    if not found:
        return None
    end = 10 ** 9
    for no, ln, kind in cl:
        if kind == "heading" and no > found[0] and parse_heading(ln)[0] <= found[1]:
            end = no
            break
    return found[0], end


def reference_entries(rows):
    """Entry count and the method used."""
    numbered = [1 for ln in rows if ENTRY_RE.match(ln)]
    if numbered:
        return len(numbered), "numbered entries (1. / [1] / 1))"
    bullets = [1 for ln in rows if BULLET_RE.match(ln)]
    if bullets:
        return len(bullets), "bullet entries"
    blocks, cur = 0, False
    for ln in rows:
        if ln.strip():
            if not cur:
                blocks += 1
            cur = True
        else:
            cur = False
    return blocks, "blank-line separated paragraphs"


def label_numbers(cap):
    nums, pending = [], False
    for tok in re.findall(r"\d+|" + DASH_CLASS, cap):
        if tok.isdigit():
            n = int(tok)
            if pending and nums:
                a = nums[-1]
                if a < n and n - a <= MAX_LABEL_SPAN:
                    nums.extend(range(a + 1, n + 1))
            else:
                nums.append(n)
            pending = False
        else:
            pending = True
    return nums


def labels(text):
    figs, tabs = set(), set()
    for m in LABEL_RE.finditer(text):
        (tabs if m.group(1).lower().startswith("t") else figs).update(label_numbers(m.group(2)))
    return sorted(figs), sorted(tabs)


def cmd_counts(path):
    text, warnings = read_text(path)
    cl = clean_lines(text)
    top, title, secs, first = split_sections(cl)
    sections, abstract, ref_words, ref_entries, ref_method = [], None, 0, None, None
    keywords_words = 0
    cap_total = tab_total = 0
    body_words = 0
    figcaps, tabcaps = set(), set()
    for no, ln, kind in cl:
        if kind == "caption":
            m = CAPTION_RE.match(ln.strip())
            if m:
                (tabcaps if m.group(1).lower().startswith("t") else figcaps).add(int(m.group(2)))

    def tally(lo, hi):
        w = cw = tw = kw = 0
        rows = []
        for no, ln, kind in cl:
            if lo < no < hi:
                if kind == "text":
                    w += count_words(ln)
                    rows.append(ln)
                elif kind == "keywords":
                    kw += count_words(ln)
                elif kind == "caption":
                    cw += count_words(ln)
                elif kind == "table":
                    tw += count_words(ln)
        return w, cw, tw, rows, kw

    preamble = tally(0, first)
    for s in secs:
        end = s["end"] if s["end"] is not None else 10 ** 9
        w, cw, tw, rows, kw = tally(s["heading_line"], end)
        name = s["name"]
        role = "main"
        if norm_name(name) in ABSTRACT_NAMES:
            role = "abstract"
            abstract = w
            keywords_words += kw
        elif norm_name(name) in REF_NAMES:
            role = "references"
            ref_words = w + kw
            ref_entries, ref_method = reference_entries(rows)
        else:
            w += kw
        sections.append({"name": name, "level": s["level"], "heading_line": s["heading_line"], "role": role,
                         "words": w, "caption_words": cw, "table_words": tw})
        if role == "main":
            body_words += w
        cap_total += cw
        tab_total += tw
    if not secs:
        body_words = preamble[0] + preamble[4]
    figs, tabs = labels("\n".join(ln for no, ln, kind in cl if kind in ("text", "caption", "table", "keywords")))
    return {
        "tool": "submission_scan", "command": "counts", "draft": str(path),
        "word_count_rule": WORD_RULE, "caveat": COUNT_CAVEAT,
        "title": title[2] if title else None,
        "top_level": top,
        "sections": sections,
        "preamble_words": preamble[0] if secs else None,
        "abstract_found": abstract is not None,
        "abstract_words": abstract,
        "keywords_words": keywords_words if abstract is not None else None,
        "main_text_words": body_words,
        "caption_words_excluded": cap_total,
        "table_words_excluded": tab_total,
        "reference_list_found": ref_entries is not None,
        "reference_list_words_excluded": ref_words,
        "reference_entries": ref_entries,
        "reference_entry_method": ref_method,
        "figure_labels_mentioned": figs,
        "table_labels_mentioned": tabs,
        "figure_captions_found": sorted(figcaps),
        "table_captions_found": sorted(tabcaps),
        "exclusions_applied": ["front matter", "HTML comments", "fenced code", "heading text", "image lines",
                               "pipe-table rows", "caption paragraphs", "Abstract section",
                               "Keywords line in the Abstract", "reference list section"],
        "not_excluded": ["acknowledgements, data statements and other back matter", "text before the first "
                         "section (counted as main text only when the draft has no sections)"],
        "not_handled": ["setext headings"],
        "labels_note": "Numbers after Figure, Fig. or Table are read when joined by commas, 'and' or '&'; a simple "
                       "range such as 'Figures 1-3' (hyphen or en dash, at most %d apart) is expanded; anything "
                       "more complex is not." % MAX_LABEL_SPAN,
        "warnings": warnings,
    }


# ------------------------------------------------------------- figures ----

class Trunc(Exception):
    pass


class Buf(object):
    """Random-access reader over a file object or bytes; raises Trunc on short reads."""

    def __init__(self, fh=None, data=None, size=None):
        self.fh, self.data = fh, data
        self.size = len(data) if data is not None else size

    def read(self, off, n):
        if off < 0 or n < 0 or off + n > self.size:
            raise Trunc()
        if self.data is not None:
            return self.data[off:off + n]
        self.fh.seek(off)
        b = self.fh.read(n)
        if len(b) != n:
            raise Trunc()
        return b


def tiff_ifd0(buf, base=0):
    """Read IFD0 of a TIFF structure at buf[base:]. Returns dict of tag -> value."""
    head = buf.read(base, 8)
    if head[:2] == b"II":
        e = "<"
    elif head[:2] == b"MM":
        e = ">"
    else:
        raise Trunc()
    if struct.unpack(e + "H", head[2:4])[0] != 42:
        raise Trunc()
    off = struct.unpack(e + "I", head[4:8])[0]
    count = struct.unpack(e + "H", buf.read(base + off, 2))[0]
    if count > 4096:
        raise Trunc()
    raw = buf.read(base + off + 2, 12 * count)
    tags = {}
    try:
        tags["next_ifd"] = struct.unpack(e + "I", buf.read(base + off + 2 + 12 * count, 4))[0]
    except Trunc:
        tags["next_ifd"] = 0
    for k in range(count):
        tag, typ, cnt = struct.unpack(e + "HHI", raw[12 * k:12 * k + 8])
        val = raw[12 * k + 8:12 * k + 12]
        if tag in (256, 257, 296) and cnt == 1:
            if typ == 3:
                tags[tag] = struct.unpack(e + "H", val[:2])[0]
            elif typ == 4:
                tags[tag] = struct.unpack(e + "I", val)[0]
        elif tag in (282, 283) and typ == 5 and cnt == 1:
            ptr = struct.unpack(e + "I", val)[0]
            num, den = struct.unpack(e + "II", buf.read(base + ptr, 8))
            tags[tag] = (num, den)
    return tags


def tiff_dpi(tags):
    """(dpi_x, dpi_y, reason). Unit 2 inch (also the TIFF default), 3 cm."""
    if 282 not in tags or 283 not in tags:
        return None, None, "the file records no resolution tag"
    unit = tags.get(296, 2)
    if unit == 1:
        return None, None, "ResolutionUnit is 'none' (aspect ratio only)"
    if unit not in (2, 3):
        return None, None, "ResolutionUnit %d is not understood" % unit
    out = []
    for t in (282, 283):
        num, den = tags[t]
        if den == 0:
            return None, None, "a resolution value has a zero denominator"
        v = num / float(den)
        out.append(round(v * 2.54 if unit == 3 else v, 2))
    return out[0], out[1], None


def magic_format(head):
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if head.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return "TIFF"
    if head[:4] in (b"II+\x00", b"MM\x00+"):
        return "BigTIFF"
    if head.startswith(b"%PDF-"):
        return "PDF"
    if head.startswith(b"%!PS") or head.startswith(b"\xc5\xd0\xd3\xc6"):
        return "EPS"
    if head.startswith(b"GIF87a") or head.startswith(b"GIF89a"):
        return "GIF"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "WebP"
    if head.startswith(b"BM"):
        return "BMP"
    probe = head.lstrip(b"\xef\xbb\xbf \t\r\n")
    if (probe.startswith(b"<svg") or probe.startswith(b"<?xml") or probe.startswith(b"<!DOCTYPE svg")) \
            and b"<svg" in head:
        return "SVG"
    return "unknown"


def read_png(buf):
    r = {"width_px": None, "height_px": None, "dpi_x": None, "dpi_y": None}
    warns = []
    off = 8
    ihdr = False
    dpi_reason = "no pHYs chunk before the image data"
    while True:
        try:
            ln, typ = struct.unpack(">I4s", buf.read(off, 8))
        except Trunc:
            raise Trunc()
        if not ihdr:
            if typ != b"IHDR" or ln != 13:
                raise ScanError("PNG does not start with a valid IHDR chunk")
            w, h = struct.unpack(">II", buf.read(off + 8, 8))
            if w == 0 or h == 0:
                raise ScanError("PNG header gives a zero dimension")
            r["width_px"], r["height_px"] = w, h
            ihdr = True
        elif typ == b"pHYs" and ln == 9:
            x, y, unit = struct.unpack(">IIB", buf.read(off + 8, 9))
            if unit == 1:
                r["dpi_x"], r["dpi_y"] = round(x * 0.0254, 2), round(y * 0.0254, 2)
                dpi_reason = None
            else:
                dpi_reason = "pHYs unit is unspecified (aspect ratio only)"
            break
        elif typ in (b"IDAT", b"IEND"):
            break
        off += 12 + ln
    if buf.size < 12 or buf.read(buf.size - 12, 12) != b"\x00\x00\x00\x00IEND\xaeB`\x82":
        warns.append("file does not end with an IEND chunk (truncated or damaged)")
    return r, dpi_reason, warns


def _jfif_dpi(seg):
    units, xd, yd = struct.unpack(">BHH", seg[9:14])
    if units == 1:
        return float(xd), float(yd), None
    if units == 2:
        return round(xd * 2.54, 2), round(yd * 2.54, 2), None
    return None, None, "JFIF density units are unspecified (aspect ratio only)"


def read_jpeg(buf):
    r = {"width_px": None, "height_px": None, "dpi_x": None, "dpi_y": None}
    warns = []
    jfif = exif = None
    off = 2
    while True:
        b = buf.read(off, 2)
        if b[0] != 0xFF:
            raise ScanError("JPEG marker segment is malformed")
        m = b[1]
        if m == 0xFF:
            off += 1
            continue
        if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7:
            off += 2
            continue
        if m in (0xD9, 0xDA):
            break
        ln = struct.unpack(">H", buf.read(off + 2, 2))[0]
        if ln < 2:
            raise ScanError("JPEG segment length is invalid")
        if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
            if ln < 8:
                raise ScanError("JPEG frame header is shorter than its fields")
            h, w = struct.unpack(">HH", buf.read(off + 5, 4))
            if w == 0 or h == 0:
                raise ScanError("JPEG header gives a zero dimension")
            r["width_px"], r["height_px"] = w, h
        elif m == 0xE0 and ln >= 16:
            seg = buf.read(off + 2, ln)
            if seg[2:7] == b"JFIF\x00":
                jfif = _jfif_dpi(seg)
        elif m == 0xE1 and ln >= 16 and exif is None:
            seg = buf.read(off + 4, ln - 2)
            if seg[:6] == b"Exif\x00\x00":
                try:
                    exif = tiff_dpi(tiff_ifd0(Buf(data=seg), 6))
                except (Trunc, struct.error):
                    exif = (None, None, "EXIF block is damaged")
        off += 2 + ln
    if r["width_px"] is None:
        raise ScanError("JPEG has no frame header before the image data")
    reason = "no JFIF or EXIF density in the file"
    cands = [c for c in (jfif, exif) if c and c[0] is not None]
    if len(cands) == 2 and (abs(cands[0][0] - cands[1][0]) > 0.5 or abs(cands[0][1] - cands[1][1]) > 0.5):
        reason = "JFIF and EXIF densities disagree (%s and %s dpi)" % (cands[0][:2], cands[1][:2])
    elif cands:
        r["dpi_x"], r["dpi_y"] = cands[0][0], cands[0][1]
        reason = None
    else:
        notes = [c[2] for c in (jfif, exif) if c and c[2]]
        if notes:
            reason = notes[0]
    tail = buf.read(max(0, buf.size - 64), min(64, buf.size)) if buf.size else b""
    if b"\xff\xd9" not in tail:
        warns.append("file does not end with an end-of-image marker (truncated or damaged)")
    return r, reason, warns


def read_tiff(buf):
    tags = tiff_ifd0(buf)
    w, h = tags.get(256), tags.get(257)
    if not w or not h:
        raise ScanError("TIFF has no width or height tag in its first directory")
    dx, dy, reason = tiff_dpi(tags)
    warns = ["only the first image directory is read"] if tags.get("next_ifd") else []
    return {"width_px": w, "height_px": h, "dpi_x": dx, "dpi_y": dy}, reason, warns


def figure_entry(path):
    ent = {"path": str(path), "format": None, "bytes": None, "width_px": None, "height_px": None,
           "dpi_x": None, "dpi_y": None, "not_measured": {}, "warnings": [], "error": None}
    try:
        if not path.is_file():
            ent["error"] = "not a file or does not exist"
            return ent
        size = path.stat().st_size
        ent["bytes"] = size
        with open(str(path), "rb") as fh:
            head = fh.read(4096)
            fmt = magic_format(head)
            ent["format"] = fmt
            ext = path.suffix.lower().lstrip(".")
            ext_fmt = {"jpg": "JPEG", "jpeg": "JPEG", "tif": "TIFF", "tiff": "TIFF", "png": "PNG", "pdf": "PDF",
                       "svg": "SVG", "eps": "EPS"}.get(ext)
            if ext_fmt and fmt not in (ext_fmt, "BigTIFF"):
                ent["warnings"].append("extension .%s does not match the file's format %s" % (ext, fmt))
            buf = Buf(fh=fh, size=size)
            reader = {"PNG": read_png, "JPEG": read_jpeg, "TIFF": read_tiff}.get(fmt)
            if reader is None:
                why = "%s files are reported as format and size only" % fmt if fmt != "unknown" \
                    else "the file format is not recognised"
                if fmt == "BigTIFF":
                    why = "BigTIFF is not parsed"
                for k in ("width_px", "height_px", "dpi_x", "dpi_y"):
                    ent["not_measured"][k] = why
                return ent
            try:
                vals, dpi_reason, warns = reader(buf)
            except (Trunc, struct.error):
                ent["error"] = "file is truncated or damaged: its headers could not be read"
                return ent
            ent.update(vals)
            ent["warnings"].extend(warns)
            if dpi_reason:
                ent["not_measured"]["dpi_x"] = ent["not_measured"]["dpi_y"] = dpi_reason
    except ScanError as e:
        ent["error"] = str(e)
    except OSError as e:
        ent["error"] = "cannot read the file: %s" % (e.strerror or e.__class__.__name__)
    return ent


def cmd_figures(paths):
    return {"tool": "submission_scan", "command": "figures",
            "files": [figure_entry(p) for p in paths],
            "note": "Pixel size and dpi come from the file's own headers only. null means not measured; "
                    "see not_measured. Print size in cm or inches is not computed."}


# ------------------------------------------------------------- phrases ----

def phrase_regex(p):
    return re.compile(r"(?<![\w'])" + r"\s+".join(re.escape(w) for w in p.split()) + r"(?![\w])", re.IGNORECASE)


def cmd_phrases(path):
    text, warnings = read_text(path)
    cl = clean_lines(text)
    rng = section_range(cl, REF_NAMES)
    if rng:
        cl = [(no, ln, "skip" if rng[0] <= no < rng[1] else kind) for no, ln, kind in cl]
    found, total_words = [], 0
    for no, ln, kind in cl:
        if kind in ("text", "heading", "caption", "keywords"):
            total_words += count_words(ln)
    for cat, plist in PHRASES.items():
        for p in plist:
            rx = phrase_regex(p)
            hits = []
            for no, ln, kind in cl:
                if kind in ("text", "caption", "keywords"):
                    norm = ln.replace(chr(0x2019), "'").replace(chr(0x2018), "'")
                    hits.extend([no] * len(rx.findall(norm)))
            if hits:
                found.append({"phrase": p, "category": cat, "count": len(hits),
                              "lines": hits[:MAX_LINES_PER_PHRASE],
                              "lines_truncated": len(hits) > MAX_LINES_PER_PHRASE})
    found.sort(key=lambda d: (-d["count"], d["phrase"]))
    total = sum(d["count"] for d in found)
    return {"tool": "submission_scan", "command": "phrases", "draft": str(path),
            "phrase_list": PHRASES, "matches": found, "total_matches": total,
            "words_scanned": total_words, "reference_list_skipped": bool(rng),
            "matches_per_1000_words": round(1000.0 * total / total_words, 2) if total_words else None,
            "note": "This is a count of listed phrases per line. It is not an AI-detector score and does not "
                    "predict any detector's result. Phrases split across a line break are not matched. Front "
                    "matter, fenced code, tables and the reference list are skipped.",
            "warnings": warnings}


# ---------------------------------------------------------------- main ----

def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--root", default=".", help="project root; --out must resolve inside it "
                        "(default: current directory). Relative paths are read from here.")
    common.add_argument("--out", default=None, help="write the JSON here instead of stdout; never overwrites")
    ap = argparse.ArgumentParser(description="Deterministic pre-pass for /submission-prep.")
    sub = ap.add_subparsers(dest="command", required=True)
    for name in ("counts", "phrases"):
        p = sub.add_parser(name, parents=[common])
        p.add_argument("draft", help="Markdown draft")
    p = sub.add_parser("figures", parents=[common])
    p.add_argument("paths", nargs="+", help="figure files")
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if args.command == "figures":
            res = cmd_figures([resolve(args.root, p) for p in args.paths])
        elif args.command == "counts":
            res = cmd_counts(resolve(args.root, args.draft))
        else:
            res = cmd_phrases(resolve(args.root, args.draft))
        emit(res, args.root, args.out)
    except ScanError as e:
        sys.stderr.write("submission_scan: %s\n" % e)
        return 2
    except (OSError, UnicodeError, RecursionError, MemoryError) as e:
        sys.stderr.write("submission_scan: cannot process the input (%s)\n" % e.__class__.__name__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
