"""Robustness math on trade lists: walk-forward matrix, system parameter permutation, Monte Carlo variants,
noisy price history. Everything here works on already computed trades, so one bt run per parameter set feeds
every window of the walk-forward matrix (the generated EAs size by fixed lot or by balance %, and a slice of the
full-history trades equals a run on that slice up to indicator warm-up at the slice start)."""
import math
import random

from . import metrics as M


# ----------------------------------------------------------------------------- helpers
def _net(tr):
    return sum(t['profit'] for t in tr)


def fitness(tr, years):
    """what an optimiser maximises on an in-sample window: net per unit of drawdown, punished for few trades."""
    if len(tr) < 10:
        return -1e9
    vals = [t['profit'] for t in sorted(tr, key=lambda t: t['ct'])]
    net = sum(vals)
    dd = M.max_dd(vals)[0]
    return net / max(dd, abs(net) * 0.05, 1e-9) * min(1.0, len(tr) / (30.0 * max(years, 0.25)))


def window(tr, a, b):
    return [t for t in tr if a <= t['ot'] < b]


# ----------------------------------------------------------------------------- walk-forward
def walk_forward(sets, t0, t1, runs, oos_frac):
    """sets: list of trade lists (one per parameter set, index 0 = base). Rolling windows: IS then OOS, step = OOS.
    Returns dict with per-run choices, combined OOS trades and the walk-forward efficiency."""
    total = t1 - t0
    w = total / ((1 - oos_frac) + runs * oos_frac)
    is_len, oos_len = w * (1 - oos_frac), w * oos_frac
    yr = 365.25 * 86400
    out_tr, rows, wfe_parts = [], [], []
    for i in range(runs):
        a = t0 + i * oos_len
        b = a + is_len
        c = b + oos_len
        best, best_f = 0, -1e18
        for k, tr in enumerate(sets):
            f = fitness(window(tr, a, b), is_len / yr)
            if f > best_f:
                best, best_f = k, f
        is_tr = window(sets[best], a, b)
        oos_tr = window(sets[best], b, c)
        out_tr += oos_tr
        is_ann = _net(is_tr) / (is_len / yr)
        oos_ann = _net(oos_tr) / (oos_len / yr)
        if is_ann > 0:
            wfe_parts.append(oos_ann / is_ann)
        rows.append(dict(run=i + 1, set=best, is_net=round(_net(is_tr), 2), oos_net=round(_net(oos_tr), 2),
                         oos_n=len(oos_tr), oos_pf=round(M.pf([t['profit'] for t in oos_tr]), 2)))
    oos_vals = [t['profit'] for t in sorted(out_tr, key=lambda t: t['ct'])]
    wfe = sum(wfe_parts) / len(wfe_parts) if wfe_parts else 0.0
    prof_runs = sum(1 for r in rows if r['oos_net'] > 0)
    ok = _net(out_tr) > 0 and wfe >= 0.5 and prof_runs >= math.ceil(0.6 * runs) and len(out_tr) >= 20
    return dict(runs=runs, oos=oos_frac, net=round(sum(oos_vals), 2), pf=round(M.pf(oos_vals), 3), n=len(oos_vals),
                wfe=round(wfe, 2), prof_runs=prof_runs, ok=ok, rows=rows, trades=out_tr)


def wf_matrix(sets, t0, t1, runs_list=(3, 5, 7, 10), oos_list=(0.15, 0.2, 0.25, 0.3)):
    cells = []
    for r in runs_list:
        for o in oos_list:
            res = walk_forward(sets, t0, t1, r, o)
            res.pop('trades')
            cells.append(res)
    passed = sum(1 for c in cells if c['ok'])
    # the reference cell: 5 runs, 20% out of sample - its stitched OOS curve is drawn on the page
    ref = walk_forward(sets, t0, t1, 5, 0.2)
    ref_curve = M.curve(sorted(ref.pop('trades'), key=lambda t: t['ct']), 0.0, 200)
    return dict(runs=list(runs_list), oos=list(oos_list), cells=cells, passed=passed, total=len(cells),
                share=round(passed / float(len(cells)), 2), ref=ref, ref_curve=ref_curve)


