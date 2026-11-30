#!/usr/bin/env python3
"""
Claims extractor  --  the extraction step of the /claim-audit system.

Extract EVERY claim BEFORE verifying any of them. Building the manifest first is
what makes coverage measurable. Without a manifest, a "120/120 verified"
verdict can coexist with wrong table cells nobody enumerated.

Two stages, and the split matters:

  MECHANICAL (this file, deterministic, no model):
    - every numeric token with its containing sentence         -> NUM
    - every table cell carrying a digit, structural anchor      -> NUM (table)
    - every reference-list entry                                -> REFERENCE
    - every in-text citation marker                             -> CITATION
    - every caption clause describing what a figure shows       -> FIGURE-DESCRIPTION
    - id computation via ledger.claim_id / anchor_id

  MODEL-REQUIRED (emitted here as a work-list, classified in the workflow):
    METHOD / VALIDATION / SOFTWARE claims -- there is no regex for "we used
    chi-square tests with Bonferroni correction", so a model reads every
    sentence asking: does this assert something was done, computed, tested,
    validated or used? We emit sentences_for_model.jsonl so that pass is
    exhaustive (the loop is over sentences) rather than a priority list.

Input is a freeze directory produced by freeze_docx.py. Output lands next to it:
    claims.jsonl               <- mechanical claims, ready for `ledger.py load-claims`
    sentences_for_model.jsonl  <- every prose sentence, for the model stage

Usage:
    python3 scripts/audit/extract_claims.py --freeze papers/example-paper/audit/runs/2026-07-26_v1
    python3 scripts/audit/extract_claims.py --freeze DIR --load --paper example-paper --run 2026-07-26_v1
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ledger as L  # noqa: E402

# --------------------------------------------------------------------------- #
# Tokenisers
# --------------------------------------------------------------------------- #

# A numeric token: integers, decimals, thousands, percentages, ranges, "Phase 3".
_NUM_TOKEN = re.compile(
    # Generic token for trial or project phases ("Phase 3", "Phase 4-5").
    r"(?:phase\s+\d+(?:[–-]\d+)?)"          # Phase 3, Phase 4-5
    r"|(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?)"    # 1,234.5
    r"|(?:\d+\.\d+)"                        # 3.14
    r"|(?:\d+\s?%)"                         # 65 %
    r"|(?:\d+)",                            # 49
    re.IGNORECASE,
)

# Sentence splitter: break after . ! ? ; when followed by whitespace + capital/
# digit. Deliberately conservative -- better a long sentence than a lost claim.
_SENT_SPLIT = re.compile(r"(?<=[.!?;])\s+(?=[A-Z0-9(])")

# In-text citation markers: (Author, 2020), (Author et al., 2019), [12], [1,2].
_CITATION = re.compile(
    r"\([A-Z][A-Za-z\-]+(?:\s+et\s+al\.)?(?:,?\s+\d{4}[a-z]?)\)"
    r"|\[\d+(?:[,–-]\s?\d+)*\]"
)

# A sentence is 'prose worth model classification' if it has >=6 words and is
# not obviously a heading or a bare number.
def _is_prose(s: str) -> bool:
    return len(s.split()) >= 6


def split_sentences(text: str) -> list[str]:
    out: list[str] = []
    for para in text.split("\n"):
        para = para.strip()
        if not para:
            continue
        out.extend(s.strip() for s in _SENT_SPLIT.split(para) if s.strip())
    return out


# --- verification-route classification ------------------------------------- #
# A HINT that tells the workflow which claims are rote (resolve deterministically,
# no agent) vs which need judgement. verify_mechanical.py is the AUTHORITY for
# data_match (it actually matches values against the source CSVs); this is a cheap
# syntactic pre-tag for tiering + reporting.
#   data_match  numeric value that should live in the source data (table cells, stats)
#   xref        structural numeral: section/figure/table/appendix ref, list marker, year
#   zotero      reference entry / citation marker -> resolve against the library
#   figure      caption clause -> visual agent
#   recompute   a computed statistic in prose -> agent recompute (the hard core)
_YEAR = re.compile(r"^\d{4}$")
_LIST_MARKER = re.compile(r"^\s*(\(?[ivxlcm]+\)|\(?\d{1,2}[.)])\s", re.IGNORECASE)
_XREF_KEYWORDS = ("section", "figure", "fig.", "fig ", "table", "appendix",
                  "chapter", "panel", "step", "equation", "eq.")


def classify_route(claim_type: str, value: str, context: str,
                   structural: Optional[str]) -> str:
    if claim_type in ("REFERENCE", "CITATION"):
        return "zotero"
    if claim_type == "FIGURE-DESCRIPTION":
        return "figure"
    if claim_type == "NUM":
        if (structural or "").startswith("TBL:"):
            return "data_match"
        v = value.strip().lower()
        low = context.lower()
        # "Section 3", "Figure 3", "Table 2", "Appendix 1" -> a cross-reference,
        # not a quantitative claim.
        for kw in _XREF_KEYWORDS:
            if f"{kw} {v}" in low or f"{kw}{v}" in low:
                return "xref"
        if _YEAR.match(value.strip().replace("%", "")):
            return "xref"                      # dates/years -> existence/consistency
        if _LIST_MARKER.match(context):
            return "xref"                      # list scaffolding ("3.", "(ii)")
        return "recompute"
    return "recompute"


def _mk(claim_type: str, value: str, context: str,
        structural: Optional[str] = None, section: str = "",
        expected_source: str = "") -> dict:
    return {
        "claim_id": L.claim_id(claim_type, context, value, structural),
        "anchor_id": L.anchor_id(context, structural),
        "type": claim_type, "value": value, "context": context,
        "structural": structural or "", "section": section,
        "expected_source": expected_source,
        "verify_route": classify_route(claim_type, value, context, structural),
        "locations": [{"section": section, "structural": structural or "",
                       "context": context[:200]}],
    }


# --------------------------------------------------------------------------- #
# Extractors
# --------------------------------------------------------------------------- #

def extract_num_from_prose(text: str) -> list[dict]:
    claims, seen = [], set()
    for sent in split_sentences(text):
        for m in _NUM_TOKEN.finditer(sent):
            value = m.group(0).strip()
            key = (value, sent)
            if key in seen:
                continue
            seen.add(key)
            claims.append(_mk("NUM", value, sent))
    return claims


def extract_from_tables(tables: list[dict]) -> list[dict]:
    claims = []
    for t in tables:
        for row in t["rows"]:
            for cell in row:
                txt = cell["text"].strip()
                if txt and any(ch.isdigit() for ch in txt):
                    claims.append(_mk("NUM", txt, txt,
                                      structural=cell["structural"],
                                      section=f"table_{t['table_index']}"))
    return claims


def extract_references(references: dict) -> list[dict]:
    claims = []
    for i, entry in enumerate(references.get("entries", [])):
        claims.append(_mk("REFERENCE", entry, entry,
                          structural=f"REF:{i}", section="references"))
    # Zotero item keys are their own verifiable objects (resolve against library)
    for key in references.get("zotero_item_keys", []):
        claims.append(_mk("REFERENCE", key, f"zotero item {key}",
                          structural=f"ZKEY:{key}", section="references",
                          expected_source="zotero_library"))
    return claims


def extract_citations(text: str) -> list[dict]:
    claims, seen = [], set()
    for sent in split_sentences(text):
        for m in _CITATION.finditer(sent):
            marker = m.group(0)
            key = (marker, sent)
            if key in seen:
                continue
            seen.add(key)
            claims.append(_mk("CITATION", marker, sent, section="body"))
    return claims


def extract_figure_descriptions(captions: list[dict]) -> list[dict]:
    claims = []
    for cap in captions:
        for cl in cap["clauses"]:
            claims.append(_mk("FIGURE-DESCRIPTION", cl["text"], cl["text"],
                              structural=cl["structural"], section="captions"))
    return claims


def sentences_for_model(text: str) -> list[dict]:
    """Every prose sentence -> a work item for the model METHOD/etc. pass."""
    out = []
    for i, sent in enumerate(split_sentences(text)):
        if _is_prose(sent):
            out.append({"index": i, "sentence": sent,
                        "anchor_id": L.anchor_id(sent),
                        "question": ("Does this assert that something was done, "
                                     "computed, tested, validated, or used? If so, "
                                     "emit METHOD/VALIDATION/SOFTWARE claim(s).")})
    return out


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #

def extract_all(freeze_dir: Path) -> tuple[list[dict], list[dict]]:
    text = (freeze_dir / "text_accepted.txt").read_text(encoding="utf-8")
    tables = json.loads((freeze_dir / "tables.json").read_text(encoding="utf-8"))
    captions = json.loads((freeze_dir / "captions.json").read_text(encoding="utf-8"))
    references = json.loads((freeze_dir / "references.json").read_text(encoding="utf-8"))

    claims: list[dict] = []
    claims += extract_num_from_prose(text)
    claims += extract_from_tables(tables)
    claims += extract_references(references)
    claims += extract_citations(text)
    claims += extract_figure_descriptions(captions)

    # Deduplicate on claim_id (same type+anchor+value). Repeated values across
    # DIFFERENT contexts are distinct claims and are NOT folded (verified: they
    # are genuinely different assertions). When the *same* assertion appears in
    # more than one place, we keep one claim but accumulate every location, so
    # nothing is lost from traceability.
    dedup: dict[str, dict] = {}
    for c in claims:
        cid = c["claim_id"]
        if cid in dedup:
            for loc in c.get("locations", []):
                if loc not in dedup[cid]["locations"]:
                    dedup[cid]["locations"].append(loc)
        else:
            dedup[cid] = c
    return list(dedup.values()), sentences_for_model(text)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Extract the claims manifest from a freeze.")
    ap.add_argument("--freeze", type=Path, required=True, help="freeze/run directory")
    ap.add_argument("--load", action="store_true", help="also load into the ledger")
    ap.add_argument("--paper", default="")
    ap.add_argument("--run", default="")
    ap.add_argument("--repo-root", type=Path, default=None)
    args = ap.parse_args(argv)

    claims, model_items = extract_all(args.freeze)

    claims_path = args.freeze / "claims.jsonl"
    with claims_path.open("w", encoding="utf-8") as fh:
        for c in claims:
            fh.write(json.dumps(c, ensure_ascii=False) + "\n")
    model_path = args.freeze / "sentences_for_model.jsonl"
    with model_path.open("w", encoding="utf-8") as fh:
        for m in model_items:
            fh.write(json.dumps(m, ensure_ascii=False) + "\n")

    by_type: dict[str, int] = {}
    for c in claims:
        by_type[c["type"]] = by_type.get(c["type"], 0) + 1
    print(f"extracted {len(claims)} mechanical claims:")
    for t, n in sorted(by_type.items()):
        print(f"  {t}: {n}")
    print(f"  + {len(model_items)} prose sentences queued for the model pass")
    print(f"  -> {claims_path}")

    if args.load:
        if not (args.paper and args.run):
            ap.error("--load needs --paper and --run")
        prefix = ["--repo-root", str(args.repo_root)] if args.repo_root else []
        rc = L.main(prefix + ["load-claims", args.paper, "--run", args.run,
                              "--file", str(claims_path)])
        return rc
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
