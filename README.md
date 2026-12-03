# TestFSParse

Exploring how Docling parses Vanguard fund financial statements (Form N-CSR, Item 7), comparing:

- **Docling, standard PDF pipeline**: layout model plus TableFormer, reading the PDF's own text layer.
- **Granite Docling V2** (`ibm-granite/granite-docling-v2-500m`, or `-2b`): a vision-language model
  that turns each rendered page into DocLang, converted with `docling-core`. Docling 2.156 has no
  preset for V2 yet, so `scripts/parse_granite_v2.py` runs it through Transformers directly.
- **pdfplumber reference** (`scripts/parse_pdfplumber.py`): rule-based, no ML. The PDFs are
  born-digital, so the text layer is exact; every text line is split into a label and its trailing
  values (shares, coupon, maturity, face, market value), with superscript footnote markers set
  apart by font size. `scripts/compare.py` scores each engine's table rows against it.

## Data

`data/raw/` holds Vanguard's annual financial statements for FY ended 2026-09-30, from
`https://personal1.vanguard.com/funds/ncsr/NCSR<fund number>.pdf`:

| File | Fund (#) | Pages | Funds inside |
|---|---|---|---|
| `vanguard_equity_income_FY2026-09-30_annual.pdf` | Equity Income (65) | 40 | Equity Income, PRIMECAP Core |
| `vanguard_wellesley_income_FY2026-09-30_annual.pdf` | Wellesley Income (27) | 278 | 10 Target Maturity Corporate Bond ETFs, Wellesley Income, 3 Wellington Active ETFs |

Those URLs always serve each fund's latest report, annual or semi-annual. A report covers
every fund in the registrant (trust), not just the one in the file name.

Results and findings: [results.md](results.md). The same
statements are filed with the SEC on EDGAR as Form N-CSR / N-CSRS, in HTML.

## Setup

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install torch==2.15.0 torchvision --index-url https://download.pytorch.org/whl/cu134
.venv\Scripts\python -m pip install -r requirements.txt
```

## Run

```powershell
.venv\Scripts\python scripts\parse_docling.py                 # all PDFs in data/raw
.venv\Scripts\python scripts\parse_granite_v2.py --pages 1-10 data\raw\vanguard_equity_income_FY2026-09-30_annual.pdf
.venv\Scripts\python scripts\parse_granite_v2.py --model 2b --pages 4,8,28 data\raw\...pdf
.venv\Scripts\python scripts\parse_pdfplumber.py               # reference, ~30 s for both PDFs
.venv\Scripts\python -X utf8 scripts\compare.py --worst 5      # score engines, list worst pages
.venv\Scripts\python -X utf8 scripts\compare.py vanguard_equity_income_FY2026-09-30_annual --page 6
```

`compare.py` keys every row by its words and numbers (order ignored, after normalizing footnote
markers, dashes and quotes) and matches rows per page. A row only counts if its label and every
value agree, so a share count paired with the wrong holding is a miss. Precision = engine rows that match the
PDF; recall = PDF rows the engine recovered. Results go to `output/compare/<pdf stem>.json`.
`-X utf8` keeps the Windows console from mangling dashes and bullets.

`check_totals.py` needs no reference: it checks the statements' own arithmetic on each
engine's output (sector subtotals, category totals, Total Investments, Net Assets, Total
Assets/Liabilities, Statement of Operations and Changes in Net Assets identities), with a
rounding tolerance of n/2 for a sum of n items in $000. Run on the pdfplumber text it passes
82/82 (Equity Income) and 431/435 (Wellesley; the 4 misses are one derivatives table in the
notes, page 233, that the rules do not model). Results go to `output/totals/<pdf stem>.json`.

```powershell
.venv\Scripts\python -X utf8 scripts\check_totals.py --failures 10
```

On a partial run (`--pages 4,8,28`) a subtotal whose sector starts on a page that was not
run cannot be checked correctly and shows as a failure.

pdfplumber writes `output/pdfplumber/<pdf stem>/line_items.json` (every line: page, position,
label, typed values, footnotes), `line_items.csv` and `pages.json` (plain text per page).

Each run writes `output/<engine>/<pdf stem>/`:

| File | Contents |
|---|---|
| `document.json` | Full `DoclingDocument`: every item with type, bbox (PDF points), page, reading order, and full table cell structure |
| `summary.json` | Simplified: `sections` (heading, level, page, text, table ids) and `tables` (page, section, caption, columns, rows) |
| `document.md` | Markdown export, for reading |
| `tables/t###.csv` | One CSV per table |
| `doclang/page_####.xml` | Granite only: the model's raw output per page, cached so runs resume |
| `pages.json` | Granite only: per-page time, density route, parse errors |

Both engines produce the same schema, so their outputs can be compared directly.

## Notes

- The PDFs are born-digital, so the standard pipeline runs without OCR (`--ocr` turns it on).
- Granite runs with `use_kernels=False`: the Hub kernels Transformers loads by default need Triton,
  which has no Windows build.
- Granite through Transformers takes about 20 s per page on an RTX 4090 (up to ~40 s on dense
  holdings pages), and the 2B is barely slower than the 500M here. The model card's fast path is
  vLLM, which needs Linux or WSL.
- The 500M has a density router (64 or 256 vision tokens per tile, chosen per page); the 2B has
  none and always reads 256. The script detects which.
- Long holdings tables come out as one table per page in both engines; they are not stitched together.
