# Parsing Vanguard fund financial statements with Docling: results

*Exploratory run, 2026-12-03. Hardware: one RTX 4090 (24 GB), Windows 11.*

## Summary

- **Standard Docling (layout model + TableFormer) is fast but not reliable on these statements.**
  About 70–80% of holdings rows come out exactly right on the equity fund and only 56% on the bond funds.
  On dense pages it splits, merges and misaligns rows, so share counts and market values end up
  next to the wrong security.
- **Granite Docling V2 500M is far more accurate per row (91% precision, 87% recall) but has
  its own failure mode:** sometimes a whole column of values shifts by one row, or two rows
  merge and one amount is lost. The numbers are all present but next to the wrong labels.
- **Granite Docling V2 2B fixed both failures on the pages tested:** 258 of 268 rows (96%) on
  the pages the 500M model handled worst, against 81% for the 500M and 70% for standard Docling. On this
  setup it was barely slower than the 500M (21.5 vs 19.6 s per page).
- **An accounting-identity check (subtotals, totals, Net Assets) finds these errors without
  any reference.** The PDF's own text passes 513 of 517 checks, so a failed check almost always means an extraction error.
- **Every engine still needs validation before its numbers are used.** The errors that matter are
  correct numbers attached to the wrong row, and a total that no longer adds up is the cheapest way to catch them.

## What was tested

### Documents

Vanguard publishes each fund's full financial statements (Form N-CSR, Item 7) as a PDF at
`personal1.vanguard.com/funds/ncsr/NCSR<fund number>.pdf`. Two annual reports for the fiscal
year ended 2026-09-30 were used. Both are born-digital (real text layer, no scanning) and both cover more funds than the file name says:

| File | Pages | Funds inside |
|---|---|---|
| `vanguard_equity_income_FY2026-09-30_annual.pdf` (NCSR65) | 40 | Equity Income, PRIMECAP Core |
| `vanguard_wellesley_income_FY2026-09-30_annual.pdf` (NCSR27) | 278 | Target Maturity 2027–2036 Corporate Bond ETFs (10), Wellesley Income, Wellington Dividend Growth / U.S. Growth / U.S. Value Active ETFs |

Each fund section has a schedule of investments (stocks: name, shares, market value; bonds:
name, coupon, maturity, face amount, market value), the three statements (Assets and
Liabilities, Operations, Changes in Net Assets), financial highlights and notes. The tables
have no ruling lines.

### Engines

| Engine | How it runs | Version |
|---|---|---|
| **Docling, standard PDF pipeline** | Layout model (Heron) + TableFormer (accurate mode), text from the PDF's text layer, no OCR | docling 2.156.0 |
| **Granite Docling V2 500M** | Vision-language model: each page rendered at 144 DPI, generates DocLang, converted to a `DoclingDocument` with docling-core | `ibm-granite/granite-docling-v2-500m`, transformers 5.25.1 |
| **Granite Docling V2 2B** | Same, larger model | `ibm-granite/granite-docling-v2-2b` |
| **pdfplumber reference** | Rule-based: each text line split into label + trailing values; superscript footnote markers told apart by font size | pdfplumber 0.11.11 |

Granite Docling V2 was released on 2026-11-30. Docling 2.156 has no V2 preset yet, so the
model runs through Transformers directly (as its model card shows), and the pages are merged
into one `DoclingDocument` with real page numbers and bounding boxes in PDF points. Both Docling
engines therefore produce the same JSON schema.

### How results were scored

1. **Row match against the PDF text** (`scripts/compare.py`). The PDF's text layer is exact,
   so pdfplumber's lines serve as the reference. A row counts only if its label *and every value*
   agree (after normalizing footnote markers, dashes and quotes; word order ignored). A share
   count next to the wrong holding is a miss.
   *Precision* = engine rows that match the PDF; *recall* = PDF rows the engine recovered.
