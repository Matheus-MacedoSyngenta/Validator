# D2D Batch Validator — Design

Status: approved design, ready to build (December 2026)
Owner: Matheus Macedo (Applied AI & Data Extraction)
Replaces: the n8n D2D Validator (Stage 1, Stage 2 and Job Status workflows)

## 1. Purpose

Doc2Data (D2D) extracts study data from PDF study reports into a JSON template of roughly 490 fields. From January 2027 we process studies in batches (10, then 50, then 100 at a time), with about 2,500 studies in the first wave. Validating one study at a time, by hand or with the n8n validator, does not scale.

The Batch Validator checks every D2D output against its study PDF, for 1 to 3,000 studies in one run, and answers two questions:

1. **Which D2D prompts need fixing?** The summary shows the accuracy of each field and field group across all studies in the batch. For example: "14 – Endpoints: 13% correct" means the Endpoints prompt is wrong, not the studies.
2. **What exactly is wrong in each study?** The detailed view shows, per study and per field, what D2D extracted, what the PDF says, the page and the quote.

It is an AI checking another AI. It does not replace human review. It shows where people need to look, and it records what they decided.

## 2. Principles

1. **The PDF is the only source of truth.** Not the schema, not the model's memory, not other studies.
2. **Quality before cost.** Every field that code cannot prove with certainty goes to the AI check, however many there are. Critical fields always go to the AI, even when code already proved them.
3. **No verdict without evidence.** An AI verdict counts only if its quote is found in the PDF text by code.
4. **Every field counts.** All template fields are in the denominator, including fields D2D did not extract.
5. **When page reading is questionable, use OCR.** Free text extraction first. Any doubt about a page sends it to the OCR model before anything on it is judged.
6. **Never touch the originals.** Input files are copied into a batch workspace. Only the copies are renamed.
7. **One validator for any batch size.** A single study is a batch of one. Same code path, same report format.
8. **Data stays inside approved services.** Study content is sent only to the company Portkey gateway. No other external service, no telemetry, no study text in logs.

## 3. Overview

```
 Sources (upload, folders, connected SharePoint library)
        │
 [1] Ingest ── copy, convert, dedupe, pair PDF↔JSON, STY0001/OPT0001, manifest ──► human approves manifest
        │
 [2] Read PDF ── text layer per page ──► questionable pages ──► OCR (Gemini via Portkey) ──► page texts + uncertain pages
        │
 [3] Rules (code, 100% of fields) ── structure, allowed values, links, IDs, evidence on cited page, proof strength
        │
 [4] AI field check (Portkey) ── critical fields always + every field without strong proof + full check on 10% sample
        │
 [5] Evidence check (code) ── quotes verified, rules override, consistency, second opinion on critical defects
        │
 [6] Per-study outputs ── report JSON (opens in the validator page) + organized D2D JSON
        │
 [7] Batch outputs ── Summary (by group and field) + Detailed (by study) + AI narrative + Excel
        │
 [8] Engine ── queue, parallel work, adaptive speed, retries, resume, pause/cancel, cost
```

Runs as a Python application with a local web page for the pilot (on a laptop), and later as a hosted service for the team. The core is the same in both.

## 4. Stage 1 — Ingest

### 4.1 Sources
- **Upload** through the web page: many files or a .zip.
- **Folders** listed in the configuration (local or synced OneDrive/SharePoint folders). Subfolders included.
- **SharePoint / OneDrive for Business** users submit the downloaded ZIP through the pilot web form. The optional API connector can read files and folders from one configured Microsoft 365 library.

### 4.2 Formats
| Input | Handling |
|---|---|
| PDF study | used as is |
| TIF / JPG / PNG scans | converted to PDF (one page per image) |
| Word (.doc, .docx) | converted to PDF (Word on Windows, or LibreOffice when hosted) |
| D2D output .json, or .txt containing JSON | parsed; invalid JSON is reported, not skipped silently |
| Anything else | listed as "unsupported" in the manifest |

### 4.3 Duplicates
Identified by file content (SHA-256), not by name. Duplicates are listed and only one copy is used.

### 4.4 Pairing and codes
- Each pair gets a code with the same number on both sides, such as `STY0001` and `OPT0001`. Direct uploads retain study selection order. ZIP and folder imports use study name order.
- Pairing:
  1. **Name match**: normalized names (lowercase, no extension, no "_output", "(1)", "copy", extra spaces or underscores), then fuzzy similarity.
  2. **Content confirmation**: the study title or report number from the JSON is looked for in the first pages of the PDF. If the D2D JSON stores the source PDF file name, that is the strongest key.
  3. A unique exact normalized filename is strong evidence when the output contains no conflicting source reference. Duplicate names, fuzzy names alone and content alone require review. The number of files alone does not establish a match.
  4. For direct uploads, the first output is proposed for the first study, and so on. File pairs shows the reason for each proposal. Reviewers can move outputs between rows before approval, including previously unmatched files.
