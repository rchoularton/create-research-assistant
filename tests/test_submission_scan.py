"""scripts/submission/submission_scan.py: counts, figures and phrases. Offline; writes only under tmp_path."""
from __future__ import annotations

import ast
import json
import struct
import subprocess
import sys
import zlib

from conftest import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts" / "submission" / "submission_scan.py"


def run(*args):
    r = subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True, timeout=60)
    return r.returncode, r.stdout, r.stderr


def scan(*args):
    code, out, err = run(*args)
    assert code == 0, err
    return json.loads(out)


# ----------------------------------------------------------- image builders

def chunk(t, d):
    return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)


def png(w=30, h=20, ppm=None, unit=1, iend=True):
    b = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
    if ppm:
        b += chunk(b"pHYs", struct.pack(">IIB", ppm[0], ppm[1], unit))
    b += chunk(b"IDAT", zlib.compress(b"\x00" * (h * (w + 1))))
    return b + (chunk(b"IEND", b"") if iend else b"")


def seg(m, d):
    return b"\xff" + bytes([m]) + struct.pack(">H", len(d) + 2) + d


def jpeg(w=40, h=10, jfif=None, exif=None, eoi=True):
    b = b"\xff\xd8"
    if jfif:
        b += seg(0xE0, b"JFIF\x00\x01\x01" + struct.pack(">BHH", *jfif) + b"\x00\x00")
    if exif:
        b += seg(0xE1, b"Exif\x00\x00" + tiff_bytes(None, None, exif[0], exif[1]))
    b += seg(0xC0, struct.pack(">BHHB", 8, h, w, 1) + b"\x01\x11\x00")
    b += b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00\x12\x34"
    return b + (b"\xff\xd9" if eoi else b"")


def tiff_bytes(w, h, dpi, unit, order="<"):
    """A TIFF structure with the given tags (None to omit). dpi is an integer."""
    ents = []
    extra = b""
    n = (w is not None) + (h is not None) + 2 * (dpi is not None) + (unit is not None)
    data_off = 8 + 2 + 12 * n + 4
    def ent(tag, typ, val):
        return struct.pack(order + "HHI", tag, typ, 1) + val
    if w is not None:
        ents.append(ent(256, 4, struct.pack(order + "I", w)))
    if h is not None:
        ents.append(ent(257, 4, struct.pack(order + "I", h)))
    if dpi is not None:
        for tag in (282, 283):
            ents.append(ent(tag, 5, struct.pack(order + "I", data_off + len(extra))))
            extra += struct.pack(order + "II", dpi, 1)
    if unit is not None:
        ents.append(ent(296, 3, struct.pack(order + "H", unit) + b"\x00\x00"))
    head = (b"II" if order == "<" else b"MM") + struct.pack(order + "HI", 42, 8)
    return head + struct.pack(order + "H", len(ents)) + b"".join(ents) + struct.pack(order + "I", 0) + extra


def fig(tmp_path, name, data):
    p = tmp_path / name
    p.write_bytes(data)
    return p


def figures(tmp_path, *files):
    res = scan("figures", *files, "--root", tmp_path)
    return res["files"]


# ------------------------------------------------------------------ figures

def test_png_size_dpi_and_unspecified_unit(tmp_path):
    a, b, c = figures(tmp_path, fig(tmp_path, "a.png", png(30, 20, (11811, 11811))),
                      fig(tmp_path, "b.png", png(30, 20)), fig(tmp_path, "c.png", png(5, 5, (1, 1), unit=0)))
    assert (a["format"], a["width_px"], a["height_px"], a["dpi_x"], a["dpi_y"]) == ("PNG", 30, 20, 300.0, 300.0)
    assert a["bytes"] > 0 and a["error"] is None and a["warnings"] == []
    assert b["dpi_x"] is None and "pHYs" in b["not_measured"]["dpi_x"] and b["width_px"] == 30
    assert c["dpi_x"] is None and "unspecified" in c["not_measured"]["dpi_x"]


def test_format_from_magic_bytes_not_extension(tmp_path):
    f, = figures(tmp_path, fig(tmp_path, "really_a_png.jpg", png()))
    assert f["format"] == "PNG" and any("does not match" in w for w in f["warnings"])


