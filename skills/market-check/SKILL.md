---
name: market-check
description: Pre-publication check of an EA for the MQL5 Market validator and listing rules. Use before uploading an EA to the Market.
---
Walk through `MARKET_CHECKLIST.md` against the source: grep for INIT_PARAMETERS_INCORRECT, OrderCalcMargin,
SYMBOL_VOLUME_STEP, SYMBOL_TRADE_STOPS_LEVEL, SetTypeFillingBySymbol, CopyBuffer return checks, DLL imports and
the description length. Report each item as pass / fix with the line number. Audit the showcase backtest with
`ea-audit`. The user publishes; never ask for or type their MQL5 password.
