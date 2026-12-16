# Phase 0 — Project setup and Portkey client

Read AGENTS.md and docs/DESIGN.md first (sections 2, 12, 13).

## Goal
A runnable Python project skeleton with configuration, logging and one safe Portkey client that every later phase uses.

## Tasks
1. Create the package layout from AGENTS.md (`d2dv/` with `ingest, reading, rules, ai, evidence, outputs, engine, web, portkey, config`), `pyproject.toml`, `requirements.txt`, `.gitignore` (include `.env`, `batches/`, `.venv/`), and `git init`.
2. Virtual environment: try the installed Python; if PyMuPDF or other wheels fail to install, document and use Python 3.12. Write the exact setup commands in `README.md` (Windows PowerShell).
3. `config/settings.yaml` with: `portkey.base_url` (default `https://portkey.syngenta.com/v1`), `models.ocr`, `models.validator`, `models.second_opinion` (placeholders like `@provider/model`), `parallel.studies: 10`, `parallel.ai_calls_per_study: 8`, `parallel.ocr_pages: 8`, `sample.full_check_pct: 10`, `budget.max_usd_per_batch`, `ocr` trigger thresholds (min_chars 60, image_area_pct 40), `decision` thresholds. Load and validate it with pydantic (`d2dv/config/`).
4. `d2dv/portkey/client.py`: async client on httpx.
   - `chat(model, messages, *, max_tokens, temperature=None, response_format=None)` → text, finish_reason, usage (prompt/completion tokens), cost if returned.
   - Header `x-portkey-api-key` from env `PORTKEY_API_KEY` (support `.env` via python-dotenv). Refuse to start without it, with a clear message.
   - Data boundary: refuse any URL that is not the configured base URL.
   - Retries with exponential backoff + jitter on 429, 5xx, timeouts (max 6 tries); raise a typed error after that.
   - A concurrency limiter object (asyncio semaphore that can be resized at runtime) — used later by the engine.
   - Never log message content; log model, latency, status, tokens.
5. CLI entry point `d2dv` (Typer or argparse) with `d2dv doctor`: checks config, key present, Node available (`node -v`), and sends one tiny request to `models.validator` ("Reply with OK") — prints latency and tokens.
6. Tests (pytest + respx): retries on 429 then success; refusal of a non-configured URL; key never appears in logs (capture logs).

## Done when
- `pytest -q` passes.
- `d2dv doctor` succeeds on the user's machine (the user runs it; real key in env).

## Report back
Tree of the repo (2 levels), `pytest -q` summary, `d2dv doctor` output (no key), any install problems.
