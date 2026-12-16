# Phase 7 — Batch outputs: Summary, Detailed, narrative, Excel, run comparison

Read docs/DESIGN.md section 10.

## Goal
Stage `batch_outputs`: the two views and the Excel file.

## Tasks
1. Aggregation (`d2dv/outputs/aggregate.py`): per field path (indices removed) and per group from `config/fields.csv`: studies with the field, values, correct, defect, review, not extracted, % correct (correct / (correct+defect+review)), top 3 reasons (normalized), 3 examples (study code, record, D2D value, PDF value, page).
2. Batch totals: PASS/REVIEW/FAIL/not processed, time, tokens, cost.
3. Narrative (`prompts/narrative_system.md`): for each group under a configurable accuracy (default 90%) and for each study, an LLM paragraph written only from the aggregated numbers and examples passed in the prompt; it must cite the example codes it uses. Store prompt version. If a cited code is not in the input, drop the sentence (validation in code).
4. Review queue: critical defects → reviews → random human sample (configurable %, includes fields marked correct), each with study, field, reason, evidence.
5. Run comparison: `d2dv batch compare <old_id> <new_id>` → per field accuracy before/after, matched by original study sha256.
6. Excel `exports/BATCH_<id>.xlsx` with openpyxl: Summary by group · Summary by field · Studies · Errors with evidence · Review queue · Manifest · Run info. Frozen headers, filters, % formats, conditional colors (green ≥ 95%, amber 80–95%, red < 80%).
7. JSON for the page: `reports/batch_summary.json`, `reports/batch_detailed.json`.
8. Tests on the kit batch and on synthetic reports (e.g. 50 generated fake study reports) for aggregation math.

## Done when
`pytest -q` passes; the kit batch produces the Excel and both JSON files.

## Report back
Screenshot or text dump of the Summary sheet for the kit batch, test summary.
