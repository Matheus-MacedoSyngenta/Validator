# Phase 1 — Ingest, pairing and manifest

Read docs/DESIGN.md section 4.

## Goal
From one or more sources, build a batch workspace with copied, converted, deduplicated and paired files coded `STY0001`/`OPT0001`, plus a manifest a person approves before anything runs.

## Tasks
1. `d2dv/ingest/sources.py`: a `Source` interface with `LocalFolderSource(path, recursive=True)` and `UploadSource(files or .zip)`. Leave `SharePointSource` as a documented stub (Microsoft Graph, later).
2. Scan → classify each file: study (pdf; tif/jpg/png → convert to PDF with PyMuPDF; doc/docx → convert via Word COM on Windows, LibreOffice `soffice --headless` elsewhere; if no converter, mark "needs conversion"), output (.json, or .txt containing valid JSON), schema (if named/flagged by the user), unsupported.
3. SHA-256 for every file; duplicates by content listed and only one used.
4. Copy (never move) into `batches/<batch_id>/input/` and rename copies to `STY0001.pdf` / `OPT0001.json` (4 digits; ordered by normalized study name). Originals stay untouched — add a test that asserts original mtimes and hashes are unchanged.
5. Pairing (`d2dv/ingest/pairing.py`):
   - Normalize names: lowercase, strip extension, `_output`, `output`, `(1)`, `copy`, `- Copy`, repeated spaces/underscores/dashes.
   - Score with rapidfuzz; best one-to-one assignment.
   - Content confirmation: look for a title / report number / source-file-name field in the JSON (search keys like `source_file`, `file_name`, `report_number`, `study_title`, configurable) and look for it in the first 3 pages of the PDF text.
   - Confidence: high (name ≥ 90 and content confirmed, or exact source-file match), medium (one of them), none.
6. Manifest: `manifest.csv` + pydantic model: code, original pdf name and path, original output name and path, sha256s, paired_by, name_score, content_check, confidence, status (`ready`, `check`, `unpaired`, `unsupported`, `duplicate`).
7. Approval: `d2dv batch create --source <path> [--source <path>] --schema <file>` creates the batch and manifest and stops. `d2dv batch approve <batch_id> [--include-medium]` marks it approved. Nothing runs before approval.
8. Store schema name + sha256 in the batch record.
9. Tests with `tests/kits/`: build a temp source folder with messy copies of the kit files (different names, a duplicate, an unsupported file, an unpaired PDF, a .txt JSON) and assert the manifest.

## Done when
`pytest -q` passes; `d2dv batch create --source tests/kits ...` produces a correct manifest for the kits.

## Report back
The manifest printed for the kit test (it's fictitious), test summary, design questions.
