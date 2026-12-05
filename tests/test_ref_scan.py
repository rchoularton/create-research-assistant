"""scripts/references/ref_scan.py: comments and numbering pre-pass. Offline; writes only under tmp_path."""
from __future__ import annotations

import ast
import json
import subprocess
import sys
import zipfile

import pytest
from conftest import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts" / "references" / "ref_scan.py"
WNS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def run(*args, cwd=None):
    r = subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True,
                       timeout=60, cwd=cwd)
    return r.returncode, r.stdout, r.stderr


def scan(*args):
    code, out, err = run(*args)
    assert code == 0, err
    return json.loads(out)


def docx(path, body, comments=None):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", f'<w:document {WNS}><w:body>{body}</w:body></w:document>')
        if comments is not None:
            z.writestr("word/comments.xml", f'<w:comments {WNS}>{comments}</w:comments>')
    return path


def comment(cid, text, author="A. Reader", date="2026-01-02T03:04:00Z"):
    return (f'<w:comment w:id="{cid}" w:author="{author}" w:date="{date}">'
            f'<w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:comment>')


def r(t):
    return f"<w:r><w:t>{t}</w:t></w:r>"


def p(inner):
    return f"<w:p>{inner}</w:p>"


# ---------------------------------------------------------------- comments

def test_docx_comment_fields_and_mentions(tmp_path):
    body = p(r("Before ") + '<w:commentRangeStart w:id="0"/>' + r("the claim") +
             '<w:commentRangeEnd w:id="0"/>' + r(" after.")) + \
        p('<w:commentRangeStart w:id="1"/>' + r("Second") + '<w:commentRangeEnd w:id="1"/>')
    f = docx(tmp_path / "d.docx", body, comment(0, "Please add a Reference here") + comment(1, "Rephrase", "B"))
    res = scan("comments", f, "--root", tmp_path)
    c0, c1 = res["comments"]
    assert c0["id"] == "0" and c0["author"] == "A. Reader" and c0["date"] == "2026-01-02T03:04:00Z"
    assert c0["anchor_text"] == "the claim" and c0["paragraph"] == "Before the claim after."
    assert c0["mentions_reference"] is True and c1["mentions_reference"] is False
    assert c1["author"] == "B" and res["count"] == 2 and res["has_comments_part"] is True


def test_whole_word_case_insensitive(tmp_path):
    texts = ["see REF 3", "Sources?", "preference", "references", "a differential", "cite it", "Citing"]
    f = docx(tmp_path / "d.docx", p(r("x")), "".join(comment(i, t) for i, t in enumerate(texts)))
    flags = [c["mentions_reference"] for c in scan("comments", f, "--root", tmp_path)["comments"]]
    assert flags == [True, True, False, True, False, True, True]


def test_range_spanning_paragraphs_and_deleted_text(tmp_path):
    body = p(r("one ") + '<w:commentRangeStart w:id="0"/>' + r("two ") +
             '<w:del><w:r><w:delText>gone </w:delText></w:r></w:del>' + r("three")) + \
        p(r("four") + '<w:commentRangeEnd w:id="0"/>' + r(" five"))
    f = docx(tmp_path / "d.docx", body, comment(0, "x"))
    c = scan("comments", f, "--root", tmp_path)["comments"][0]
    assert c["anchor_text"] == "two three four"
    assert "gone" not in c["anchor_text"] and "gone" not in c["paragraph"]
    assert c["paragraph"] == "one two three"      # paragraph holding the range start


def test_comment_without_range_and_no_comments_part(tmp_path):
    f = docx(tmp_path / "d.docx", p(r("x")), comment(7, "orphan"))
    c = scan("comments", f, "--root", tmp_path)["comments"][0]
    assert c["anchored"] is False and c["anchor_text"] == "" and c["paragraph"] == ""
    g = docx(tmp_path / "e.docx", p(r("x")))
    res = scan("comments", g, "--root", tmp_path)
    assert res["comments"] == [] and res["has_comments_part"] is False


def test_non_ascii_comment_text_under_c_locale(tmp_path):
    f = docx(tmp_path / "d.docx", p(r("café ") + '<w:commentRangeStart w:id="0"/>' + r("naïve") +
                                   '<w:commentRangeEnd w:id="0"/>'), comment(0, "Cite über source"))
    code, out, err = run("comments", f, "--root", tmp_path)
    assert code == 0
    c = json.loads(out)["comments"][0]
    assert c["anchor_text"] == "naïve" and c["mentions_reference"] is True
    out.encode("ascii")  # JSON is ASCII-escaped, so any locale can print it


