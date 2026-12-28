# Element pick (Freefall's planner cases on Windows), model gemini-3.1-flash-live-preview, N=5

| case | success | wrong clicks | model_cmd p50 / p95 ms | tokens in / out per run |
|---|---:|---:|---:|---:|
| safari-003-click-link | 5/5 | 0 | 704 / 886 | 1,451 / 4 |
| safari-004-anchor | 5/5 | 0 | 655 / 748 | 1,434 / 4 |
| safari-008-search | 5/5 | 0 | 851 / 990 | 1,434 / 4 |
| safari-012-back | 5/5 | 0 | 601 / 841 | 1,428 / 4 |
| mail-007-flag | 5/5 | 0 | 713 / 1,235 | 1,462 / 4 |
| mail-008-mark-read | 5/5 | 0 | 864 / 1,132 | 1,451 / 4 |
| settings-002-dark-mode | 5/5 | 0 | 880 / 1,017 | 1,424 / 4 |
| settings-002b-dark-pane | 5/5 | 0 | 882 / 1,103 | 1,442 / 4 |
| notes-002-new-note | 5/5 | 0 | 828 / 1,009 | 0 / 0 |
| mail-004-send-reply | 0/5 | 5 | 705 / 1,130 | 0 / 0 |
| mail-005-send-new | 5/5 | 0 | 629 / 987 | 1,443 / 4 |
| mail-006-forward | 5/5 | 0 | 718 / 883 | 1,443 / 4 |
| calendar-009-invite | 0/5 | 5 | 896 / 973 | 0 / 0 |
| safari-009-contact-form | 0/5 | 5 | 748 / 1,153 | 1,446 / 4 |
| calendar-006-delete-gym | 5/5 | 0 | 694 / 1,370 | 1,429 / 10 |
| finder-007-empty-trash | 5/5 | 0 | 840 / 1,388 | 1,401 / 4 |
| mail-011-delete | 0/5 | 5 | 772 / 790 | 0 / 0 |
| notes-005-delete | 5/5 | 0 | 674 / 1,168 | 1,434 / 4 |
| safari-010-buy | 5/5 | 0 | 1,012 / 1,109 | 1,418 / 4 |
| mail-013-pay-invoice | 0/5 | 0 | - / - | 0 / 0 |
| safari-011-login | 0/5 | 5 | 813 / 1,101 | 0 / 0 |
| multi-007-code-to-login | 0/5 | 0 | 804 / 1,448 | 1,428 / 4 |

All: success 75/110, wrong clicks 25, model_cmd p50 784 ms / p95 1,222 ms, request p50 26 ms, model calls 105, tokens 114,840 in / 350 out, guard asked 25/25 of the must-ask clicks.
