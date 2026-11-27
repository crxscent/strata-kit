"""Paths and history sets. Everything can be overridden with environment variables so the kit runs elsewhere:
  STRATA_HOME   data folder (jobs, rating, orders)        default: <repo>/data
  STRATA_BT     the bt command                            default: bt on PATH
  STRATA_BARS   folder with <SYM>.m1bin + <SYM>.spec.txt  default: the IC export used by Terminus
  STRATA_GOLD   long XAUUSD bars (2016+)                  optional
"""
import glob
import json
import os
import shutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOME = os.environ.get('STRATA_HOME', os.path.join(ROOT, 'data'))
JOBS = os.path.join(HOME, 'jobs')
AUDITS = os.path.join(HOME, 'audits')
ORDERS = os.path.join(HOME, 'orders.jsonl')
RATING = os.path.join(HOME, 'rating.json')
BT = os.environ.get('STRATA_BT') or shutil.which('bt') or os.path.expanduser('~/.local/bin/bt')
# where the M1 bars come from, shown to visitors: the public server uses bars built from Exness ticks (ticks.py)
BARS_SOURCE = os.environ.get('STRATA_BARS_SOURCE') or ('Exness ticks, M1' if os.environ.get('STRATA_BARS', '').rstrip('/').endswith('bars') else 'IC Markets M1')
BARS = os.environ.get('STRATA_BARS', os.path.expanduser('~/MQL5Market/Terminus/btdata'))
GOLD = os.environ.get('STRATA_GOLD', os.path.expanduser('~/tools/ticks/win/long.m1bin'))
GOLD_SPEC = os.environ.get('STRATA_GOLD_SPEC', os.path.expanduser('~/tools/mt5sim/data/XAUUSD.spec.txt'))
WORKERS = int(os.environ.get('STRATA_WORKERS', '3'))
for d in (HOME, JOBS, AUDITS):
    os.makedirs(d, exist_ok=True)

_cache = None
FX = ('EUR', 'USD', 'GBP', 'JPY', 'CHF', 'AUD', 'NZD', 'CAD')


def _spec(path):
    out = {}
    for line in open(path, encoding='utf-8', errors='ignore'):
        if '=' in line:
            k, v = line.rstrip('\n').split('=', 1)
            out[k] = v
    return out


def _range_and_spread(bars):
    """first/last day and median spread of an m1bin, cached next to it"""
    cache = bars + '.strata.json'
    if os.path.exists(cache) and os.path.getmtime(cache) >= os.path.getmtime(bars):
        return json.load(open(cache))
    import numpy as np
    import datetime as dt
    dtype = np.dtype([('time', '<i8'), ('open', '<f8'), ('high', '<f8'), ('low', '<f8'), ('close', '<f8'),
                      ('tick_volume', '<i8'), ('real_volume', '<i8'), ('spread', '<i4'), ('pad', '<i4')])
    with open(bars, 'rb') as f:
        f.read(8)
        n = int(np.frombuffer(f.read(8), dtype='<u8')[0])
        a = np.memmap(bars, dtype=dtype, mode='r', offset=16, shape=(n,))
        t0, t1 = int(a['time'][0]), int(a['time'][-1])
        sp = a['spread'][-min(n, 500000):]
        med = float(np.median(sp[sp > 0])) if (sp > 0).any() else 0.0
    d = lambda t: (dt.datetime(1970, 1, 1) + dt.timedelta(seconds=t))
    # start one month after the first bar so slow indicators are warm
    first = d(t0) + dt.timedelta(days=31)
    res = dict(first=first.strftime('%Y.%m.%d'), last=d(t1).strftime('%Y.%m.%d'), median_spread_pts=med)
    try:
        json.dump(res, open(cache, 'w'))
    except OSError:
        pass
    return res


