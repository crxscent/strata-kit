# The laws of testing a trading robot

Thirty rules learned by building, testing and auditing several hundred MT5 experts, cloning dozens of public
signals trade by trade and watching most of them fail. Every rule cost real time or money to learn. Numbers in
brackets are measurements, not opinions.

## The edge

1. **An entry alone is worth PF ≈ 1.0.** With a fixed stop S and target R a random walk gives `p = S/(R+S)` and an
   expectation of exactly zero before costs, for *any* entry. All an entry can add is a small `Δp`; all the money is
   `Δp·(R+S)` minus costs. Measure every idea against a coin flip on the same exits.
2. **Moving the stop and target does not create an edge.** It changes the shape of the distribution and pays the
   spread more or less often. If tuning SL/TP "fixed" a strategy, the fix is a fit.
3. **Costs come before code.** Compute spread ÷ ATR of your bar and the commission per trade before writing a line.
   An M5 scalper with a 22-pip stop and a 2-pip spread pays 10% of its stop on every trade; on H1 it pays 2.7%.
4. **Use the spread of the current regime, not the archive median.** One cross had 1.0 pip over 2020-26 and
   1.8-2.1 pips since 2024; any thin edge measured on the median is dead today.
5. **Forum blueprints are not strategies.** About fifteen popular "systems" (trend pyramid, DEMA + Bollinger,
   London breakout, break-and-retest…) all sat at PF ≈ 1.0 on honest data. The tester was right.
6. **A trending instrument needs a buy-and-hold control.** On an index that rises, every "working" long entry was
   beta minus friction. Compare with holding for the same time in the market.

## The test

7. **Never trust a single run.** Move every number ±20%: a real edge survives its neighbourhood, a fit dies. Ship the
   centre of a plateau, never the peak next to a cliff.
8. **Keep data the strategy never saw.** The last third of history, scored on its own, is the only honest estimate.
   Every look at it and change spends it.
9. **Sweep noise is ±20%** on systems whose money comes from a few tail trades (`1/√n_tail`). A smaller
   difference between two settings is not a result.
10. **"Too good" is a bug until proven otherwise.** Check monotone improvement up to the edge of the range, a
    single avoided loss, a lot that shrinks when volatility grows, steps smaller than twice the spread.
11. **Signals on closed bars only.** A pattern that fires before its detection window is complete gave +9.3 instead
    of +2.8 in one audit: six bars of leaked future. Read `shift 1`, not `shift 0`.
12. **Entries at the exact high or low of the bar mean look-ahead.** Honest systems hit the H1 extreme in 3-10% of
    entries; we have seen "AI" EAs at 40%+.
13. **"1 minute OHLC" lies for scalpers.** Inside a bar the tester guesses the price path. Anything that holds
    minutes needs real ticks.
14. **MetaQuotes "real ticks" for gold before June 2025 are generated.** A gold scalper's 2016-2025 "100% real
    ticks" report is a simulation. Judge it on June 2025 onward.
15. **The tester's execution delay matters.** Every request executes at the last tick before *request time + ~40 ms*
    and requests queue; a cancel + two pendings take 120 ms and the last one can be rejected.
16. **Zero trades in 40 seconds is a diagnosis, not a result.** A full disk, a busy port, an unparsed input: the MT5
    tester fails silently. A result identical to the cent with the previous run is an alarm too: your change did not
    reach the binary.
17. **The tester keeps the last value of an input you left empty**, cuts string inputs at ~254 characters and wants
    `0/1` for booleans in a `.set`/ini. Pass the full input set every time.

## The numbers

18. **Do not trust PF alone.** Read it next to the largest loss, PF without the worst trade, PF without the three
    worst and the per-year table. On 800 trades with 91% winners PF is decided by 2-3 losses.
19. **Balance drawdown is blind to open baskets.** One grid showed 7.3% balance DD and 38.6% equity DD. Read equity.
20. **The first year on a small deposit is the buyer's real risk.** One EA: 4.5% DD in the report, 28.5% in the first
    year at $1,000 with the same lot per deposit.
21. **Profit from one quarter or from 5% of the trades is luck** until it repeats. One ladder made 83% of its profit
    in a single quarter.
22. **Per-year table first, PF second.** A family that looked great on 2025-26 lost 7 of 9 earlier years: fitted to
    one regime.
23. **More legs, layers or symbols are usually leverage.** Compare every "mechanism" with simply a bigger lot.

## The market and other people's robots

24. **Judge a Market EA only after its last update.** The history before it is the selection sample. Measured on real
    data: PF 3.67 → 0.61, 3.80 → 1.00, 3.09 → 1.05 after release.
25. **Grids, averaging down and martingale hide the risk** until the account is gone. They look like the best
    curves in any catalogue.
26. **A tester PF of 5 can be a live PF of 1.0.** A night limit EA: tester 5.08, live 1.01 — fills at levels that
    real liquidity does not give.
27. **Edited reports exist.** The balance chain of a genuine MT5 report adds up to the cent; recompute it.
28. **Cracked or decompiled EAs carry surprises:** hard-coded date tables that make the backtest perfect and trade at
    random afterwards, tester-only behaviour, expiry dates.
29. **Measure behaviour, not descriptions.** Two "different" bots that share 89% of their trade sides are one bot
    with twice the lot.
30. **A swap you are paid today may be charged tomorrow.** If more than a third of the profit is swap, the strategy
    is a carry trade that depends on one broker.