- **Manifest** (`manifest.csv` + sheet in the batch Excel): code, original PDF name, original output name, SHA-256 of each, paired by, confidence, status.
- **Approval gate.** Strong matches are preselected. Each complete pair can be included individually. Approving records the final one-to-one assignments and selection. The operator then starts the batch. The engine queues the approved studies in code order and can process them concurrently.

### 4.5 Schema
One schema (or prompt) per batch. Its file name and SHA-256 are stored in every study report.

## 5. Stage 2 — Read the PDF

### 5.1 Free extraction first
Text layer per page with PyMuPDF.

### 5.2 Questionable pages go to OCR
| Trigger | Detection |
|---|---|
| Scanned page | fewer than 60 letters and digits on the page |
| Unreadable text | `(cid:..)` codes, glued words, spaced-out letters, words without vowels |
| Image with text | one image covers more than 40% of the page |
| Scanner text layer | the page is one full-page image but still has text (scanner OCR, often wrong in numbers) |
| Quote not in text | a D2D quote citing this page is not found in its text layer |
| Value not in text | a D2D value citing this page is not found in its text layer (number formats normalized) |
| Scrambled table | the page has "Table" and many numbers, and a value cited on it is not found |

### 5.3 OCR
- Model: Gemini through Portkey (model slug in configuration).
- Send **rendered page images** (PNG, about 200 dpi) of only the pages that need OCR, not the whole PDF. No PDF size limit. Pages detected as rotated are rotated before sending.
- 2–3 pages per call. The answer is plain text with a `=== PAGE n ===` line before each page (same contract as the n8n version).
- If the answer is cut (finish reason "length") or a page is missing, those pages are sent again one by one.
- Merge: for scanned or unreadable pages the OCR text replaces the text layer. For the other triggers the OCR text is added after it, marked `[PAGE READ BY OCR]`.
- **Uncertain pages**: pages that need OCR and could not be read. Nothing on them can be "correct"; fields citing them go to review.

### 5.4 Cache
OCR results are stored by (PDF SHA-256, page, model, OCR prompt version). Re-runs of the same study do not pay for OCR again.

### 5.5 Output
`pages.json` per study: page number, text, source (text layer / OCR / both), triggers, uncertain flag.

## 6. Stage 3 — Rule checks (code, all fields)

Reuse the audited n8n rules (`reference/n8n_code/s1_stage1.js`) through a Node bridge first, then port to Python with parity tests.

Existing rules:
- Structure vs schema (missing, extra, wrong type), allowed values, `$ref` / `allOf` / `anyOf` handling.
- Links point to existing records; a link left empty or "Not reported" when only one parent record exists is a defect (`missing_link`).
- Duplicate IDs (checked per ID field).
- Quote on the cited page (distinctive pieces decide; short numbers cannot prove location).
- Qualifiers ("< LOQ" accepted with or without a space).
- Page citations like "42 of 60" read as 42.

New rules:
- **Value on the cited page**, with normalized number formats (4.8 / 4,8), units (µg/L / ug/L), whitespace and dashes.
- **Coherence inside a record**: numeric value matches its literal; unit is in the allowed list; qualified values (">", "≥", "at or above") leave the numeric field empty.
- **Cited page exists** (page ≤ page count).
- **Required field empty** per schema.

**Proof strength per field** (drives Stage 4):
- `strong`: a distinctive value (long text, or a specific number with unit) found exactly on the cited page.
- `weak`: found, but short or common (e.g. "2", "48"), so the location is not certain.
- `none`: not found on the cited page.

**Result of rule findings:**
| Finding | Result |
|---|---|
| Structure (schema, broken link, duplicate ID, missing link) | Final defect. No human confirmation needed. |
| Evidence (wrong page, value not on page) | Defect, included in the human sample |
| Uncertain page | Review |

## 7. Stage 4 — AI field check (Portkey)