def test_jpeg_jfif_exif_and_disagreement(tmp_path):
    j1, j2, j3, j4, j5 = figures(
        tmp_path,
        fig(tmp_path, "1.jpg", jpeg(jfif=(1, 300, 300))),
        fig(tmp_path, "2.jpg", jpeg(jfif=(2, 118, 118))),
        fig(tmp_path, "3.jpg", jpeg(jfif=(0, 1, 1), exif=(600, 2))),
        fig(tmp_path, "4.jpg", jpeg(jfif=(1, 72, 72), exif=(300, 2))),
        fig(tmp_path, "5.jpg", jpeg()))
    assert (j1["format"], j1["width_px"], j1["height_px"], j1["dpi_x"]) == ("JPEG", 40, 10, 300.0)
    assert j2["dpi_x"] == 299.72
    assert j3["dpi_x"] == 600.0 and j3["dpi_y"] == 600.0
    assert j4["dpi_x"] is None and "disagree" in j4["not_measured"]["dpi_x"]
    assert j5["dpi_x"] is None and "no JFIF or EXIF" in j5["not_measured"]["dpi_x"]


def test_tiff_both_byte_orders_and_units(tmp_path):
    t1, t2, t3, t4 = figures(
        tmp_path,
        fig(tmp_path, "1.tif", tiff_bytes(200, 100, 300, 2)),
        fig(tmp_path, "2.tif", tiff_bytes(200, 100, 118, 3, ">")),
        fig(tmp_path, "3.tif", tiff_bytes(7, 8, None, None)),
        fig(tmp_path, "4.tif", tiff_bytes(7, 8, 300, 1)))
    assert (t1["format"], t1["width_px"], t1["height_px"], t1["dpi_x"]) == ("TIFF", 200, 100, 300.0)
    assert t2["dpi_x"] == 299.72 and t2["width_px"] == 200
    assert t3["dpi_x"] is None and "no resolution" in t3["not_measured"]["dpi_x"]
    assert t4["dpi_x"] is None and "none" in t4["not_measured"]["dpi_x"]


def test_pdf_svg_eps_report_format_and_size_only(tmp_path):
    pdf, svg, eps, unk = figures(
        tmp_path, fig(tmp_path, "a.pdf", b"%PDF-1.4\n%%EOF"), fig(tmp_path, "a.svg", b'<?xml version="1.0"?><svg/>'),
        fig(tmp_path, "a.eps", b"%!PS-Adobe-3.0 EPSF-3.0\n"), fig(tmp_path, "a.bin", b"\x00\x01\x02"))
    assert [pdf["format"], svg["format"], eps["format"], unk["format"]] == ["PDF", "SVG", "EPS", "unknown"]
    for f in (pdf, svg, eps, unk):
        assert f["bytes"] > 0 and f["width_px"] is None and f["dpi_x"] is None
        assert set(f["not_measured"]) == {"width_px", "height_px", "dpi_x", "dpi_y"} and f["error"] is None


def test_truncated_and_hostile_files_give_entries_not_tracebacks(tmp_path):
    good = png(30, 20, (11811, 11811))
    files = [
        fig(tmp_path, "t1.png", good[:20]),                       # inside IHDR
        fig(tmp_path, "t2.png", png(iend=False)),                 # IHDR intact, no IEND
        fig(tmp_path, "t3.png", b"\x89PNG\r\n\x1a\n" + chunk(b"IDAT", b"x")),   # no IHDR
        fig(tmp_path, "t4.png", b"\x89PNG\r\n\x1a\n"),
        fig(tmp_path, "t5.jpg", b"\xff\xd8\xff\xe0\x00"),
        fig(tmp_path, "t6.jpg", jpeg(eoi=False)),
        fig(tmp_path, "t7.jpg", b"\xff\xd8\xff\xe1\xff\xff" + b"Exif\x00\x00" + b"II*\x00"),
        fig(tmp_path, "t8.tif", b"II*\x00\xff\xff\xff\x7f"),
        fig(tmp_path, "t9.tif", b"II*\x00\x08\x00\x00\x00\xff\xff"),
        fig(tmp_path, "zero.png", png(0, 5)),
        fig(tmp_path, "empty.png", b""),
        tmp_path / "missing.png", tmp_path,
    ]
    res = figures(tmp_path, *files)
    by = {f["path"].split("/")[-1]: f for f in res}
    for name in ("t1.png", "t3.png", "t4.png", "t5.jpg", "t8.tif", "t9.tif", "zero.png", "missing.png"):
        assert by[name]["error"], name
    assert by["t2.png"]["error"] is None and any("IEND" in w for w in by["t2.png"]["warnings"])
    assert any("end-of-image" in w for w in by["t6.jpg"]["warnings"])
    assert by["t7.jpg"]["error"]
    assert by["empty.png"]["format"] == "unknown" and by[tmp_path.name]["error"]


