"""Shared output helpers: every engine writes the same set of files so results can be compared.

For each input PDF, an engine writes to output/<engine>/<pdf stem>/:
    document.json   full DoclingDocument (lossless: every item, bbox, table cell, reading order)
    document.md     Markdown export, for eyeballing
    summary.json    simplified view: sections with their text, and tables as columns + rows
    tables/t###.csv one CSV per table
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from docling_core.types.doc import (
    DoclingDocument,
    SectionHeaderItem,
    TableItem,
    TextItem,
    TitleItem,
)

ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "data" / "raw"
OUTPUT_DIR = ROOT / "output"


def input_pdfs(paths: list[str]) -> list[Path]:
    """The PDFs named on the command line, or every PDF in data/raw."""
    if paths:
        return [Path(p).resolve() for p in paths]
    return sorted(RAW_DIR.glob("*.pdf"))


def parse_page_range(spec: str | None) -> tuple[int, int] | None:
    """'5' -> (5, 5); '1-10' -> (1, 10); None -> None (all pages)."""
    if not spec:
        return None
    m = re.fullmatch(r"(\d+)(?:-(\d+))?", spec.strip())
    if not m:
        raise ValueError(f"bad page range {spec!r}, expected N or N-M")
    start = int(m.group(1))
    end = int(m.group(2) or start)
    if end < start:
        raise ValueError(f"bad page range {spec!r}")
    return start, end


def parse_page_list(spec: str | None, num_pages: int) -> list[int]:
    """'4,8,28' / '1-5,12' / None (all) -> sorted page numbers within the document."""
    if not spec or spec == "all":
        return list(range(1, num_pages + 1))
    pages: set[int] = set()
    for part in spec.split(","):
        start, end = parse_page_range(part)
        pages.update(range(start, min(end, num_pages) + 1))
    return sorted(pages)


def _page_of(item) -> int | None:
    return item.prov[0].page_no if getattr(item, "prov", None) else None


def build_summary(doc: DoclingDocument) -> dict:
    """Walk the body in reading order and group text under the nearest heading.

    Page headers and footers are furniture in Docling and are left out here,
    though they stay in document.json.
    """
    sections: list[dict] = []
    tables: list[dict] = []
    current = {"heading": None, "level": 0, "page": None, "text": [], "tables": []}
    sections.append(current)

    for item, _level in doc.iterate_items():
        if isinstance(item, (TitleItem, SectionHeaderItem)):
            current = {
                "heading": item.text,
                "level": 0 if isinstance(item, TitleItem) else item.level,
                "page": _page_of(item),
                "text": [],
                "tables": [],
            }
            sections.append(current)
        elif isinstance(item, TableItem):
            table_id = f"t{len(tables):03d}"
            df = item.export_to_dataframe(doc=doc)
            tables.append(
                {
                    "id": table_id,
                    "page": _page_of(item),
                    "pages": sorted({p.page_no for p in item.prov}),
                    "section": current["heading"],
                    "caption": item.caption_text(doc) or None,
                    "n_rows": item.data.num_rows,
                    "n_cols": item.data.num_cols,
                    "columns": [str(c) for c in df.columns],
                    "rows": df.astype(str).values.tolist(),
                }
            )
            current["tables"].append(table_id)
        elif isinstance(item, TextItem) and item.text.strip():
            current["text"].append(item.text)

    # Drop the leading untitled section if nothing came before the first heading.
    if not sections[0]["text"] and not sections[0]["tables"]:
        sections.pop(0)

    return {
        "name": doc.name,
        "num_pages": len(doc.pages),
        "counts": {
            "sections": len(sections),
            "tables": len(tables),
            "texts": len(doc.texts),
            "pictures": len(doc.pictures),
        },
        "sections": sections,
        "tables": tables,
    }


def write_outputs(doc: DoclingDocument, out_dir: Path, meta: dict) -> dict:
    """Write document.json, document.md, summary.json and tables/*.csv. Returns the summary."""
    out_dir.mkdir(parents=True, exist_ok=True)
    doc.save_as_json(out_dir / "document.json")
    doc.save_as_markdown(out_dir / "document.md")

    summary = {**meta, **build_summary(doc)}
    (out_dir / "summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    tables_dir = out_dir / "tables"
    tables_dir.mkdir(exist_ok=True)
    for old in tables_dir.glob("*.csv"):
        old.unlink()
    for i, table in enumerate(doc.tables):
        table.export_to_dataframe(doc=doc).to_csv(tables_dir / f"t{i:03d}.csv", index=False)

    return summary


class Timer:
    def __enter__(self):
        self.start = time.perf_counter()
        return self

    def __exit__(self, *exc):
        self.seconds = time.perf_counter() - self.start
