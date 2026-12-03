"""Rule-based reference extraction with pdfplumber, to check the Docling engines against.

Vanguard's PDFs are born-digital, so the text layer is exact. Their tables have no ruling
lines, so instead of table detection this reads every text line and splits it into a label
and its trailing values. A holdings line such as

    1 JPMorgan Chase & Co. 3.509% 1/23/2029 185 181

becomes {"label": "JPMorgan Chase & Co.", "values": ["3.509%", "1/23/2029", "185", "181"],
"footnotes": ["1"]}. Superscript footnote markers are told apart by their smaller font.

    python scripts/parse_pdfplumber.py                    # every PDF in data/raw
    python scripts/parse_pdfplumber.py some.pdf --pages 4-10

Writes output/pdfplumber/<pdf stem>/:
    line_items.json  every text line: page, position, label, typed values, footnote markers
    line_items.csv   the lines that carry values, one per row, for a quick look
    pages.json       plain text per page
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import statistics
import sys
import time

import pdfplumber

from common import OUTPUT_DIR, input_pdfs, parse_page_range

ENGINE = "pdfplumber"
X_TOLERANCE = 1.5  # the default (3) merges words in these PDFs: "itscomplete"
LINE_TOLERANCE = 3  # words whose tops are this close (points) share a line
SUPERSCRIPT_RATIO = 0.8  # smaller than this x the line's main font size = footnote marker
FURNITURE_MARGIN = 0.06  # top/bottom fraction of the page treated as header/footer

_NUM = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+"  # 1,234,567 / 1234 / 12.5 / .25 (not "30,")
VALUE_PATTERNS = [  # parentheses must balance: "$937,028)" closes a label like "(Cost $937,028)"
    ("percent", re.compile(rf"^(?:\(-?(?:{_NUM})%\)|-?(?:{_NUM})%)$")),
    ("date", re.compile(r"^\d{1,2}/\d{1,2}/\d{2,4}$")),
    ("number", re.compile(rf"^(?:\(-?\$?(?:{_NUM})\)|-?\$?(?:{_NUM}))$")),
    ("dash", re.compile(r"^[—–-]$")),
]


def classify(token: str) -> str | None:
    for kind, pattern in VALUE_PATTERNS:
        if pattern.match(token):
            return kind
    return None


def to_number(token: str, kind: str) -> float | None:
    if kind == "dash":
        return 0.0
    if kind not in ("number", "percent"):
        return None
    neg = token.startswith("(") and token.endswith(")")
    digits = token.strip("()$%").replace(",", "")
    try:
        value = float(digits)
    except ValueError:
        return None
    return -value if neg else value


def group_lines(words: list[dict]) -> list[list[dict]]:
    lines: list[list[dict]] = []
    for w in sorted(words, key=lambda w: (round(w["top"]), w["x0"])):
        if lines and abs(lines[-1][0]["top"] - w["top"]) <= LINE_TOLERANCE:
            lines[-1].append(w)
        else:
            lines.append([w])
    # Superscripts sit a little higher than their line; fold them into the nearest line.
    return [sorted(line, key=lambda w: w["x0"]) for line in lines]


def parse_line(words: list[dict], page_height: float) -> dict:
    main_size = statistics.median(w["size"] for w in words)
    footnotes: list[str] = []
    tokens: list[dict] = []
    for w in words:
        if w["size"] < main_size * SUPERSCRIPT_RATIO and re.fullmatch(r"[\d,*†‡§]+", w["text"]):
            footnotes.append(w["text"])
        else:
            tokens.append(w)

    # Peel values off the end of the line. A parenthesised percentage directly after words
    # ("Common Stocks (98.7%)", "Net Assets (100%)  64,173,245") is part of the label.
    values: list[dict] = []
    while tokens:
        w = tokens[-1]
        kind = classify(w["text"])
        if kind is None:
            break
        if kind == "percent" and w["text"].startswith("(") and len(tokens) > 1 \
                and classify(tokens[-2]["text"]) is None:
            break
        values.insert(0, {
            "text": w["text"],
            "kind": kind,
            "value": to_number(w["text"], kind),
            "x1": round(w["x1"], 1),
        })
        tokens.pop()

    top = min(w["top"] for w in words)
    return {
        "top": round(top, 1),
        "x0": round(words[0]["x0"], 1),
        "label": " ".join(w["text"] for w in tokens),
        "values": values,
        "footnotes": footnotes,
        "furniture": top < page_height * FURNITURE_MARGIN or top > page_height * (1 - FURNITURE_MARGIN),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pdfs", nargs="*", help="PDF files (default: data/raw/*.pdf)")
    ap.add_argument("--pages", help="page range, e.g. 5 or 1-20 (default: all)")
    args = ap.parse_args()
    page_range = parse_page_range(args.pages)

    for pdf_path in input_pdfs(args.pdfs):
        start = time.perf_counter()
        out_dir = OUTPUT_DIR / ENGINE / pdf_path.stem
        out_dir.mkdir(parents=True, exist_ok=True)
        line_items: list[dict] = []
        page_text: list[dict] = []

        with pdfplumber.open(pdf_path) as pdf:
            first, last = page_range or (1, len(pdf.pages))
            last = min(last, len(pdf.pages))
            print(f"\n=== {pdf_path.name}  [{ENGINE}, pages {first}-{last} of {len(pdf.pages)}]")
            for page_no in range(first, last + 1):
                page = pdf.pages[page_no - 1]
                words = page.extract_words(x_tolerance=X_TOLERANCE, extra_attrs=["size"])
                for line in group_lines(words):
                    line_items.append({"page": page_no, **parse_line(line, page.height)})
                page_text.append({"page": page_no, "text": page.extract_text(x_tolerance=X_TOLERANCE)})

        (out_dir / "line_items.json").write_text(
            json.dumps({"source": pdf_path.name, "engine": ENGINE, "page_range": f"{first}-{last}",
                        "lines": line_items}, indent=1, ensure_ascii=False),
            encoding="utf-8",
        )
        (out_dir / "pages.json").write_text(json.dumps(page_text, indent=1, ensure_ascii=False), encoding="utf-8")

        with_values = [li for li in line_items if li["values"] and not li["furniture"]]
        width = max((len(li["values"]) for li in with_values), default=0)
        with open(out_dir / "line_items.csv", "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow(["page", "label", "footnotes", *[f"v{i + 1}" for i in range(width)]])
            for li in with_values:
                writer.writerow([li["page"], li["label"], " ".join(li["footnotes"]),
                                 *[v["text"] for v in li["values"]]])

        print(f"    {len(line_items)} lines, {len(with_values)} with values, "
              f"in {time.perf_counter() - start:.1f}s")
        print(f"    -> {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
