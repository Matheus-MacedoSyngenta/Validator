# Phase 2 — Engine skeleton

Read docs/DESIGN.md sections 11 and 12.

## Goal
The batch engine that moves every approved study through the stages, in parallel, with checkpoints, resume, pause/cancel, progress and cost — with stages still as stubs.

## Tasks
1. SQLite store (`d2dv/engine/store.py`): batches, studies (code, status, current stage, error), stage runs (start, end, duration, tokens, cost), cost totals. Migrations as plain SQL files.
2. Stage interface: `async run(study_ctx) -> artifact path`; each stage writes `batches/<id>/work/STYxxxx/<stage>.json` and is skipped if that file exists and its input hashes match (idempotent).
3. Stages (stubs for now): `read_pdf`, `rules`, `ai_check`, `evidence`, `study_outputs`; plus batch-level `batch_outputs` after all studies.
4. Scheduler: asyncio; `parallel.studies` studies at once; stages of different studies overlap. A per-batch shared Portkey limiter (from Phase 0) with **adaptive concurrency**: increase by 1 after N successes, halve on 429/timeout, never below 1, cap from config. Log level changes.
5. Failures: a study that raises after retries is `not_processed` with the error type and message (no study text); the batch continues. `d2dv batch retry <id> --study STY0007`.
6. Controls: `d2dv batch run <id>`, `pause`, `resume`, `cancel`, `status` (counts per state, ETA from average stage durations, tokens, cost). Budget cap: stop starting new AI work when the batch cost reaches `budget.max_usd_per_batch`, mark remaining as `paused_budget`.
7. Resume: killing the process and running `batch run` again continues from the last finished stage of each study.
8. Tests: with stub stages that sleep randomly and fail sometimes — parallelism respected, resume after simulated crash, failed study isolated, budget stop.

## Done when
`pytest -q` passes; on 20 fake studies `batch run` + Ctrl+C + `batch run` finishes all without redoing finished stages.

## Report back
Test summary, `batch status` output of the fake run, decisions you made.