### 7.1 Which fields go to the AI
1. **Critical fields: always**, even with strong proof (a correct number can be mapped to the wrong endpoint or time point). Also critical fields left empty by D2D, to detect missing extraction. The list comes from the field catalogue (`config/fields.csv`: field number, group, path, critical yes/no).
2. **Every field without strong proof.**
3. **Full-check sample**: in 10% of the studies of each batch (random, seeded and recorded), all fields go to the AI. This measures the true error rate of non-critical fields.

Only non-critical fields with strong proof outside the sample skip the AI.

### 7.2 How
- Review units: the fields of one record plus the pages they cite (and linked records), max 40 fields per call (port of `s2_build_units.js`).
- System prompt: `prompts/validator_system.md` (from `reference/prompts/validator_system.txt`, round-5 version: no invented units, read the whole test context, accept a reasonable category, judge identical records consistently).
- Structured output (JSON schema): for each field `status` (correct, incorrect_value, missing_extraction, wrong_mapping, evidence_mismatch, not_applicable, unverifiable), `pdf_quote`, `pdf_page`, `pdf_value`, `explanation`.
- Temperature 0 where the model supports it.

### 7.3 Verdict cache
Stored by (study SHA-256, field path, D2D value, prompt version, model). Re-running after a D2D prompt fix only sends changed fields.

## 8. Stage 5 — Evidence check (code checks the AI)

| Check | Result |
|---|---|
| AI quote not found in the PDF text | verdict not accepted → review |
| Quote found on another page | page corrected; if nowhere → review |
| AI's PDF value not inside its own quote | verdict not accepted → review |
| Page read by OCR | small character differences accepted (fuzzy match) |
| Uncertain page | never "correct" → review |
| Rule finding vs AI | structural rule findings override an AI "correct" |
| Same value, same situation, different AI verdicts | minority (<20%) → review; evenly split → whole group → review |
| Second opinion | AI defect on a critical field is re-checked by a second, different model. Agree → defect. Disagree → review. |

Each field ends with: final result (correct / defect / review / not applicable / not extracted), severity, plain-language reason, and **proof type** (proven by code / proven by AI with verified quote / confirmed by two models / no proof).

**Study decision** (thresholds in configuration, calibrated in the pilot):
- **PASS**: no critical defect and few reviews.
- **REVIEW**: reviews or non-critical defects.
- **FAIL**: confirmed critical defect, or a serious structural error (e.g. a required block missing).

## 9. Stage 6 — Per-study outputs

- `STY0001_report.json`: same structure as the n8n report, so it opens in the validator page (`reference/front/validator_page_v5.html`), plus: original file names, schema name and hash, models and prompt versions, OCR pages, uncertain pages, time, tokens and cost, decision.
- `OPT0001_organized.json`: D2D output organized by the formatter (`reference/formatter/d2d_format.js`): same values, schema order, missing schema fields as null, extra fields kept, verified unchanged.

### Human review marks
On fields marked defect or review, a reviewer can mark **Error confirmed**, **Validator wrong**, or **Not sure** (sends it to a specialist).
- Marks never overwrite the validator result. They are stored separately, with name, role, date and optional note.
- On critical fields, "Validator wrong" needs a specialist's confirmation.
- Marks can be undone and are kept in history.
- Marks feed the validator's own accuracy metrics (how often it reports a false error).

## 10. Stage 7 — Batch outputs

### Summary (fix the prompts)
- Batch totals: studies PASS / REVIEW / FAIL / not processed, time, cost.
- **By group** (e.g. "14 – Endpoints") and **by field**: % correct across studies, defects, reviews, not extracted, top error reasons, three examples.
- **AI narrative** per weak group: a short paragraph explaining the error pattern (e.g. "in most studies the 48 h value was placed in the 24 h field"). Written only from the batch numbers and examples, which it cites. No claims beyond the data.
- **Run comparison**: field accuracy before and after a prompt fix (e.g. "treatment_group_id: 92% → 3% error").

### Detailed (fix the studies)
- Study table: code, original name, decision, % correct fields, defects, reviews, cost; opens each study report.
- Per study: AI summary of its problems; every defect with record, D2D value, PDF value, page, quote.
- Review queue in priority order: critical defects, reviews, then the random human sample (which also includes fields marked correct, to measure what the validator misses).

### Excel (`BATCH_<id>.xlsx`)
Sheets: Summary by group · Summary by field · Studies · Errors with evidence · Review queue · Manifest · Run info.

## 11. Stage 8 — Engine

