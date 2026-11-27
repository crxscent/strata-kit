"""Strategy spec (JSON) -> a complete, Market-ready MQL5 expert.

spec = {
  "name": "TrendPulse", "symbol": "EURUSD", "timeframe": "H1",
  "direction": "both" | "long" | "short",
  "indicators": [ {"id": "fast", "type": "EMA", "period": 20}, {"id": "slow", "type": "EMA", "period": 50},
                  {"id": "rsi", "type": "RSI", "period": 14} ],
  "long":  {"mode": "all", "rules": [ {"a": "fast", "op": "cross_above", "b": "slow"},
                                       {"a": "rsi", "op": ">", "b": 50} ]},
  "short": "mirror",                      # or a rule block like "long"
  "filters": {"hour_from": 7, "hour_to": 20, "days": [1,2,3,4,5], "max_spread": 0},
  "exit": {"sl": {"mode": "atr", "value": 2.0}, "tp": {"mode": "rr", "value": 1.5},
           "trail": {"mode": "atr", "value": 0, "start": 1.0}, "breakeven": 0, "max_bars": 0,
           "opposite": false, "friday_hour": 0, "atr_period": 14},
  "risk": {"mode": "fixed", "lots": 0.01}  |  {"mode": "percent", "value": 1.0}
}
Operands: an indicator id ("rsi"), id.buffer ("bb.upper", "macd.signal", "adx.plus", "don.upper", "stoch.k"),
price.open|high|low|close, or a number. "[k]" adds k bars of lookback ("price.close[3]").
Every rule is read on CLOSED bars (shift 1 and 2 for crosses) - no look-ahead by construction.
"""
import re
import zlib

IND = {
    # type: (buffers {name: index}, default buffer, centre for mirroring or None, params with defaults)
    'SMA': ({'main': 0}, 'main', None, [('period', 50)]),
    'EMA': ({'main': 0}, 'main', None, [('period', 50)]),
    'RSI': ({'main': 0}, 'main', 50.0, [('period', 14)]),
    'CCI': ({'main': 0}, 'main', 0.0, [('period', 20)]),
    'ATR': ({'main': 0}, 'main', None, [('period', 14)]),
    'ADX': ({'main': 0, 'plus': 1, 'minus': 2}, 'main', None, [('period', 14)]),
    'BANDS': ({'middle': 0, 'upper': 1, 'lower': 2}, 'middle', None, [('period', 20), ('dev', 2.0)]),
    'MACD': ({'main': 0, 'signal': 1}, 'main', 0.0, [('fast', 12), ('slow', 26), ('signal', 9)]),
    'STOCH': ({'k': 0, 'd': 1}, 'k', 50.0, [('k', 14), ('d', 3), ('slowing', 3)]),
    'DONCHIAN': ({'upper': 0, 'lower': 1, 'middle': 2}, 'upper', None, [('period', 20)]),
    'MOMENTUM': ({'main': 0}, 'main', 100.0, [('period', 14)]),
    # user MQL5: body of  double F(int shift, double a, double b, double c)  - return EMPTY_VALUE while not ready
    'CUSTOM': ({'main': 0}, 'main', 0.0, [('a', 4), ('b', 5), ('c', 100)]),
    'SAR': ({'main': 0}, 'main', None, [('step', 0.02), ('max', 0.2)]),
    'KELTNER': ({'upper': 0, 'middle': 1, 'lower': 2}, 'middle', None, [('period', 20), ('mult', 2.0)]),
    # chikou is left out on purpose: it is drawn 26 bars back, so reading it on a closed bar leaks the future
    'ICHIMOKU': ({'tenkan': 0, 'kijun': 1, 'span_a': 2, 'span_b': 3}, 'kijun', None, [('tenkan', 9), ('kijun', 26), ('senkou', 52)]),
    'PIVOT': ({'p': 0, 'r1': 1, 's1': 2, 'r2': 3, 's2': 4}, 'p', None, []),
    # range of today's session window [from, to) hours; EMPTY until the window has closed - an opening-range breakout
    'SESSION': ({'high': 0, 'low': 1}, 'high', None, [('from', 0), ('to', 8)]),
    # +1 bullish / -1 bearish pattern on the bar, 0 none: engulfing, pin bar, inside bar, bar direction
    'CANDLE': ({'engulf': 0, 'pin': 1, 'inside': 2, 'dir': 3}, 'dir', 0.0, []),
}
FLOAT_PARAMS = ('dev', 'step', 'max', 'mult')
ZERO_OK = {'CUSTOM', 'SESSION'}
TF_ENUM = {'': 'PERIOD_CURRENT', 'M1': 'PERIOD_M1', 'M5': 'PERIOD_M5', 'M15': 'PERIOD_M15', 'M30': 'PERIOD_M30',
           'H1': 'PERIOD_H1', 'H4': 'PERIOD_H4', 'D1': 'PERIOD_D1', 'W1': 'PERIOD_W1'}

# Built-in example for CUSTOM: z-score of the a-th finite difference of SMA(b) of close over a window of c bars
# ("derivative 4-5-100"). Positive = price accelerating up versus its recent history.
DERIV_EXAMPLE = '''int order = (int)MathMax(1, a), sm = (int)MathMax(1, b), win = (int)MathMax(10, c);
double cl[];
ArraySetAsSeries(cl, true);
int need = win + order + sm + 1;
if(CopyClose(_Symbol, PERIOD_CURRENT, shift, need, cl) != need) return EMPTY_VALUE;
double d[];
ArrayResize(d, win + 1);
for(int j = 0; j <= win; j++)
  {
   double s = 0, coef = 1;
   for(int k = 0; k <= order; k++)
     {
      if(k > 0) coef = coef * (order - k + 1) / k;          // binomial coefficient C(order, k)
      double sma = 0;
      for(int m = 0; m < sm; m++) sma += cl[j + k + m];
      s += ((k % 2) ? -coef : coef) * sma / sm;
     }
   d[j] = s;
  }
double mu = 0, v = 0;
for(int j = 1; j <= win; j++) mu += d[j];
mu /= win;
for(int j = 1; j <= win; j++) v += (d[j] - mu) * (d[j] - mu);
v = MathSqrt(v / win);
return v > 0 ? (d[0] - mu) / v : 0;'''

BANNED = [(r'#\s*import', 'DLL imports (#import) are not allowed'),
          (r'#\s*include\s*"', 'local #include "..." files are not available: paste their code inline'),
          (r'\bWebRequest\b|\bSocket\w*\s*\(', 'network calls are not allowed'),
          (r'\bShellExecute|\bWinExec|kernel32|user32|shell32', 'system calls are not allowed')]
# FileOpen stays allowed: MT5 sandboxes it to MQL5/Files and bt to the run folder. A public deployment must still run
# every job in a container without network - the check above is a first gate, not a sandbox.