def test_text_markers(tmp_path):
    f = tmp_path / "d.md"
    f.write_text("Line one [citation needed].\nok\nBoth [REF] and [ref needed] here\n[^1] no\n", encoding="utf-8")
    res = scan("comments", f, "--root", tmp_path)
    assert [(m["line"], m["marker"]) for m in res["markers"]] == [
        (1, "[citation needed]"), (3, "[REF]"), (3, "[ref needed]")]
    assert res["markers"][0]["text"] == "Line one [citation needed]." and res["comments"] == []


# ------------------------------------------------------------------ errors

@pytest.mark.parametrize("cmd", ["comments", "numbering"])
def test_corrupt_zip_and_malformed_xml_exit_2(tmp_path, cmd):
    bad = tmp_path / "bad.docx"
    bad.write_bytes(b"PK\x03\x04 this is not a zip")
    code, out, err = run(cmd, bad, "--root", tmp_path)
    assert code == 2 and out == "" and "Traceback" not in err and err.count("\n") == 1
    xml = tmp_path / "x.docx"
    with zipfile.ZipFile(xml, "w") as z:
        z.writestr("word/document.xml", "<w:document><w:body>")
    code, out, err = run(cmd, xml, "--root", tmp_path)
    assert code == 2 and "malformed XML" in err and "Traceback" not in err
    nodoc = tmp_path / "n.docx"
    with zipfile.ZipFile(nodoc, "w") as z:
        z.writestr("other.txt", "x")
    assert run(cmd, nodoc, "--root", tmp_path)[0] == 2


def test_missing_file_and_unsupported_type(tmp_path):
    code, out, err = run("comments", tmp_path / "nope.md", "--root", tmp_path)
    assert code == 2 and "Traceback" not in err
    f = tmp_path / "a.pdf"
    f.write_bytes(b"%PDF")
    code, out, err = run("numbering", f, "--root", tmp_path)
    assert code == 2 and "unsupported" in err


def test_malformed_comments_part(tmp_path):
    f = tmp_path / "d.docx"
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("word/document.xml", f'<w:document {WNS}><w:body/></w:document>')
        z.writestr("word/comments.xml", "<w:comments")
    code, out, err = run("comments", f, "--root", tmp_path)
    assert code == 2 and "comments.xml" in err


# ------------------------------------------------------------- --out rules

def test_out_inside_root_never_overwrites_and_outside_root_refused(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "d.md").write_text("x [ref]\n", encoding="utf-8")
    code, out, err = run("comments", "d.md", "--root", root, "--out", "reviews/c.json")
    assert code == 0 and (root / "reviews" / "c.json").is_file()
    assert json.loads((root / "reviews" / "c.json").read_text())["count"] == 1
    before = (root / "reviews" / "c.json").read_text()
    code, out, err = run("comments", "d.md", "--root", root, "--out", "reviews/c.json")
    assert code == 2 and "already exists" in err and (root / "reviews" / "c.json").read_text() == before
    outside = tmp_path / "elsewhere.json"
    code, out, err = run("comments", "d.md", "--root", root, "--out", outside)
    assert code == 2 and "outside" in err and not outside.exists()
    code, out, err = run("comments", "d.md", "--root", root, "--out", "../elsewhere.json")
    assert code == 2 and not outside.exists()


# --------------------------------------------------------------- numbering

def num(tmp_path, text, name="d.md"):
    f = tmp_path / name
    f.write_text(text, encoding="utf-8")
    return scan("numbering", f, "--root", tmp_path)


def test_clean_numbered_draft(tmp_path):
    res = num(tmp_path, "# T\n\nA [1]. B [2, 3]. C [4-5].\n\n## References\n\n" +
              "".join(f"{i}. Entry {i}\n" for i in range(1, 6)))
    assert res["style"] == "numbered" and res["cited_numbers"] == [1, 2, 3, 4, 5]
    assert res["cited_without_entry"] == [] and res["list_never_cited"] == []
    assert res["duplicate_list_numbers"] == [] and res["gaps_in_list"] == [] and res["order_violations"] == []
    assert res["reference_list"]["entries"] == 5 and res["not_covered"]


