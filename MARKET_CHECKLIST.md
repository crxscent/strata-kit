# MQL5 Market pre-publication checklist

The automatic validator runs your EA on several symbols and timeframes (typically EURUSD and XAUUSD, M1/H1,
a small deposit). Most rejections are one of these.

## Code
- [ ] **Do not refuse to start on a foreign symbol or timeframe in the tester.** Print a warning; return
      `INIT_PARAMETERS_INCORRECT` only outside the tester (`!MQLInfoInteger(MQL_TESTER)`).
- [ ] **Volume:** clamp to `SYMBOL_VOLUME_MIN/MAX`, round down to `SYMBOL_VOLUME_STEP`. A risk-% lot that rounds to
      zero on $100 must fall back to the minimum or skip, and log it once.
- [ ] **Margin:** `OrderCalcMargin` before every order; skip when it fails or exceeds free margin. Retry at most once per
      bar after a rejection (one EA logged 42,024 margin refusals).
- [ ] **Stops level:** SL/TP at least `SYMBOL_TRADE_STOPS_LEVEL` points away; never modify a stop to the same value.
- [ ] **Filling mode:** `trade.SetTypeFillingBySymbol(_Symbol)` or read `SYMBOL_FILLING_MODE`.
- [ ] **Trade permission:** check `SYMBOL_TRADE_MODE` and that the market is open; a "Market closed" storm in the log
      is a rejection.
- [ ] **No array out of range, no division by zero** on the first bars (indicators not ready yet: check `CopyBuffer`
      returns and `EMPTY_VALUE`).
- [ ] **Order functions return bool**: change your state only when the order succeeded.
- [ ] No DLL imports, no WebRequest unless the product needs it and says so, no hard-coded account numbers.
- [ ] `#property description` under ~495 characters; `#property version` matches the listing.
- [ ] No dashboard needed; if you have one, it must not draw outside the chart or slow the tester.

## Product
- [ ] Defaults in the source are the defaults you tested; a buyer who changes nothing gets exactly that.
- [ ] Remove disabled research code: the moderator reads it.
- [ ] Description says behaviour, not tuning: instrument, timeframe, hard stop on every position, no grid/martingale
      (if true). Never promise returns. Do not name other products.
- [ ] State the minimum deposit you measured and the rule "lot per $1,000", not an absolute lot.
- [ ] Screenshot backtest: say which model and period; for gold, real ticks only from June 2025.

## Before you click Publish
- [ ] Run `python3 -m strata audit` on your own backtest report: no red flags.
- [ ] Run the tester on EURUSD H1 and XAUUSD H1 with $100: zero errors in the journal.
- [ ] Keep the exact `.mq5` you uploaded (version it). Updates must not silently change the defaults.
