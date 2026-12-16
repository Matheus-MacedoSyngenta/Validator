# AGENTS.md — rules for coding agents in this repository

Read this file and `docs/DESIGN.md` before every task. The design is the source of truth; if a task seems to conflict with it, stop and say so instead of guessing.

## What this project is
The D2D Batch Validator: a Python application that checks Doc2Data (D2D) JSON outputs against their study PDFs, for 1 to 3,000 studies per run, using rule-based code plus AI checks through the company Portkey gateway. It replaces an n8n workflow whose audited logic lives in `reference/`.

## Hard rules (never break these)
1. **Data boundary.** Study content (PDF text, images, D2D values) may be sent only to the Portkey base URL from `config/settings.yaml`. The read-only Microsoft 365 intake in design section 16 may authenticate and retrieve source files from its configured library. Never add telemetry, analytics, crash reporters, or calls to other external services. Never send study content to a public API, paste service or package registry.
2. **Secrets.** Read `PORTKEY_API_KEY` from the environment or a local `.env`. Never write it to code, config, logs, test fixtures, reports or commits. `.env` is git-ignored.
3. **No study text in logs.** Logs contain study codes (STY0001), stages, counts, timings, token usage and error types. Never page text, quotes or field values.
4. **Originals are read-only.** Never rename, move, edit or delete input files. Copy into the batch workspace first.
5. **Fictitious data only during development.** Use `tests/kits/`. Never open, read or print files from real study folders while developing or testing. If a task needs a real study, stop and ask the user to run it.
6. **The PDF is the only truth.** No rule or prompt may judge a field by the schema's expectations, by other studies, or by model knowledge.
7. **No silent skips.** Every file, page, study and field ends with an explicit status. Unsupported, failed, unread and uncertain things are listed, never dropped.
8. **Evidence before "correct".** A field may be marked correct only by strong code proof or by an AI verdict whose quote code found in the PDF text.

## Reference code (audited — preserve behaviour)
- `reference/n8n_code/` holds the n8n Code-node JavaScript. `reference/n8n_code/harness.js` runs those files outside n8n (it fakes `$input` and `$()`).
- First reuse them through a Node bridge (subprocess, JSON in/out). Port to Python only when asked, and only with parity tests against `tests/golden/`.
- `reference/prompts/` holds the validator prompts and OCR instructions. Keep their rules; copy them into `prompts/` with a version header.
- `reference/front/validator_page_v5.html` is the current report page. Reports must stay compatible with it.
- `reference/formatter/d2d_format.js` organizes the D2D output (same values, schema order, missing fields as null).

## Stack
- Python 3.12 or 3.13 (if packages fail to install on a newer Python, create the venv with 3.12). Node 20+ for the bridge.
- Libraries: PyMuPDF (pdf text and rendering), httpx (async HTTP to Portkey, OpenAI-compatible API), pydantic (models and config), PyYAML, openpyxl (Excel), FastAPI + uvicorn (local web page), SQLite (stdlib `sqlite3`), pytest + pytest-asyncio, respx (HTTP mocking), rapidfuzz (name matching).
- Portkey: base URL from config (company gateway, e.g. `https://portkey.syngenta.com/v1`), header `x-portkey-api-key`, model as `@provider/model` from config. Use `/chat/completions`.

## Code conventions
- Package: `d2dv/` with modules per stage: `ingest/`, `reading/`, `rules/`, `ai/`, `evidence/`, `outputs/`, `engine/`, `web/`, `portkey/`, `config/`.
- Type hints everywhere; pydantic models for anything written to disk.
- Every stage writes its own artifact per study under `batches/<batch_id>/work/STYxxxx/` and is idempotent (re-running a finished stage does nothing).
- All Portkey calls go through one client in `d2dv/portkey/` (retries, backoff, concurrency limits, usage and cost capture, data-boundary check of the URL).
- English for code, comments, UI text and reports.

## How to finish a task
1. Run `pytest -q` — all tests pass.
2. Run the phase's "done" commands from its prompt.
3. Reply with: what you built, files changed, test output summary, anything you could not do, and open questions. Do not paste study data.
