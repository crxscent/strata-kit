---
name: ea-test
description: Honest test of an EA spec - backtest, out-of-sample, ±20% neighbours, doubled spread, audit - and a PASS/WEAK/FAIL verdict. Use after building an EA or when the user asks whether a strategy works.
---
1. With the `bt` backtester available: `python3 -m strata test spec.json`. Report the verdict line first, then each
   gate with its number. Without `bt`: compile in MetaEditor, run the MT5 tester (model "Every tick based on real
   ticks" where possible), save the report as HTML and use `ea-audit`.
2. Read the per-year table before PF. Flag any year that loses, any quarter that made most of the money.
3. If out-of-sample PF is below 1.1 or fewer than 70% of neighbours keep PF > 1.05, the verdict is "no edge" — say it
   plainly and suggest a different hypothesis, not more parameters.
4. Each change spends the out-of-sample period. Count the iterations and tell the user how many were made.
5. Scalpers and gold need a real-tick confirmation (gold real ticks from June 2025) before any money.
