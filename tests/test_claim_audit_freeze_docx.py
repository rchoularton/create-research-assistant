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


def test_resolve_uses_the_single_docx_in_drafts(tmp_path):
    root = tmp_path / "my project"
    docx = _make_docx(root / "papers" / PAPER / "drafts" / "manuscript.docx")
    (root / "papers" / PAPER / "config.json").write_text(
        json.dumps({"title": "x", "current_version": 1}), encoding="utf-8")
    # No current_draft: the one .docx in drafts/ is used; nothing else is consulted.
    assert F.resolve_submitted_docx(PAPER, root) == docx


def test_resolve_prefers_current_draft_and_refuses_to_guess(tmp_path):
    root = tmp_path / "my project"
    drafts = root / "papers" / PAPER / "drafts"
    _make_docx(drafts / "a.docx")
    b = _make_docx(drafts / "b.docx")
    with pytest.raises(FileNotFoundError, match="--docx"):
        F.resolve_submitted_docx(PAPER, root)
    (root / "papers" / PAPER / "config.json").write_text(
        json.dumps({"current_draft": "b.docx"}), encoding="utf-8")
    assert F.resolve_submitted_docx(PAPER, root) == b