def test_missing_uncited_duplicate_gap_and_order(tmp_path):
    text = "A [3]. B [1]. C [9]. D [2].\n\nReferences\n1. a\n2. b\n2. b again\n3. c\n5. e\n7. g\n"
    res = num(tmp_path, text, "d.txt")
    assert res["cited_without_entry"] == [9]
    assert res["list_never_cited"] == [5, 7]
    assert res["duplicate_list_numbers"] == [{"number": 2, "lines": [5, 6]}]
    assert res["gaps_in_list"] == [4, 6]
    assert res["first_mention_order"] == [3, 1, 9, 2]
    assert [v["number"] for v in res["order_violations"]] == [3, 1, 9, 2]


def test_ranges_hyphen_and_en_dash_and_bracket_entries(tmp_path):
    res = num(tmp_path, "X [1–3] and [5-6].\n\n# References\n[1] a\n[2] b\n[3] c\n[5] e\n[6] f\n")
    assert res["cited_numbers"] == [1, 2, 3, 5, 6] and res["gaps_in_list"] == [4]
    assert res["cited_without_entry"] == []


def test_paren_entries_and_reversed_range_warning(tmp_path):
    res = num(tmp_path, "X [4-2] and [1].\n\nBibliography\n1) a\n")
    assert res["cited_numbers"] == [1] and any("reversed" in w for w in res["warnings"])


def test_no_reference_list(tmp_path):
    res = num(tmp_path, "Some text [1] and [2].\n")
    assert res["style"] == "numbered" and res["reference_list"] == {"found": False}
    assert res["cited_without_entry"] is None and res["list_never_cited"] is None and "not_computed" in res


def test_not_numbered_claims_nothing_else(tmp_path):
    res = num(tmp_path, "Smith (2020) found this. Jones et al. 2019.\n\nReferences\nSmith, A. 2020.\n")
    assert res["style"] == "not_numbered" and "cited_without_entry" not in res and "claim" in res


def test_year_zero_code_links_footnotes_not_citations(tmp_path):
    text = ("Text [2020] and [0] and `[7]` and [8](http://x) and [^9].\n[10]: http://x\n```\n[11]\n```\n"
            "Real [1].\n\nReferences\n1. a\n2. b\n")
    res = num(tmp_path, text)
    assert res["cited_numbers"] == [1]
    assert {i["text"] for i in res["ignored"]} == {"[2020]", "[0]", "[8]", "[10]"}
    assert all(i["reason"] for i in res["ignored"])


def test_brackets_inside_reference_list_are_not_citations(tmp_path):
    res = num(tmp_path, "A [1].\n\n## References\n1. Entry citing [5] oddly\n2. b\n\n## Appendix\nSee [2].\n")
    assert res["cited_numbers"] == [1, 2] and res["list_never_cited"] == []


def test_year_like_kept_when_list_is_that_long(tmp_path):
    entries = "".join(f"{i}. e\n" for i in range(1, 1601))
    res = num(tmp_path, "A [1600].\n\nReferences\n" + entries)
    assert res["cited_numbers"] == [1600] and res["ignored"] == []


def test_non_ascii_text_and_docx_numbering(tmp_path):
    f = docx(tmp_path / "d.docx", p(r("Café [1], [3].")) + p(r("References")) + p(r("1. one")) +
             p('<w:del><w:r><w:delText>2. gone</w:delText></w:r></w:del>') + p(r("3. three")))
    res = scan("numbering", f, "--root", tmp_path)
    assert res["format"] == "docx" and res["gaps_in_list"] == [2] and res["cited_without_entry"] == []


def test_huge_range_not_expanded(tmp_path):
    res = num(tmp_path, "A [1-9000] [2].\n\nReferences\n1. a\n2. b\n")
    assert res["cited_numbers"] == [2] and any("spans more than" in w for w in res["warnings"])


# ------------------------------------------------------------- constraints

def test_script_is_ascii_python39_stdlib():
    raw = SCRIPT.read_bytes()
    raw.decode("ascii")
    tree = ast.parse(raw.decode(), feature_version=(3, 9))
    stdlib = getattr(sys, "stdlib_module_names", None)
    for n in ast.walk(tree):
        mods = [a.name for a in n.names] if isinstance(n, ast.Import) else \
            ([n.module] if isinstance(n, ast.ImportFrom) and not n.level and n.module else [])
        for m in mods:
            top = m.split(".")[0]
            assert top in ("freeze_docx",) or stdlib is None or top in stdlib, m