def check_code(code, max_len=400000):
    """user MQL5 is compiled and run on our machine: refuse what could reach outside the tester."""
    if len(code) > max_len:
        raise SpecError('code too large (max %d KB)' % (max_len // 1000))
    for rx, msg in BANNED:
        if re.search(rx, code):
            raise SpecError(msg)
    return code
MIRROR_BUF = {'upper': 'lower', 'lower': 'upper', 'plus': 'minus', 'minus': 'plus', 'r1': 's1', 's1': 'r1', 'r2': 's2', 's2': 'r2',
              'high': 'low', 'low': 'high'}
MIRROR_OP = {'>': '<', '<': '>', '>=': '<=', '<=': '>=', 'cross_above': 'cross_below', 'cross_below': 'cross_above'}
OPS = ('>', '<', '>=', '<=', 'cross_above', 'cross_below')
PRICES = ('open', 'high', 'low', 'close')
TFS = ('M1', 'M5', 'M15', 'M30', 'H1', 'H4', 'D1')


class SpecError(ValueError):
    pass


def ident(s):
    s = re.sub(r'[^A-Za-z0-9_]', '_', str(s))
    return s if re.match(r'[A-Za-z_]', s) else 'x' + s


def validate(spec):
    if not isinstance(spec, dict):
        raise SpecError('spec must be an object')
    spec = dict(spec)
    spec['name'] = ident(spec.get('name') or 'StrataEA')[:40]
    spec['symbol'] = (spec.get('symbol') or 'XAUUSD').upper()
    syms = [x.strip().upper() for x in (spec.get('symbols') or []) if x and x.strip()]
    syms = [spec['symbol']] + [x for x in dict.fromkeys(syms) if x != spec['symbol']]
    if len(syms) > 12:
        raise SpecError('не больше 12 символов в одном советнике')
    spec['symbols'] = syms
    tf = (spec.get('timeframe') or 'H1').upper()
    if tf not in TFS:
        raise SpecError('timeframe must be one of %s' % ', '.join(TFS))
    spec['timeframe'] = tf
    spec['direction'] = spec.get('direction') or 'both'
    if spec['direction'] not in ('both', 'long', 'short'):
        raise SpecError('direction: both | long | short')
    ids = set()
    inds = []
    for x in spec.get('indicators') or []:
        typ = (x.get('type') or '').upper()
        if typ not in IND:
            raise SpecError('unknown indicator type %r (have %s)' % (typ, ', '.join(IND)))
        iid = ident(x.get('id') or typ.lower())
        if iid in ids or iid == 'price':
            raise SpecError('duplicate indicator id %r' % iid)
        ids.add(iid)
        y = dict(id=iid, type=typ)
        tfv = (x.get('tf') or '').upper()
        if tfv not in TF_ENUM:
            raise SpecError('%s.tf must be one of %s' % (iid, ', '.join(k for k in TF_ENUM if k)))
        y['tf'] = tfv
        if typ == 'CUSTOM':
            code = (x.get('code') or '').strip() or DERIV_EXAMPLE
            if 'return' not in code:
                raise SpecError('%s: the custom function must return a number (or EMPTY_VALUE)' % iid)
            y['code'] = check_code(code, 60000)
            c = x.get('centre', 0.0)
            y['centre'] = None if c in (None, '', 'none') else float(c)
        for p, dv in IND[typ][3]:
            v = x.get(p, dv)
            try:
                v = float(v)
            except (TypeError, ValueError):
                raise SpecError('%s.%s must be a number' % (iid, p))
            if v < 0 or (v == 0 and typ not in ZERO_OK):
                raise SpecError('%s.%s must be > 0' % (iid, p))
            y[p] = v
        inds.append(y)
    spec['indicators'] = inds
    for side in ('long', 'short'):
        blk = spec.get(side)
        if blk == 'mirror' or blk is None and side == 'short':
            spec[side] = 'mirror'
            continue
        if not isinstance(blk, dict) or not blk.get('rules'):
            raise SpecError('%s: need {"mode": "all"|"any", "rules": [...]}' % side)
        for r in blk['rules']:
            if r.get('op') not in OPS:
                raise SpecError('rule op must be one of %s' % ', '.join(OPS))
            for k in ('a', 'b'):
                _operand(spec, r.get(k))
    if spec.get('long') == 'mirror' and spec.get('short') == 'mirror':
        raise SpecError('long and short cannot both be "mirror"')
    for side in ('exit_long', 'exit_short'):
        blk = spec.get(side)
        if blk in (None, '', 'mirror'):
            spec[side] = 'mirror' if side == 'exit_short' else None
            continue
        if not isinstance(blk, dict) or not blk.get('rules'):
            spec[side] = None
            continue
        for r in blk['rules']:
            if r.get('op') not in OPS:
                raise SpecError('exit rule op must be one of %s' % ', '.join(OPS))
            for k in ('a', 'b'):
                _operand(spec, r.get(k))
    en = dict(spec.get('entry') or {})
    en['type'] = en.get('type') or 'market'
    if en['type'] not in ('market', 'stop', 'limit'):
        raise SpecError('entry.type: market | stop | limit')
    en['mode'] = en.get('mode') or 'atr'
    if en['mode'] not in ('atr', 'hl'):
        raise SpecError('entry.mode: atr (distance in ATR from the close) | hl (high/low of the last N bars)')
    spec['entry'] = en
    return spec


def _operand(spec, s):
    """-> ('num', value) | ('price', field, lag) | ('ind', ind, buffer, lag)"""
    if isinstance(s, (int, float)):
        return ('num', float(s))
    s = str(s or '').strip()
    if re.match(r'^-?\d+(\.\d+)?$', s):
        return ('num', float(s))
    m = re.match(r'^([A-Za-z_][A-Za-z0-9_]*)(?:\.([a-z][a-z0-9_]*))?(?:\[(\d+)\])?$', s)
    if not m:
        raise SpecError('bad operand %r' % s)
    name, buf, lag = m.group(1), m.group(2), int(m.group(3) or 0)
    if name == 'price':
        if (buf or 'close') not in PRICES:
            raise SpecError('price.%s: use open|high|low|close' % buf)
        return ('price', buf or 'close', lag)
    ind = next((i for i in spec['indicators'] if i['id'] == name), None)
    if ind is None:
        raise SpecError('operand %r: no indicator with id %r' % (s, name))
    bufs, dflt = IND[ind['type']][0], IND[ind['type']][1]
    buf = buf or dflt
    if buf not in bufs:
        raise SpecError('%s has buffers %s' % (ind['type'], ', '.join(bufs)))
    return ('ind', ind, buf, lag)


def mirror_rules(spec, blk):
    out = []
    for r in blk['rules']:
        a, b = _operand(spec, r['a']), _operand(spec, r['b'])
        centre = None
        for o in (a, b):
            if o[0] == 'ind':
                centre = o[1].get('centre') if o[1]['type'] == 'CUSTOM' else IND[o[1]['type']][2]
        out.append(dict(a=_mir(a, centre), op=MIRROR_OP[r['op']], b=_mir(b, centre)))
    return dict(mode=blk.get('mode', 'all'), rules=out, mirrored=True)


def _mir(o, centre):
    if o[0] == 'num':
        return ('mirnum', o[1], centre)
    if o[0] == 'ind':
        return ('ind', o[1], MIRROR_BUF.get(o[2], o[2]), o[3])
    return o


# ----------------------------------------------------------------------------- code generation
def generate(spec, dialect='mq5', tradelib='own'):
    spec = validate(spec)
    mq4 = dialect == 'mq4'
    name = spec['name']
    inputs, init, handles, customs, releases = [], [], [], [], []
    lits = []  # (input name, value)
    tfc = 'PERIOD_CURRENT'
    for ind in spec['indicators']:
        i, t = ind['id'], ind['type']
        pin = lambda p, typ='int': '%s_%s' % (i, p.capitalize())
        if ind.get('tf'):
            inputs.append('// %s reads %s' % (i, ind['tf']))
        for p, _ in IND[t][3]:
            v = ind[p]
            if p in FLOAT_PARAMS or t == 'CUSTOM':
                inputs.append('input double %s = %s;' % (pin(p), _f(v)))
            else:
                inputs.append('input int    %s = %d;' % (pin(p), int(round(v))))
        if t == 'CUSTOM':
            body = '\n'.join('   ' + ln for ln in ind['code'].split('\n'))
            customs.append('// custom function "%s" (user code)\ndouble Custom_%s(int shift, double a, double b, double c)\n  {\n%s\n  }' % (i, i, body))
            continue
        tfe = TF_ENUM[ind.get('tf') or '']
        if t in ('DONCHIAN', 'PIVOT', 'SESSION', 'CANDLE') or mq4:
            continue
        if t == 'KELTNER':
            handles.append('int h_%s_m = INVALID_HANDLE, h_%s_a = INVALID_HANDLE;' % (i, i))
            init.append('   h_%s_m = iMA(_Symbol, %s, %s, 0, MODE_EMA, PRICE_CLOSE);\n   h_%s_a = iATR(_Symbol, %s, %s);\n'
                        '   if(h_%s_m == INVALID_HANDLE || h_%s_a == INVALID_HANDLE) { Print("indicator %s failed"); return INIT_FAILED; }'
                        % (i, tfe, pin('period'), i, tfe, pin('period'), i, i, i))
            releases.append('   if(h_%s_m != INVALID_HANDLE) IndicatorRelease(h_%s_m);\n   if(h_%s_a != INVALID_HANDLE) IndicatorRelease(h_%s_a);' % (i, i, i, i))
            continue
        handles.append('int h_%s = INVALID_HANDLE;' % i)
        releases.append('   if(h_%s != INVALID_HANDLE) IndicatorRelease(h_%s);' % (i, i))
        tfc = tfe
        call = {
            'SMA': 'iMA(_Symbol, %s, %s, 0, MODE_SMA, PRICE_CLOSE)' % (tfc, pin('period')),
            'EMA': 'iMA(_Symbol, %s, %s, 0, MODE_EMA, PRICE_CLOSE)' % (tfc, pin('period')),
            'RSI': 'iRSI(_Symbol, %s, %s, PRICE_CLOSE)' % (tfc, pin('period')),
            'CCI': 'iCCI(_Symbol, %s, %s, PRICE_TYPICAL)' % (tfc, pin('period')),
            'ATR': 'iATR(_Symbol, %s, %s)' % (tfc, pin('period')),
            'ADX': 'iADX(_Symbol, %s, %s)' % (tfc, pin('period')),
            'BANDS': 'iBands(_Symbol, %s, %s, 0, %s, PRICE_CLOSE)' % (tfc, pin('period'), pin('dev')),
            'MACD': 'iMACD(_Symbol, %s, %s, %s, %s, PRICE_CLOSE)' % (tfc, pin('fast'), pin('slow'), pin('signal')),
            'STOCH': 'iStochastic(_Symbol, %s, %s, %s, %s, MODE_SMA, STO_LOWHIGH)' % (tfc, pin('k'), pin('d'), pin('slowing')),
            'MOMENTUM': 'iMomentum(_Symbol, %s, %s, PRICE_CLOSE)' % (tfc, pin('period')),
            'SAR': 'iSAR(_Symbol, %s, %s, %s)' % (tfc, pin('step'), pin('max')),
            'ICHIMOKU': 'iIchimoku(_Symbol, %s, %s, %s, %s)' % (tfc, pin('tenkan'), pin('kijun'), pin('senkou')),
        }[t]
        tfc = 'PERIOD_CURRENT'
        init.append('   h_%s = %s;\n   if(h_%s == INVALID_HANDLE) { Print("indicator %s failed"); return INIT_FAILED; }' % (i, call, i, i))

    litmap = {}

    def lit(v):
        if v not in litmap:
            litmap[v] = 'Lvl%d' % (len(lits) + 1)
            lits.append((litmap[v], v))
        return litmap[v]

    def expr(o, shift):
        if o[0] == 'num':
            return lit(o[1])
        if o[0] == 'mirnum':
            nm = lit(o[1])  # the mirrored side shares the input: one level drives both directions
            return '(%s - %s)' % (_f(2 * o[2]), nm) if o[2] is not None else nm
        if o[0] == 'price':
            fn = {'open': 'iOpen', 'high': 'iHigh', 'low': 'iLow', 'close': 'iClose'}[o[1]]
            if mq4:
                return '%s(NULL, 0, SignalDelay+%d)' % (fn, shift + o[2])
            return '%s(_Symbol, %s, SignalDelay+%d)' % (fn, tfc, shift + o[2])
        ind, buf, lag = o[1], o[2], o[3]
        sh = 'SignalDelay+%d' % (shift + lag)
        tfe = TF_ENUM[ind.get('tf') or '']
        t_ = ind['type']
        if t_ == 'PIVOT':
            return 'PivotV(%d, %s)' % (IND['PIVOT'][0][buf], sh)
        if t_ == 'SESSION':
            return 'SessV(%s_From, %s_To, %d, %s)' % (ind['id'], ind['id'], IND['SESSION'][0][buf], sh)
        if t_ == 'CANDLE':
            return 'CandleV(%s, %d, %s)' % (tfe if not mq4 else (TF_ENUM[ind.get('tf') or ''] if ind.get('tf') else '0'), IND['CANDLE'][0][buf], sh)
        if t_ == 'KELTNER':
            k = {'upper': 1, 'middle': 0, 'lower': -1}[buf]
            if mq4:
                return 'KelV(%s, %s_Period, %s_Mult, %d, %s)' % (TF_ENUM[ind.get('tf') or ''] if ind.get('tf') else '0', ind['id'], ind['id'], k, sh)
            return 'KelV(h_%s_m, h_%s_a, %s_Mult, %d, %s)' % (ind['id'], ind['id'], ind['id'], k, sh)
        if ind['type'] == 'CUSTOM':
            return 'Custom_%s(SignalDelay+%d, %s_A, %s_B, %s_C)' % (ind['id'], shift + lag, ind['id'], ind['id'], ind['id'])
        if ind['type'] == 'DONCHIAN':
            fn = {'upper': 'DonHi', 'lower': 'DonLo', 'middle': 'DonMid'}[buf]
            return '%s(%s_Period, SignalDelay+%d, %s)' % (fn, ind['id'], shift + lag, tfe if not mq4 else (tfe if ind.get('tf') else '0'))
        if mq4:
            return mq4_call(ind, buf, 'SignalDelay+%d' % (shift + lag))
        return 'V(h_%s, %d, SignalDelay+%d)' % (ind['id'], IND[ind['type']][0][buf], shift + lag)

    def cond_code(blk, spec_):
        parts = []
        for r in blk['rules']:
            a = r['a'] if blk.get('mirrored') else _operand(spec_, r['a'])
            b = r['b'] if blk.get('mirrored') else _operand(spec_, r['b'])
            op = r['op']
            if op in ('cross_above', 'cross_below'):
                a1, b1, a2, b2 = expr(a, 1), expr(b, 1), expr(a, 2), expr(b, 2)
                if op == 'cross_above':
                    parts.append('(Ok(%s, %s) && Ok(%s, %s) && %s > %s && %s <= %s)' % (a1, b1, a2, b2, a1, b1, a2, b2))
                else:
                    parts.append('(Ok(%s, %s) && Ok(%s, %s) && %s < %s && %s >= %s)' % (a1, b1, a2, b2, a1, b1, a2, b2))
            else:
                a1, b1 = expr(a, 1), expr(b, 1)
                parts.append('(Ok(%s, %s) && %s %s %s)' % (a1, b1, a1, op, b1))
        j = ' && ' if blk.get('mode', 'all') == 'all' else ' || '
        return j.join(parts) if parts else 'false'

    lblk = spec['long'] if spec['long'] != 'mirror' else mirror_rules(spec, spec['short'])
    sblk = spec['short'] if spec['short'] != 'mirror' else mirror_rules(spec, spec['long'])
    long_c = cond_code(lblk, spec) if spec['direction'] in ('both', 'long') else 'false'
    short_c = cond_code(sblk, spec) if spec['direction'] in ('both', 'short') else 'false'
    xl = spec.get('exit_long')
    xs = spec.get('exit_short')
    if xl:
        xl_blk = dict(xl, mode=xl.get('mode', 'any'))
        xs_blk = mirror_rules(spec, xl_blk) if xs == 'mirror' or not xs else dict(xs, mode=xs.get('mode', 'any'))
        exit_l, exit_s = cond_code(xl_blk, spec), cond_code(xs_blk, spec)
    elif xs and xs != 'mirror':
        exit_l, exit_s = 'false', cond_code(dict(xs, mode=xs.get('mode', 'any')), spec)
    else:
        exit_l = exit_s = 'false'
    lit_inputs = []
    for nm, v in lits:
        lit_inputs.append('input double %s = %s;' % (nm, _f(v)))

    fl = spec.get('filters') or {}
    ex = spec.get('exit') or {}
    sl, tp, tr = ex.get('sl') or {'mode': 'atr', 'value': 2.0}, ex.get('tp') or {'mode': 'rr', 'value': 1.5}, ex.get('trail') or {}
    rk = spec.get('risk') or {'mode': 'fixed', 'lots': 0.01}
    days = fl.get('days') or [1, 2, 3, 4, 5]
    magic = 100000 + zlib.crc32(name.encode()) % 800000
    MODES = {'none': 0, 'atr': 1, 'points': 2, 'percent': 3, 'rr': 4}
    ctx = dict(
        name=name, symbol=spec['symbol'], tf=spec['timeframe'], magic=magic,
        ind_inputs='\n'.join(inputs) or '// (no indicators)', lit_inputs='\n'.join(lit_inputs) or '// (no levels)',
        handles='\n'.join(handles), init='\n'.join(init), release='\n'.join(releases),
        exit_l=exit_l, exit_s=exit_s,
        tradelib=PBTRADE if tradelib == 'own' else '#include <Trade\\Trade.mqh>', tradeclass='PbTrade' if tradelib == 'own' else 'CTrade',
        etype={'market': 0, 'stop': 1, 'limit': 2}[spec['entry']['type']], emode={'atr': 1, 'hl': 2}[spec['entry']['mode']],
        evalue=_f(spec['entry'].get('value', 0.3)), ebars=int(spec['entry'].get('bars', 10)), eexp=int(spec['entry'].get('expiry', 4)),
        prr=_f((ex.get('partial') or {}).get('rr', 0) or 0), ppct=_f((ex.get('partial') or {}).get('pct', 50) or 50),
        pbe='true' if (ex.get('partial') or {}).get('be') else 'false',
        long_c=long_c, short_c=short_c, customs='\n\n'.join(customs) or '// (no custom functions)',
        hf=int(fl.get('hour_from', 0)), ht=int(fl.get('hour_to', 24)), maxspr=int(fl.get('max_spread', 0)),
        d=dict((k, 'true' if k in days else 'false') for k in range(7)),
        slm=MODES.get(sl.get('mode', 'atr'), 1), slv=_f(sl.get('value', 2.0)),
        tpm=MODES.get(tp.get('mode', 'rr'), 4), tpv=_f(tp.get('value', 1.5)),
        trv=_f(tr.get('value', 0) or 0), trs=_f(tr.get('start', 1.0) or 0),
        be=_f(ex.get('breakeven', 0) or 0), maxbars=int(ex.get('max_bars', 0) or 0),
        opp='true' if ex.get('opposite') else 'false', fri=int(ex.get('friday_hour', 0) or 0),
        atrp=int(ex.get('atr_period', 14) or 14),
        lots=_f(rk.get('lots', 0.01) if rk.get('mode') == 'fixed' else rk.get('lots', 0.01)),
        risk=_f(rk.get('value', 0) if rk.get('mode') == 'percent' else 0),
        descr=_descr(spec),
    )
    code = (TEMPLATE4 if mq4 else TEMPLATE).format(**ctx)
    if len(spec['symbols']) > 1:
        if mq4:
            raise SpecError('Экспорт в MQL4 есть только для советника на одном символе')
        code = multi_symbolize(code, spec['symbols'])
    return code, spec


def multi_symbolize(code, symbols):
    """turn a generated single-symbol EA into one that runs the same rules on every symbol of the Symbols input.

    The chart symbol gives the ticks; on each tick the EA walks the list, sets the current symbol (g_sym, g_pt, g_si)
    and runs the original per-symbol logic: indicator handles and the last-bar time become arrays indexed by symbol,
    positions and orders are already filtered by symbol and magic."""
    import re as _re
    names = []

    def arr_decl(m):
        found = _re.findall(r'\b(h_\w+)\s*=\s*INVALID_HANDLE', m.group(0))
        names.extend(found)
        return 'int      ' + ', '.join(n + '[]' for n in found) + ';'
    code = _re.sub(r'(?m)^int\s+h_\w+\s*=\s*INVALID_HANDLE(\s*,\s*h_\w+\s*=\s*INVALID_HANDLE)*\s*;', arr_decl, code)
    code = code.replace('datetime g_lastBar = 0;', 'datetime g_lastBar[];')
    code = _re.sub(r'\bg_lastBar\b(?!\[\])(?!\s*\[)', 'g_lastBar[g_si]', code)
    for n in names:
        code = _re.sub(r'\b%s\b(?!\[\])(?!\s*\[)' % n, '%s[g_si]' % n, code)
    code = _re.sub(r'\b_Symbol\b', 'g_sym', code)
    code = _re.sub(r'\b_Point\b', 'g_pt', code)
    code = code.replace('int OnInit()', 'int PbInitSymbol()', 1)
    code = code.replace('void OnDeinit(const int reason)', 'void PbDeinitSymbol(const int reason)', 1)
    code = code.replace('void OnTick()', 'void PbTickSymbol()', 1)
    head = ('\n//--- multi-symbol: the same rules on every symbol of the list\n'
            'input string Symbols        = "%s";   // Symbols to trade, comma separated (the chart symbol gives the ticks)\n'
            'string g_syms[];\nint    g_si  = 0;\nstring g_sym = "";\ndouble g_pt  = 0;\n' % ','.join(symbols))
    code = _re.sub(r'(?m)^(#property description[^\n]*\n)', lambda m: m.group(1) + head, code, count=1)
    resize = ''.join('   ArrayResize(%s, n);\n' % x for x in names + ['g_lastBar'])
    loop = '''
//+------------------------------------------------------------------+
bool PbSelect(int i)
  {
   g_si = i; g_sym = g_syms[i];
   g_pt = SymbolInfoDouble(g_sym, SYMBOL_POINT);
   return g_pt > 0;
  }

int OnInit()
  {
   string parts[];
   int k = StringSplit(Symbols, ',', parts), n = 0;
   ArrayResize(g_syms, k);
   for(int i = 0; i < k; i++)
     {
      string x = parts[i];
      StringTrimLeft(x); StringTrimRight(x);
      if(x == "") continue;
      if(!SymbolSelect(x, true)) { Print("Unknown symbol ", x); return INIT_PARAMETERS_INCORRECT; }
      g_syms[n++] = x;
     }
   if(n == 0) return INIT_PARAMETERS_INCORRECT;
   ArrayResize(g_syms, n);
%s   for(int i = 0; i < n; i++)
     {
      g_lastBar[i] = 0;
      if(!PbSelect(i)) return INIT_FAILED;
      int r = PbInitSymbol();
      if(r != INIT_SUCCEEDED) return r;
     }
   return INIT_SUCCEEDED;
  }

void OnDeinit(const int reason)
  {
   for(int i = 0; i < ArraySize(g_syms); i++) { PbSelect(i); PbDeinitSymbol(reason); }
  }

void OnTick()
  {
   for(int i = 0; i < ArraySize(g_syms); i++)
     {
      if(!PbSelect(i)) continue;
      trade.SetTypeFillingBySymbol(g_sym);
      PbTickSymbol();
     }
  }
//+------------------------------------------------------------------+
''' % resize
    return code.rstrip() + '\n' + loop


def mq4_call(ind, buf, sh):
    i, t = ind['id'], ind['type']
    TF4 = TF_ENUM[ind.get('tf') or ''] if ind.get('tf') else '0'
    P = lambda p: '%s_%s' % (i, p.capitalize())
    if t in ('SMA', 'EMA'):
        return 'iMA(NULL, %s, %s, 0, %s, PRICE_CLOSE, %s)' % (TF4, P('period'), 'MODE_SMA' if t == 'SMA' else 'MODE_EMA', sh)
    if t == 'RSI':
        return 'iRSI(NULL, %s, %s, PRICE_CLOSE, %s)' % (TF4, P('period'), sh)
    if t == 'CCI':
        return 'iCCI(NULL, %s, %s, PRICE_TYPICAL, %s)' % (TF4, P('period'), sh)
    if t == 'ATR':
        return 'iATR(NULL, %s, %s, %s)' % (TF4, P('period'), sh)
    if t == 'ADX':
        return 'iADX(NULL, %s, %s, PRICE_CLOSE, %s, %s)' % (TF4, P('period'), {'main': 'MODE_MAIN', 'plus': 'MODE_PLUSDI', 'minus': 'MODE_MINUSDI'}[buf], sh)
    if t == 'BANDS':
        return 'iBands(NULL, %s, %s, %s, 0, PRICE_CLOSE, %s, %s)' % (TF4, P('period'), P('dev'), {'middle': 'MODE_MAIN', 'upper': 'MODE_UPPER', 'lower': 'MODE_LOWER'}[buf], sh)
    if t == 'MACD':
        return 'iMACD(NULL, %s, %s, %s, %s, PRICE_CLOSE, %s, %s)' % (TF4, P('fast'), P('slow'), P('signal'), {'main': 'MODE_MAIN', 'signal': 'MODE_SIGNAL'}[buf], sh)
    if t == 'STOCH':
        return 'iStochastic(NULL, %s, %s, %s, %s, MODE_SMA, 0, %s, %s)' % (TF4, P('k'), P('d'), P('slowing'), {'k': 'MODE_MAIN', 'd': 'MODE_SIGNAL'}[buf], sh)
    if t == 'MOMENTUM':
        return 'iMomentum(NULL, %s, %s, PRICE_CLOSE, %s)' % (TF4, P('period'), sh)
    if t == 'SAR':
        return 'iSAR(NULL, %s, %s, %s, %s)' % (TF4, P('step'), P('max'), sh)
    if t == 'ICHIMOKU':
        return 'iIchimoku(NULL, %s, %s, %s, %s, %s, %s)' % (TF4, P('tenkan'), P('kijun'), P('senkou'),
                                                       {'tenkan': 'MODE_TENKANSEN', 'kijun': 'MODE_KIJUNSEN', 'span_a': 'MODE_SENKOUSPANA', 'span_b': 'MODE_SENKOUSPANB'}[buf], sh)
    raise SpecError('no MQL4 mapping for %s' % t)


def _f(v):
    v = float(v)
    return ('%.6f' % v).rstrip('0').rstrip('.') if v != int(v) else '%d.0' % int(v)


def _descr(spec):
    s = '%s %s %s' % (spec['symbol'], spec['timeframe'], spec['direction'])
    return s.replace('"', "'")


TEMPLATE = r'''//+------------------------------------------------------------------+
//| {name}.mq5
//| Generated by Strata from a strategy spec ({descr})
//| Rules are read on closed bars only. Market checks: volume limits,
//| margin, stops level, filling mode, trade permission.
//+------------------------------------------------------------------+
#property copyright "{name}"
#property link      "https://www.mql5.com"
#property version   "1.00"
#property description "{descr}. Signals on closed bars, server-side SL/TP."
{tradelib}

input group "=== Indicators ==="
{ind_inputs}

input group "=== Rule levels ==="
{lit_inputs}

input group "=== Filters ==="
input int    HourFrom       = {hf};      // Trade from this server hour
input int    HourTo         = {ht};      // ... until this server hour (24 = end of day)
input bool   TradeSun       = {d[0]};
input bool   TradeMon       = {d[1]};
input bool   TradeTue       = {d[2]};
input bool   TradeWed       = {d[3]};
input bool   TradeThu       = {d[4]};
input bool   TradeFri       = {d[5]};
input bool   TradeSat       = {d[6]};
input int    MaxSpreadPts   = {maxspr};      // Skip entries above this spread, points (0 = off)

input group "=== Exit ==="
input int    SLMode         = {slm};      // Stop: 0 none, 1 ATR x, 2 points, 3 % of price
input double SLValue        = {slv};
input int    TPMode         = {tpm};      // Take: 0 none, 1 ATR x, 2 points, 3 % of price, 4 x stop (RR)
input double TPValue        = {tpv};
input double TrailATR       = {trv};      // Trailing stop distance, ATR x (0 = off)
input double TrailStartATR  = {trs};      // Start trailing after this profit, ATR x
input double BreakevenATR   = {be};      // Move stop to entry after this profit, ATR x (0 = off)
input int    MaxBars        = {maxbars};        // Close after this many bars (0 = off)
input bool   ExitOnOpposite = {opp};    // Close on the opposite signal
input int    FridayCloseHour= {fri};        // Close everything on Friday from this hour (0 = off)
input int    ExitAtrPeriod  = {atrp};       // ATR period for stops and trailing
input int    SignalDelay    = 0;        // Read the rules this many bars later (robustness test; keep 0)
input double PartialRR      = {prr};      // Close part of the position at this profit, x initial stop (0 = off)
input double PartialPct     = {ppct};     // ... this % of the volume
input bool   PartialToBE    = {pbe};    // ... and move the stop to entry

input group "=== Entry order ==="
input int    EntryType      = {etype};        // 0 market, 1 stop order, 2 limit order
input int    EntryMode      = {emode};        // Pending level: 1 close +/- ATR x EntryValue, 2 high/low of EntryBars bars
input double EntryValue     = {evalue};
input int    EntryBars      = {ebars};
input int    EntryExpiryBars= {eexp};        // Delete an unfilled pending order after this many bars

input group "=== Money ==="
input double FixedLots      = {lots};    // Lot when RiskPercent = 0
input double RiskPercent    = {risk};      // Risk % of balance per trade (needs a stop)
input long   MagicNumber    = {magic};

{tradeclass}   trade;
datetime g_lastBar = 0;
int      h_exitAtr = INVALID_HANDLE;
{handles}

//+------------------------------------------------------------------+
double V(int h, int buf, int shift)
  {{
   double a[1];
   if(h == INVALID_HANDLE || CopyBuffer(h, buf, shift, 1, a) != 1) return EMPTY_VALUE;
   return a[0];
  }}
bool Ok(double a, double b) {{ return a != EMPTY_VALUE && b != EMPTY_VALUE; }}
// Donchian: highest high / lowest low of the n bars BEFORE bar 'shift' (so close > DonHi = breakout)
double DonHi(int n, int shift, ENUM_TIMEFRAMES tf = PERIOD_CURRENT) {{ int i = iHighest(_Symbol, tf, MODE_HIGH, n, shift + 1); return i < 0 ? EMPTY_VALUE : iHigh(_Symbol, tf, i); }}
double DonLo(int n, int shift, ENUM_TIMEFRAMES tf = PERIOD_CURRENT) {{ int i = iLowest(_Symbol, tf, MODE_LOW, n, shift + 1); return i < 0 ? EMPTY_VALUE : iLow(_Symbol, tf, i); }}
double DonMid(int n, int shift, ENUM_TIMEFRAMES tf = PERIOD_CURRENT) {{ double h = DonHi(n, shift, tf), l = DonLo(n, shift, tf); return (h == EMPTY_VALUE || l == EMPTY_VALUE) ? EMPTY_VALUE : (h + l) / 2.0; }}
double KelV(int hm, int ha, double mult, int k, int shift) {{ double m = V(hm, 0, shift), a = V(ha, 0, shift); if(m == EMPTY_VALUE || a == EMPTY_VALUE) return EMPTY_VALUE; return m + k * mult * a; }}
// classic daily pivots from the day BEFORE the chart bar 'shift'
double PivotV(int kind, int shift)
  {{
   datetime t = iTime(_Symbol, PERIOD_CURRENT, shift);
   if(t == 0) return EMPTY_VALUE;
   int d = iBarShift(_Symbol, PERIOD_D1, t) + 1;
   double h = iHigh(_Symbol, PERIOD_D1, d), l = iLow(_Symbol, PERIOD_D1, d), c = iClose(_Symbol, PERIOD_D1, d);
   if(h == 0 || l == 0) return EMPTY_VALUE;
   double p = (h + l + c) / 3.0;
   switch(kind) {{ case 0: return p; case 1: return 2 * p - l; case 2: return 2 * p - h; case 3: return p + (h - l); default: return p - (h - l); }}
  }}
// high/low of today's [from, to) session on the chart timeframe; EMPTY until the window has closed
double SessV(int from, int to, int kind, int shift)
  {{
   datetime t = iTime(_Symbol, PERIOD_CURRENT, shift);
   if(t == 0 || to <= from) return EMPTY_VALUE;
   datetime day = t - t % 86400, a = day + from * 3600, b = day + to * 3600;
   if(t + PeriodSeconds(PERIOD_CURRENT) <= b) return EMPTY_VALUE;
   int i0 = iBarShift(_Symbol, PERIOD_CURRENT, b - 1), i1 = iBarShift(_Symbol, PERIOD_CURRENT, a);
   if(i0 < 0 || i1 < i0 || iTime(_Symbol, PERIOD_CURRENT, i1) < a) return EMPTY_VALUE;
   int n = i1 - i0 + 1;
   int k = kind == 0 ? iHighest(_Symbol, PERIOD_CURRENT, MODE_HIGH, n, i0) : iLowest(_Symbol, PERIOD_CURRENT, MODE_LOW, n, i0);
   if(k < 0) return EMPTY_VALUE;
   return kind == 0 ? iHigh(_Symbol, PERIOD_CURRENT, k) : iLow(_Symbol, PERIOD_CURRENT, k);
  }}
double CandleV(ENUM_TIMEFRAMES tf, int kind, int s)
  {{
   double o = iOpen(_Symbol, tf, s), c = iClose(_Symbol, tf, s), h = iHigh(_Symbol, tf, s), l = iLow(_Symbol, tf, s);
   double o2 = iOpen(_Symbol, tf, s + 1), c2 = iClose(_Symbol, tf, s + 1), h2 = iHigh(_Symbol, tf, s + 1), l2 = iLow(_Symbol, tf, s + 1);
   if(o == 0 || o2 == 0) return EMPTY_VALUE;
   double body = MathAbs(c - o), up = h - MathMax(o, c), dn = MathMin(o, c) - l;
   switch(kind)
     {{
      case 0: if(c > o && c2 < o2 && c >= o2 && o <= c2) return 1; if(c < o && c2 > o2 && c <= o2 && o >= c2) return -1; return 0;
      case 1: if(dn >= 2 * body && up <= body && dn > 0) return 1; if(up >= 2 * body && dn <= body && up > 0) return -1; return 0;
      case 2: if(h < h2 && l > l2) return c >= o ? 1 : -1; return 0;
     }}
   return c > o ? 1 : (c < o ? -1 : 0);
  }}

{customs}

//+------------------------------------------------------------------+
int OnInit()
  {{
{init}
   h_exitAtr = iATR(_Symbol, PERIOD_CURRENT, ExitAtrPeriod);
   if(h_exitAtr == INVALID_HANDLE) return INIT_FAILED;
   if(RiskPercent > 0 && SLMode == 0) {{ Print("RiskPercent needs a stop loss (SLMode > 0)"); return INIT_PARAMETERS_INCORRECT; }}
   trade.SetExpertMagicNumber(MagicNumber);
   trade.SetDeviationInPoints(20);
   trade.SetTypeFillingBySymbol(_Symbol);
   return INIT_SUCCEEDED;
  }}

void OnDeinit(const int reason)
  {{
{release}
   if(h_exitAtr != INVALID_HANDLE) IndicatorRelease(h_exitAtr);
  }}

//+------------------------------------------------------------------+
bool DayAllowed(int dow)
  {{
   switch(dow)
     {{
      case 0: return TradeSun; case 1: return TradeMon; case 2: return TradeTue; case 3: return TradeWed;
      case 4: return TradeThu; case 5: return TradeFri; default: return TradeSat;
     }}
  }}

bool TimeAllowed()
  {{
   MqlDateTime t; TimeToStruct(TimeCurrent(), t);
   if(!DayAllowed(t.day_of_week)) return false;
   if(FridayCloseHour > 0 && t.day_of_week == 5 && t.hour >= FridayCloseHour) return false;
   if(HourFrom == HourTo || (HourFrom == 0 && HourTo >= 24)) return true;
   if(HourFrom < HourTo) return t.hour >= HourFrom && t.hour < HourTo;
   return t.hour >= HourFrom || t.hour < HourTo;   // window across midnight
  }}

int PendCount()
  {{
   int n = 0;
   for(int i = OrdersTotal() - 1; i >= 0; i--)
     {{
      ulong tk = OrderGetTicket(i);
      if(tk != 0 && OrderGetString(ORDER_SYMBOL) == _Symbol && OrderGetInteger(ORDER_MAGIC) == MagicNumber) n++;
     }}
   return n;
  }}

void DeletePending(bool expiredOnly)
  {{
   for(int i = OrdersTotal() - 1; i >= 0; i--)
     {{
      ulong tk = OrderGetTicket(i);
      if(tk == 0 || OrderGetString(ORDER_SYMBOL) != _Symbol || OrderGetInteger(ORDER_MAGIC) != MagicNumber) continue;
      if(expiredOnly && iBarShift(_Symbol, PERIOD_CURRENT, (datetime)OrderGetInteger(ORDER_TIME_SETUP)) < EntryExpiryBars) continue;
      trade.OrderDelete(tk);
     }}
  }}

ulong g_partDone[];
bool PartDone(ulong tk) {{ for(int i = 0; i < ArraySize(g_partDone); i++) if(g_partDone[i] == tk) return true; return false; }}

int PosCount(int &dir)
  {{
   int n = 0; dir = 0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {{
      ulong tk = PositionGetTicket(i);
      if(tk == 0 || PositionGetString(POSITION_SYMBOL) != _Symbol || PositionGetInteger(POSITION_MAGIC) != MagicNumber) continue;
      n++;
      dir = PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY ? 1 : -1;
     }}
   return n;
  }}

void CloseAll()
  {{
   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {{
      ulong tk = PositionGetTicket(i);
      if(tk == 0 || PositionGetString(POSITION_SYMBOL) != _Symbol || PositionGetInteger(POSITION_MAGIC) != MagicNumber) continue;
      trade.PositionClose(tk);
     }}
  }}

double StopDistance(double price, double atr)
  {{
   switch(SLMode)
     {{
      case 1: return SLValue * atr;
      case 2: return SLValue * _Point;
      case 3: return price * SLValue / 100.0;
     }}
   return 0;
  }}

double TakeDistance(double price, double atr, double sld)
  {{
   switch(TPMode)
     {{
      case 1: return TPValue * atr;
      case 2: return TPValue * _Point;
      case 3: return price * TPValue / 100.0;
      case 4: return TPValue * sld;
     }}
   return 0;
  }}

double NormalizeLots(double lots)
  {{
   double mn = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN), mx = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX);
   double st = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP);
   if(st <= 0) st = 0.01;
   lots = MathFloor(lots / st + 1e-9) * st;
   if(lots < mn) lots = mn;
   if(lots > mx) lots = mx;
   return NormalizeDouble(lots, 2);
  }}

double LotsFor(double sld)
  {{
   if(RiskPercent <= 0 || sld <= 0) return NormalizeLots(FixedLots);
   double tv = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_VALUE), ts = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   if(tv <= 0 || ts <= 0) return NormalizeLots(FixedLots);
   double risk = AccountInfoDouble(ACCOUNT_BALANCE) * RiskPercent / 100.0;
   double perLot = sld / ts * tv;
   if(perLot <= 0) return NormalizeLots(FixedLots);
   return NormalizeLots(risk / perLot);
  }}

bool MarginOk(ENUM_ORDER_TYPE type, double lots, double price)
  {{
   double m = 0;
   if(!OrderCalcMargin(type, _Symbol, lots, price, m)) return false;
   return m < AccountInfoDouble(ACCOUNT_MARGIN_FREE) * 0.9;
  }}

void Open(int dir)
  {{
   if(SymbolInfoInteger(_Symbol, SYMBOL_TRADE_MODE) == SYMBOL_TRADE_MODE_DISABLED) return;
   if(!TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) && !MQLInfoInteger(MQL_TESTER)) return;
   MqlTick tk;
   if(!SymbolInfoTick(_Symbol, tk)) return;
   if(MaxSpreadPts > 0 && (tk.ask - tk.bid) / _Point > MaxSpreadPts) return;
   double atr = V(h_exitAtr, 0, 1);
   if(atr == EMPTY_VALUE || atr <= 0) return;
   double price = dir > 0 ? tk.ask : tk.bid;
   if(EntryType > 0)
     {{
      double ref = iClose(_Symbol, PERIOD_CURRENT, 1), lvl;
      bool stop = EntryType == 1;
      if(EntryMode == 2)
        {{
         int k = (dir > 0) == stop ? iHighest(_Symbol, PERIOD_CURRENT, MODE_HIGH, EntryBars, 1) : iLowest(_Symbol, PERIOD_CURRENT, MODE_LOW, EntryBars, 1);
         if(k < 0) return;
         lvl = (dir > 0) == stop ? iHigh(_Symbol, PERIOD_CURRENT, k) + _Point : iLow(_Symbol, PERIOD_CURRENT, k) - _Point;
        }}
      else
         lvl = ref + ((dir > 0) == stop ? 1 : -1) * EntryValue * atr;
      price = lvl;
     }}
   double sld = StopDistance(price, atr), tpd = TakeDistance(price, atr, sld);
   double minD = (SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL) + 2) * _Point;
   if(sld > 0 && sld < minD) sld = minD;
   if(tpd > 0 && tpd < minD) tpd = minD;
   int dg = (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS);
   double sl = sld > 0 ? NormalizeDouble(price - dir * sld, dg) : 0;
   double tp = tpd > 0 ? NormalizeDouble(price + dir * tpd, dg) : 0;
   double lots = LotsFor(sld);
   ENUM_ORDER_TYPE ot = dir > 0 ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
   if(!MarginOk(ot, lots, price)) return;
   if(EntryType > 0)
     {{
      double lvlMin = (SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL) + 1) * _Point;
      price = NormalizeDouble(price, dg);
      if(EntryType == 1 && (dir > 0 ? price <= tk.ask + lvlMin : price >= tk.bid - lvlMin)) return;   // already through the level
      if(EntryType == 2 && (dir > 0 ? price >= tk.bid - lvlMin : price <= tk.ask + lvlMin)) return;
      if(EntryType == 1) {{ if(dir > 0) trade.BuyStop(lots, price, _Symbol, sl, tp, ORDER_TIME_GTC, 0, "{name}"); else trade.SellStop(lots, price, _Symbol, sl, tp, ORDER_TIME_GTC, 0, "{name}"); }}
      else               {{ if(dir > 0) trade.BuyLimit(lots, price, _Symbol, sl, tp, ORDER_TIME_GTC, 0, "{name}"); else trade.SellLimit(lots, price, _Symbol, sl, tp, ORDER_TIME_GTC, 0, "{name}"); }}
      return;
     }}
   if(dir > 0) trade.Buy(lots, _Symbol, price, sl, tp, "{name}");
   else        trade.Sell(lots, _Symbol, price, sl, tp, "{name}");
  }}

void Manage()
  {{
   double atr = V(h_exitAtr, 0, 1);
   MqlDateTime t; TimeToStruct(TimeCurrent(), t);
   bool friday = FridayCloseHour > 0 && t.day_of_week == 5 && t.hour >= FridayCloseHour;
   int dg = (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS);
   double minD = (SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL) + 2) * _Point;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {{
      ulong tk = PositionGetTicket(i);
      if(tk == 0 || PositionGetString(POSITION_SYMBOL) != _Symbol || PositionGetInteger(POSITION_MAGIC) != MagicNumber) continue;
      if(friday) {{ trade.PositionClose(tk); continue; }}
      if(MaxBars > 0)
        {{
         int held = iBarShift(_Symbol, PERIOD_CURRENT, (datetime)PositionGetInteger(POSITION_TIME));
         if(held >= MaxBars) {{ trade.PositionClose(tk); continue; }}
        }}
      bool buy = PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY;
      double op = PositionGetDouble(POSITION_PRICE_OPEN), sl = PositionGetDouble(POSITION_SL), tp = PositionGetDouble(POSITION_TP);
      double px = buy ? SymbolInfoDouble(_Symbol, SYMBOL_BID) : SymbolInfoDouble(_Symbol, SYMBOL_ASK);
      double prof = buy ? px - op : op - px;
      if(PartialRR > 0 && !PartDone(tk))
        {{
         double atrE = V(h_exitAtr, 0, iBarShift(_Symbol, PERIOD_CURRENT, (datetime)PositionGetInteger(POSITION_TIME)) + 1);
         double risk = atrE != EMPTY_VALUE ? StopDistance(op, atrE) : 0;
         if(risk > 0 && prof >= PartialRR * risk)
           {{
            double vol = PositionGetDouble(POSITION_VOLUME), part = NormalizeLots(vol * PartialPct / 100.0);
            int n = ArraySize(g_partDone); ArrayResize(g_partDone, n + 1); g_partDone[n] = tk;
            if(part < vol && trade.PositionClosePartial(tk, part) && PartialToBE)
               trade.PositionModify(tk, NormalizeDouble(buy ? op + _Point : op - _Point, dg), tp);
            continue;
           }}
        }}
      if(atr == EMPTY_VALUE || atr <= 0 || (TrailATR <= 0 && BreakevenATR <= 0)) continue;
      double nsl = sl;
      if(BreakevenATR > 0 && prof >= BreakevenATR * atr)
        {{
         double be = buy ? op + _Point : op - _Point;
         if(buy ? (sl == 0 || be > nsl) : (sl == 0 || be < nsl)) nsl = be;
        }}
      if(TrailATR > 0 && prof >= TrailStartATR * atr)
        {{
         double tr = buy ? px - TrailATR * atr : px + TrailATR * atr;
         if(buy ? (nsl == 0 || tr > nsl) : (nsl == 0 || tr < nsl)) nsl = tr;
        }}
      nsl = NormalizeDouble(nsl, dg);
      if(nsl == sl || MathAbs(nsl - sl) < 0.1 * atr && sl != 0) continue;  // move in steps, not every tick
      if(MathAbs(px - nsl) < minD) continue;
      trade.PositionModify(tk, nsl, tp);
     }}
  }}

//+------------------------------------------------------------------+
int Signal()
  {{
   bool L = {long_c};
   bool S = {short_c};
   if(L && !S) return 1;
   if(S && !L) return -1;
   return 0;
  }}

bool ExitLong()  {{ return {exit_l}; }}
bool ExitShort() {{ return {exit_s}; }}

void OnTick()
  {{
   Manage();
   datetime bt = iTime(_Symbol, PERIOD_CURRENT, 0);
   if(bt == g_lastBar) return;
   g_lastBar = bt;
   if(EntryType > 0) DeletePending(true);
   int sig = Signal();
   int dir = 0;
   int n = PosCount(dir);
   if(n > 0 && ((dir > 0 && ExitLong()) || (dir < 0 && ExitShort()))) {{ CloseAll(); n = PosCount(dir); }}
   if(n > 0 && ExitOnOpposite && sig != 0 && sig != dir) {{ CloseAll(); n = PosCount(dir); }}
   if(sig == 0 || n > 0 || !TimeAllowed()) return;
   if(EntryType > 0) {{ if(PendCount() > 0) DeletePending(false); }}
   Open(sig);
  }}
//+------------------------------------------------------------------+
'''


TEMPLATE4 = r'''//+------------------------------------------------------------------+
//| {name}.mq4
//| Generated by Strata from a strategy spec ({descr})
//| Rules are read on closed bars only. Market checks: volume limits,
//| free margin, stops level, trade permission.
//+------------------------------------------------------------------+
#property copyright "{name}"
#property link      "https://www.mql5.com"
#property version   "1.00"
#property description "{descr}. Signals on closed bars, server-side SL/TP."
#property strict

input string _g1 = "=== Indicators ===";
{ind_inputs}

input string _g2 = "=== Rule levels ===";
{lit_inputs}

input string _g3 = "=== Filters ===";
input int    HourFrom       = {hf};
input int    HourTo         = {ht};
input bool   TradeSun       = {d[0]};
input bool   TradeMon       = {d[1]};
input bool   TradeTue       = {d[2]};
input bool   TradeWed       = {d[3]};
input bool   TradeThu       = {d[4]};
input bool   TradeFri       = {d[5]};
input bool   TradeSat       = {d[6]};
input int    MaxSpreadPts   = {maxspr};

input string _g4 = "=== Exit ===";
input int    SLMode         = {slm};      // Stop: 0 none, 1 ATR x, 2 points, 3 % of price
input double SLValue        = {slv};
input int    TPMode         = {tpm};      // Take: 0 none, 1 ATR x, 2 points, 3 % of price, 4 x stop (RR)
input double TPValue        = {tpv};
input double TrailATR       = {trv};
input double TrailStartATR  = {trs};
input double BreakevenATR   = {be};
input int    MaxBars        = {maxbars};
input bool   ExitOnOpposite = {opp};
input int    FridayCloseHour= {fri};
input int    ExitAtrPeriod  = {atrp};
input int    SignalDelay    = 0;
input double PartialRR      = {prr};
input double PartialPct     = {ppct};
input bool   PartialToBE    = {pbe};
input int    EntryType      = {etype};        // 0 market, 1 stop order, 2 limit order
input int    EntryMode      = {emode};        // 1 close +/- ATR x EntryValue, 2 high/low of EntryBars bars
input double EntryValue     = {evalue};
input int    EntryBars      = {ebars};
input int    EntryExpiryBars= {eexp};

input string _g5 = "=== Money ===";
input double FixedLots      = {lots};
input double RiskPercent    = {risk};
input int    MagicNumber    = {magic};

datetime g_lastBar = 0;

bool Ok(double a, double b) {{ return a != EMPTY_VALUE && b != EMPTY_VALUE; }}
double DonHi(int n, int shift, int tf = 0) {{ int i = iHighest(NULL, tf, MODE_HIGH, n, shift + 1); return i < 0 ? EMPTY_VALUE : iHigh(NULL, tf, i); }}
double DonLo(int n, int shift, int tf = 0) {{ int i = iLowest(NULL, tf, MODE_LOW, n, shift + 1); return i < 0 ? EMPTY_VALUE : iLow(NULL, tf, i); }}
double DonMid(int n, int shift, int tf = 0) {{ double h = DonHi(n, shift, tf), l = DonLo(n, shift, tf); return (h == EMPTY_VALUE || l == EMPTY_VALUE) ? EMPTY_VALUE : (h + l) / 2.0; }}
double KelV(int tf, int period, double mult, int k, int shift) {{ return iMA(NULL, tf, period, 0, MODE_EMA, PRICE_CLOSE, shift) + k * mult * iATR(NULL, tf, period, shift); }}
double PivotV(int kind, int shift)
  {{
   datetime t = iTime(NULL, 0, shift);
   if(t == 0) return EMPTY_VALUE;
   int d = iBarShift(NULL, PERIOD_D1, t) + 1;
   double h = iHigh(NULL, PERIOD_D1, d), l = iLow(NULL, PERIOD_D1, d), c = iClose(NULL, PERIOD_D1, d);
   if(h == 0 || l == 0) return EMPTY_VALUE;
   double p = (h + l + c) / 3.0;
   switch(kind) {{ case 0: return p; case 1: return 2 * p - l; case 2: return 2 * p - h; case 3: return p + (h - l); default: return p - (h - l); }}
  }}
double SessV(int from, int to, int kind, int shift)
  {{
   datetime t = iTime(NULL, 0, shift);
   if(t == 0 || to <= from) return EMPTY_VALUE;
   datetime day = t - t % 86400, a = day + from * 3600, b = day + to * 3600;
   if(t + PeriodSeconds() <= b) return EMPTY_VALUE;
   int i0 = iBarShift(NULL, 0, b - 1), i1 = iBarShift(NULL, 0, a);
   if(i0 < 0 || i1 < i0 || iTime(NULL, 0, i1) < a) return EMPTY_VALUE;
   int n = i1 - i0 + 1;
   int k = kind == 0 ? iHighest(NULL, 0, MODE_HIGH, n, i0) : iLowest(NULL, 0, MODE_LOW, n, i0);
   if(k < 0) return EMPTY_VALUE;
   return kind == 0 ? iHigh(NULL, 0, k) : iLow(NULL, 0, k);
  }}
double CandleV(int tf, int kind, int s)
  {{
   double o = iOpen(NULL, tf, s), c = iClose(NULL, tf, s), h = iHigh(NULL, tf, s), l = iLow(NULL, tf, s);
   double o2 = iOpen(NULL, tf, s + 1), c2 = iClose(NULL, tf, s + 1), h2 = iHigh(NULL, tf, s + 1), l2 = iLow(NULL, tf, s + 1);
   if(o == 0 || o2 == 0) return EMPTY_VALUE;
   double body = MathAbs(c - o), up = h - MathMax(o, c), dn = MathMin(o, c) - l;
   switch(kind)
     {{
      case 0: if(c > o && c2 < o2 && c >= o2 && o <= c2) return 1; if(c < o && c2 > o2 && c <= o2 && o >= c2) return -1; return 0;
      case 1: if(dn >= 2 * body && up <= body && dn > 0) return 1; if(up >= 2 * body && dn <= body && up > 0) return -1; return 0;
      case 2: if(h < h2 && l > l2) return c >= o ? 1 : -1; return 0;
     }}
   return c > o ? 1 : (c < o ? -1 : 0);
  }}

{customs}

int OnInit()
  {{
   if(RiskPercent > 0 && SLMode == 0) {{ Print("RiskPercent needs a stop loss (SLMode > 0)"); return INIT_PARAMETERS_INCORRECT; }}
   return INIT_SUCCEEDED;
  }}

bool DayAllowed(int dow)
  {{
   switch(dow)
     {{
      case 0: return TradeSun; case 1: return TradeMon; case 2: return TradeTue; case 3: return TradeWed;
      case 4: return TradeThu; case 5: return TradeFri; default: return TradeSat;
     }}
  }}

bool TimeAllowed()
  {{
   int dow = TimeDayOfWeek(TimeCurrent()), hr = TimeHour(TimeCurrent());
   if(!DayAllowed(dow)) return false;
   if(FridayCloseHour > 0 && dow == 5 && hr >= FridayCloseHour) return false;
   if(HourFrom == HourTo || (HourFrom == 0 && HourTo >= 24)) return true;
   if(HourFrom < HourTo) return hr >= HourFrom && hr < HourTo;
   return hr >= HourFrom || hr < HourTo;
  }}

int PendCount()
  {{
   int n = 0;
   for(int i = OrdersTotal() - 1; i >= 0; i--)
     {{
      if(!OrderSelect(i, SELECT_BY_POS, MODE_TRADES)) continue;
      if(OrderSymbol() == Symbol() && OrderMagicNumber() == MagicNumber && OrderType() > OP_SELL) n++;
     }}
   return n;
  }}

void DeletePending(bool expiredOnly)
  {{
   for(int i = OrdersTotal() - 1; i >= 0; i--)
     {{
      if(!OrderSelect(i, SELECT_BY_POS, MODE_TRADES)) continue;
      if(OrderSymbol() != Symbol() || OrderMagicNumber() != MagicNumber || OrderType() <= OP_SELL) continue;
      if(expiredOnly && iBarShift(NULL, 0, OrderOpenTime()) < EntryExpiryBars) continue;
      if(!OrderDelete(OrderTicket())) Print("delete failed: ", GetLastError());
     }}
  }}

int PosCount(int &dir)
  {{
   int n = 0; dir = 0;
   for(int i = OrdersTotal() - 1; i >= 0; i--)
     {{
      if(!OrderSelect(i, SELECT_BY_POS, MODE_TRADES)) continue;
      if(OrderSymbol() != Symbol() || OrderMagicNumber() != MagicNumber || OrderType() > OP_SELL) continue;
      n++;
      dir = OrderType() == OP_BUY ? 1 : -1;
     }}
   return n;
  }}

void CloseAll()
  {{
   for(int i = OrdersTotal() - 1; i >= 0; i--)
     {{
      if(!OrderSelect(i, SELECT_BY_POS, MODE_TRADES)) continue;
      if(OrderSymbol() != Symbol() || OrderMagicNumber() != MagicNumber || OrderType() > OP_SELL) continue;
      RefreshRates();
      if(!OrderClose(OrderTicket(), OrderLots(), OrderType() == OP_BUY ? Bid : Ask, 20, clrNONE))
         Print("close failed: ", GetLastError());
     }}
  }}

double StopDistance(double price, double atr)
  {{
   switch(SLMode) {{ case 1: return SLValue * atr; case 2: return SLValue * Point; case 3: return price * SLValue / 100.0; }}
   return 0;
  }}

double TakeDistance(double price, double atr, double sld)
  {{
   switch(TPMode) {{ case 1: return TPValue * atr; case 2: return TPValue * Point; case 3: return price * TPValue / 100.0; case 4: return TPValue * sld; }}
   return 0;
  }}

double NormalizeLots(double lots)
  {{
   double mn = MarketInfo(Symbol(), MODE_MINLOT), mx = MarketInfo(Symbol(), MODE_MAXLOT), st = MarketInfo(Symbol(), MODE_LOTSTEP);
   if(st <= 0) st = 0.01;
   lots = MathFloor(lots / st + 1e-9) * st;
   if(lots < mn) lots = mn;
   if(lots > mx) lots = mx;
   return NormalizeDouble(lots, 2);
  }}

double LotsFor(double sld)
  {{
   if(RiskPercent <= 0 || sld <= 0) return NormalizeLots(FixedLots);
   double tv = MarketInfo(Symbol(), MODE_TICKVALUE), ts = MarketInfo(Symbol(), MODE_TICKSIZE);
   if(tv <= 0 || ts <= 0) return NormalizeLots(FixedLots);
   return NormalizeLots(AccountBalance() * RiskPercent / 100.0 / (sld / ts * tv));
  }}

void Open(int dir)
  {{
   if(!IsTradeAllowed() && !IsTesting()) return;
   RefreshRates();
   if(MaxSpreadPts > 0 && (Ask - Bid) / Point > MaxSpreadPts) return;
   double atr = iATR(NULL, 0, ExitAtrPeriod, 1);
   if(atr <= 0) return;
   double price = dir > 0 ? Ask : Bid;
   if(EntryType > 0)
     {{
      bool stop = EntryType == 1;
      if(EntryMode == 2)
        {{
         int k = (dir > 0) == stop ? iHighest(NULL, 0, MODE_HIGH, EntryBars, 1) : iLowest(NULL, 0, MODE_LOW, EntryBars, 1);
         if(k < 0) return;
         price = (dir > 0) == stop ? iHigh(NULL, 0, k) + Point : iLow(NULL, 0, k) - Point;
        }}
      else
         price = iClose(NULL, 0, 1) + ((dir > 0) == stop ? 1 : -1) * EntryValue * atr;
     }}
   double sld = StopDistance(price, atr), tpd = TakeDistance(price, atr, sld);
   double minD = (MarketInfo(Symbol(), MODE_STOPLEVEL) + 2) * Point;
   if(sld > 0 && sld < minD) sld = minD;
   if(tpd > 0 && tpd < minD) tpd = minD;
   double sl = sld > 0 ? NormalizeDouble(price - dir * sld, Digits) : 0;
   double tp = tpd > 0 ? NormalizeDouble(price + dir * tpd, Digits) : 0;
   double lots = LotsFor(sld);
   int type = dir > 0 ? OP_BUY : OP_SELL;
   if(EntryType > 0)
     {{
      double lvlMin = (MarketInfo(Symbol(), MODE_STOPLEVEL) + 1) * Point;
      price = NormalizeDouble(price, Digits);
      if(EntryType == 1 && (dir > 0 ? price <= Ask + lvlMin : price >= Bid - lvlMin)) return;
      if(EntryType == 2 && (dir > 0 ? price >= Bid - lvlMin : price <= Ask + lvlMin)) return;
      type = EntryType == 1 ? (dir > 0 ? OP_BUYSTOP : OP_SELLSTOP) : (dir > 0 ? OP_BUYLIMIT : OP_SELLLIMIT);
     }}
   if(AccountFreeMarginCheck(Symbol(), dir > 0 ? OP_BUY : OP_SELL, lots) <= 0 || GetLastError() == 134) return;   // 134 = not enough money
   if(OrderSend(Symbol(), type, lots, price, 20, sl, tp, "{name}", MagicNumber, 0, clrNONE) < 0)
      Print("order failed: ", GetLastError());
  }}

void Manage()
  {{
   double atr = iATR(NULL, 0, ExitAtrPeriod, 1);
   bool friday = FridayCloseHour > 0 && TimeDayOfWeek(TimeCurrent()) == 5 && TimeHour(TimeCurrent()) >= FridayCloseHour;
   double minD = (MarketInfo(Symbol(), MODE_STOPLEVEL) + 2) * Point;
   for(int i = OrdersTotal() - 1; i >= 0; i--)
     {{
      if(!OrderSelect(i, SELECT_BY_POS, MODE_TRADES)) continue;
      if(OrderSymbol() != Symbol() || OrderMagicNumber() != MagicNumber || OrderType() > OP_SELL) continue;
      bool buy = OrderType() == OP_BUY;
      RefreshRates();
      double px = buy ? Bid : Ask;
      if(friday || (MaxBars > 0 && iBarShift(NULL, 0, OrderOpenTime()) >= MaxBars))
        {{
         if(!OrderClose(OrderTicket(), OrderLots(), px, 20, clrNONE)) Print("close failed: ", GetLastError());
         continue;
        }}
      double op = OrderOpenPrice(), sl = OrderStopLoss(), nsl = sl;
      double prof = buy ? px - op : op - px;
      if(PartialRR > 0 && StringFind(OrderComment(), "from #") < 0)
        {{
         double atrE = iATR(NULL, 0, ExitAtrPeriod, iBarShift(NULL, 0, OrderOpenTime()) + 1);
         double risk = StopDistance(op, atrE);
         if(risk > 0 && prof >= PartialRR * risk)
           {{
            double part = NormalizeLots(OrderLots() * PartialPct / 100.0);
            int tkt = OrderTicket();
            if(part < OrderLots() && OrderClose(tkt, part, px, 20, clrNONE) && PartialToBE)
              {{
               for(int j = OrdersTotal() - 1; j >= 0; j--)
                  if(OrderSelect(j, SELECT_BY_POS, MODE_TRADES) && StringFind(OrderComment(), "from #" + IntegerToString(tkt)) >= 0)
                     if(!OrderModify(OrderTicket(), OrderOpenPrice(), NormalizeDouble(buy ? op + Point : op - Point, Digits), OrderTakeProfit(), 0, clrNONE)) Print("modify failed: ", GetLastError());
              }}
            continue;
           }}
        }}
      if(atr <= 0 || (TrailATR <= 0 && BreakevenATR <= 0)) continue;
      if(BreakevenATR > 0 && prof >= BreakevenATR * atr)
        {{
         double be = buy ? op + Point : op - Point;
         if(buy ? (sl == 0 || be > nsl) : (sl == 0 || be < nsl)) nsl = be;
        }}
      if(TrailATR > 0 && prof >= TrailStartATR * atr)
        {{
         double tr = buy ? px - TrailATR * atr : px + TrailATR * atr;
         if(buy ? (nsl == 0 || tr > nsl) : (nsl == 0 || tr < nsl)) nsl = tr;
        }}
      nsl = NormalizeDouble(nsl, Digits);
      if(nsl == sl || (MathAbs(nsl - sl) < 0.1 * atr && sl != 0)) continue;
      if(MathAbs(px - nsl) < minD) continue;
      if(!OrderModify(OrderTicket(), op, nsl, OrderTakeProfit(), 0, clrNONE)) Print("modify failed: ", GetLastError());
     }}
  }}

int Signal()
  {{
   bool L = {long_c};
   bool S = {short_c};
   if(L && !S) return 1;
   if(S && !L) return -1;
   return 0;
  }}

bool ExitLong()  {{ return {exit_l}; }}
bool ExitShort() {{ return {exit_s}; }}

void OnTick()
  {{
   Manage();
   if(Time[0] == g_lastBar) return;
   g_lastBar = Time[0];
   if(EntryType > 0) DeletePending(true);
   int sig = Signal();
   int dir = 0;
   int n = PosCount(dir);
   if(n > 0 && ((dir > 0 && ExitLong()) || (dir < 0 && ExitShort()))) {{ CloseAll(); n = PosCount(dir); }}
   if(n > 0 && ExitOnOpposite && sig != 0 && sig != dir) {{ CloseAll(); n = PosCount(dir); }}
   if(sig == 0 || n > 0 || !TimeAllowed()) return;
   if(EntryType > 0 && PendCount() > 0) DeletePending(false);
   Open(sig);
  }}
//+------------------------------------------------------------------+
'''


# Strata' own trade helper: the same method names the template calls on CTrade, written on plain OrderSend, so a
# generated expert needs nothing from the MetaQuotes standard library (which cannot be shipped in a cloud image).
PBTRADE = r'''// ---- PbTrade: minimal trade helper on OrderSend (no standard library needed) ----
class PbTrade
  {
private:
   ulong             m_magic;
   ulong             m_dev;
   ENUM_ORDER_TYPE_FILLING m_fill;
   bool              Send(MqlTradeRequest &rq)
     {
      MqlTradeResult rs;
      ZeroMemory(rs);
      if(!OrderSend(rq, rs)) { PrintFormat("trade error %u: %s", rs.retcode, rs.comment); return false; }
      return rs.retcode == TRADE_RETCODE_DONE || rs.retcode == TRADE_RETCODE_PLACED || rs.retcode == TRADE_RETCODE_DONE_PARTIAL;
     }
   bool              Open(ENUM_ORDER_TYPE type, double vol, double price, double sl, double tp, string comment, string sym)
     {
      MqlTradeRequest rq; ZeroMemory(rq);
      bool pending = type != ORDER_TYPE_BUY && type != ORDER_TYPE_SELL;
      rq.action = pending ? TRADE_ACTION_PENDING : TRADE_ACTION_DEAL;
      rq.symbol = sym; rq.magic = m_magic; rq.volume = vol; rq.type = type; rq.price = price;
      rq.sl = sl; rq.tp = tp; rq.deviation = m_dev; rq.type_filling = m_fill; rq.comment = comment;
      if(pending) { rq.type_time = ORDER_TIME_GTC; rq.expiration = 0; }
      return Send(rq);
     }
   bool              Close(ulong ticket, double vol)
     {
      if(!PositionSelectByTicket(ticket)) return false;
      string sym = PositionGetString(POSITION_SYMBOL);
      bool buy = PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY;
      MqlTradeRequest rq; ZeroMemory(rq);
      rq.action = TRADE_ACTION_DEAL; rq.position = ticket; rq.symbol = sym; rq.magic = m_magic;
      rq.volume = vol > 0 ? vol : PositionGetDouble(POSITION_VOLUME);
      rq.type = buy ? ORDER_TYPE_SELL : ORDER_TYPE_BUY;
      rq.price = buy ? SymbolInfoDouble(sym, SYMBOL_BID) : SymbolInfoDouble(sym, SYMBOL_ASK);
      rq.deviation = m_dev; rq.type_filling = m_fill;
      return Send(rq);
     }
public:
                     PbTrade(void) : m_magic(0), m_dev(10), m_fill(ORDER_FILLING_FOK) {}
   void              SetExpertMagicNumber(ulong magic) { m_magic = magic; }
   void              SetDeviationInPoints(ulong dev) { m_dev = dev; }
   bool              SetTypeFillingBySymbol(string sym)
     {
      uint f = (uint)SymbolInfoInteger(sym, SYMBOL_FILLING_MODE);
      if((f & SYMBOL_FILLING_FOK) == SYMBOL_FILLING_FOK) { m_fill = ORDER_FILLING_FOK; return true; }
      if((f & SYMBOL_FILLING_IOC) == SYMBOL_FILLING_IOC) { m_fill = ORDER_FILLING_IOC; return true; }
      return false;
     }
   bool              Buy(double vol, string sym, double price, double sl, double tp, string c)  { return Open(ORDER_TYPE_BUY, vol, price, sl, tp, c, sym); }
   bool              Sell(double vol, string sym, double price, double sl, double tp, string c) { return Open(ORDER_TYPE_SELL, vol, price, sl, tp, c, sym); }
   bool              BuyStop(double vol, double price, string sym, double sl, double tp, ENUM_ORDER_TYPE_TIME tt, datetime ex, string c)  { return Open(ORDER_TYPE_BUY_STOP, vol, price, sl, tp, c, sym); }
   bool              SellStop(double vol, double price, string sym, double sl, double tp, ENUM_ORDER_TYPE_TIME tt, datetime ex, string c) { return Open(ORDER_TYPE_SELL_STOP, vol, price, sl, tp, c, sym); }
   bool              BuyLimit(double vol, double price, string sym, double sl, double tp, ENUM_ORDER_TYPE_TIME tt, datetime ex, string c) { return Open(ORDER_TYPE_BUY_LIMIT, vol, price, sl, tp, c, sym); }
   bool              SellLimit(double vol, double price, string sym, double sl, double tp, ENUM_ORDER_TYPE_TIME tt, datetime ex, string c){ return Open(ORDER_TYPE_SELL_LIMIT, vol, price, sl, tp, c, sym); }
   bool              PositionClose(ulong ticket) { return Close(ticket, 0); }
   bool              PositionClosePartial(ulong ticket, double vol) { return Close(ticket, vol); }
   bool              PositionModify(ulong ticket, double sl, double tp)
     {
      if(!PositionSelectByTicket(ticket)) return false;
      MqlTradeRequest rq; ZeroMemory(rq);
      rq.action = TRADE_ACTION_SLTP; rq.position = ticket; rq.symbol = PositionGetString(POSITION_SYMBOL);
      rq.magic = m_magic; rq.sl = sl; rq.tp = tp;
      return Send(rq);
     }
   bool              OrderDelete(ulong ticket)
     {
      MqlTradeRequest rq; ZeroMemory(rq);
      rq.action = TRADE_ACTION_REMOVE; rq.order = ticket;
      return Send(rq);
     }
  };'''
