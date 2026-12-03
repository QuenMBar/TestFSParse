"""Parse the PDFs with Granite Docling V2, a vision-language model that writes DocLang per page.

Docling has no Granite Docling V2 preset yet, so this runs the model with Transformers
as its model card shows, then converts each page's DocLang into a DoclingDocument with
docling-core. The pages are merged into one document with the real page numbers and
bounding boxes in PDF points, the same coordinates the standard Docling pipeline uses.

    python scripts/parse_granite_v2.py                       # 500M model, every PDF in data/raw
    python scripts/parse_granite_v2.py --model 2b --pages 1-10 some.pdf
    python scripts/parse_granite_v2.py --redo                # ignore cached per-page output

Raw DocLang for each page is cached in output/<engine>/<pdf stem>/doclang/, so an
interrupted run resumes where it stopped and the conversion can be re-run without the GPU.
"""

from __future__ import annotations

import os

# Windows without Developer Mode cannot symlink in the HF cache; caching still works, so silence the warning.
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

import argparse
import json
import sys
import time
from pathlib import Path

import pypdfium2 as pdfium
import torch
from docling_core.transforms.deserializer.doclang import DocLangDocDeserializer
from docling_core.types.doc import BoundingBox, DoclingDocument, PageItem, Size
from transformers import AutoModelForImageTextToText, AutoProcessor

from common import OUTPUT_DIR, Timer, input_pdfs, parse_page_list, write_outputs

MODELS = {
    "500m": "ibm-granite/granite-docling-v2-500m",
    "2b": "ibm-granite/granite-docling-v2-2b",
}
RENDER_SCALE = 2.0  # 144 DPI, as the model card recommends for PDFs
DOCLANG_GRID = 512  # DocLang location tokens are on a 512 x 512 grid
MAX_NEW_TOKENS = 16384


class GraniteDocling:
    def __init__(self, model_id: str):
        self.processor = AutoProcessor.from_pretrained(model_id)
        self.model = AutoModelForImageTextToText.from_pretrained(
            model_id, dtype=torch.bfloat16, device_map="cuda",
            # Hub kernels (liger) need Triton, which has no Windows build; they are only a speed-up.
            use_kernels=False,
        )
        self.model.eval()
        config = self.model.config
        self.has_router = bool(getattr(config, "density_router_hidden_size", None)
                               or getattr(getattr(config, "vision_config", None), "density_router_hidden_size", None))

    @torch.inference_mode()
    def page_to_doclang(self, image) -> tuple[str, bool | None]:
        messages = [{"role": "user", "content": [
            {"type": "image", "image": image},
            {"type": "text", "text": "<doclang>"},
        ]}]

        def prepare(fine_route: bool):
            return self.processor.apply_chat_template(
                messages, add_generation_prompt=True, tokenize=True, return_dict=True,
                return_tensors="pt", processor_kwargs={"fine_route": fine_route},
            ).to(self.model.device, dtype=torch.bfloat16)

        # The 500M's density router picks 64 tokens per tile, or 256 for dense pages.
        # The 2B has no router: it always reads 256 tokens per tile.
        inputs = prepare(False)
        fine = None
        if self.has_router:
            fine = bool(self.model.model.predict_fine_route(
                inputs["pixel_values"], inputs["pixel_attention_mask"])[0])
            if fine:
                inputs = prepare(True)

        output = self.model.generate(**inputs, max_new_tokens=MAX_NEW_TOKENS, do_sample=False)
        text = self.processor.decode(output[0, inputs["input_ids"].shape[1]:], skip_special_tokens=False)
        return text.removesuffix(self.processor.tokenizer.eos_token), fine


def doclang_to_page_doc(doclang: str) -> DoclingDocument:
    return DocLangDocDeserializer().deserialize_str(doclang, page_no=1, repair_unescaped_text=True)


