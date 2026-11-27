"""Statistics of a closed-trade list. Pure Python (no numpy) so the kit runs anywhere."""
import bisect
import datetime as _dt
import math
import random

from .trades import EPOCH


def _year(t):
    return (EPOCH + _dt.timedelta(seconds=t)).year


def _month(t):
    d = EPOCH + _dt.timedelta(seconds=t)
    return '%04d-%02d' % (d.year, d.month)


def _quarter(t):
    d = EPOCH + _dt.timedelta(seconds=t)
    return '%04dQ%d' % (d.year, (d.month - 1) // 3 + 1)


def pf(vals):
    gp = sum(v for v in vals if v > 0)
    gl = -sum(v for v in vals if v < 0)
    if gl <= 0:
        return 99.0 if gp > 0 else 0.0
    return gp / gl


def max_dd(vals, start=0.0):
    """max closed-balance drawdown in money and as % of the peak balance (start = deposit)."""
    eq, peak, dd, ddp = start, start, 0.0, 0.0
    for v in vals:
        eq += v
        if eq > peak:
            peak = eq
        if peak - eq > dd:
            dd = peak - eq
            ddp = dd / peak * 100 if peak > 0 else 0.0
    return dd, ddp


def table(trades, key):
    out = {}
    for t in trades:
        k = key(t['ct'])
        r = out.setdefault(k, [0, 0.0, 0.0, 0.0])
        r[0] += 1
        r[1] += t['profit']
        if t['profit'] > 0:
            r[2] += t['profit']
        else:
            r[3] -= t['profit']
    return {k: dict(n=v[0], net=round(v[1], 2), pf=round(v[2] / v[3], 2) if v[3] > 0 else (99.0 if v[2] > 0 else 0.0))
            for k, v in sorted(out.items())}


def concurrency(trades):
    """For every trade: same-symbol same-side positions already open at its entry, and whether the entry
    averages down (worse price than all of them). Returns (max_open_any, stack_share, avg_down_share)."""
    events = []
    for i, t in enumerate(trades):
        zero = t['ct'] <= t['ot']  # a zero-length trade (e.g. a partial close on the fill tick) opens before it closes
        events.append((t['ot'], -1 if zero else 1, i))
        events.append((t['ct'], 2 if zero else 0, i))
    events.sort(key=lambda e: (e[0], e[1]))  # closes before opens at the same second
    groups = {}  # (sym, side) -> {i: open price}
    n_open, max_any, stacked, avgdown, nall = 0, 0, 0, 0, 0
    for _, kind, i in events:
        t = trades[i]
        g = groups.setdefault((t['sym'], t['side']), {})
        if kind in (0, 2):
            if i in g:
                del g[i]
                n_open -= 1
            continue
        nall += 1
        pos = t.get('pos')
        # parts of one position (partial closes) are not stacking on each other
        others = {j: v for j, v in g.items() if pos is None or trades[j].get('pos') != pos}
        if others:
            stacked += 1
            ops = list(others.values())
            if t['op'] is not None and None not in ops:
                if (t['side'] > 0 and t['op'] < min(ops)) or (t['side'] < 0 and t['op'] > max(ops)):
                    avgdown += 1
        g[i] = t['op']
        n_open += 1
        max_any = max(max_any, n_open)
    n = max(nall, 1)
    return max_any, stacked / n, avgdown / n


def martingale(trades):
    """share of entries that follow a closed loss with a lot >= 1.4x the losing lot, and max/min lot ratio."""
    by_open = sorted(trades, key=lambda t: t['ot'])
    closed = sorted(trades, key=lambda t: t['ct'])
    j, last = 0, None
    after_loss, up = 0, 0
    for t in by_open:
        while j < len(closed) and closed[j]['ct'] <= t['ot']:
            last = closed[j]
            j += 1
        if last is not None and last['profit'] < 0 and last['lots'] > 0:
            after_loss += 1
            if t['lots'] >= 1.4 * last['lots']:
                up += 1
    lots = [t['lots'] for t in trades if t['lots'] > 0]
    ratio = (max(lots) / min(lots)) if lots else 1.0
    return (up / after_loss if after_loss else 0.0), after_loss, ratio


def equity_low(trades, start):
    """estimate of the worst floating drawdown when MAE is known: closed balance minus the MAE of every
    position open at that moment (upper bound - adverse peaks of concurrent trades are summed)."""
    if not any(t.get('mae') is not None for t in trades):
        return None
    ev = []
    for i, t in enumerate(trades):
        zero = t['ct'] <= t['ot']
        ev.append((t['ot'], -1 if zero else 1, i))
        ev.append((t['ct'], 2 if zero else 0, i))
    ev.sort(key=lambda e: (e[0], e[1]))
    bal, peak, worst, active, fl = start, start, 0.0, set(), 0.0
    for _, kind, i in ev:
        m = min(0.0, trades[i].get('mae') or 0.0)
        if kind in (0, 2):
            if i in active:
                active.discard(i)
                fl -= m
            bal += trades[i]['profit']
            peak = max(peak, bal)
        else:
            active.add(i)
            fl += m
            worst = max(worst, peak - (bal + fl))
    return worst


def monte_carlo(vals, start=0.0, runs=500, seed=7):
    """bootstrap the trade sequence; returns drawdown percentiles (money) and share of losing runs."""
    if len(vals) < 10:
        return None
    rnd = random.Random(seed)
    dds, nets = [], []
    n = len(vals)
    for _ in range(runs):
        s = [vals[rnd.randrange(n)] for _ in range(n)]
        dds.append(max_dd(s, start)[0])
        nets.append(sum(s))
    dds.sort()
    nets.sort()
    q = lambda a, p: a[min(len(a) - 1, int(p * len(a)))]
    return dict(dd50=round(q(dds, 0.5), 2), dd95=round(q(dds, 0.95), 2), dd99=round(q(dds, 0.99), 2),
                net5=round(q(nets, 0.05), 2), lose_share=round(sum(1 for x in nets if x <= 0) / runs, 3))


def curve(trades, start=0.0, points=400):
    eq = start
    pts = [(trades[0]['ot'], start)] if trades else []
    for t in trades:
        eq += t['profit']
        pts.append((t['ct'], round(eq, 2)))
    if len(pts) > points:
        step = len(pts) / float(points)
        pts = [pts[int(i * step)] for i in range(points)] + [pts[-1]]
    return pts



# ----------------------------------------------------------------------------- risk-adjusted quality (scale-free, pure Python)
def _mean(x):
    return sum(x) / len(x) if x else 0.0


def _std(x):
    if len(x) < 2:
        return 0.0
    m = _mean(x)
    return math.sqrt(sum((v - m) ** 2 for v in x) / (len(x) - 1))


def _q(x, p):
    if not x:
        return 0.0
    s = sorted(x)
    return s[min(len(s) - 1, max(0, int(round(p * (len(s) - 1)))))]


def _norm_sf(z):
    return 0.5 * math.erfc(z / math.sqrt(2))


def risk(trades, deposit=None):
    """Sharpe, Sortino, Calmar and friends on the daily P&L series (weekdays from the first to the last trade, zeros
    included), plus per-trade SQN, t-test, skew/kurtosis, streak Z-score. Money cancels out of every ratio, so a
    report without a deposit gets the same numbers as one with it."""
    if len(trades) < 5:
        return None
    day = {}
    for t in trades:
        d = int(t['ct'] // 86400)
        day[d] = day.get(d, 0.0) + t['profit']
    d0, d1 = int(trades[0]['ot'] // 86400), int(trades[-1]['ct'] // 86400)
    days = [d for d in range(d0, d1 + 1) if (d + 3) % 7 < 5]          # 1970-01-01 was a Thursday: weekdays only
    if len(days) < 10:
        return None
    pnl = [day.get(d, 0.0) for d in days]
    for d, v in day.items():                                            # weekend closes count on the nearest weekday
        if (d + 3) % 7 >= 5 and pnl:
            pnl[min(len(pnl) - 1, bisect.bisect_left(days, d))] += v
    m, sd = _mean(pnl), _std(pnl)
    down = [min(0.0, v) for v in pnl]
    dsd = math.sqrt(sum(v * v for v in down) / len(down))
    ann = 252.0
    sharpe = m / sd * math.sqrt(ann) if sd > 0 else None
    sortino = m / dsd * math.sqrt(ann) if dsd > 0 else None
    # drawdown in money, its length and the time spent under water
    eq, peak, mdd, under, longest, cur, ulcer = 0.0, 0.0, 0.0, 0, 0, 0, 0.0
    for v in pnl:
        eq += v
        if eq >= peak:
            peak, cur = eq, 0
        else:
            cur += 1
            under += 1
            longest = max(longest, cur)
        dd = peak - eq
        mdd = max(mdd, dd)
        ulcer += dd * dd
    ulcer = math.sqrt(ulcer / len(pnl))
    years = len(pnl) / ann
    annual = sum(pnl) / years if years > 0 else 0.0
    calmar = annual / mdd if mdd > 0 else None
    upi = annual / ulcer if ulcer > 0 else None
    gains, pains = sum(v for v in pnl if v > 0), -sum(v for v in pnl if v < 0)
    omega = gains / pains if pains > 0 else None
    gtp = sum(pnl) / pains if pains > 0 else None
    p95, p5 = _q(pnl, 0.95), _q(pnl, 0.05)
    tail = p95 / -p5 if p5 < 0 else None
    worst5 = sorted(pnl)[:max(1, int(len(pnl) * 0.05))]
    # K-ratio: straightness of the cumulative curve (slope over its standard error, per sqrt of points)
    cum, s = [], 0.0
    for v in pnl:
        s += v
        cum.append(s)
    n = len(cum)
    xm, ym = (n - 1) / 2.0, _mean(cum)
    sxx = sum((i - xm) ** 2 for i in range(n))
    b = sum((i - xm) * (c - ym) for i, c in enumerate(cum)) / sxx if sxx else 0.0
    res = [c - (ym + b * (i - xm)) for i, c in enumerate(cum)]
    se = math.sqrt(sum(r * r for r in res) / (n - 2) / sxx) if n > 2 and sxx else 0.0
    kratio = b / se / math.sqrt(n) if se > 0 else None
    # per trade
    vals = [t['profit'] for t in trades]
    tm, tsd = _mean(vals), _std(vals)
    sqn = math.sqrt(min(len(vals), 100)) * tm / tsd if tsd > 0 else None
    tstat = tm / tsd * math.sqrt(len(vals)) if tsd > 0 else None
    pval = _norm_sf(tstat) if tstat is not None else None            # one-sided: chance the edge is zero or less
    skew = sum(((v - tm) / tsd) ** 3 for v in vals) / len(vals) if tsd > 0 else None
    kurt = sum(((v - tm) / tsd) ** 4 for v in vals) / len(vals) - 3 if tsd > 0 else None
    # streaks: Z-score of runs (negative = wins and losses cluster, positive = they alternate)
    w = [v > 0 for v in vals]
    nw, nl = sum(w), len(w) - sum(w)
    runs = 1 + sum(1 for i in range(1, len(w)) if w[i] != w[i - 1])
    nn = len(w)
    zs = None
    if nw and nl and nn > 2:
        mu = 2.0 * nw * nl / nn + 1
        var = (mu - 1) * (mu - 2) / (nn - 1)
        zs = (runs - mu) / math.sqrt(var) if var > 0 else None
    r2 = lambda x, k=2: round(x, k) if x is not None else None
    out = dict(sharpe=r2(sharpe), sortino=r2(sortino), calmar=r2(calmar), upi=r2(upi), omega=r2(omega), gain_pain=r2(gtp),
               tail=r2(tail), k_ratio=r2(kratio), sqn=r2(sqn), t_stat=r2(tstat), p_value=r2(pval, 4), skew=r2(skew), kurt=r2(kurt),
               z_streak=r2(zs), dd_days=longest, under_pct=round(100.0 * under / len(pnl), 1),
               var95=round(-p5, 2), cvar95=round(-_mean(worst5), 2), day_mean=round(m, 2), days=len(pnl))
    if deposit:
        end = deposit + sum(pnl)
        out['cagr'] = round(100 * ((end / deposit) ** (1 / years) - 1), 2) if years > 0 and end > 0 else None
        out['var95_pct'] = round(100 * -p5 / deposit, 2)
    return out


def compute(trades, deposit=None, mc=True, points=400):
    trades = sorted([t for t in trades if t.get('ct') and t.get('ot')], key=lambda t: (t['ct'], t['ot']))
    n = len(trades)
    if n == 0:
        return dict(n=0)
    vals = [t['profit'] for t in trades]
    wins = [v for v in vals if v > 0]
    losses = [v for v in vals if v <= 0]
    net = sum(vals)
    span = max(trades[-1]['ct'] - trades[0]['ot'], 86400.0)
    years = span / (365.25 * 86400)
    start = deposit or 0.0
    dd, ddp = max_dd(vals, start)
    avg_w = sum(wins) / len(wins) if wins else 0.0
    avg_l = -sum(losses) / len(losses) if losses else 0.0
    hold = lambda xs: sorted(xs)[len(xs) // 2] if xs else 0.0
    hall = hold([(t['ct'] - t['ot']) / 60.0 for t in trades])
    hw = hold([(t['ct'] - t['ot']) / 3600.0 for t in trades if t['profit'] > 0])
    hl = hold([(t['ct'] - t['ot']) / 3600.0 for t in trades if t['profit'] <= 0])
    ys = table(trades, _year)
    ms = table(trades, _month)
    qs = table(trades, _quarter)
    full_years = {y: v for y, v in ys.items()}
    srt = sorted(vals, reverse=True)
    k = max(1, int(round(n * 0.05)))
    top_share = sum(srt[:k]) / net if net > 0 else None
    best_q = max(qs.values(), key=lambda v: v['net'])['net'] if qs else 0.0
    best_q_share = best_q / net if net > 0 else None
    mx_open, stack, avgdown = concurrency(trades)
    mart, after_loss, lot_ratio = martingale(trades)
    sl_known = [t for t in trades if t.get('sl') is not None]
    no_sl = (sum(1 for t in sl_known if not t['sl']) / len(sl_known)) if sl_known else None
    swap = sum(t.get('swap') or 0.0 for t in trades)
    cons, mcons = 0, 0
    for v in vals:
        cons = cons + 1 if v <= 0 else 0
        mcons = max(mcons, cons)
    eql = equity_low(trades, start)
    # last 12 months vs before
    cut = trades[-1]['ct'] - 365.25 * 86400
    rec = [t['profit'] for t in trades if t['ct'] >= cut]
    old = [t['profit'] for t in trades if t['ct'] < cut]
    syms = {}
    for t in trades:
        syms[t['sym']] = syms.get(t['sym'], 0) + 1
    return dict(
        n=n, net=round(net, 2), pf=round(pf(vals), 3), win=round(len(wins) / n, 4),
        avg_win=round(avg_w, 2), avg_loss=round(avg_l, 2), payoff=round(avg_w / avg_l, 3) if avg_l > 0 else None,
        expectancy=round(net / n, 3), best=round(max(vals), 2), worst=round(min(vals), 2),
        dd=round(dd, 2), dd_pct=round(ddp, 2) if deposit else None, recovery=round(net / dd, 2) if dd > 0 else None,
        eq_dd=round(eql, 2) if eql is not None else None,
        first=trades[0]['ot'], last=trades[-1]['ct'], years=round(years, 2), per_year=round(n / years, 1),
        hold_win_h=round(hw, 2), hold_loss_h=round(hl, 2), hold_min=round(hall, 2),
        years_tab=full_years, months_tab=ms,
        pos_years=sum(1 for v in ys.values() if v['net'] > 0), n_years=len(ys),
        pos_months=sum(1 for v in ms.values() if v['net'] > 0), n_months=len(ms),
        top5_share=round(top_share, 3) if top_share is not None else None,
        best_q_share=round(best_q_share, 3) if best_q_share is not None else None,
        max_open=mx_open, stack_share=round(stack, 3), avgdown_share=round(avgdown, 3),
        mart_share=round(mart, 3), after_loss=after_loss, lot_ratio=round(lot_ratio, 2),
        no_sl_share=round(no_sl, 3) if no_sl is not None else None,
        swap=round(swap, 2), swap_share=round(swap / net, 3) if net > 0 else None,
        max_cons_loss=mcons, pf_recent=round(pf(rec), 3) if len(rec) >= 20 else None, n_recent=len(rec),
        pf_before=round(pf(old), 3) if len(old) >= 20 else None, n_before=len(old),
        symbols=dict(sorted(syms.items(), key=lambda x: -x[1])[:12]),
        lots_min=round(min(t['lots'] for t in trades), 3), lots_max=round(max(t['lots'] for t in trades), 3),
        mc=monte_carlo(vals, start) if mc else None, curve=curve(trades, start, points),
        deposit=deposit, risk=risk(trades, deposit),
    )


def split_at(trades, t0):
    return [t for t in trades if t['ot'] < t0], [t for t in trades if t['ot'] >= t0]
