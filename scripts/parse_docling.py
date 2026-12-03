"""Parse the PDFs with Docling's standard PDF pipeline (layout model + TableFormer).

    python scripts/parse_docling.py                      # every PDF in data/raw
    python scripts/parse_docling.py some.pdf --pages 1-10
    python scripts/parse_docling.py --table-mode fast --ocr

Output goes to output/docling/<pdf stem>/ (see common.py for the file list).
"""

from __future__ import annotations

import os

# Windows without Developer Mode cannot symlink in the HF cache; caching still works, so silence the warning.
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

import argparse
import logging
import sys

from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import PdfPipelineOptions, TableFormerMode
from docling.document_converter import DocumentConverter, PdfFormatOption

from common import OUTPUT_DIR, Timer, input_pdfs, parse_page_range, write_outputs

ENGINE = "docling"


def make_converter(table_mode: str, ocr: bool) -> DocumentConverter:
    opts = PdfPipelineOptions()
    # Vanguard's PDFs are born-digital, so the embedded text layer is exact and OCR is unnecessary.
    opts.do_ocr = ocr
    opts.do_table_structure = True
    opts.table_structure_options.mode = TableFormerMode(table_mode)
    opts.table_structure_options.do_cell_matching = True
    opts.accelerator_options = AcceleratorOptions(device=AcceleratorDevice.CUDA)
    return DocumentConverter(
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)}
    )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pdfs", nargs="*", help="PDF files (default: data/raw/*.pdf)")
    ap.add_argument("--pages", help="page range, e.g. 5 or 1-20 (default: all)")
    ap.add_argument("--table-mode", choices=["accurate", "fast"], default="accurate")
    ap.add_argument("--ocr", action="store_true", help="also run OCR (not needed for these PDFs)")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    page_range = parse_page_range(args.pages)
    converter = make_converter(args.table_mode, args.ocr)

    for pdf in input_pdfs(args.pdfs):
        print(f"\n=== {pdf.name}  [{ENGINE}, pages {args.pages or 'all'}]")
        kwargs = {"page_range": page_range} if page_range else {}
        with Timer() as t:
            result = converter.convert(pdf, **kwargs)
        doc = result.document

        out_dir = OUTPUT_DIR / ENGINE / pdf.stem
        summary = write_outputs(
            doc,
            out_dir,
            meta={
                "engine": ENGINE,
                "source": pdf.name,
                "page_range": args.pages or "all",
                "status": str(result.status),
                "seconds": round(t.seconds, 1),
                "options": {"table_mode": args.table_mode, "ocr": args.ocr},
            },
        )
        n = summary["num_pages"] or 1
        print(
            f"    {result.status}  {summary['num_pages']} pages in {t.seconds:.1f}s "
            f"({t.seconds / n:.2f}s/page): {summary['counts']}"
        )
        print(f"    -> {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