# ------------------------------------------------------- fix round 1 ----

import time  # noqa: E402


@pytest.mark.parametrize("out", ["papers/p1/gold_standard/x.json", ".git/x.json", "a/Gold_Standard_archived_2026/x.json",
                                 ".GIT/x.json"])
def test_out_refuses_git_and_gold_standard(tmp_path, out):
    (tmp_path / "d.md").write_text("x [ref]\n", encoding="utf-8")
    code, o, err = run("comments", "d.md", "--root", tmp_path, "--out", out)
    assert code == 2 and ("gold_standard" in err or ".git" in err)
    assert not (tmp_path / out).exists()


def test_long_whitespace_lines_are_fast(tmp_path):
    spaces = " " * 50000
    text = ("# a" + spaces + "b\n" + spaces + "\n" + "[1" + spaces + "2]\n## References" + spaces + "\n" +
            "1." + spaces + "x\n" + "[ref" + spaces + "]\n")
    f = tmp_path / "d.md"
    f.write_text(text, encoding="utf-8")
    for cmd in ("comments", "numbering"):
        t0 = time.time()
        code, out, err = run(cmd, f, "--root", tmp_path)
        assert code == 0 and time.time() - t0 < 2, (cmd, time.time() - t0)


def test_binary_and_undecodable_drafts(tmp_path):
    for name, data in (("a.md", b"PK\x03\x04zip"), ("b.txt", b"%PDF-1.4"), ("c.md", b"text\x00more")):
        f = tmp_path / name
        f.write_bytes(data)
        for cmd in ("comments", "numbering"):
            code, out, err = run(cmd, f, "--root", tmp_path)
            assert code == 2 and "binary" in err and err.count("\n") == 1
    f = tmp_path / "d.md"
    f.write_bytes(b"caf\xe9 [1]\n")
    res = scan("numbering", f, "--root", tmp_path)
    assert any("undecodable" in w for w in res["warnings"])
    assert any("undecodable" in w for w in scan("comments", f, "--root", tmp_path)["warnings"])


def test_headings_with_numbers_and_bold(tmp_path):
    for head in ("## 7. References", "**References**", "## **Bibliography**", "3) Works Cited", "References:"):
        res = num(tmp_path, "A [1].\n\n" + head + "\n1. a\n")
        assert res["reference_list"]["found"] is True and res["reference_list"]["entries"] == 1, head


def test_adjacent_brackets_and_bracket_ranges(tmp_path):
    res = num(tmp_path, "A [1][2][3] B [5]-[7] C [9]–[10].\n\nReferences\n1. a\n")
    assert res["cited_numbers"] == [1, 2, 3, 5, 6, 7, 9, 10]


def test_zero_and_ci_intervals_ignored_with_reasons(tmp_path):
    res = num(tmp_path, "Rate [0, 1] and 95% CI [12, 18] and 95% ci[3, 4] but [5].\n\nReferences\n1. a\n")
    assert res["cited_numbers"] == [5]
    reasons = {i["text"]: i["reason"] for i in res["ignored"]}
    assert "0" in reasons["[0, 1]"] and "CI" in reasons["[12, 18]"] and "CI" in reasons["[3, 4]"]
    assert "numeric intervals written in square brackets may be read as citations" in res["not_covered"]


def test_link_definition_only_at_line_start(tmp_path):
    res = num(tmp_path, "[1]: http://x\nSee [2](http://y) and [3]: ok.\n\nReferences\n1. a\n")
    assert res["cited_numbers"] == [3]
    assert {i["text"] for i in res["ignored"]} == {"[1]", "[2]"}


def test_wrapped_year_line_is_not_an_entry(tmp_path):
    res = num(tmp_path, "A [1] [2] [3].\n\nReferences\n1. Smith A.\n   2019. 12:45-50.\n2. b\n2. b2\n3. c\n5. e\n")
    assert [u["line"] for u in res["unparsed_lines"]] == [5]
    assert res["gaps_in_list"] == [4] and res["duplicate_list_numbers"][0]["number"] == 2
    assert res["reference_list"]["highest_number"] == 5


