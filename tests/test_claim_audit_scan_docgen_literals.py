"""scripts/audit/scan_docgen_literals.py: hand-typed values in doc-gen scripts.

The two mechanisms the scanner exists for are reproduced as small doc-gen
scripts written into tmp_path:

  - a table body whose rows mix computed cells with hand-typed numbers
  - a statistical-methods sentence passed to add_paragraph as a plain literal
"""
from __future__ import annotations

import sys
import textwrap

import pytest

from conftest import REPO_ROOT

sys.path.insert(0, str(REPO_ROOT / "scripts" / "audit"))
import scan_docgen_literals as sc  # noqa: E402

TABLES_SRC = textwrap.dedent('''\
    from docx import Document


    def build(results):
        doc = Document()
        rows = [
            [str(results["control"]["n"]), "3", "Phase 2"],
            [str(results["treated"]["n"]), "8", "Phase 3"],
            [str(results["pooled"]["n"]), "11", "Phase 3"],
        ]
        add_table(doc, ["n", "median", "stage"], rows)
        doc.save("tables.docx")
''')
TABLES_MIXED_LINES = {7, 8, 9}

WORDDOC_SRC = textwrap.dedent('''\
    from docx import Document


    def build(results):
        doc = Document()
        doc.add_heading("Methods", level=1)
        doc.add_paragraph(f"We enrolled {results['n']} participants.")
        doc.add_paragraph("Group differences were tested with chi-square and Welch tests, "
                          "with a Bonferroni correction for multiple comparisons.")
        doc.save("manuscript.docx")
''')
WORDDOC_STAT_LINE = 8


@pytest.fixture
def fixtures(tmp_path):
    tables = tmp_path / "create_tables_doc.py"
    tables.write_text(TABLES_SRC, encoding="utf-8")
    worddoc = tmp_path / "create_manuscript_doc.py"
    worddoc.write_text(WORDDOC_SRC, encoding="utf-8")
    return tmp_path, tables, worddoc


def _kinds_at(findings, file_substr, line):
    return {f.kind for f in findings if file_substr in f.file and f.line == line}


def test_tables_fixture_flags_mixed_rows(fixtures):
    """A table body that mixes computed and typed cells flags the typed ones."""
    root, tables, _ = fixtures
    findings = sc.scan_file(tables, root=root)
    mixed = [f for f in findings if f.kind == "mixed_provenance_cell"]
    assert mixed, "expected mixed_provenance_cell findings in the table body"
    lines = {f.line for f in mixed}
    assert lines == TABLES_MIXED_LINES, sorted(lines)
    assert all(f.severity == "HIGH" for f in mixed)


def test_worddoc_fixture_flags_stats_sentence(fixtures):
    """The literal statistical-methods sentence is flagged at its line."""
    root, _, worddoc = fixtures
    findings = sc.scan_file(worddoc, root=root)
    assert "stat_vocab_literal" in _kinds_at(findings, "create_manuscript_doc",
                                             WORDDOC_STAT_LINE), findings


def test_nonzero_exit_on_fixtures(fixtures):
    """As a gate, the scanner must exit 1 on each fixture at HIGH threshold."""
    _, tables, worddoc = fixtures
    assert sc.main([str(tables)]) == 1
    assert sc.main([str(worddoc)]) == 1


def test_clean_source_yields_nothing():
    """A pipeline script that only computes and returns is not flagged."""
    clean = textwrap.dedent('''
        import json
        def compute(data):
            total = sum(data.values())
            return {"n": total, "pct": total / 100}
    ''')
    assert sc.scan_source(clean, "clean.py") == []


def test_docgen_with_only_dynamic_cells_is_clean():
    """A docx table whose every cell is a variable read is not a finding."""
    src = textwrap.dedent('''
        from docx import Document
        def build(ac, ap):
            doc = Document()
            rows = [
                [str(ac["a"]), str(ap["a"])],
                [str(ac["b"]), str(ap["b"])],
            ]
            add_table(doc, ["x", "y"], rows)
    ''')
    findings = sc.scan_source(src, "dyn.py")
    assert [f for f in findings if f.kind == "mixed_provenance_cell"] == []


def test_mixed_row_is_flagged_minimal():
    """Minimal reproduction of the mixed-provenance table mechanism."""
    src = textwrap.dedent('''
        from docx import Document
        def build(ac):
            rows = [
                [str(ac["early"]), "3", "Phase 3"],
                [str(ac["late"]), "8", "Phase 4"],
            ]
            add_table(Document(), ["n", "dur", "stage"], rows)
    ''')
    findings = sc.scan_source(src, "mini.py")
    mixed = [f for f in findings if f.kind == "mixed_provenance_cell"]
    assert len(mixed) >= 4, f"expected the typed dur/stage cells flagged, got {mixed}"
