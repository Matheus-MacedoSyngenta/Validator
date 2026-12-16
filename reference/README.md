# Reference — the audited n8n validator

These files are the logic of the n8n D2D Validator (December 2026, after the audit of a real study). Preserve their behaviour unless docs/DESIGN.md says otherwise.

| File | n8n node | What it does |
|---|---|---|
| n8n_code/s1_normalize.js | Normalize Uploaded Files | Reads the uploaded PDF, D2D JSON and schema; job id |
| n8n_code/s1_find_pages.js | Find Pages to Read | Decides which pages need OCR (scanned, unreadable text, quote not in text) and builds the OCR request (Gemini via Portkey, page markers) |
| n8n_code/s1_merge_reading.js | Merge Page Reading | Merges OCR text into the page texts; OCR pages, uncertain pages |
| n8n_code/s1_stage1.js | Stage 1 - Rule-Based Checks | All rule checks (structure, allowed values, links, missing links, IDs, quotes on cited page, qualifiers) |
| n8n_code/s2_build_units.js | Build Review Units | Groups fields by record with their cited pages for the AI (max 40 fields per unit) |
| (AI node) | AI Field Verifier | LLM via Portkey with prompts/validator_system.txt + validator_user.txt, structured verdicts |
| n8n_code/s2_final_report.js | Check AI Evidence and Build Final Report | Verifies AI quotes in the PDF text, rules override, consistency harmonization, final report |
| n8n_code/s1_format_output.js + formatter/d2d_format.js | Format D2D Output | Organized D2D JSON (same values, schema order, missing fields as null) |
| n8n_code/harness.js | — | Runs any of these files outside n8n (fakes $input and $()) |
| n8n_code/run_pipeline_example.js | — | Example: rules → units → simulated AI → report on a fictitious kit |
| prompts/ocr_instructions.txt | (inside Find Pages) | OCR instructions (plain text with === PAGE n === markers) |
| front/validator_page_v5.html | — | Current validator page: opens report JSON, summary by template field |
| n8n_workflows/*.json | — | The three n8n workflows, for structure only |

Expected outputs of this code on the fictitious kits are in tests/golden/ (AI simulated as "correct" with no quote, which is why many fields end in review).