2. **Totals check** (`scripts/check_totals.py`), which needs no reference. Each
   statement's own arithmetic is checked: sector subtotals, category totals, Total
   Investments, Net Assets, Total Assets − Total Liabilities, Statement of Operations and
   Changes in Net Assets identities. The allowance for rounding in $000 is n/2 for a sum of
   n items.

Both scorers were first run on the reference itself and corrected until it passed: 82/82
checks on Equity Income and 431/435 on Wellesley. The 4 misses are one derivatives table in
the notes that the rules do not model.

## Results

### Row accuracy, full documents

| Document | Engine | Precision | Recall | Matched / engine rows / PDF rows |
|---|---|---|---|---|
| Equity Income (40 pp.) | Docling standard | 79.1% | 72.5% | 504 / 637 / 695 |
| Equity Income (40 pp.) | Granite V2 500M | **91.7%** | **87.3%** | 607 / 662 / 695 |
| Wellesley (278 pp.) | Docling standard | 56.7% | 55.9% | 4,566 / 8,059 / 8,172 |

Granite was not run on the full Wellesley file (estimated 1.5–2 hours with Transformers).

### Row accuracy on the 500M model's worst pages (Equity Income)

Pages 5 and 6 are controls where the 500M model was already perfect.

| Page | Content | Docling standard | Granite 500M | Granite 2B |
|---|---|---|---|---|
| 4 | Stock holdings | 54/57 | 38/57 | **56/57** |
| 5 | Stock holdings | 26/68 | 67/68 | **68/68** |
| 6 | Stock holdings | 41/68 | **68/68** | **68/68** |
| 8 | End of schedule, futures, swaps | **13/14** | 8/14 | 12/14 |
| 12 | Notes | **12/14** | 11/14 | **12/14** |
| 18 | Notes | 8/9 | 8/9 | 8/9 |
| 28 | Statement of Operations (2nd fund) | **23/24** | 7/24 | **23/24** |
| 30 | Statement of Changes / highlights | 11/14 | 11/14 | 11/14 |
| **Total** | | 188/268 (70%) | 218/268 (81%) | **258/268 (96%)** |

Where all three engines tie (pages 12, 18, 30), the leftover misses are probably labels that wrap
over three or more lines in the PDF, which the reference does not join.

### Totals check

| Document | Engine | Checks passed | PDF text passes |
|---|---|---|---|
| Equity Income | Docling standard | 64 of 69 | 82 |
| Equity Income | Granite V2 500M | 69 of 77 | 82 |
| Equity Income (8 pages) | Granite V2 2B | 23 of 24* | 26 |
| Wellesley | Docling standard | 281 of 330 | 431 |

\*The one failure is caused by the partial run: a sector that starts on page 7, which was not
run, cannot sum correctly on page 8.

Engines run fewer checks than the PDF has because scrambled rows lose the labels the checks look for.
The 500M model's failures include all of its known errors: Total Common Stocks on page 7 (the page-4
dropped row), Total Investments and Net Assets on page 8, and the operations result on page 28.
They also flag pages not yet examined (Total Income on page 10, the PRIMECAP Core schedule on
pages 25–26).

### Speed (RTX 4090, Transformers, one page at a time)

| Engine | Time |
|---|---|
| Docling standard | 0.6 s/page (Equity Income), 1.1 s/page (Wellesley), including model load |
| Granite V2 500M | 19.6 s/page on average; 1–3 s for sparse pages, up to 43 s for dense holdings pages |
| Granite V2 2B | 21.5 s/page (8 pages) |

IBM's model card quotes about 14–18 pages/s for the 500M on an H100 with vLLM. Transformers
`generate` without batching is far slower; vLLM would need Linux or WSL here.

## How each engine fails

**Docling standard: cell scrambling on dense tables.** On Equity Income page 5 (`tables/t002.csv`):

| | Docling output | PDF |
|---|---|---|
| Citigroup Inc. | 998,997 / **129,350 122,156** | 998,997 / 129,350 |
| MGIC Investment Corp. | **MGIC … Popular Inc.** / **4,727,387 776,053** / 120,637 | 4,727,387 / 122,156 |
| Popular Inc. | (merged into the row above) | 776,053 / 120,637 |
| Essent Group Ltd. | 2,055,819 / *(empty)*, then a blank row with 119,052 | 2,055,819 / 119,052 |

