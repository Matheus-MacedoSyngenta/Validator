# Phase 5 — AI field check

Read docs/DESIGN.md section 7, `reference/n8n_code/s2_build_units.js`, `reference/prompts/validator_system.txt`, `validator_user.txt`.

## Goal
Stage `ai_check`: AI verdicts for every field that needs one, through Portkey, in parallel, cached.

## Tasks
1. Field catalogue `config/fields.csv` (columns: number, group, path, critical). Ship a placeholder generated from the kit schemas; the user will replace it with the real 490-field list. Paths use `[]` for arrays (e.g. `biological_observations[].response_value_literal`).
2. Selection: critical fields always (also when empty in D2D); fields with proof `weak` or `none`; all fields for studies in the full-check sample (random 10%, seed stored in the batch). Record why each field was selected.
3. Review units: reuse `s2_build_units.js` through the Node bridge (parity with `tests/golden/<kit>_units.json`), then filter to selected fields; max 40 fields per unit.
4. Prompts: copy validator system/user prompts into `prompts/` with a version header; build messages exactly like the n8n AI node (system + user with record JSON, linked records, cited page texts).
5. Structured output: JSON schema for `field_verdicts[]` {field, status, pdf_quote, pdf_page, pdf_value, explanation}; validate with pydantic; one repair retry on invalid JSON, then mark the unit `unverifiable`.
6. Parallel calls per study via the engine limiter; temperature 0 when supported.
7. Verdict cache by (study sha256, field path, d2d value, prompt version, model) in `batches/_cache/ai/`.
8. Output `ai_check.json`: verdicts, selection reasons, tokens, cost.
9. Tests with mocked Portkey: selection logic, cache hit, invalid JSON repair, unit splitting.

## Done when
`pytest -q` passes; the kit batch runs end to end to `ai_check.json` with a mocked model (or real model if the user enables it).

## Report back
Per kit: fields total / selected (by reason) / units / calls; test summary.
