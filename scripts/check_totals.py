"""Check that each engine's numbers add up, using the accounting identities in the statements.

No reference is needed: a fund's own subtotals and totals say what the rows above them
must sum to, so a dropped, duplicated or shifted value shows up as a total that fails.

Schedule of Investments
    sector subtotal      unlabelled one-value row = holdings since the sector heading
    Total <Category>     = rows under the "<Category> (x%)" heading (not subtotals)
    Total Investments    = the category totals
    Net Assets           = Total Investments + Other Assets and Liabilities
Statement of Assets and Liabilities
    Total Assets / Total Liabilities = their items
    Net Assets = Total Assets - Total Liabilities;  = Paid-in Capital + Distributable Earnings
Statement of Operations
    Total Income, Total Expenses, Realized Net Gain (Loss), Change in Unrealized = their items
    Net Expenses = Total Expenses + offsets;  Net Investment Income = Total Income - Net Expenses
    Net Increase ... from Operations = NII + Realized + Change in Unrealized
Statement of Changes in Net Assets (each year column)
    Total Distributions, Net ... from Capital Share Transactions = their items
    Total Increase (Decrease) = Operations + Distributions + Capital Share Transactions
    End of Period = Beginning of Period + Total Increase (Decrease)

Rows come from summary.json tables (engines) or line_items.json (pdfplumber), as
(label, values) in reading order, split by cell content as in compare.py. Values are in
$000 and rounded, so a sum of n items may differ from its total by up to n/2.

    python scripts/check_totals.py                       # every engine, every PDF
    python scripts/check_totals.py --failures 10         # list up to 10 failed checks per engine
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys

from common import OUTPUT_DIR, parse_page_list
from compare import REFERENCE, UNIT_HEADER, norm
from parse_pdfplumber import classify, to_number

YEAR = re.compile(r"^(19|20)\d\d$")
PCT = re.compile(r"\(-?\d+(\.\d+)?%\)")  # schedule headings carry their share of net assets


class Row:
    def __init__(self, page: int, label: str, values: list[str]):
        self.page = page
        self.label = label
        self.raw = values
        self.nums = [to_number(v.replace("$", ""), classify(v) or "") for v in values]
        self.key = strip_parens(label).lower()

    @property
    def heading(self) -> bool:
        return not self.raw

    @property
    def is_total(self) -> bool:
        return self.key.startswith("total ")

    def tail(self, k: int) -> list[float | None]:
        """The last k values, right-aligned (market value is the last column)."""
        return self.nums[-k:] if len(self.nums) >= k else [None] * k


def strip_parens(label: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\s*\([^)]*\)", "", label)).strip(" ,")


def rows_from_summary(summary: dict) -> list[Row]:
    rows = []
    for table in summary["tables"]:
        for cells in table["rows"]:
            cells = [norm(c) for c in cells if norm(c)]
            if len(cells) > 1 and re.fullmatch(r"[\d*†‡]{1,2}", cells[0]) and classify(cells[1]) is None:
                cells = cells[1:]
            if not cells:
                continue
            label = " ".join(c for c in cells if classify(c) is None)
            values = [c for c in cells if classify(c) is not None]
            rows.append(Row(table["page"], label, values))
    return rows


def rows_from_reference(stem: str) -> list[Row]:
    data = json.loads((OUTPUT_DIR / REFERENCE / stem / "line_items.json").read_text(encoding="utf-8"))
    return [Row(li["page"], norm(li["label"]), [norm(v["text"]) for v in li["values"]])
            for li in data["lines"] if not li["furniture"] and (li["label"] or li["values"])]


def usable(row: Row) -> bool:
    """Value rows that can take part in a sum: drop column headers such as 2026 / ($000)."""
    # Only the last value must be numeric: bond rows also carry a maturity date.
    return bool(row.raw) and not all(YEAR.match(v) or UNIT_HEADER.match(v) for v in row.raw) \
        and row.nums[-1] is not None


class Checker:
    def __init__(self, rows: list[Row]):
        self.rows = rows
        self.results: list[dict] = []

    def record(self, rule: str, row: Row, parts: list[Row] | list[list[float]], expected_cols: list[float]):
        k = len(expected_cols)
        n_items = len(parts)
        tol = max(1, math.ceil(n_items / 2))
        for col, (expected, reported) in enumerate(zip(expected_cols, row.tail(k))):
            if reported is None:
                continue
            diff = round(reported - expected, 2)
            self.results.append({
                "rule": rule, "page": row.page, "label": row.label, "column": col,
                "reported": reported, "computed": round(expected, 2), "diff": diff,
                "items": n_items, "ok": abs(diff) <= tol,
            })

    def sum_rows(self, rows: list[Row], k: int) -> list[float]:
        """Column sums of the last k values; a row with fewer than k values adds nothing."""
        return [sum(r.tail(k)[c] or 0 for r in rows if len(r.nums) >= k) for c in range(k)]

    def last(self, before: int, pattern: str, need_values: bool = True) -> Row | None:
        rx = re.compile(pattern, re.I)
        for r in reversed(self.rows[:before]):
            if rx.search(r.key) and (usable(r) or not need_values):
                return r
        return None

    def items_since_heading(self, i: int, heading_key: str, max_back: int = 5000) -> list[Row] | None:
        """Value rows between the most recent heading with this key and row i, excluding
        nested totals and unlabelled subtotals. None if there is no such heading."""
        items = []
        for r in reversed(self.rows[max(0, i - max_back):i]):
            if r.heading and r.key.lower() == heading_key:
                # Statement sections stay on one page; only schedule categories ("Corporate
                # Bonds (42.1%)") run across pages. This keeps a reused heading such as
                # "Assets" in a notes table from matching a total pages later.
                if r.page != self.rows[i].page and not PCT.search(r.label):
                    return None
                return list(reversed(items))
            if usable(r) and r.label and not r.is_total:
                items.append(r)
        return None

    def schedule_start(self, first_heading: int) -> int:
        """Walk back from the first totalled category over holdings (2+ values) and short
        heading lines, to catch a single-holding category placed before it."""
        start = first_heading
        for j in range(first_heading - 1, max(-1, first_heading - 300), -1):
            r = self.rows[j]
            holding = usable(r) and r.label and not r.is_total and len(r.nums) >= 2
            short_heading = r.heading and len(r.label) < 60
            if not (holding or short_heading):
                break
            if (r.heading and PCT.search(r.label)) or holding:
                start = j
        return start

    def run(self) -> list[dict]:
        category_totals: list[Row] = []
        covered: list[tuple[int, int]] = []  # (heading index, total index) of each totalled category
        for i, row in enumerate(self.rows):
            if not usable(row):
                if row.key.startswith("net assets"):
                    category_totals, covered = [], []  # a fund's schedule ends at Net Assets
                continue
            k = len(row.nums)
            key = row.key

            # Sector subtotal: unlabelled one-value row; sum holdings back to the sector heading,
            # "Energy (8.5%)". Other label-only rows (repeated column headers after a page
            # break, wrapped names) do not end the sector.
            if not row.label and k == 1:
                items = []
                for r in reversed(self.rows[:i]):
                    if r.heading and PCT.search(r.label):
                        break
                    if not r.label and usable(r):
                        items = []  # an earlier subtotal: we went past the sector start
                        break
                    if usable(r) and r.label:
                        items.append(r)
                if items:
                    self.record("sector subtotal", row, items, self.sum_rows(items, 1))
                continue

            if key == "total investments":
                if category_totals:
                    # A category with a single holding has no Total row: add every holding
                    # after the first category heading that is not inside a totalled category.
                    start = self.schedule_start(covered[0][0])
                    loose = [r for j, r in enumerate(self.rows[start:i], start)
                             if usable(r) and r.label and not r.is_total
                             and not any(a < j < b for a, b in covered)]
                    parts = category_totals + loose
                    self.record("total investments", row, parts, self.sum_rows(parts, 1))
                continue

            if key.startswith("net assets") and i >= 2:
                prev = self.last(i, r"^other assets and liabilities")
                tot = self.last(i, r"^total investments$")
                if prev is not None and prev is self.rows[i - 1] and tot is not None:
                    self.record("net assets (schedule)", row, [tot, prev], self.sum_rows([tot, prev], 1))
                    continue
                if self.rows[i - 1].key == "total liabilities":
                    ta = self.last(i, r"^total assets$")
                    if ta is not None:
                        self.record("net assets = assets - liabilities", row, [ta, self.rows[i - 1]],
                                    [ta.tail(1)[0] - self.rows[i - 1].tail(1)[0]])
                    continue
                if self.rows[i - 1].key.startswith("total distributable earnings"):
                    paid = self.last(i - 1, r"^paid-in capital")
                    if paid is not None:
                        parts = [paid, self.rows[i - 1]]
                        self.record("net assets = capital + earnings", row, parts, self.sum_rows(parts, 1))
                    continue

            if key == "net expenses":
                te = self.last(i, r"^total expenses$")
                if te is not None:
                    j = self.rows.index(te)
                    parts = [r for r in self.rows[j:i] if usable(r)]
                    self.record("net expenses", row, parts, self.sum_rows(parts, k))
                continue

            if key == "net investment income" and self.rows[i - 1].key == "net expenses":
                ti = self.last(i, r"^total income$")
                if ti is not None:
                    self.record("net investment income", row, [ti, self.rows[i - 1]],
                                [ti.tail(1)[0] - self.rows[i - 1].tail(1)[0]])
                continue

            if key.startswith("net increase in net assets resulting from operations") or \
                    key.startswith("net increase (decrease) in net assets resulting from operations"):
                parts = [self.last(i, r"^net investment income$"),
                         self.last(i, r"^realized net gain"),
                         self.last(i, r"^change in unrealized appreciation")]
                if all(p is not None and len(p.nums) >= k for p in parts):
                    self.record("operations result", row, parts, self.sum_rows(parts, k))
                continue

            if key.startswith("total increase"):
                parts = [self.last(i, r"resulting from operations"),
                         self.last(i, r"^total distributions"),
                         self.last(i, r"from capital share transactions")]
                if all(p is not None and len(p.nums) >= k for p in parts):
                    self.record("total increase", row, parts, self.sum_rows(parts, k))
                continue

            if key == "end of period":
                b = self.last(i, r"^beginning of period")
                t = self.last(i, r"^total increase")
                if b is not None and t is not None:
                    self.record("end of period", row, [b, t], self.sum_rows([b, t], k))
                continue

            # "Total X" against the "X" heading; also "Net ... from Capital Share Transactions",
            # and a value row repeating a heading's label ("Realized Net Gain (Loss)").
            heading_key = None
            if row.is_total:
                heading_key = key[len("total "):]
            elif key.endswith("from capital share transactions"):
                heading_key = "capital share transactions"
            else:
                # A value row repeating the nearest same-label row, which is a heading:
                # "Realized Net Gain (Loss)" heading ... items ... "Realized Net Gain (Loss)" total.
                same = next((r for r in reversed(self.rows[max(0, i - 40):i]) if r.key == key), None)
                if same is not None and same.heading and same.page == row.page:
                    heading_key = key
            if heading_key:
                items = self.items_since_heading(i, heading_key)
                if items:
                    self.record("total of section", row, items, self.sum_rows(items, k))
                    heading = next(r for r in reversed(self.rows[:i]) if r.heading and r.key == heading_key)
                    if row.is_total and PCT.search(heading.label):
                        category_totals.append(row)  # a schedule category, e.g. Common Stocks (98.7%)
                        covered.append((self.rows.index(heading), i))
        return self.results


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("stems", nargs="*", help="PDF stems (default: all with pdfplumber output)")
    ap.add_argument("--failures", type=int, default=0, help="list up to N failed checks per engine")
    args = ap.parse_args()

    stems = args.stems or sorted(p.name for p in (OUTPUT_DIR / REFERENCE).iterdir() if p.is_dir())
    (OUTPUT_DIR / "totals").mkdir(exist_ok=True)
    for stem in stems:
        print(f"\n=== {stem}")
        engines = [REFERENCE] + sorted(
            d.name for d in OUTPUT_DIR.iterdir()
            if d.is_dir() and d.name not in (REFERENCE, "compare", "totals") and (d / stem / "summary.json").exists()
        )
        out = {}
        ref_pages: dict[int, int] = {}
        for name in engines:
            if name == REFERENCE:
                rows, page_spec = rows_from_reference(stem), "all"
            else:
                summary = json.loads((OUTPUT_DIR / name / stem / "summary.json").read_text(encoding="utf-8"))
                rows, page_spec = rows_from_summary(summary), str(summary.get("page_range", "all"))
            results = Checker(rows).run()
            ok = sum(r["ok"] for r in results)
            pages = set(parse_page_list(page_spec, max((r.page for r in rows), default=0)))
            if name == REFERENCE:
                ref_pages = {}
                for r in results:
                    ref_pages[r["page"]] = ref_pages.get(r["page"], 0) + r["ok"]
            expected = sum(n for p, n in ref_pages.items() if p in pages)
            # An engine that splits or merges rows can run more or fewer checks than the PDF;
            # the PDF's own passing checks on the same pages are the target.
            print(f"  {name:<18} pages {page_spec:<24} {ok:>4} of {len(results):>4} checks pass"
                  f"   (PDF text passes {expected} on these pages)")
            for r in [r for r in results if not r["ok"]][: args.failures]:
                print(f"      p{r['page']:>3} {r['rule']:<32} {r['label'][:44]!r:<47} "
                      f"reported {r['reported']:>14,.0f}  computed {r['computed']:>14,.0f}  ({r['items']} items)")
            out[name] = {"page_range": page_spec, "passed": ok, "checks": len(results), "results": results}
        (OUTPUT_DIR / "totals" / f"{stem}.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