def test_tiff_with_huge_entry_count_is_an_error(tmp_path):
    f, = figures(tmp_path, fig(tmp_path, "h.tif", b"II*\x00\x08\x00\x00\x00" + struct.pack("<H", 60000) + b"\x00" * 50))
    assert f["error"]


# ------------------------------------------------------------------- counts

DRAFT = """---
title: Front matter words are not counted
---
# The Title Words

## Abstract

One two three four five.

## Introduction

Alpha beta gamma delta [1]. See Figure 1 and Table 2.

<!-- hidden comment words -->

### Sub heading

Epsilon **zeta** [eta](http://example.org/ignored) theta.

```
code words here
```

![alt text](img.png)

Figure 1. A caption with seven words in it.
continued caption line.

| a | b |
|---|---|
| cell | cell |

Table 2: Table caption.

## Methods

Iota kappa.

## References

1. Ref one.
2. Ref two.
3. Ref three.
"""


def test_counts_sections_abstract_main_and_references(tmp_path):
    f = tmp_path / "d.md"
    f.write_text(DRAFT, encoding="utf-8")
    res = scan("counts", f, "--root", tmp_path)
    s = {x["name"]: x for x in res["sections"]}
    assert res["title"] == "The Title Words" and res["top_level"] == 2
    assert res["abstract_found"] and res["abstract_words"] == 5 == s["Abstract"]["words"]
    # Intro: "Alpha beta gamma delta [1]. See Figure 1 and Table 2." = 11, "Epsilon zeta eta theta." = 4
    assert s["Introduction"]["words"] == 15 and s["Methods"]["words"] == 2
    assert res["main_text_words"] == 17
    assert s["Introduction"]["caption_words"] == res["caption_words_excluded"] == 16
    assert res["table_words_excluded"] == 4
    assert res["reference_entries"] == 3 and res["reference_list_found"] and res["reference_list_words_excluded"] == 6
    assert res["figure_labels_mentioned"] == [1] and res["table_labels_mentioned"] == [2]
    assert res["figure_captions_found"] == [1] and res["table_captions_found"] == [2]
    assert "may count differently" in res["caveat"] and "whitespace" in res["word_count_rule"]
    assert res["exclusions_applied"] and res["not_excluded"]


def test_counts_without_abstract_references_or_headings(tmp_path):
    f = tmp_path / "d.md"
    f.write_text("Just five plain words here. Figures 1 and 2, Fig. 3 and Table 4.\n", encoding="utf-8")
    res = scan("counts", f, "--root", tmp_path)
    assert res["abstract_found"] is False and res["abstract_words"] is None
    assert res["reference_list_found"] is False and res["reference_entries"] is None
    assert res["sections"] == [] and res["main_text_words"] == 14
    assert res["figure_labels_mentioned"] == [1, 2, 3] and res["table_labels_mentioned"] == [4]


def test_counts_reference_entry_methods_and_figure_text_is_not_a_caption(tmp_path):
    f = tmp_path / "d.md"
    f.write_text("# Paper\n\n## Body\n\nFigure 2 shows the result.\n\n## Bibliography\n\n- One.\n- Two.\n",
                 encoding="utf-8")
    res = scan("counts", f, "--root", tmp_path)
    assert res["reference_entries"] == 2 and res["reference_entry_method"] == "bullet entries"
    assert res["caption_words_excluded"] == 0 and res["main_text_words"] == 5


def test_counts_non_ascii_and_c_locale(tmp_path):
    f = tmp_path / "d.md"
    f.write_text("## Abstract\n\nnaïve café résumé — done.\n", encoding="utf-8")
    code, out, err = run("counts", f, "--root", tmp_path)
    assert code == 0
    out.encode("ascii")
    assert json.loads(out)["abstract_words"] == 4


def test_unreadable_draft_exits_2(tmp_path):
    code, out, err = run("counts", tmp_path / "none.md", "--root", tmp_path)
    assert code == 2 and "Traceback" not in err and err.count("\n") == 1
    d = tmp_path / "bin.md"
    d.write_bytes(b"\xff\xfebad \x80 bytes\n")
    code, out, err = run("counts", d, "--root", tmp_path)
    assert code == 0 and "undecodable" in json.loads(out)["warnings"][0]   # replaced, reported, not fatal


# ------------------------------------------------------------------ phrases

