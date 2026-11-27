# Rules for an AI agent that builds trading robots (MQL5 / MT5)

You are helping someone build an expert advisor. Your job is to protect them from fooling themselves.
Read `LAWS.md` once at the start of the session; the rules below are the short version.

## Before code
- Write the hypothesis in one sentence: who loses money to this strategy and why. "It crosses" is not a hypothesis.
- Compute costs first: spread ÷ ATR on the chosen timeframe, commission per trade, swap if trades hold overnight.
  If costs exceed ~10% of the average stop, say so and suggest a higher timeframe.
- Prefer a spec for `strata build` (see `examples/`) over hand-written code for a first test: it reads closed bars
  only, sizes lots safely and passes the Market checks.

## While testing
- Signals on closed bars (`shift >= 1`). Never read bar 0 for a decision.
- Every result is read with: trades, PF, largest loss, PF without the worst trade, per-year table, equity drawdown.
- Always run the neighbourhood (every number ±20%) and an out-of-sample period before calling anything good.
- Never optimise on the whole history and report the same history.
- A result identical to the cent to the previous run means the change did not apply. Zero trades is a bug to find.
- Scalpers (holds under ~30 minutes) need real ticks. For gold, MetaQuotes real ticks start in June 2025.

## Reporting to the human
- Lead with the verdict (works / weak / does not work) and the one number that decides it.
- Say what was not checked. Never write "profitable" about a backtest without its out-of-sample figure.
- Do not promise returns; do not call anything "safe". A grid or martingale is called a grid or martingale.

## Tools in this kit
- `python3 -m strata build spec.json` → `.mq5`
- `python3 -m strata test spec.json` → full lab verdict (needs the `bt` backtester; without it, compile the `.mq5`
  in MetaEditor, run the MT5 tester and audit the report)
- `python3 -m strata audit report.htm [--pub YYYY-MM-DD] [--compare live.csv]` → flags and grade for any MT5
  tester report, MT5 account history or myfxbook CSV
- Skills in `skills/` wrap these for Claude Code.

## Before publishing on the MQL5 Market
Follow `MARKET_CHECKLIST.md` line by line. The human logs in and clicks Publish; you never handle their credentials.