def test_untyped_list_gives_nulls_not_false_missing(tmp_path):
    res = num(tmp_path, "A [1] [2].\n\nReferences\nSmith, A. A paper.\nJones, B. Another.\n")
    assert res["reference_list"]["entries"] is None
    for k in ("cited_without_entry", "list_never_cited", "duplicate_list_numbers", "gaps_in_list"):
        assert res[k] is None
    assert "no typed numbers" in res["not_computed"]
    f = docx(tmp_path / "d.docx", p(r("Text [1].")) + p(r("References")) + p("<w:pPr><w:numPr/></w:pPr>" + r("Auto numbered")))
    res = scan("numbering", f, "--root", tmp_path)
    assert res["cited_without_entry"] is None and res["position_unit"] == "paragraph"


def test_second_list_after_references_ends_the_list(tmp_path):
    res = num(tmp_path, "A [1] [2].\n\nReferences\n1. a\n2. b\n1. Protocol step\n2. Another step\n", "d.txt")
    assert res["reference_list"]["entries"] == 2 and res["duplicate_list_numbers"] == []
    assert any("line 6" in w for w in res["warnings"])
    f = docx(tmp_path / "d.docx", p(r("A [1].")) + p(r("References")) + p(r("1. a")) + p(r("2. b")) +
             p(r("Appendix protocol")) + p(r("1. step")))
    res = scan("numbering", f, "--root", tmp_path)
    assert res["duplicate_list_numbers"] == [] and res["reference_list"]["entries"] == 2


def test_position_unit(tmp_path):
    assert num(tmp_path, "A [1].\n")["position_unit"] == "line"
    assert scan("comments", tmp_path / "d.md", "--root", tmp_path)["position_unit"] == "line"


def test_moved_away_text_excluded_from_anchor_and_paragraph(tmp_path):
    body = p(r("Keep ") + '<w:commentRangeStart w:id="0"/>' + r("a ") +
             '<w:moveFrom><w:r><w:t>GONE </w:t></w:r></w:moveFrom>' +
             '<w:moveTo><w:r><w:t>here</w:t></w:r></w:moveTo>' + '<w:commentRangeEnd w:id="0"/>')
    f = docx(tmp_path / "d.docx", body, comment(0, "x"))
    c = scan("comments", f, "--root", tmp_path)["comments"][0]
    assert c["anchor_text"] == "a here" and "GONE" not in c["paragraph"]


def test_unclosed_range_stops_at_its_paragraph(tmp_path):
    body = p(r("one ") + '<w:commentRangeStart w:id="0"/>' + r("two")) + p(r("rest of document")) + p(r("more"))
    f = docx(tmp_path / "d.docx", body, comment(0, "x"))
    c = scan("comments", f, "--root", tmp_path)["comments"][0]
    assert c["range_closed"] is False and c["anchor_text"] == "two" and c["paragraph"] == "one two"
    g = docx(tmp_path / "e.docx", p(r("a ") + '<w:commentRangeStart w:id="0"/>' + r("b")) + p(r("c") + '<w:commentRangeEnd w:id="0"/>'),
             comment(0, "x"))
    assert scan("comments", g, "--root", tmp_path)["comments"][0]["range_closed"] is True


def test_range_starting_between_paragraphs_uses_first_paragraph_inside(tmp_path):
    body = p(r("before")) + '<w:commentRangeStart w:id="0"/>' + p(r("inside one")) + p(r("inside two") +
                                                                                         '<w:commentRangeEnd w:id="0"/>')
    f = docx(tmp_path / "d.docx", body, comment(0, "x"))
    c = scan("comments", f, "--root", tmp_path)["comments"][0]
    assert c["paragraph"] == "inside one" and c["anchor_text"] == "inside one inside two"


def test_doctype_and_entity_parts_are_refused_fast(tmp_path):
    bomb = ('<?xml version="1.0"?><!DOCTYPE d [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">]>'
            f'<w:document {WNS}><w:body><w:p><w:r><w:t>&b;</w:t></w:r></w:p></w:body></w:document>')
    for part in ("document", "comments"):
        f = tmp_path / f"{part}.docx"
        with zipfile.ZipFile(f, "w") as z:
            good = f'<w:document {WNS}><w:body/></w:document>'
            z.writestr("word/document.xml", bomb if part == "document" else good)
            z.writestr("word/comments.xml", bomb.replace("w:document", "w:comments").replace("w:body", "w:x")
                       if part == "comments" else f'<w:comments {WNS}/>')
        t0 = time.time()
        code, out, err = run("comments", f, "--root", tmp_path)
        assert code == 2 and "DOCTYPE" in err and err.count("\n") == 1 and time.time() - t0 < 5