def test_phrases_counts_lines_and_disclaimer(tmp_path):
    f = tmp_path / "d.md"
    f.write_text("---\nx: Moreover\n---\nMoreover, this works. MOREOVER again.\n\n```\nmoreover\n```\n"
                 "It is worth noting that in today’s world we leverage data.\nNo match here.\n",
                 encoding="utf-8")
    res = scan("phrases", f, "--root", tmp_path)
    m = {x["phrase"]: x for x in res["matches"]}
    assert m["moreover"]["count"] == 2 and m["moreover"]["lines"] == [4, 4]
    assert m["it is worth noting that"]["lines"] == [9] and m["in today's world"]["count"] == 1
    assert m["leverage"]["lines"] == [9] and "leveraging" not in m
    assert res["total_matches"] == 5 and res["words_scanned"] > 0
    assert "not an AI-detector score" in res["note"] and "does not predict" in res["note"]
    assert "phrase_list" in res


def test_phrases_whole_words_only(tmp_path):
    f = tmp_path / "d.md"
    f.write_text("Overalls and leveraged and additionally.\n", encoding="utf-8")
    res = scan("phrases", f, "--root", tmp_path)
    assert [x["phrase"] for x in res["matches"]] == ["additionally"]


# ------------------------------------------------------------- --out rules

def test_out_rules(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "d.md").write_text("Words here.\n", encoding="utf-8")
    assert run("counts", "d.md", "--root", root, "--out", "r/c.json")[0] == 0
    first = (root / "r" / "c.json").read_text()
    assert json.loads(first)["command"] == "counts"
    code, out, err = run("counts", "d.md", "--root", root, "--out", "r/c.json")
    assert code == 2 and "already exists" in err and (root / "r" / "c.json").read_text() == first
    outside = tmp_path / "o.json"
    code, out, err = run("phrases", "d.md", "--root", root, "--out", outside)
    assert code == 2 and "outside" in err and not outside.exists()
    code, out, err = run("figures", "d.md", "--root", root, "--out", "../o.json")
    assert code == 2 and not outside.exists()


def test_script_is_ascii_python39_stdlib():
    raw = SCRIPT.read_bytes()
    raw.decode("ascii")
    tree = ast.parse(raw.decode(), feature_version=(3, 9))
    stdlib = getattr(sys, "stdlib_module_names", None)
    for n in ast.walk(tree):
        mods = [a.name for a in n.names] if isinstance(n, ast.Import) else \
            ([n.module] if isinstance(n, ast.ImportFrom) and not n.level and n.module else [])
        for m in mods:
            assert stdlib is None or m.split(".")[0] in stdlib, m


# ------------------------------------------------------- fix round 1 ----

import time  # noqa: E402

import pytest  # noqa: E402


@pytest.mark.parametrize("cmd", ["counts", "phrases"])
@pytest.mark.parametrize("name,data", [("a.md", b"PK\x03\x04zipbytes"), ("b.txt", b"%PDF-1.4 x"), ("c.md", b"a\x00b"),
                                       ("d.docx", b"hello"), ("e.pdf", b"hello")])
def test_binary_or_wrong_suffix_drafts_are_refused(tmp_path, cmd, name, data):
    f = tmp_path / name
    f.write_bytes(data)
    code, out, err = run(cmd, f, "--root", tmp_path)
    assert code == 2 and out == "" and err.count("\n") == 1 and "Traceback" not in err


@pytest.mark.parametrize("out", ["papers/p1/gold_standard/x.json", ".git/x.json", "gold_standard_archived_2026/x.json"])
def test_out_refuses_git_and_gold_standard(tmp_path, out):
    (tmp_path / "d.md").write_text("Words.\n", encoding="utf-8")
    for cmd in ("counts", "phrases"):
        code, o, err = run(cmd, "d.md", "--root", tmp_path, "--out", out)
        assert code == 2 and not (tmp_path / out).exists()


def test_long_whitespace_lines_are_fast(tmp_path):
    spaces = " " * 50000
    text = ("# a" + spaces + "b\n\n## Abstract\n\n" + spaces + "\n" + "Figure 1" + spaces + "x\n" +
            "Figure" + spaces + "\n" + "Keywords" + spaces + "\n" + "## References" + spaces + "\n" + "1." + spaces + "x\n")
    f = tmp_path / "d.md"
    f.write_text(text, encoding="utf-8")
    for cmd in ("counts", "phrases"):
        t0 = time.time()
        code, out, err = run(cmd, f, "--root", tmp_path)
        assert code == 0 and time.time() - t0 < 2, (cmd, time.time() - t0)
    g = tmp_path / "e.md"
    g.write_text("[" * 50000 + "\n" + "![" * 20000 + "\n" + "<" * 50000 + "\n", encoding="utf-8")
    t0 = time.time()
    assert run("counts", g, "--root", tmp_path)[0] == 0 and time.time() - t0 < 2


