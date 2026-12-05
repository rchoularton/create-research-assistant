"""scripts/audit/freeze_docx.py: freeze / extract a submitted manuscript.

Raw WordprocessingML is crafted inline, so no real .docx and no python-docx is
needed:

  * accepted text keeps <w:t> (unchanged + <w:ins> insertions) and DROPS
    <w:delText> (deletions) -- the referee's accepted view.
  * tables keep structure with a per-cell structural anchor.
  * Zotero field codes (<w:instrText>) and their item keys are recovered, so a
    reference list that renders fine but points at a deleted record is visible.

The namespace and Zotero URIs below are string data; nothing is fetched.
"""
from __future__ import annotations

import json
import sys
import zipfile
from xml.etree import ElementTree as ET

import pytest

from conftest import REPO_ROOT

sys.path.insert(0, str(REPO_ROOT / "scripts" / "audit"))
import freeze_docx as F  # noqa: E402
import ledger as L  # noqa: E402

WNS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
PAPER = "example-paper"


def _doc(body_inner: str) -> ET.Element:
    xml = f'<w:document {WNS}><w:body>{body_inner}</w:body></w:document>'
    return ET.fromstring(xml)


def test_accepted_text_drops_deletions_keeps_insertions():
    body = (
        '<w:p><w:r><w:t>We analysed </w:t></w:r>'
        # a deletion: old value 49, should NOT appear
        '<w:del><w:r><w:delText>49</w:delText></w:r></w:del>'
        # an insertion: new value 53, SHOULD appear
        '<w:ins><w:r><w:t>53</w:t></w:r></w:ins>'
        '<w:r><w:t> sites.</w:t></w:r></w:p>'
    )
    text = F.extract_text_accepted(_doc(body))
    assert "53" in text and "49" not in text, text
    assert text.strip() == "We analysed 53 sites."


def test_table_structure_and_anchors():
    body = (
        '<w:tbl>'
        '<w:tr><w:tc><w:p><w:r><w:t>Group</w:t></w:r></w:p></w:tc>'
        '<w:tc><w:p><w:r><w:t>Median</w:t></w:r></w:p></w:tc></w:tr>'
        '<w:tr><w:tc><w:p><w:r><w:t>Control</w:t></w:r></w:p></w:tc>'
        '<w:tc><w:p><w:r><w:t>3</w:t></w:r></w:p></w:tc></w:tr>'
        '</w:tbl>'
    )
    tables = F.extract_tables(_doc(body))
    assert len(tables) == 1
    t = tables[0]
    assert t["n_rows"] == 2
    assert t["rows"][1][1]["text"] == "3"
    assert t["rows"][1][1]["structural"] == "TBL:0:r1:c1"


def test_caption_split_into_clauses():
    body = (
        '<w:p><w:r><w:t>Figure 1. Outcomes by group across regions; '
        'colours denote treatment arm. Bars show counts.</w:t></w:r></w:p>'
    )
    caps = F.extract_captions(_doc(body))
    assert len(caps) == 1
    clauses = caps[0]["clauses"]
    assert len(clauses) >= 3
    assert clauses[0]["structural"] == "CAP:0:cl0"


def test_zotero_field_codes_and_item_keys():
    instr = ('ADDIN ZOTERO_ITEM CSL_CITATION '
             '{"citationItems":[{"uris":["http://zotero.org/groups/1/items/ABCD1234"]}]}')
    body = f'<w:p><w:r><w:instrText>{instr}</w:instrText></w:r></w:p>'
    raw = f'<w:document {WNS}><w:body>{body}</w:body></w:document>'.encode()
    refs = F.extract_references(ET.fromstring(raw), raw)
    assert refs["n_field_codes"] == 1
    assert "ABCD1234" in refs["zotero_item_keys"], refs["zotero_item_keys"]


def test_references_after_heading():
    body = (
        '<w:p><w:r><w:t>References</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>1. Author, A. Title. (Publisher, 2020).</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>2. Other, B. Title2. (Publisher, 2021).</w:t></w:r></w:p>'
    )
    refs = F.extract_references(_doc(body), b"<w:document/>")
    assert refs["n_entries"] == 2
    assert refs["entries"][0].startswith("1.")


