# Phase 6 — Evidence check, second opinion, study outputs

Read docs/DESIGN.md sections 8 and 9, `reference/n8n_code/s2_final_report.js`, `s1_format_output.js`, `reference/formatter/d2d_format.js`.

## Goal
Stages `evidence` and `study_outputs`: final result per field with proof type, study decision, `STYxxxx_report.json` compatible with the validator page, and `OPTxxxx_organized.json`.

## Tasks
1. Reuse `s2_final_report.js` through the Node bridge (inputs as in `run_pipeline_example.js`: AI items + stage-1 output + units). Parity with `tests/golden/<kit>_report_ai_all_correct.json` when fed the same simulated verdicts.
2. Extra checks in Python on top of its result: AI `pdf_value` must be inside its quote (else review); fuzzy quote match on OCR pages (rapidfuzz partial ratio ≥ 92, configurable); proof type per field (`code`, `ai_quote_verified`, `two_models`, `none`).
3. Second opinion: for AI defects on critical fields, call `models.second_opinion` with the same unit restricted to those fields. Both defect → defect; otherwise → review with both explanations.
4. Study decision from config thresholds: PASS / REVIEW / FAIL (design section 8).
5. `STYxxxx_report.json`: same keys as today's report plus `batch_id`, `study_code`, original file names, schema name+sha256, models, prompt versions, OCR pages, uncertain pages, timings, tokens, cost, decision, proof types. It must open in `reference/front/validator_page_v5.html` (test with Playwright or by loading in a headless browser).
6. `OPTxxxx_organized.json` via `s1_format_output.js` / `d2d_format.js` through the bridge; keep its "values unchanged" check.
7. Tests: parity, second-opinion merge, decision rules, report opens in the page.

## Done when
`pytest -q` passes; the kit batch produces both files per study.

## Report back
Summary block of each kit report, test summary.