- **Queue** of studies; each study moves through stages 2–6.
- **Parallel work** at three levels: studies at once (start 10), AI calls per study (start 8), OCR pages at once. Stages overlap across studies.
- **Adaptive speed**: start at a safe level and increase while calls succeed; on rate-limit or timeout responses, reduce and keep the highest working level (additive increase, multiplicative decrease).
- **Retries** with exponential backoff and jitter on 429 / 5xx / timeouts. A study that fails permanently is marked "not processed" with the reason and can be retried alone. The batch continues.
- **Checkpoints**: every stage writes its own file per study; a re-run skips completed stages (resume after crash).
- **Pause / resume / cancel** per batch.
- **Progress and ETA** per study and per batch.
- **Cost**: tokens and cost per call from Portkey response usage, totals per study and batch. Safety budget cap per batch (configurable, protection against loops, not a saving measure).

Rough estimate (to be measured in the pilot): ~100 AI calls per study, ~30 s per call, 150 calls in parallel → 100 studies in 30–60 min, 2,500 studies in 12–24 h. Model provider quotas (tokens per minute) behind Portkey may still apply.

## 12. Configuration and storage

- `config/settings.yaml`: Portkey base URL, models (OCR, validator, second opinion), parallel levels, sample %, decision thresholds, budget cap, OCR triggers.
- `config/fields.csv`: field number, group, JSON path, critical yes/no (from the 490-field catalogue).
- `prompts/`: validator system prompt, user prompt, OCR instructions, narrative prompt. Versioned; the version is stored in every report.
- Secrets: `PORTKEY_API_KEY` in an environment variable or `.env` (never committed, never logged).
- Storage: one folder per batch (`batches/<batch_id>/` with `input/`, `work/STY0001/…`, `reports/`, `exports/`) and SQLite for jobs, progress, cache index and review marks. Postgres when hosted.

## 13. Security and data rules

- Study content goes only to the Portkey base URL in the configuration.
- No telemetry, no third-party upload, no study text in logs (IDs and counts only).
- Originals are read-only.
- Development and tests use fictitious kits only (`tests/kits/`).

## 14. Testing and acceptance

1. **Unit and regression tests** on the fictitious kits, every change (`pytest`).
2. **Parity with n8n code**: the reused rules must give the same results as `tests/golden/` before and after any port.
3. **Load test**: 100 copies of a fictitious kit, with a mocked Portkey, to prove parallel work, retries and resume.
4. **Comparison with the n8n validator** on the same real studies; every difference explained.
5. **Gold set**: 20–30 studies reviewed by people. Measure errors caught (recall) and false errors (precision). **The n8n validator is retired only when the new one is equal or better on the gold set.**

## 15. Open items (not blocking the build)

- Hosting and IT (server, SharePoint app registration, SSO, service Portkey key).
- Field catalogue (490 fields with number, group, critical yes/no).
- Second-opinion model.
- Provider quotas behind Portkey.

## 16. Decisions

1. **Study decision.** Apply the first matching outcome in the order FAIL > REVIEW > PASS. Decision thresholds live in `config/settings.yaml` and will be calibrated during the pilot.
   - **FAIL** if any critical field has a confirmed defect or a structural defect removes a required block.
   - **REVIEW** if any critical field is in review or the percentage of all study fields that are non-critical and marked defect or review exceeds `decision.max_noncritical_issue_pct` (default 2%).
   - **PASS** in all other cases.
2. **Full-check sample.** Check every field in every study when the batch has fewer than 10 studies or the `--full-check` flag is set. Otherwise, select `ceil(sample.full_check_pct × number of studies)` studies, with a minimum of one, and check every field in each selected study.
3. **Field catalogue.** Until the real `config/fields.csv` arrives, build a placeholder catalogue from the kit schemas. Mark endpoint, concentration, unit, study identification, guideline, GLP, species, test type and duration fields as `critical = yes`.
4. **Second opinion.** If `models.second_opinion` is empty, skip the second opinion, keep the AI defect, set its proof type to `one_model`, and log one warning per batch.
5. **Phase 9 scope.** Defer hosting, SharePoint, SSO and the service key until Phase 9. Phase 9 covers documentation only for these items.

6. **Pilot source integration.** Enable read-only Microsoft 365 intake ahead of hosted deployment. The connector may authenticate to the corporate tenant, list the configured drive and download its files. Validation continues to use the corporate Portkey gateway.
7. **Remote pilot after Phase 9.** For fictitious studies, the pilot opens directly at its HTTPS URL and accepts file or ZIP uploads. Anyone with the URL can read and run batches. Use free hosting with temporary batch storage and export the results during the session. Model checks use the corporate Portkey gateway. Durable history and uninterrupted long runs require persistent storage and an available worker on the future private host.