# --------------------------------------------------------------------------- #
# Whole-file freeze and .docx resolution (Wren: paper's drafts/ folder only)
# --------------------------------------------------------------------------- #

def _make_docx(path, body_inner="<w:p><w:r><w:t>We enrolled 312 people.</w:t></w:r></w:p>"):
    path.parent.mkdir(parents=True, exist_ok=True)
    xml = f'<w:document {WNS}><w:body>{body_inner}</w:body></w:document>'
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", xml)
        z.writestr("word/media/image1.png", b"\x89PNG fake")
    return path


def test_freeze_writes_outputs_and_records_hash_in_ledger(tmp_path):
    root = tmp_path / "my project"
    docx = _make_docx(root / "papers" / PAPER / "drafts" / "manuscript.docx")
    out = root / "papers" / PAPER / "audit" / "runs" / "2026-01-01_v1"
    meta = F.freeze(docx, out, repo_root=root, paper_id=PAPER, run_id="2026-01-01_v1")
    for name in ("FREEZE.json", "document.xml", "text_accepted.txt", "tables.json",
                 "captions.json", "references.json"):
        assert (out / name).exists(), name
    assert (out / "media" / "image1.png").exists()
    assert meta["docx"]["sha256"] == L.sha256_file(docx)
    assert json.loads((out / "FREEZE.json").read_text(encoding="utf-8"))["counts"]["media_files"] == 1
    events = L.read_events(PAPER, root)
    assert events[-1]["event"] == "run.frozen"
    assert events[-1]["docx_sha256"] == meta["docx"]["sha256"]


def _paper(tmp_path, cfg=None):
    root = tmp_path / "my project"
    (root / "papers" / PAPER / "drafts").mkdir(parents=True)
    if cfg is not None:
        (root / "papers" / PAPER / "config.json").write_text(json.dumps(cfg),
                                                             encoding="utf-8")
    return root, root / "papers" / PAPER / "drafts"


def test_resolve_uses_the_single_docx_in_drafts(tmp_path):
    # Wren's example config ships onedrive_path as "": drafts/ only.
    root, drafts = _paper(tmp_path, {"title": "x", "onedrive_path": ""})
    docx = _make_docx(drafts / "manuscript.docx")
    _make_docx(drafts / "~$nuscript.docx")          # Word lock file: ignored
    assert F.resolve_submitted_docx(PAPER, root) == docx


def test_resolve_uses_the_single_docx_in_the_sync_folder(tmp_path):
    ext = tmp_path / "sync folder"
    root, _ = _paper(tmp_path, {"onedrive_path": str(ext)})
    docx = _make_docx(ext / "submitted.docx")
    assert F.resolve_submitted_docx(PAPER, root) == docx


def test_resolve_refuses_several_docx_across_folders(tmp_path):
    ext = tmp_path / "sync folder"
    root, drafts = _paper(tmp_path, {"onedrive_path": str(ext)})
    a = _make_docx(drafts / "a.docx")
    b = _make_docx(ext / "b.docx")
    with pytest.raises(FileNotFoundError, match="--docx") as e:
        F.resolve_submitted_docx(PAPER, root)
    assert str(a) in str(e.value) and str(b) in str(e.value)


def test_resolve_refuses_several_docx_in_drafts(tmp_path):
    root, drafts = _paper(tmp_path)
    _make_docx(drafts / "a.docx")
    _make_docx(drafts / "b.docx")
    with pytest.raises(FileNotFoundError, match="2 .docx files"):
        F.resolve_submitted_docx(PAPER, root)


def test_resolve_none_names_the_folders_searched(tmp_path):
    ext = tmp_path / "sync folder"
    ext.mkdir()
    root, drafts = _paper(tmp_path, {"onedrive_path": str(ext)})
    with pytest.raises(FileNotFoundError, match="no .docx") as e:
        F.resolve_submitted_docx(PAPER, root)
    assert str(drafts) in str(e.value) and str(ext) in str(e.value)