def merge_pages(page_docs: list[tuple[int, DoclingDocument]], sizes: dict[int, tuple[float, float]],
                name: str) -> DoclingDocument:
    """Concatenate one-page documents and map them back to real page numbers and PDF points."""
    doc = DoclingDocument.concatenate([d for _, d in page_docs])
    doc.name = name
    actual = [page_no for page_no, _ in page_docs]  # concatenate numbers pages 1..n in this order

    def fix_bbox(bbox: BoundingBox, page_no: int) -> BoundingBox:
        w, h = sizes[page_no]
        sx, sy = w / DOCLANG_GRID, h / DOCLANG_GRID
        return BoundingBox(l=bbox.l * sx, t=bbox.t * sy, r=bbox.r * sx, b=bbox.b * sy,
                           coord_origin=bbox.coord_origin)

    for items in (doc.texts, doc.tables, doc.pictures, doc.key_value_items, doc.form_items):
        for item in items:
            for prov in item.prov:
                prov.page_no = actual[prov.page_no - 1]
                prov.bbox = fix_bbox(prov.bbox, prov.page_no)
    for table in doc.tables:
        page_no = table.prov[0].page_no if table.prov else None
        if page_no is None:
            continue
        for cell in table.data.table_cells:
            if cell.bbox is not None:
                cell.bbox = fix_bbox(cell.bbox, page_no)

    doc.pages = {
        p: PageItem(page_no=p, size=Size(width=sizes[p][0], height=sizes[p][1])) for p in actual
    }
    return doc


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pdfs", nargs="*", help="PDF files (default: data/raw/*.pdf)")
    ap.add_argument("--model", choices=sorted(MODELS), default="500m")
    ap.add_argument("--pages", help="pages, e.g. 5, 1-20 or 4,8,28 (default: all)")
    ap.add_argument("--redo", action="store_true", help="regenerate pages even if cached")
    args = ap.parse_args()

    engine = f"granite_v2_{args.model}"
    model: GraniteDocling | None = None  # loaded on first uncached page

    for pdf_path in input_pdfs(args.pdfs):
        pdf = pdfium.PdfDocument(pdf_path)
        pages = parse_page_list(args.pages, len(pdf))
        page_spec = args.pages or f"1-{len(pdf)}"
        print(f"\n=== {pdf_path.name}  [{engine}, pages {page_spec} of {len(pdf)}]")

        out_dir = OUTPUT_DIR / engine / pdf_path.stem
        cache_dir = out_dir / "doclang"
        cache_dir.mkdir(parents=True, exist_ok=True)

        sizes: dict[int, tuple[float, float]] = {}
        page_docs: list[tuple[int, DoclingDocument]] = []
        page_log: list[dict] = []
        gen_seconds = 0.0
        t_start = time.perf_counter()

        for page_no in pages:
            page = pdf[page_no - 1]
            sizes[page_no] = page.get_size()
            cache = cache_dir / f"page_{page_no:04d}.xml"
            entry: dict = {"page": page_no}

            if cache.exists() and not args.redo:
                doclang = cache.read_text(encoding="utf-8")
                entry["cached"] = True
            else:
                if model is None:
                    print(f"    loading {MODELS[args.model]} ...")
                    model = GraniteDocling(MODELS[args.model])
                image = page.render(scale=RENDER_SCALE).to_pil().convert("RGB")
                with Timer() as t:
                    doclang, fine = model.page_to_doclang(image)
                gen_seconds += t.seconds
                cache.write_text(doclang, encoding="utf-8")
                entry.update(seconds=round(t.seconds, 2), fine_route=fine)
            entry["chars"] = len(doclang)

            try:
                page_docs.append((page_no, doclang_to_page_doc(doclang)))
            except Exception as e:  # keep going: one bad page should not lose the rest
                entry["error"] = f"{type(e).__name__}: {e}"[:300]
                print(f"    page {page_no}: DocLang did not parse ({entry['error'][:120]})")
            page_log.append(entry)

            if "seconds" in entry:
                print(f"    page {page_no:>4}: {entry['seconds']:6.2f}s  "
                      f"{ {True: 'dense', False: 'normal', None: 'fixed'}[entry['fine_route']] }  "
                      f"{entry['chars']} chars")

        if not page_docs:
            print("    no pages converted")
            continue

        doc = merge_pages(page_docs, sizes, name=pdf_path.stem)
        total = time.perf_counter() - t_start
        generated = [e for e in page_log if "seconds" in e]
        summary = write_outputs(
            doc,
            out_dir,
            meta={
                "engine": engine,
                "model": MODELS[args.model],
                "source": pdf_path.name,
                "page_range": page_spec,
                "seconds": round(total, 1),
                "generation_seconds": round(gen_seconds, 1),
                "pages_generated": len(generated),
                "pages_failed": [e["page"] for e in page_log if "error" in e],
            },
        )
        (out_dir / "pages.json").write_text(json.dumps(page_log, indent=2), encoding="utf-8")
        per_page = f" ({gen_seconds / len(generated):.2f}s/page generated)" if generated else ""
        print(f"    {len(page_docs)}/{len(pages)} pages converted in {total:.1f}s{per_page}: "
              f"{summary['counts']}")
        print(f"    -> {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
