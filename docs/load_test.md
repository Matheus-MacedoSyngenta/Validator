# Phase 9 load test

Windows pilot workstation, 14 December 2026. The engine completed **100 of 100 fictitious SISPA studies in 27 min 39 s**, or **216.98 studies/hour**, including one forced process exit, restart, all study reports, batch narratives and Excel publication.

| Measurement | Observed |
| --- | ---: |
| Completed study reports | 100 |
| Completed stage checkpoints | 501 / 501 |
| Completed checkpoints reused after restart | 46 |
| Successful simulated gateway responses | 210 |
| Injected HTTP 429 / HTTP 500 / timeouts | 4 / 5 / 4 |
| Prompt / completion tokens from mock ledger | 2,100 / 1,050 |
| Simulated cost / unpriced calls | USD 0.210 / 0 |
| Measured wall time from first launch through final export | 1,659.17 s |

## Workload and assertions

Run `.\.venv\Scripts\python.exe .\scripts\load_test.py` from the project directory after installing the test dependencies. The harness creates an isolated temporary workspace. PDF metadata and JSON trailing whitespace distinguish the 100 copies for hash-based ingest. Page content and the ten SISPA field values stay identical. The timer starts after ingest and approval.

The production scheduler and stages ran with the pilot settings, ten study workers, the Node bridge, SQLite checkpoints and local report generation. An in-process mock intercepted every gateway request. Each completed request waited a random 1–20 wall-clock seconds, with seeded probabilities of 2% each for HTTP 429, HTTP 500 and timeout. The PDF text layer was sufficient for this kit. No OCR call was needed. The machine also ran regression tests during part of the benchmark.

The first worker exited abruptly after committing its fifth study-output checkpoint. A fresh process reopened the batch at 0:26. The harness verified that all 46 previously completed stage artifacts retained their timestamps, and that the final batch-output marker was complete. Each successful mock call returned ten prompt tokens, five completion tokens and USD 0.001. An independent mock response count reconciled to the persisted token totals and batch cost, including calls made before the interruption.

## Adaptive concurrency

The series shows elapsed minutes:seconds and the allowed number of simultaneous gateway calls at startup, restart and every limit change. The limiter halves its allowance after 429 or timeout and raises it after consecutive successes. Actual simultaneous use also depends on ready work.
 
```text
0:03 = 8    0:26 = 8    0:43 = 4    0:54 = 5    2:29 = 6
2:46 = 3    3:18 = 4    3:36 = 2    4:11 = 3    4:55 = 4
5:17 = 5    5:33 = 2    6:18 = 3    6:49 = 4    6:59 = 2
9:56 = 3    11:35 = 4    12:04 = 2    13:23 = 3    14:44 = 4
16:12 = 5    17:40 = 6    17:49 = 3    19:33 = 4    21:16 = 5
22:14 = 6    24:02 = 7    25:19 = 8    26:34 = 9    27:11 = 4
```

## Pilot implications

Batch export started around 7 min 15 s. The remaining 20 min 24 s included 100 study narratives and ten group narratives requested sequentially. That stage accounted for roughly 74% of elapsed time. Larger schemas, more OCR pages, longer gateway queues and real model response times can change throughput substantially.

The USD 0.210 was a test ledger value. The configured budget uses prices returned by Portkey. Where the gateway omits pricing, the reported cost excludes those calls. Check the unpriced-call count and provider quotas during the pilot.

The current catalogue uses kit-derived groups and critical-field flags. Record which catalogue and thresholds the pilot uses. Scientific acceptance requires a local comparison against n8n on 20–30 human-reviewed studies. Measure precision, recall and coverage on the same labelled fields before retiring n8n. See the [evaluation procedure](../README.md#compare-with-n8n-and-score-a-gold-set).
