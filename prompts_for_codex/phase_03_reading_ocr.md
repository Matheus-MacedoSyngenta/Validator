# Phase 3 — Read the PDF and OCR

Read docs/DESIGN.md section 5, `reference/n8n_code/s1_find_pages.js`, `s1_merge_reading.js` and `reference/prompts/ocr_instructions.txt`.

## Goal
Stage `read_pdf`: page texts for each study, with every questionable page read by OCR (Gemini via Portkey), and uncertain pages listed.

## Tasks
1. Text layer per page with PyMuPDF.
2. Port the page-selection heuristics from `s1_find_pages.js` (scanned: < `ocr.min_chars` letters/digits; unreadable: `(cid:` codes, glued words, spaced letters, vowel-less words; quote not in text: D2D quotes per cited page — reuse its quote extraction and page parsing incl. "42 of 60", ranges "12–14", lists "3, 5").
3. New triggers: image covering > `ocr.image_area_pct` of the page; full-page image with a text layer (scanner OCR); D2D value citing the page not found in its text (normalize numbers 4.8/4,8, µ/u, dashes, spaces); scrambled table ("Table" + many numbers + a cited value not found). Record every trigger per page.
4. Rotation: detect page rotation (page.rotation and text direction); render rotated pages upright.
5. OCR calls: render needed pages to PNG (~200 dpi, configurable), send 2–3 pages per call as image parts to `models.ocr` through the Portkey client, with the OCR instructions adapted to images (keep the `=== PAGE n ===` contract and all transcription rules). Parse markers; if `finish_reason == "length"` or a page is missing, resend missing pages one at a time. Keep a JSON-answer fallback parser as in `s1_merge_reading.js`.
6. Merge like `s1_merge_reading.js`: scanned/unreadable → OCR replaces text; other triggers → OCR text appended with the `[PAGE READ BY OCR - ...]` marker. Uncertain pages = pages that needed OCR and were not read.
7. Cache OCR per (pdf sha256, page, model, ocr prompt version) in `batches/_cache/ocr/` (shared across batches).
8. Output `read_pdf.json`: pages [{n, text, source: text|ocr|both, triggers[], uncertain}], counts, tokens, cost.
9. Tests: `tests/kits/2_study_FICTITIOUS_FICTA-001_partly_scanned.pdf` must flag its scanned pages; mocked Portkey (respx) OCR answers incl. a cut answer → retry single pages; cache hit avoids a second call; rotation test with a generated rotated PDF.

## Done when
`pytest -q` passes; `d2dv batch run` on the kit batch produces `read_pdf.json` (with a mocked or real OCR model — user decides).

## Report back
Trigger counts per kit page, test summary, one OCR request payload shape (no image data, no text).