def test_numbered_and_bold_headings_are_recognised(tmp_path):
    f = tmp_path / "d.md"
    f.write_text("# T\n\n## 1. Abstract\n\nOne two.\n\n## 2. Body\n\nThree.\n\n## **References**\n\n1. A.\n2. B.\n",
                 encoding="utf-8")
    res = scan("counts", f, "--root", tmp_path)
    assert res["abstract_found"] and res["abstract_words"] == 2 and res["reference_entries"] == 2
    g = tmp_path / "e.md"
    g.write_text("## 7. References\n\n1. A.\n", encoding="utf-8")
    assert scan("counts", g, "--root", tmp_path)["reference_list_found"] is True


def test_angle_brackets_in_text_are_words_and_html_is_stripped(tmp_path):
    f = tmp_path / "d.md"
    f.write_text("p < 0.05 and effect > 0.3 <b>bold</b> <!-- gone --> end\n", encoding="utf-8")
    res = scan("counts", f, "--root", tmp_path)
    # p, 0.05, and, effect, 0.3, bold, end: the bare "<" and ">" carry no letter or digit; nothing between
    # them is deleted as if it were a tag
    assert res["main_text_words"] == 7


def test_label_lists_oxford_comma_and_ranges(tmp_path):
    f = tmp_path / "d.md"
    f.write_text("See Tables 1, 2, and 3. Also Figures 4-6, Fig. 8 and 9, Figure 20–22 and Table 7 & 10.\n",
                 encoding="utf-8")
    res = scan("counts", f, "--root", tmp_path)
    assert res["table_labels_mentioned"] == [1, 2, 3, 7, 10]
    assert res["figure_labels_mentioned"] == [4, 5, 6, 8, 9, 20, 21, 22]
    assert "range" in res["labels_note"]


def test_word_rule_underscores_hash_and_not_handled(tmp_path):
    f = tmp_path / "d.md"
    f.write_text("# T\n\n## Using C#\n\nThe N_obs value and _emph_ [3] here.\n", encoding="utf-8")
    res = scan("counts", f, "--root", tmp_path)
    assert res["sections"][0]["name"] == "Using C#"
    assert res["main_text_words"] == 7          # The N_obs value and emph [3] here
    assert "setext headings" in res["not_handled"] and "citation markers" in res["word_count_rule"]
    assert "underscores" in res["word_count_rule"]


def test_keywords_line_in_abstract_is_reported_apart(tmp_path):
    f = tmp_path / "d.md"
    f.write_text("# T\n\n## Abstract\n\nOne two three.\n\n**Keywords:** alpha, beta\n\n## Body\n\nKeywords: kept here\n",
                 encoding="utf-8")
    res = scan("counts", f, "--root", tmp_path)
    assert res["abstract_words"] == 3 and res["keywords_words"] == 3
    assert res["main_text_words"] == 3 and any("Keywords" in x for x in res["exclusions_applied"])


def test_phrases_skip_the_reference_list(tmp_path):
    f = tmp_path / "d.md"
    f.write_text("Moreover it holds.\n\n## References\n\n1. Shedding light on delving, in order to leverage.\n"
                 "2. Moreover and furthermore.\n\n## Appendix\n\nFurthermore.\n", encoding="utf-8")
    res = scan("phrases", f, "--root", tmp_path)
    assert {m["phrase"]: m["count"] for m in res["matches"]} == {"moreover": 1, "furthermore": 1}
    assert res["reference_list_skipped"] is True and "reference list" in res["note"]


def test_tiff_warning_only_with_a_second_directory(tmp_path):
    one = tiff_bytes(10, 10, 300, 2)
    # a second IFD: patch the next-IFD pointer of the first to point at a copy appended at the end
    n = struct.unpack("<H", one[8:10])[0]
    ptr_at = 10 + 12 * n
    two = bytearray(one + one[8:])
    struct.pack_into("<I", two, ptr_at, len(one))
    a, b = figures(tmp_path, fig(tmp_path, "1.tif", one), fig(tmp_path, "2.tif", bytes(two)))
    assert a["warnings"] == [] and any("first image directory" in w for w in b["warnings"])


def test_jpeg_sof_shorter_than_its_fields_is_an_error(tmp_path):
    data = b"\xff\xd8" + seg(0xC0, b"\x08") + b"\x00\x10\x00\x20" + b"\xff\xd9"
    f, = figures(tmp_path, fig(tmp_path, "s.jpg", data))
    assert f["error"] and f["width_px"] is None and f["height_px"] is None
