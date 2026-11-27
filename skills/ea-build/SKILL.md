---
name: ea-build
description: Turn a trading idea into an MQL5 expert through a Strata spec (indicators, rules on closed bars, exits, risk). Use when the user describes entry/exit rules and wants an EA.
---
1. Restate the idea as a hypothesis: who pays for this edge and why. Compute spread ÷ ATR for the symbol/timeframe.
2. Write a spec JSON (format: `python3 -m strata build --help`, examples in `examples/`). Rules read closed bars;
   operands are indicator ids (`rsi`, `bb.upper`, `adx.plus`, `don.upper`, `macd.signal`, `stoch.k`), `price.close`,
   or numbers. `"short": "mirror"` builds the sell side by symmetry.
   A rule that no built-in indicator expresses becomes a CUSTOM indicator: the body of
   `double F(int shift, double a, double b, double c)` in MQL5, closed bars only (see README "CUSTOM").
3. `python3 -m strata build spec.json -o <Name>.mq5` and show the user the Signal() function so they can check the rule.
4. Do not hand-edit the generated file before the first test; change the spec instead.
5. Next step is always `ea-test`. Never describe an untested EA as working.
