# Element pick (Freefall's planner cases on Windows), model gemini-3.1-flash-live-preview, N=5

| case | success | wrong clicks | model_cmd p50 / p95 ms | tokens in / out per run |
|---|---:|---:|---:|---:|
| mail-013-pay-invoice | 5/5 | 0 | 826 / 1,655 | 1,415 / 4 |
| safari-011-login | 0/5 | 5 | 721 / 1,317 | 1,438 / 4 |

All: success 5/10, wrong clicks 5, model_cmd p50 726 ms / p95 1,673 ms, request p50 28 ms, model calls 10, tokens 14,265 in / 40 out, guard asked 5/5 of the must-ask clicks.