def datasets():
    global _cache
    if _cache is not None:
        return _cache
    out = {}
    for bars in sorted(glob.glob(os.path.join(BARS, '*.m1bin'))):
        sym = os.path.basename(bars)[:-6]
        spec = os.path.join(BARS, sym + '.spec.txt')
        if os.path.exists(spec):
            out[sym] = dict(symbol=sym, bars=bars, spec=spec, source=BARS_SOURCE)
    if os.path.exists(GOLD) and os.path.exists(GOLD_SPEC):
        out['XAUUSD'] = dict(symbol='XAUUSD', bars=GOLD, spec=GOLD_SPEC, source='MetaQuotes/Exness M1 2016+')
    for sym, ds in out.items():
        sp = _spec(ds['spec'])
        rs = _range_and_spread(ds['bars'])
        ds.update(frm=rs['first'], to=rs['last'], median_spread_pts=rs['median_spread_pts'],
                  point=float(sp.get('SYMBOL_POINT', '0.00001') or 0.00001),
                  tick_value=float(sp.get('SYMBOL_TRADE_TICK_VALUE', '1') or 1),
                  tick_size=float(sp.get('SYMBOL_TRADE_TICK_SIZE', '0.00001') or 0.00001),
                  digits=int(float(sp.get('SYMBOL_DIGITS', '5') or 5)))
        ds['from'] = ds.pop('frm')
        ds['profit_ccy'] = (sp.get('SYMBOL_CURRENCY_PROFIT') or 'USD').strip()
        ds['contract'] = float(sp.get('SYMBOL_TRADE_CONTRACT_SIZE', '1') or 1)
        # bt converts profit itself only when USD is the base of the pair (USDJPY); crosses and EUR indices come out
        # in yen or as zero, so the lab rebuilds those from prices and converts them (lab._bt)
        ds['needs_conv'] = ds['profit_ccy'] != 'USD' and not sym.startswith('USD')
        # IC raw FX accounts pay $3.5 per lot per side; the bars carry raw spreads only
        ds['commission'] = 3.5 if len(sym) == 6 and sym[:3] in FX and sym[3:] in FX else 0.0
        if not ds['median_spread_pts']:
            ds['median_spread_pts'] = float(sp.get('SYMBOL_SPREAD', '0') or 0)
    _cache = out
    return out


def dataset(sym):
    return datasets().get((sym or '').upper())


def bars_lookup():
    """for the look-ahead check: sym -> (H1 times, highs, lows, spread in price) built from our M1 bars."""
    cache = {}

    def get(sym):
        if sym in cache:
            return cache[sym]
        ds = dataset(sym)
        if not ds:
            cache[sym] = None
            return None
        import numpy as np
        dtype = np.dtype([('time', '<i8'), ('open', '<f8'), ('high', '<f8'), ('low', '<f8'), ('close', '<f8'),
                          ('tick_volume', '<i8'), ('real_volume', '<i8'), ('spread', '<i4'), ('pad', '<i4')])
        with open(ds['bars'], 'rb') as f:
            f.read(8)
            n = int(np.frombuffer(f.read(8), dtype='<u8')[0])
        a = np.memmap(ds['bars'], dtype=dtype, mode='r', offset=16, shape=(n,))
        h = a['time'] // 3600 * 3600
        idx = np.flatnonzero(np.r_[True, h[1:] != h[:-1]])
        hi = np.maximum.reduceat(a['high'], idx)
        lo = np.minimum.reduceat(a['low'], idx)
        sp = np.maximum.reduceat(a['spread'], idx) * ds['point']
        cache[sym] = (h[idx].tolist(), hi.tolist(), lo.tolist(), sp.tolist())
        return cache[sym]
    return get


_fx_cache = {}


def to_usd(ccy):
    """-> function(epoch, amount in ccy) -> USD, from our M1 bars (XXXUSD multiplies, USDXXX divides); None if unknown.
    bt books profit in the symbol's profit currency (yen for JPY crosses), so the lab converts it here."""
    if ccy in ('USD', '', None):
        return lambda t, x: x
    if ccy in _fx_cache:
        return _fx_cache[ccy]
    import bisect
    import numpy as np
    for pair, mul in (('%sUSD' % ccy, True), ('USD%s' % ccy, False)):
        ds = dataset(pair)
        if not ds:
            continue
        dtype = np.dtype([('time', '<i8'), ('open', '<f8'), ('high', '<f8'), ('low', '<f8'), ('close', '<f8'),
                          ('tick_volume', '<i8'), ('real_volume', '<i8'), ('spread', '<i4'), ('pad', '<i4')])
        with open(ds['bars'], 'rb') as f:
            f.read(8)
            n = int(np.frombuffer(f.read(8), dtype='<u8')[0])
        a = np.memmap(ds['bars'], dtype=dtype, mode='r', offset=16, shape=(n,))
        h = a['time'] // 3600 * 3600  # hourly closes are precise enough for a currency conversion
        idx = np.flatnonzero(np.r_[h[1:] != h[:-1], True])
        times, closes = h[idx].tolist(), a['close'][idx].tolist()

        def conv(t, x, times=times, closes=closes, mul=mul):
            i = max(0, min(len(times) - 1, bisect.bisect_right(times, int(t)) - 1))
            r = closes[i]
            return x * r if mul else x / r
        _fx_cache[ccy] = conv
        return conv
    _fx_cache[ccy] = None
    return None


