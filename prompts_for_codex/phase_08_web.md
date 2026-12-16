# Phase 8 — Web page (local) and human review marks

Read docs/DESIGN.md sections 9 (review marks) and 10, and `reference/front/validator_page_v5.html`.

## Goal
`d2dv serve` opens a local page: create/approve/run batches, follow progress, read Summary and Detailed views, open study reports, mark reviews.

## Tasks
1. FastAPI app (`d2dv/web/`), bound to 127.0.0.1 by default. Static front reusing the v5 page style and its report viewer for single studies.
2. Tabs: **New batch** (sources/upload, schema) → **Manifest** (table with confidence; approve, include medium, exclude rows) → **Batches** (list, status, pause/resume/cancel/retry) → **Batch** view with **Summary** and **Detailed** sub-views → study report (v5 viewer).
3. Progress via polling every 5 s (local) — no external CDN; all JS/CSS served locally.
4. Review marks on defect/review fields: Error confirmed / Validator wrong / Not sure; reviewer name + role (reviewer | specialist) entered once and stored; optional note; undo; history. "Validator wrong" on critical fields stays "pending specialist" until a specialist confirms. Marks stored in SQLite, never overwrite results; included in Excel (extra columns) and in metrics (validator false-error rate).
5. Downloads: Excel, study report JSON, organized JSON.
6. Login: none in local mode (document that hosting adds SSO later).
7. Tests: API tests with FastAPI TestClient; a Playwright smoke test that loads the batch view for the kit batch.

## Done when
`pytest -q` passes; `d2dv serve` → the user can run the kit batch from the page end to end.

## Report back
Screenshots of each tab with the kit batch (fictitious data), test summary.
