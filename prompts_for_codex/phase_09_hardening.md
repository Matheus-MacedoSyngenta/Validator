# Phase 9 — Load test, comparison with n8n, gold set, docs

Read docs/DESIGN.md section 14.

## Goal
Prove speed, resilience and accuracy before the n8n validator is retired.

## Tasks
1. Load test: generate 100 copies of the kits (different codes, same content), mocked Portkey with random latency (1–20 s) and random 429/500/timeouts; assert all finish, adaptive concurrency moves, resume works after a kill, cost totals add up. Report throughput (studies/hour) and the concurrency curve.
2. n8n comparison tool: `d2dv compare-n8n <n8n_report.json> <new_report.json>` → per field: same / different result, with both reasons. The user runs it on real studies; output stays local.
3. Gold-set tool: `d2dv gold import <file.xlsx>` (columns: study code, field path, human truth: correct/incorrect/not in pdf) and `d2dv gold score <batch_id>` → recall (errors caught), precision (reported errors that are real), per group; plus validator false-error rate from review marks.
4. README for users (run a batch, read the outputs, review marks) and for maintainers (architecture, stages, prompts and their versions, how to add a rule, how to change models).
5. Packaging for hosting later: Dockerfile and a short HOSTING.md (needs: server, Postgres option, SharePoint Graph app registration, SSO, service Portkey key). Do not deploy anything.

## Done when
`pytest -q` passes; load test report written to `docs/load_test.md`.

## Report back
Load test numbers, test summary, anything that looks risky for the January pilot.