def test_resolve_current_draft_in_one_folder(tmp_path):
    ext = tmp_path / "sync folder"
    root, drafts = _paper(tmp_path, {"onedrive_path": str(ext),
                                     "current_draft": "final.docx"})
    _make_docx(drafts / "older.docx")
    final = _make_docx(ext / "final.docx")
    assert F.resolve_submitted_docx(PAPER, root) == final


def test_resolve_current_draft_in_both_identical(tmp_path):
    ext = tmp_path / "sync folder"
    root, drafts = _paper(tmp_path, {"onedrive_path": str(ext),
                                     "current_draft": "final.docx"})
    local = _make_docx(drafts / "final.docx")
    ext.mkdir()
    (ext / "final.docx").write_bytes(local.read_bytes())
    assert F.resolve_submitted_docx(PAPER, root) == local


def test_resolve_current_draft_in_both_different(tmp_path):
    ext = tmp_path / "sync folder"
    root, drafts = _paper(tmp_path, {"onedrive_path": str(ext),
                                     "current_draft": "final.docx"})
    local = _make_docx(drafts / "final.docx")
    remote = _make_docx(ext / "final.docx", _p("A different 999."))
    with pytest.raises(FileNotFoundError, match="SHA256") as e:
        F.resolve_submitted_docx(PAPER, root)
    assert str(local) in str(e.value) and str(remote) in str(e.value)


def test_resolve_current_draft_in_neither(tmp_path):
    ext = tmp_path / "sync folder"
    root, drafts = _paper(tmp_path, {"onedrive_path": str(ext),
                                     "current_draft": "final.docx"})
    _make_docx(drafts / "other.docx")
    with pytest.raises(FileNotFoundError, match="not found in") as e:
        F.resolve_submitted_docx(PAPER, root)
    assert str(drafts) in str(e.value) and str(ext) in str(e.value)


def test_cli_prints_resolved_path_to_stderr(tmp_path):
    import subprocess
    root, drafts = _paper(tmp_path)
    docx = _make_docx(drafts / "manuscript.docx")
    r = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "audit" / "freeze_docx.py"),
         "--paper", PAPER, "--run", "2026-01-01_v1", "--repo-root", str(root)],
        capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert f"resolved manuscript: {docx}" in r.stderr
    r2 = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "audit" / "freeze_docx.py"),
         "--paper", PAPER, "--run", "2026-01-01_v2", "--repo-root", str(root),
         "--docx", str(docx)], capture_output=True, text=True, timeout=30)
    assert r2.returncode == 0 and "resolved manuscript" not in r2.stderr


# --------------------------------------------------------------------------- #
# Fix round 1: every paragraph exactly once, in document order
# --------------------------------------------------------------------------- #

MC_NS = ('xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
         'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape" '
         'xmlns:v="urn:schemas-microsoft-com:vml"')


def _p(text):
    return f'<w:p><w:r><w:t>{text}</w:t></w:r></w:p>'


def _sdt(inner):
    return f'<w:sdt><w:sdtPr/><w:sdtContent>{inner}</w:sdtContent></w:sdt>'


def test_body_content_control_paragraphs_are_extracted_in_order():
    body = _p("First 11.") + _sdt(_p("Inside control 22.")) + _p("Last 33.")
    assert F.extract_text_accepted(_doc(body)).split("\n") == [
        "First 11.", "Inside control 22.", "Last 33."]


def test_content_control_inside_a_table_cell():
    body = ('<w:tbl><w:tr><w:tc>' + _sdt(_p("cell 44")) + '</w:tc>'
            '<w:tc>' + _p("cell 55") + '</w:tc></w:tr></w:tbl>')
    root = _doc(body)
    rows = F.extract_tables(root)[0]["rows"]
    assert [c["text"] for c in rows[0]] == ["cell 44", "cell 55"]
    # table text stays out of the body text
    assert F.extract_text_accepted(root) == ""


