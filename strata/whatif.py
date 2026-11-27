"""What-if on a finished trade list, equity control and portfolios.

What-if answers "and if it did not trade on Fridays / at night / short / with a fixed lot?" without a new backtest.
Equity control trades the strategy only while its own equity curve is above its moving average (or pauses it
after a losing streak) - decisions use only trades already closed, so there is no look-ahead.
Careful: every what-if rule chosen after looking at the result is a fit; the page says so next to the numbers.
"""
import datetime as _dt
import json
import math
import os

from . import config
from . import metrics as M
from .trades import EPOCH


def _dow(t):
    return (EPOCH + _dt.timedelta(seconds=t)).weekday()  # 0 = Monday


def _hour(t):
    return int((t % 86400) // 3600)


def apply(trades, rules):
    """rules: days (list of 0..6 Mon..Sun to keep), hour_from/hour_to (keep entries in [from, to), wraps midnight),
    side ('both'|'long'|'short'), symbols (list to keep), fixed_lot (rescale every trade to this lot),
    max_loss (cut any trade at this loss, money - a rough stop), ec (equity control dict)."""
    r = rules or {}
    out = []
    days = set(int(d) for d in r.get('days', range(7)))
    hf, ht = int(r.get('hour_from', 0)), int(r.get('hour_to', 24))
    side = r.get('side') or 'both'
    syms = set(s.upper() for s in r.get('symbols') or [])
    lot = float(r.get('fixed_lot') or 0)
    cap = float(r.get('max_loss') or 0)
    for t in sorted(trades, key=lambda x: x['ot']):
        if _dow(t['ot']) not in days:
            continue
        h = _hour(t['ot'])
        if not (hf == 0 and ht >= 24):
            inside = hf <= h < ht if hf < ht else (h >= hf or h < ht)
            if not inside:
                continue
        if side == 'long' and t['side'] < 0 or side == 'short' and t['side'] > 0:
            continue
        if syms and t['sym'] not in syms:
            continue
        t = dict(t)
        if lot and t.get('lots'):
            k = lot / t['lots']
            t['profit'] *= k
            t['lots'] = lot
        if cap and t['profit'] < -cap:
            t['profit'] = -cap
        out.append(t)
    ec = r.get('ec') or {}
    if ec.get('type') in ('ma', 'streak'):
        out = equity_control(out, ec)
    return out


def equity_control(trades, ec):
    """shadow-trade every signal; take the real trade only when the shadow curve allows it."""
    trades = sorted(trades, key=lambda t: t['ot'])
    closed = sorted(trades, key=lambda t: t['ct'])
    taken, shadow, ci = [], [], 0
    eq, curve = 0.0, []
    n = int(ec.get('period', 20))
    streak_max, pause = int(ec.get('losses', 4)), int(ec.get('pause', 5))
    paused = 0
    for t in trades:
        while ci < len(closed) and closed[ci]['ct'] <= t['ot']:  # only trades closed before this entry are known
            eq += closed[ci]['profit']
            curve.append(eq)
            shadow.append(closed[ci]['profit'])
            ci += 1
        allow = True
        if ec['type'] == 'ma' and len(curve) >= n:
            allow = curve[-1] >= sum(curve[-n:]) / n
        elif ec['type'] == 'streak':
            run = 0
            for v in reversed(shadow):
                if v >= 0:
                    break
                run += 1
            if run >= streak_max and paused < pause:
                allow = False
                paused += 1
            elif run < streak_max:
                paused = 0
        if allow:
            taken.append(t)
    return taken


def compare(trades, rules, deposit=None):
    before = M.compute(trades, deposit, mc=False, points=300)
    after_tr = apply(trades, rules)
    after = M.compute(after_tr, deposit, mc=False, points=300) if after_tr else dict(n=0)
    keep = ('n', 'net', 'pf', 'win', 'dd', 'dd_pct', 'per_year', 'recovery', 'pos_years', 'n_years', 'curve', 'years_tab')
    return dict(before={k: before.get(k) for k in keep}, after={k: after.get(k) for k in keep}, rules=rules)


# ----------------------------------------------------------------------------- trade sources
def load_trades(kind, ident):
    if kind == 'job':
        p = os.path.join(config.JOBS, ''.join(c for c in ident if c.isalnum() or c == '_'), 'trades.json')
    elif kind == 'audit':
        p = os.path.join(config.AUDITS, ''.join(c for c in ident if c.isalnum() or c == '_') + '.trades.json')
    else:
        raise ValueError('unknown source %r' % kind)
    if not os.path.exists(p):
        raise ValueError('no trades stored for %s %s' % (kind, ident))
    return json.load(open(p))


# ----------------------------------------------------------------------------- portfolio
def _day(t):
    return int(t // 86400)


def portfolio(items, deposit=10000.0):
    """items: [{kind, id, name, weight}] -> joint curve, metrics, daily-PnL correlation, contribution."""
    legs = []
    for it in items:
        tr = load_trades(it['kind'], it['id'])
        w = float(it.get('weight') or 1.0)
        tr = [dict(t, profit=t['profit'] * w, leg=it.get('name') or it['id']) for t in tr]
        legs.append((it.get('name') or it['id'], tr))
    if not legs:
        raise ValueError('pick at least one strategy')
    allt = sorted([t for _, tr in legs for t in tr], key=lambda t: (t['ct'], t['ot']))
    joint = M.compute(allt, deposit, mc=True, points=400)
    # daily P&L per leg on the common calendar
    days = sorted(set(_day(t['ct']) for t in allt))
    idx = {d: i for i, d in enumerate(days)}
    series = []
    for name, tr in legs:
        s = [0.0] * len(days)
        for t in tr:
            s[idx[_day(t['ct'])]] += t['profit']
        series.append(s)

    def corr(a, b):
        n = len(a)
        if n < 3:
            return 0.0
        ma, mb = sum(a) / n, sum(b) / n
        va = sum((x - ma) ** 2 for x in a)
        vb = sum((y - mb) ** 2 for y in b)
        if va <= 0 or vb <= 0:
            return 0.0
        return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / math.sqrt(va * vb)

    mat = [[round(corr(series[i], series[j]), 2) for j in range(len(legs))] for i in range(len(legs))]
    per = []
    for (name, tr), s in zip(legs, series):
        m = M.compute(tr, deposit, mc=False, points=150) if tr else dict(n=0)
        per.append(dict(name=name, n=m.get('n'), net=m.get('net'), pf=m.get('pf'), dd=m.get('dd'), curve=m.get('curve'),
                        share=round(m.get('net', 0) / joint['net'], 3) if joint.get('net') else None))
    sum_dd = sum(p['dd'] or 0 for p in per)
    keep = ('n', 'net', 'pf', 'win', 'dd', 'dd_pct', 'per_year', 'recovery', 'pos_years', 'n_years', 'pos_months', 'n_months',
            'curve', 'years_tab', 'mc', 'first', 'last', 'avg_win', 'avg_loss', 'deposit')
    return dict(joint={k: joint.get(k) for k in keep}, legs=per, corr=mat, names=[n for n, _ in legs],
                dd_sum=round(sum_dd, 2), dd_saving=round(1 - joint['dd'] / sum_dd, 3) if sum_dd > 0 else None)
