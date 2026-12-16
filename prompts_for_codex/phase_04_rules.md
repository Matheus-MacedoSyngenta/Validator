# Phase 4 — Rule checks and proof strength

Read docs/DESIGN.md section 6, `reference/README.md`, `reference/n8n_code/run_pipeline_example.js`.

## Goal
Stage `rules`: all audited rule checks on 100% of fields, new rules, and a proof strength per field.

## Tasks
1. Node bridge (`d2dv/rules/node_bridge.py` + `d2dv/rules/bridge.js`): run `s1_stage1.js` through `harness.js` with the exact inputs shown in `run_pipeline_example.js` (page texts array, d2d, ocr/scanned/uncertain pages, ocr_status; Normalize item with schema text). JSON via stdin/stdout, timeout, clear errors. Do not modify the reference files; copy them into `d2dv/rules/js/` with a version note.
2. Parity tests: for each kit in `tests/golden/`, the bridge output equals `<kit>_stage1.json` (ignore timestamps/ids).
3. New rules in Python, added to the stage-1 findings in the same finding format: value on cited page (normalized), record coherence (numeric vs literal, allowed units, qualified values leave numeric empty), cited page within page count, required field empty (schema).
4. Proof strength per field: `strong` (distinctive value — length ≥ 12 chars after normalization, or a number with unit/decimal that occurs ≤ 2 times on the page — found exactly on the cited page), `weak` (found but short/common), `none` (not found or no page). Store in `rules.json` with the findings.
5. Rule result classes from the design: structural (final defect), evidence (defect, sampled for humans), uncertain page (review).
6. Tests for each new rule and for proof strength on kit fields.

## Done when
`pytest -q` passes including parity with `tests/golden/*_stage1.json`.

## Report back
Parity result per kit, counts of proof strength per kit, test summary.