def test_content_control_wrapping_rows_and_cells():
    body = ('<w:tbl>' + _sdt('<w:tr><w:tc>' + _p("r0") + '</w:tc>'
                             + _sdt('<w:tc>' + _p("r0c1") + '</w:tc>') + '</w:tr>')
            + '<w:tr><w:tc>' + _p("r1") + '</w:tc></w:tr></w:tbl>')
    t = F.extract_tables(_doc(body))[0]
    assert t["n_rows"] == 2
    assert [[c["text"] for c in r] for r in t["rows"]] == [["r0", "r0c1"], ["r1"]]


def test_nested_table_text_extracted_once_in_its_own_table():
    inner = '<w:tbl><w:tr><w:tc>' + _p("inner 77") + '</w:tc></w:tr></w:tbl>'
    body = ('<w:tbl><w:tr><w:tc>' + _p("outer 66") + inner + '</w:tc></w:tr></w:tbl>'
            + _p("Body 88."))
    root = _doc(body)
    tables = F.extract_tables(root)
    assert [t["table_index"] for t in tables] == [0, 1]
    assert tables[0]["rows"][0][0]["text"] == "outer 66"       # not "outer 66 inner 77"
    assert tables[1]["rows"][0][0] == {"row": 0, "col": 0, "text": "inner 77",
                                       "structural": "TBL:1:r0:c0"}
    assert F.extract_text_accepted(root) == "Body 88."


def test_text_box_choice_kept_fallback_skipped():
    """A text box is stored under mc:Choice and again under mc:Fallback. The
    source extracted its text twice; it must appear once."""
    box = '<w:txbxContent>' + _p("Box says 42.") + '</w:txbxContent>'
    body = ('<w:p><w:r><w:t>Before.</w:t></w:r><w:r><mc:AlternateContent>'
            f'<mc:Choice Requires="wps"><w:drawing><wps:wsp><wps:txbx>{box}'
            '</wps:txbx></wps:wsp></w:drawing></mc:Choice>'
            f'<mc:Fallback><w:pict><v:shape><v:textbox>{box}</v:textbox>'
            '</v:shape></w:pict></mc:Fallback>'
            '</mc:AlternateContent></w:r><w:r><w:t>After.</w:t></w:r></w:p>')
    xml = f'<w:document {WNS} {MC_NS}><w:body>{body}</w:body></w:document>'
    text = F.extract_text_accepted(ET.fromstring(xml))
    assert text.count("Box says 42.") == 1, text
    assert " ".join(text.split()) == "Before. Box says 42. After."


def test_caption_inside_content_control_is_found():
    body = _p("Intro text here.") + _sdt(_p("Figure 2. Outcomes by arm; bars show counts."))
    caps = F.extract_captions(_doc(body))
    assert len(caps) == 1 and caps[0]["para_index"] == 1


def test_moved_away_text_is_not_accepted_text_but_moved_to_text_is():
    body = (
        '<w:p><w:r><w:t>Keep. </w:t></w:r>'
        '<w:moveFrom><w:r><w:t>MOVEDAWAY </w:t></w:r></w:moveFrom>'
        '<w:moveTo><w:r><w:t>Arrived.</w:t></w:r></w:moveTo></w:p>'
        '<w:tbl><w:tr><w:tc><w:p><w:moveFrom><w:r><w:t>CELLGONE</w:t></w:r></w:moveFrom>'
        '<w:r><w:t>cell</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
        '<w:p><w:r><w:t>Figure 1. Cap </w:t></w:r><w:moveFrom><w:r><w:t>CAPGONE</w:t></w:r></w:moveFrom></w:p>'
    )
    root = _doc(body)
    text = F.extract_text_accepted(root)
    assert text.splitlines()[0] == "Keep. Arrived." and "MOVEDAWAY" not in text
    assert F.extract_tables(root)[0]["rows"][0][0]["text"] == "cell"
    assert all("CAPGONE" not in c["text"] for c in F.extract_captions(root))
