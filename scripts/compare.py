"""Score each engine's table rows against the pdfplumber reference, page by page.

The reference is every text line in the PDF that carries values (see parse_pdfplumber.py),
keyed by (label, values). An engine's table row is keyed the same way: first cell is the
label, the other non-empty cells are the values. Rows are matched as multisets per page.

    precision = engine rows found in the reference / engine rows
    recall    = reference rows found in the engine's tables / reference rows

Only reference lines with a label shorter than MAX_LABEL count, so prose lines that end in
a number ("... for calendar year 2025") are not expected to appear in tables. Header rows
without values are skipped on both sides.

    python scripts/compare.py                 # every PDF with pdfplumber output
    python scripts/compare.py --worst 10      # also list the 10 worst pages per engine
    python scripts/compare.py --page 6        # show the mismatched rows on one page

Writes output/compare/<pdf stem>.json.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from collections import Counter

from common import OUTPUT_DIR, parse_page_list
from parse_pdfplumber import classify

REFERENCE = "pdfplumber"
MAX_LABEL = 80


def norm(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    text = re.sub(r"^[*†‡§\d]{1,2}\s+(?=\S)", "", text.strip())  # leading footnote marker
    # trailing footnote marker: "Interest2", "Futures Contracts 1"
    text = re.sub(r"(?<=[a-z\)])\s?[\d*†‡]{1,2}$", "", text)
    text = re.sub(r"[‐-―−]", "-", text)  # em/en dashes, minus sign -> "-"
    return re.sub(r"\s+", " ", text).strip()


UNIT_HEADER = re.compile(r"^\(\$?0+s?\)$")  # "($000)" / "(000)" column headers are not data


def row_key(label: str, values) -> tuple[str, ...]:
    """A row's words and numbers, order ignored.

    Column order differs between engines and the reference (a swap table's date column sits
    between two text columns; "December 2026" ends in a year), so position is not compared.
    A value attached to the wrong holding still changes the key and fails to match.
    """
    return tuple(sorted(" ".join([label, *values]).split()))


def ref_rows(stem: str) -> tuple[dict[int, Counter], dict[int, dict]]:
    """Reference rows per page, plus wrapped-label aliases.

    A label that wraps in the PDF ("Total Temporary Cash Investments" / "(Cost $937,028)  937,088")
    is two lines, and only the second carries the values. The alias maps the joined label
    to that reference row, so an engine that joins the label correctly still matches.
    """
    data = json.loads((OUTPUT_DIR / REFERENCE / stem / "line_items.json").read_text(encoding="utf-8"))
    pages: dict[int, Counter] = {}
    aliases: dict[int, dict] = {}
    prev = None
    for li in data["lines"]:
        if li["furniture"]:
            continue
        if not li["values"]:
            prev = li
            continue
        if len(li["label"]) > MAX_LABEL:
            prev = None
            continue
        values = [norm(v["text"]) for v in li["values"]]
        if all(UNIT_HEADER.match(v) for v in values):
            prev = None
            continue
        key = row_key(norm(li["label"]), values)
        pages.setdefault(li["page"], Counter())[key] += 1
        if prev is not None and prev["page"] == li["page"] and li["top"] - prev["top"] < 14:
            joined = row_key(norm(prev["label"] + " " + li["label"]), values)
            aliases.setdefault(li["page"], {})[joined] = key
        prev = None
    return pages, aliases


def engine_rows(summary: dict) -> dict[int, Counter]:
    pages: dict[int, Counter] = {}
    for table in summary["tables"]:
        for row in table["rows"]:
            cells = [norm(c) for c in row if norm(c)]
            # A lone footnote marker in its own leading column ("1", "*") is not a value.
            if len(cells) > 1 and re.fullmatch(r"[\d*†‡]{1,2}", cells[0]) and classify(cells[1]) is None:
                cells = cells[1:]
            # Split by content, not position: engines differ in where the label column falls.
            # A cell holding two numbers ("20,950 15,286") stays a label cell and so fails to match.
            label = " ".join(c for c in cells if classify(c) is None)
            values = tuple(c for c in cells if classify(c) is not None)
            if not values:  # section/header rows carry no values; the reference skips them too
                continue
            pages.setdefault(table["page"], Counter())[row_key(label, values)] += 1
    return pages


def resolve_aliases(engine: dict[int, Counter], aliases: dict[int, dict]) -> dict[int, Counter]:
    """Rewrite engine rows whose label is a wrapped label joined up, to the reference key."""
    out = {}
    for p, rows in engine.items():
        page_aliases = aliases.get(p, {})
        out[p] = Counter()
        for key, n in rows.items():
            out[p][page_aliases.get(key, key)] += n
    return out


def score(engine: dict[int, Counter], ref: dict[int, Counter], pages: set[int]) -> dict:
    per_page = {}
    tot = Counter()
    for p in sorted(pages):
        e, r = engine.get(p, Counter()), ref.get(p, Counter())
        matched = sum((e & r).values())
        n_e, n_r = sum(e.values()), sum(r.values())
        per_page[p] = {"engine_rows": n_e, "ref_rows": n_r, "matched": matched}
        tot.update(engine_rows=n_e, ref_rows=n_r, matched=matched)
    return {
        "precision": round(tot["matched"] / tot["engine_rows"], 4) if tot["engine_rows"] else None,
        "recall": round(tot["matched"] / tot["ref_rows"], 4) if tot["ref_rows"] else None,
        **tot,
        "pages": per_page,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("stems", nargs="*", help="PDF stems (default: all with pdfplumber output)")
    ap.add_argument("--worst", type=int, default=0, help="list the N pages with the lowest recall")
    ap.add_argument("--page", type=int, help="print mismatched rows for this page")
    args = ap.parse_args()

    stems = args.stems or sorted(p.name for p in (OUTPUT_DIR / REFERENCE).iterdir() if p.is_dir())
    (OUTPUT_DIR / "compare").mkdir(exist_ok=True)

    for stem in stems:
        ref, aliases = ref_rows(stem)
        engines = sorted(
            d.name for d in OUTPUT_DIR.iterdir()
            if d.is_dir() and d.name not in (REFERENCE, "compare") and (d / stem / "summary.json").exists()
        )
        print(f"\n=== {stem}")
        results = {}
        for name in engines:
            summary = json.loads((OUTPUT_DIR / name / stem / "summary.json").read_text(encoding="utf-8"))
            rows = resolve_aliases(engine_rows(summary), aliases)
            # Score only the pages this engine processed, so partial runs compare fairly.
            pages = set(ref) | set(rows)
            pages &= set(parse_page_list(str(summary.get("page_range", "all")), max(pages, default=0)))
            res = score(rows, ref, pages)
            results[name] = {"page_range": summary.get("page_range"), **res}
            print(f"  {name:<18} pages {str(summary.get('page_range')):<6}  "
                  f"precision {res['precision']!s:<7} recall {res['recall']!s:<7} "
                  f"({res['matched']} matched / {res['engine_rows']} engine rows / {res['ref_rows']} reference rows)")

            if args.worst:
                worst = sorted(
                    ((p, v) for p, v in res["pages"].items() if v["ref_rows"] >= 5),
                    key=lambda pv: pv[1]["matched"] / pv[1]["ref_rows"],
                )[: args.worst]
                for p, v in worst:
                    print(f"      page {p:>4}: {v['matched']}/{v['ref_rows']} reference rows found, "
                          f"{v['engine_rows']} engine rows")

            if args.page:
                e, r = rows.get(args.page, Counter()), ref.get(args.page, Counter())
                for key in (e - r):
                    print(f"      extra   {' '.join(key)}")
                for key in (r - e):
                    print(f"      missing {' '.join(key)}")

        (OUTPUT_DIR / "compare" / f"{stem}.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