Other patterns: wrapped names split across rows ("Northrop Grumman" / "Corp."), bond coupons
and maturities merged into the name cell ("Florida Power & Light Co. 3.700% 12/1/2047"), and
one holding split over two rows. Pages with dozens of holdings are the worst (0–20% of rows
correct on some Wellesley pages).

**Granite V2 500M: row misalignment.** The model reads almost every value correctly but
occasionally drops or merges a label and the following rows shift:

- Page 4: the name "Industria de Diseno Textil SA" was dropped; every name after it in that
  block moved up a row, so Dick's Sporting Goods shows Inditex's 8,616,123 shares.
- Page 8: the values moved up a row at the end of the schedule; "Net Assets" shows
  (87,366), which is Other Assets and Liabilities.
- Page 28: pairs of Statement of Operations rows were merged ("Dividends Interest",
  "Custodian Fees Auditing Fees") with only one amount kept.

These errors are harder to spot than Docling's, because every row looks plausible. The totals check
catches all three.

**Granite V2 2B:** no misalignment on the pages tested. Its remaining misses on page 8 are
scoring artifacts: three-line repurchase-agreement labels and a swap table whose columns are in
a different order.

## Practical notes

- **Windows:** Transformers 5.x loads Hub kernels by default, and the liger kernel needs Triton,
  which has no Windows build. Load with `use_kernels=False`.
- **Density router:** the 500M has a density router (64 or 256 vision tokens per tile, chosen per
  page). The 2B has none and always reads 256. Calling the router on the 2B raises an error.
- **Word spacing:** pdfplumber's default `x_tolerance=3` merges words in these PDFs
  ("itscomplete"); 1.5 works.
- **Mixed-up values:** footnote markers (superscript `1`, `*`) and em dashes for zero values are easy to mix
  up with data; the reference uses font size for the markers and treats `—` as 0.
- **Multiple funds per file:** one N-CSR PDF covers every fund in the registrant (the trust), so a
  "Wellesley" file holds 14 funds.
- **Tables split by page:** both Docling engines output one table per page. Long holdings lists are
  not joined across pages.

## Limitations

- The reference is rule-based. Labels wrapping over three or more lines, and a few unusual
  layouts, are scored as misses for every engine. Treat the numbers as close, not exact.
- Granite 2B was run on 8 pages only. Granite was not run on the bond-heavy Wellesley file,
  where the standard pipeline did worst.
- Each configuration was run once with greedy decoding. Run-to-run variation was not measured.
- Only born-digital PDFs were tested. Scanned reports would need OCR for the standard pipeline,
  which would change the comparison.

## Next steps

1. Run Granite V2 2B on all of Equity Income and on Wellesley (bond tables with four value columns).
2. Set up vLLM under WSL to reach the throughput the model card quotes.
3. Join each fund's per-page holdings tables into one table, then turn the output into typed records
   (holding, shares/face, coupon, maturity, market value, footnotes) and validate with the totals check.
4. Use the totals check as a gate: re-run failed pages with the 2B model, or flag them for review.

## Reproducing

See [README.md](README.md) for setup. In short:

```powershell
.venv\Scripts\python scripts\parse_docling.py
.venv\Scripts\python scripts\parse_granite_v2.py data\raw\vanguard_equity_income_FY2026-09-30_annual.pdf
.venv\Scripts\python scripts\parse_granite_v2.py --model 2b --pages 4,5,6,8,12,18,28,30 data\raw\vanguard_equity_income_FY2026-09-30_annual.pdf
.venv\Scripts\python scripts\parse_pdfplumber.py
.venv\Scripts\python -X utf8 scripts\compare.py --worst 5
.venv\Scripts\python -X utf8 scripts\check_totals.py --failures 10
```