def spp(sets):
    """System Parameter Permutation: the median result over the whole parameter space, not the best point."""
    pfs = sorted(M.pf([t['profit'] for t in tr]) for tr in sets if len(tr) >= 10)
    nets = sorted(_net(tr) for tr in sets)
    if not pfs:
        return None
    med = lambda a: a[len(a) // 2] if len(a) % 2 else (a[len(a) // 2 - 1] + a[len(a) // 2]) / 2.0
    return dict(median_pf=round(med(pfs), 3), median_net=round(med(nets), 2), share_profitable=round(sum(1 for x in nets if x > 0) / float(len(nets)), 2),
                worst_pf=round(pfs[0], 3), best_pf=round(pfs[-1], 3), n=len(sets))


# ----------------------------------------------------------------------------- Monte Carlo
def mc_skip(trades, skip=0.1, runs=400, seed=3):
    """each trade is missed with probability `skip` (requotes, disconnects, a full margin) - does the edge survive?"""
    if len(trades) < 20:
        return None
    rnd = random.Random(seed)
    vals = [t['profit'] for t in sorted(trades, key=lambda t: t['ct'])]
    nets, dds = [], []
    for _ in range(runs):
        s = [v for v in vals if rnd.random() >= skip]
        nets.append(sum(s))
        dds.append(M.max_dd(s)[0])
    nets.sort(); dds.sort()
    q = lambda a, p: a[min(len(a) - 1, int(p * len(a)))]
    return dict(skip=skip, net5=round(q(nets, 0.05), 2), net50=round(q(nets, 0.5), 2), dd95=round(q(dds, 0.95), 2),
                lose_share=round(sum(1 for x in nets if x <= 0) / float(runs), 3))


def mc_worse(trades, slip_frac=0.1, runs=400, seed=5):
    """every trade loses a random 0..2x slip_frac of the average absolute trade (slippage, worse fills)."""
    if len(trades) < 20:
        return None
    rnd = random.Random(seed)
    vals = [t['profit'] for t in trades]
    unit = sum(abs(v) for v in vals) / len(vals) * slip_frac
    nets = sorted(sum(v - rnd.uniform(0, 2) * unit for v in vals) for _ in range(runs))
    return dict(slip=slip_frac, net5=round(nets[int(0.05 * runs)], 2), net50=round(nets[runs // 2], 2),
                lose_share=round(sum(1 for x in nets if x <= 0) / float(runs), 3))


# ----------------------------------------------------------------------------- noisy history
def noisy_bars(src, dst, t_from, t_to, seed, amp=0.15, warm_days=120):
    """copy the M1 bars between t_from - warm_days and t_to, shifting every bar by gaussian noise of `amp` x the
    median M1 range and keeping OHLC consistent. A strategy that only works on the exact historical path dies here."""
    import numpy as np
    dtype = np.dtype([('time', '<i8'), ('open', '<f8'), ('high', '<f8'), ('low', '<f8'), ('close', '<f8'),
                      ('tick_volume', '<i8'), ('real_volume', '<i8'), ('spread', '<i4'), ('pad', '<i4')])
    with open(src, 'rb') as f:
        f.read(8)
        n = int(np.frombuffer(f.read(8), dtype='<u8')[0])
    a = np.memmap(src, dtype=dtype, mode='r', offset=16, shape=(n,))
    lo = np.searchsorted(a['time'], int(t_from - warm_days * 86400))
    hi = np.searchsorted(a['time'], int(t_to + 2 * 86400))
    b = np.array(a[lo:hi])
    rng = np.random.RandomState(seed)
    rngs = (b['high'] - b['low'])
    unit = float(np.median(rngs[rngs > 0])) if (rngs > 0).any() else 0.0
    # noise is a slowly varying offset (random walk smoothed) plus per-bar jitter: shapes change, levels stay honest
    jitter = rng.normal(0, amp * unit, len(b))
    drift = np.cumsum(rng.normal(0, amp * unit * 0.05, len(b)))
    drift -= np.convolve(drift, np.ones(600) / 600.0, mode='same')
    off = jitter + drift
    for k in ('open', 'close'):
        b[k] = b[k] + off + rng.normal(0, amp * unit * 0.3, len(b))
    b['high'] = np.maximum(b['high'] + off, np.maximum(b['open'], b['close']))
    b['low'] = np.minimum(b['low'] + off, np.minimum(b['open'], b['close']))
    with open(dst, 'wb') as f:
        f.write(b'MT5SIMM1')
        f.write(np.array([len(b)], dtype='<u8').tobytes())
        f.write(b.tobytes())
    return dst


# ----------------------------------------------------------------------------- deposit and lot sizing (law 20)
def sizing(trades, runs=1000, seed=11, targets=(0.1, 0.2, 0.3), deposits=(500, 1000, 3000, 10000)):
    """the first year is the buyer's real risk: simulate one year of trades at 0.01 lot many times and size the
    deposit so the 95th percentile drawdown stays within a target share of it."""
    tr = [t for t in trades if t.get('lots')]
    if len(tr) < 30:
        return None
    tr.sort(key=lambda t: t['ct'])
    per = [t['profit'] * 0.01 / t['lots'] for t in tr]  # money per 0.01 lot
    span = max(tr[-1]['ct'] - tr[0]['ot'], 86400.0) / (365.25 * 86400)
    n_year = max(10, int(round(len(tr) / span)))
    rnd = random.Random(seed)
    dds, nets = [], []
    for _ in range(runs):
        s = [per[rnd.randrange(len(per))] for _ in range(n_year)]
        dds.append(M.max_dd(s)[0])
        nets.append(sum(s))
    dds.sort(); nets.sort()
    q = lambda a, p: a[min(len(a) - 1, int(p * len(a)))]
    dd95, dd99 = q(dds, 0.95), q(dds, 0.99)
    # worst real 12-month window of the history, at 0.01 lot
    worst12, i0 = 0.0, 0
    for i in range(len(tr)):
        while tr[i]['ct'] - tr[i0]['ct'] > 365.25 * 86400:
            i0 += 1
        worst12 = max(worst12, M.max_dd(per[i0:i + 1])[0])
    rows = []
    for tg in targets:
        dep = max(dd95, worst12) / tg
        rows.append(dict(target=tg, deposit_001=round(dep, 0), lot_per_1000=round(0.01 * 1000.0 / dep, 3) if dep > 0 else None))
    ruin = []
    for d in deposits:
        ruin.append(dict(deposit=d, p_dd30=round(sum(1 for x in dds if x > 0.3 * d) / float(runs), 3),
                         p_dd50=round(sum(1 for x in dds if x > 0.5 * d) / float(runs), 3), p_loss=round(sum(1 for x in nets if x < 0) / float(runs), 3)))
    return dict(n_year=n_year, dd50=round(q(dds, 0.5), 2), dd95=round(dd95, 2), dd99=round(dd99, 2), worst12=round(worst12, 2),
                net50=round(q(nets, 0.5), 2), net5=round(q(nets, 0.05), 2), rows=rows, ruin=ruin)


def sizing_for(ev, trades):
    """no deposit figure for grids and martingale: resampling single trades breaks their linked baskets and the
    number would understate the risk many times over"""
    if any(f['id'] in ('grid', 'martingale') and f['level'] == 'red' for f in ev.get('flags') or []):
        return dict(blocked=True, ru='Для сетки и мартингейла депозит не считаем: убытки приходят связанными корзинами, и любая цифра занизит риск.',
                    en='No deposit figure for grids and martingale: losses come in linked baskets, so any number understates the risk.')
    return sizing(trades)


# ----------------------------------------------------------------------------- selection bias (data mining)
# A search that tries N variants and keeps the best will find a good-looking one even when none has an edge.
# The deflated Sharpe ratio (Bailey & Lopez de Prado, 2014) asks: how likely is the best result to beat the best of N
# variants with no edge, given how much the N results varied, the sample length and fat tails?
_GAMMA = 0.5772156649015329


def _ncdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _ninv(p):
    lo, hi = -12.0, 12.0
    for _ in range(80):
        mid = (lo + hi) / 2
        if _ncdf(mid) < p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def sharpe_stats(trades, years):
    """per-trade Sharpe, its annualised value, skewness and kurtosis of the trade results"""
    x = [t['profit'] for t in trades]
    n = len(x)
    if n < 5 or years <= 0:
        return None
    mean = sum(x) / n
    m2 = sum((v - mean) ** 2 for v in x) / n
    if m2 <= 0:
        return None
    sd = math.sqrt(m2 * n / (n - 1))
    m3 = sum((v - mean) ** 3 for v in x) / n
    m4 = sum((v - mean) ** 4 for v in x) / n
    sr = mean / sd
    per_year = n / years
    return dict(n=n, sr=sr, sr_ann=sr * math.sqrt(per_year), skew=m3 / m2 ** 1.5, kurt=m4 / m2 ** 2, per_year=per_year)


def expected_max_sharpe(trials, var_sr):
    """the annualised Sharpe the best of `trials` edgeless variants reaches, given the variance across variants"""
    if trials < 2 or var_sr <= 0:
        return 0.0
    return math.sqrt(var_sr) * ((1 - _GAMMA) * _ninv(1 - 1.0 / trials) + _GAMMA * _ninv(1 - 1.0 / (trials * math.e)))


def deflated(stats, trials, var_sr):
    """probability that the edge is real after `trials` tries (0..1), with the bar it had to clear"""
    if not stats or trials < 2:
        return None
    sr0_ann = expected_max_sharpe(trials, var_sr)
    sr, sr0 = stats['sr'], sr0_ann / math.sqrt(stats['per_year'])
    den = math.sqrt(max(1e-9, 1 - stats['skew'] * sr + (stats['kurt'] - 1) / 4.0 * sr * sr))
    p = _ncdf((sr - sr0) * math.sqrt(stats['n'] - 1) / den)
    return dict(trials=int(trials), sr_ann=round(stats['sr_ann'], 3), sr0_ann=round(sr0_ann, 3), prob=round(p, 4))


def variance(xs):
    xs = [x for x in xs if x is not None]
    if len(xs) < 2:
        return 0.0
    m = sum(xs) / len(xs)
    return sum((x - m) ** 2 for x in xs) / (len(xs) - 1)