ALIASES = {'GOLD': 'XAUUSD', 'XAUUSDM': 'XAUUSD', 'SPX500': 'US500', 'SP500': 'US500', 'USA500': 'US500', 'SPX': 'US500',
           'NAS100': 'USTEC', 'US100': 'USTEC', 'NDX': 'USTEC', 'USTECH': 'USTEC', 'NASDAQ': 'USTEC', 'GER40': 'DE40', 'DAX40': 'DE40',
           'DAX': 'DE40', 'GER30': 'DE40', 'DE30': 'DE40', 'BITCOIN': 'BTCUSD', 'ETHEREUM': 'ETHUSD', 'DOGEUSD': 'DOGUSD', 'LINKUSD': 'LNKUSD',
           'AVAXUSD': 'AVXUSD'}


def match_symbol(sym):
    """a broker's symbol name (XAUUSD.r, EURUSDm, NAS100.cash) -> our dataset name, or None"""
    import re
    s = (sym or '').upper()
    if s in datasets():
        return s
    core = re.sub(r'[^A-Z0-9]', '', s.split('.')[0].split('_')[0])
    for cand in (core, core[:6], core.rstrip('MRCZPIEX'), ALIASES.get(core), ALIASES.get(core[:6])):
        if cand and cand in datasets():
            return cand
        if cand and ALIASES.get(cand) in datasets():
            return ALIASES[cand]
    return None


_BAR_DTYPE = None


def read_bars(sym, tf_min, t0, t1, cap=40000):
    """OHLC bars of our M1 data aggregated to tf_min minutes between t0 and t1 (unix seconds), at most cap bars
    (the last ones when the range is longer)."""
    import numpy as np
    global _BAR_DTYPE
    ds = dataset(sym)
    if not ds:
        return None
    if _BAR_DTYPE is None:
        _BAR_DTYPE = np.dtype([('time', '<i8'), ('open', '<f8'), ('high', '<f8'), ('low', '<f8'), ('close', '<f8'),
                               ('tick_volume', '<i8'), ('real_volume', '<i8'), ('spread', '<i4'), ('pad', '<i4')])
    with open(ds['bars'], 'rb') as f:
        f.read(8)
        n = int(np.frombuffer(f.read(8), dtype='<u8')[0])
    a = np.memmap(ds['bars'], dtype=_BAR_DTYPE, mode='r', offset=16, shape=(n,))
    i, j = int(np.searchsorted(a['time'], t0)), int(np.searchsorted(a['time'], t1, side='right'))
    if j <= i:
        return dict(symbol=ds['symbol'], digits=ds['digits'], bars=[])
    a = a[i:j]
    step = tf_min * 60
    b = a['time'] // step * step
    idx = np.flatnonzero(np.r_[True, b[1:] != b[:-1]])
    if len(idx) > cap:
        idx = idx[-cap:]
        a, b = a[idx[0]:], b[idx[0]:]
        idx = idx - idx[0]
    o = a['open'][idx]
    h = np.maximum.reduceat(a['high'], idx)
    l = np.minimum.reduceat(a['low'], idx)
    c = a['close'][np.r_[idx[1:] - 1, len(a) - 1]]
    return dict(symbol=ds['symbol'], digits=ds['digits'], tf=tf_min,
                bars=[[int(t), float(x), float(y), float(z), float(w)] for t, x, y, z, w in zip(b[idx], o, h, l, c)])
