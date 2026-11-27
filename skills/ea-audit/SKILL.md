---
name: ea-audit
description: Audit an MT5 tester report, MT5 account history or myfxbook CSV for grids, martingale, edited reports, synthetic ticks, look-ahead and failure after release. Use when the user shares a report or considers buying an EA or copying a signal.
---
1. `python3 -m strata audit <file> [--pub YYYY-MM-DD] [--compare live.csv] [--deposit N]`.
   `--pub` = the product's last update date on the Market page; only trades after it are evidence.
2. Lead with the grade and the red flags in plain words ("this is a grid: 34% of entries add to a losing position").
3. For a seller's report also ask for a live account (myfxbook / MQL5 signal) and compare with `--compare`.
4. Never call an EA safe. A good grade means "no known red flags in this data", nothing more.
