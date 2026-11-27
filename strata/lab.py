"""The lab: spec -> EA -> bt -> honest evaluation.

Steps of a job (each writes progress into job.json so the web page can follow):
  1. build      generate the .mq5 from the spec
  2. base       one bt run over the whole history of the symbol
  3. split      in-sample vs out-of-sample (the last 35% of the history the author never looked at)
  4. neighbours 8 runs with every numeric input moved +-20% at random: an edge must survive its neighbourhood
  5. costs      every trade pays one more median spread: an edge must survive another broker
  6. verdict    audit flags + lab gates -> PASS / WEAK / FAIL
"""
import json
import os
import sys
import random
import re
import shutil
import subprocess
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor

from . import audit, builder, config, robust, sandbox, stdlib
from . import metrics as M
from .trades import load_csv, parse_time, fmt_time

_queue_lock = threading.Lock()   # one heavy job at a time (8 GB laptop law)
_waiting = []                     # job ids in arrival order: [0] runs, the rest wait
_owner = {}                       # job id -> client key (ip) while waiting or running
QUEUE_MAX = int(os.environ.get('STRATA_QUEUE_MAX', '12'))
PER_CLIENT = int(os.environ.get('STRATA_PER_CLIENT', '1'))
MIN_FREE_GB = float(os.environ.get('STRATA_MIN_FREE_GB', '5' if os.environ.get('STRATA_PUBLIC') == '1' else '0.5'))


class Busy(ValueError):
    pass


JOB_RETENTION_D = float(os.environ.get('STRATA_JOB_RETENTION_D', '7'))


def purge_jobs():
    """public mode: finished jobs (code, trades, logs) are deleted after JOB_RETENTION_D days"""
    cut = time.time() - JOB_RETENTION_D * 86400
    for d in os.listdir(config.JOBS) if os.path.isdir(config.JOBS) else []:
        fp = os.path.join(config.JOBS, d)
        if d in _waiting or not os.path.isdir(fp):
            continue
        try:
            if os.path.getmtime(os.path.join(fp, 'job.json') if os.path.exists(os.path.join(fp, 'job.json')) else fp) < cut:
                shutil.rmtree(fp, ignore_errors=True)
        except OSError:
            pass


def queue_pos(jid):
    return _waiting.index(jid) if jid in _waiting else None


def queue_info():
    return dict(length=len(_waiting), max=QUEUE_MAX, free_gb=round(free_gb(), 1), min_free_gb=MIN_FREE_GB)


def datasets():
    return config.datasets()


def _bt(mq5, ds, tf, frm, to, out, sets=None, deposit=10000, timeout=1800, bars=None, model=None, ticks=None, extra=None):
    if model == '4':  # real ticks: bt's own XAUUSD data and tick window (cached window dates only, see TICK_WINDOW)
        cmd = [config.BT, 'run', mq5, '--symbol', ds['symbol'], '--period', tf, '--model', '4', '--ticks', ticks or 'long']
        if bars:    # a tick window of another symbol (ticks.py): its own bars and the dataset spec
            cmd += ['--data', bars, '--spec', ds['spec']]
    else:
        cmd = [config.BT, 'run', mq5, '--symbol', ds['symbol'], '--data', bars or ds['bars'], '--spec', ds['spec'], '--period', tf]
    cmd += ['--from', frm, '--to', to, '--deposit', str(deposit), '--out', out]
    if ds.get('commission'):
        cmd += ['--commission', str(ds['commission'])]
    for k, v in (sets or {}).items():
        cmd += ['--set', '%s=%s' % (k, v)]
    extra = [x for x in (extra or []) if x and x['symbol'] != ds['symbol']]
    if extra:  # multi-symbol EA: every other symbol with its own M1 bars, spec and commission
        if model == '4':
            raise RuntimeError('реальные тики есть только для одного символа')
        for x in extra:
            cmd += ['--extra', '%s=%s,%s,%s' % (x['symbol'], x['bars'], x['spec'], x.get('commission') or 0)]
        cmd += ['--timer-ticks']
    rw = [os.path.dirname(os.path.abspath(mq5)), out] + ([os.path.dirname(os.path.abspath(bars))] if bars else [])
    p = sandbox.run(cmd, rw, timeout, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
    deals = os.path.join(out, 'parsed', 'deals.csv')
    if not os.path.exists(deals):
        raise RuntimeError('bt failed:\n' + p.stdout[-3000:])
    if extra:
        from . import multisym
        path, _unclear = multisym.assign(out, [ds] + extra)
        trades, meta = load_csv(path)
        by = {x['symbol']: x for x in [ds] + extra}
        for t in trades:
            t['sym'] = t.get('sym') if t.get('sym') in by else ds['symbol']
        for sym, d in by.items():
            usd_fix([t for t in trades if t['sym'] == sym], d)
    else:
        trades, meta = load_csv(deals)
        for t in trades:
            t['sym'] = ds['symbol']
        usd_fix(trades, ds)
    rep = {}
    try:
        rep = json.load(open(os.path.join(out, 'report.json')))
    except Exception:
        pass
    return trades, rep, p.stdout


def usd_fix(trades, ds):
    """bt leaves crosses in the quote currency (EURJPY in yen) and EUR indices at zero: rebuild the result from the
    prices, the volume and the contract size, convert it to USD at the close, keep the commission (already USD)."""
    if not ds.get('needs_conv'):
        return trades
    conv = config.to_usd(ds['profit_ccy'])
    if not conv:
        return trades
    for t in trades:
        if t.get('op') is None or t.get('cp') is None:
            continue
        gross = (t['cp'] - t['op']) * t['side'] * t['lots'] * ds['contract']
        swap_q = t.get('swap') or 0.0  # bt's swap comes in the quote currency too
        t['swap'] = round(conv(t['ct'], swap_q), 4)
        t['profit'] = round(conv(t['ct'], gross) + t['swap'] + (t.get('comm') or 0.0), 4)
        t['ccy_converted'] = ds['profit_ccy']
    return trades


def all_inputs(code):
    """every input of an uploaded expert for the override form: name, type, default, comment"""
    out = []
    for m in re.finditer(r'^\s*s?input\s+([\w:]+)\s+(\w+)\s*=\s*([^;]+);[ \t]*(?://[ \t]*(.*))?$', code, re.M):
        out.append(dict(type=m.group(1), name=m.group(2), value=m.group(3).strip(), comment=(m.group(4) or '').strip()[:80]))
    return out


def inputs_of(code):
    """numeric inputs of the generated EA: name -> (type, value)"""
    out = {}
    for typ, name, val in re.findall(r'^\s*input\s+(int|double|long|uint|ulong|float)\s+(\w+)\s*=\s*([-+]?[\d.]+(?:[eE][-+]?\d+)?)\s*;', code, re.M):
        typ = 'double' if typ in ('double', 'float') else 'int'
        out[name] = (typ, float(val))
    return out


PERTURB_SKIP = ('SignalDelay', 'EntryType', 'EntryMode', 'HourFrom', 'HourTo', 'MaxSpreadPts', 'SLMode', 'TPMode', 'FridayCloseHour', 'MagicNumber', 'FixedLots', 'RiskPercent')


SKIP_WORDS = ('magic', 'lot', 'risk', 'hour', 'day', 'mode', 'slip', 'deviation', 'spread', 'spred', 'deposit', 'balance', 'gmt',
              'offset', 'maxorders', 'maxcount', 'count', 'panel', 'font', 'color', 'colour', 'width', 'scale', 'delay', 'percent',
              'timeout', 'retry', 'attempt', 'size')


def inactive_inputs(inp):
    """inputs of switched-off features of a generated expert: moving them changes nothing, so they only waste runs"""
    val = lambda k: inp.get(k, (None, 0))[1]
    out = set()
    if 'EntryType' in inp and val('EntryType') == 0:
        out |= {'EntryMode', 'EntryValue', 'EntryBars', 'EntryExpiryBars'}
    if 'EntryMode' in inp and val('EntryMode') == 1:
        out.add('EntryBars')
    if 'EntryMode' in inp and val('EntryMode') == 2:
        out.add('EntryValue')
    if 'PartialRR' in inp and val('PartialRR') == 0:
        out |= {'PartialPct'}
    if 'TrailATR' in inp and val('TrailATR') == 0:
        out.add('TrailStartATR')
    if 'TPMode' in inp and val('TPMode') == 0:
        out.add('TPValue')
    if 'SLMode' in inp and val('SLMode') == 0:
        out.add('SLValue')
    return out


def neighbours(code, n=8, seed=11, spread=0.2, base=None, skip=()):
    """n input sets with every numeric 'strategy' input moved +-spread. Money, time and id inputs stay put."""
    rnd = random.Random(seed)
    inp = inputs_of(code)
    for k, v in (base or {}).items():
        if k in inp:
            try:
                inp[k] = (inp[k][0], float(v))
            except ValueError:
                pass
    dead = inactive_inputs(inp)
    inp = {k: v for k, v in inp.items() if k not in PERTURB_SKIP and k not in skip and k not in dead and v[1] != 0
           and not any(w in k.lower() for w in SKIP_WORDS) and not re.search(r'(^|_)[xy]$', k.lower())}
    sets = []
    for _ in range(n):
        s = {}
        for k, (typ, v) in inp.items():
            f = 1 + rnd.uniform(-spread, spread)
            if typ == 'int':
                nv = max(1, int(round(v * f)))
            else:
                nv = round(v * f, 4)
                if k.startswith('Lvl') and abs(v) >= 10:  # oscillator levels move in their own units, not by %
                    nv = round(v + rnd.uniform(-5, 5), 2)
            s[k] = nv
        full = dict(base or {})
        full.update(s)
        sets.append(full)
    return sets


def bake(code, sets):
    """write input values into the source as defaults, so the downloaded expert is exactly what was tested"""
    for k, v in (sets or {}).items():
        code = re.sub(r'^(\s*s?input\s+[\w:]+\s+%s\s*=\s*)[^;]+;' % re.escape(k), lambda m: m.group(1) + str(v) + ';', code, count=1, flags=re.M)
    return code


def prepare_code(req):
    """an uploaded expert: safety check, name from the file, input overrides validated against its inputs."""
    code = req.get('code') or ''
    if 'OnTick' not in code and 'OnTimer' not in code:
        raise builder.SpecError('это не советник: нет OnTick/OnTimer')
    builder.check_code(code)
    name = builder.ident(os.path.splitext(req.get('name') or 'MyEA')[0])[:40] or 'MyEA'
    sym = (req.get('symbol') or 'XAUUSD').upper()
    tf = (req.get('timeframe') or 'H1').upper()
    if tf not in builder.TFS:
        raise builder.SpecError('timeframe: ' + ', '.join(builder.TFS))
    known = inputs_of(code)
    sets = {}
    for k, v in (req.get('sets') or {}).items():
        if str(v).strip() != '':
            sets[builder.ident(k)] = str(v).strip()
    syms = [sym] + [x.upper() for x in dict.fromkeys(req.get('symbols') or []) if x and x.upper() != sym]
    return code, dict(name=name, symbol=sym, symbols=syms, timeframe=tf, mode='code', sets=sets, inputs=sorted(known), fixed=req.get('fixed') or [])


def by_symbol(trades, symbols, dep):
    """one row per symbol (its share of the result) and the correlation of their daily results"""
    rows, days = [], {}
    total = sum(t['profit'] for t in trades) or 1e-9
    for s_ in symbols:
        tr = [t for t in trades if t.get('sym') == s_]
        m = M.compute(tr, dep, mc=False, points=120) if tr else dict(n=0)
        rows.append(dict(sym=s_, n=m.get('n', 0), pf=m.get('pf'), net=m.get('net'), dd=m.get('dd'), win=m.get('win'),
                         share=round((m.get('net') or 0) / total * 100, 1) if tr else 0, curve=m.get('curve')))
        d = {}
        for t in tr:
            k = int(t['ct'] // 86400)
            d[k] = d.get(k, 0.0) + t['profit']
        days[s_] = d
    allk = sorted(set(k for d in days.values() for k in d))

    def corr(a, b):
        x = [days[a].get(k, 0.0) for k in allk]
        y = [days[b].get(k, 0.0) for k in allk]
        n = len(x)
        if n < 3:
            return None
        mx, my = sum(x) / n, sum(y) / n
        sx = sum((v - mx) ** 2 for v in x) ** 0.5
        sy = sum((v - my) ** 2 for v in y) ** 0.5
        return round(sum((a_ - mx) * (b_ - my) for a_, b_ in zip(x, y)) / (sx * sy), 2) if sx > 0 and sy > 0 else None
    mat = [[1.0 if a == b else corr(a, b) for b in symbols] for a in symbols]
    return dict(rows=rows, corr=mat, symbols=symbols)


def spread_cost(ds, trades):
    """money of one median spread for each trade (lots aware); multi-symbol trades use their own symbol's spread"""
    if any(t.get('sym') and t['sym'] != ds['symbol'] for t in trades):
        out = []
        for t in trades:
            d = config.dataset(t.get('sym')) or ds
            out.append(spread_cost(d, [t])[0])
        return out
    sp = ds.get('median_spread_pts') or 0
    if not sp:
        return [0.0] * len(trades)
    point, tv, ts = ds['point'], ds['tick_value'], ds['tick_size']
    per_lot = sp * point / ts * tv if ts > 0 else 0
    return [per_lot * t['lots'] for t in trades]


# ----------------------------------------------------------------------------- pipeline configuration
PRESETS = {
    'quick':    dict(sets=8,  wf=True, mc=True, delay=False, markets=0, tfs=False, noisy=0, ticks=False),
    'standard': dict(sets=16, wf=True, mc=True, delay=True,  markets=3, tfs=True,  noisy=2, ticks=False),
    'full':     dict(sets=24, wf=True, mc=True, delay=True,  markets=4, tfs=True,  noisy=3, ticks=True),
}
THRESHOLDS = dict(min_trades=100, pf_full=1.2, pf_oos=1.1, oos_trades=30, nb_share=0.7, nb_pf=1.05, wf_share=0.6,
                  pf_spread=1.05, mc_lose=0.10, noisy_pf=1.0, delay_pf=1.0, markets_share=0.5, ticks_pf=1.05, ticks_ratio=0.7,
                  max_dd_pct=30, min_per_year=0, min_recovery=0, min_years_share=0, max_worst_pct=0, dsr=0.9)
# the one cached real-tick window (4.5 GB): building another would fill the disk
TICK_WINDOW = ('2025.06.01', '2026.09.18')
TICK_CACHE = os.path.expanduser('~/tools/ticks/win/cache/long_20250601_20260918.ticks')


# how much of the real-tick window one run replays (pipeline.tick_period): the whole window since 2022 is ~5 years of
# ticks (2+ GB written per run for EURUSD), so the default is the last year; longer periods are for access keys
TICK_PERIODS = {'1y': 12, '2y': 24, 'all': None}


def tick_span(win, period):
    """clip a tick window (from, to) to the last N months of it"""
    n = TICK_PERIODS.get(period or '1y', 12)
    if not n:
        return win
    y, m = int(win[1][:4]), int(win[1][5:7])
    m -= n
    while m < 1:
        y, m = y - 1, m + 12
    start = '%04d.%02d.01' % (y, m)
    return (max(win[0], start), win[1])


def tick_ok(sym):
    """gold: the broker's own cached window; other symbols: Exness ticks in data/ticks (ticks.py)"""
    if sym == 'XAUUSD' and os.path.exists(TICK_CACHE):
        return True
    from . import ticks
    return ticks.have(sym)
CLASSES = [('EURUSD', 'GBPUSD', 'USDJPY', 'EURJPY', 'GBPJPY'), ('US500', 'USTEC', 'DE40'),
           ('BTCUSD', 'ETHUSD', 'SOLUSD', 'XRPUSD', 'LTCUSD', 'BNBUSD', 'ADAUSD', 'DOTUSD', 'LNKUSD', 'BCHUSD', 'AVXUSD', 'DOGUSD'),
           ('XAUUSD',)]
STAGES = [('base', 'Бэктест', 'Backtest'), ('audit', 'Аудит сделок', 'Trade audit'), ('oos', 'Вне выборки и издержки', 'Out of sample and costs'),
          ('space', 'Пространство параметров', 'Parameter space'), ('wf', 'Walk-forward матрица', 'Walk-forward matrix'),
          ('robust', 'Устойчивость', 'Robustness'), ('ticks', 'Реальные тики', 'Real ticks')]


def pipeline_config(req):
    pl = req.get('pipeline') or {}
    cfg = dict(PRESETS.get(pl.get('preset') or 'standard', PRESETS['standard']))
    for k, v in (pl.get('stages') or {}).items():
        if k in cfg:
            cfg[k] = v
    th = dict(THRESHOLDS)
    for k, v in (pl.get('thresholds') or {}).items():
        if k in th:
            try:
                th[k] = float(v)
            except (TypeError, ValueError):
                pass
    cfg['preset'] = pl.get('preset') or 'standard'
    return cfg, th


def free_gb():
    st = os.statvfs(config.HOME)
    return st.f_bavail * st.f_frsize / 1e9


def neighbour_markets(sym, n):
    for cl in CLASSES:
        if sym in cl:
            return [x for x in cl if x != sym and config.dataset(x)][:n]
    return []


def neighbour_tfs(tf):
    order = ['M5', 'M15', 'M30', 'H1', 'H4', 'D1']
    if tf not in order:
        return []
    i = order.index(tf)
    return [order[j] for j in (i - 1, i + 1) if 0 <= j < len(order)]


def save_trades(path, trades):
    keep = ('pos', 'ot', 'ct', 'sym', 'side', 'lots', 'op', 'cp', 'sl', 'tp', 'profit', 'swap', 'comm', 'reason')
    json.dump([{k: t.get(k) for k in keep} for t in trades], open(path, 'w'))


class Job(object):
    def __init__(self, spec, jid=None):
        self.id = jid or time.strftime('%Y%m%d_%H%M%S_') + uuid.uuid4().hex[:16 if os.environ.get('STRATA_PUBLIC') == '1' else 6]
        self.dir = os.path.join(config.JOBS, self.id)
        os.makedirs(self.dir, exist_ok=True)
        self.spec = spec
        self.state = dict(id=self.id, status='queued', step='', progress=0, log=[], created=time.time(),
                          stages=[dict(key=k, ru=r, en=e, state='wait', val='') for k, r, e in STAGES])
        self.save()

    def save(self):
        tmp = os.path.join(self.dir, 'job.json.tmp')
        json.dump(self.state, open(tmp, 'w'), default=str)
        os.replace(tmp, os.path.join(self.dir, 'job.json'))

    def log(self, msg, progress=None):
        self.state['log'].append('%s  %s' % (time.strftime('%H:%M:%S'), msg))
        if progress is not None:
            self.state['progress'] = progress
        self.save()

    def stage(self, key, state, val=None):
        for s_ in self.state['stages']:
            if s_['key'] == key:
                s_['state'] = state
                if val is not None:
                    s_['val'] = val
        self.save()

    def run(self):
        try:
            self._locked()
        finally:
            if os.environ.get('STRATA_PUBLIC') == '1' and self.state.get('name'):  # a visitor's compiled code leaves the box
                shutil.rmtree(os.path.join(sandbox.MT5SIM, 'build', self.state['name']), ignore_errors=True)
            if self.id in _waiting:
                _waiting.remove(self.id)
            _owner.pop(self.id, None)

    def _locked(self):
        with _queue_lock:
            try:
                self._run()
            except Exception as e:
                self.state['status'] = 'error'
                # visitors get the message; the traceback goes to the server log (and stays in the local version)
                tb = traceback.format_exc()[-1500:]
                self.state['error'] = str(e) if os.environ.get('STRATA_PUBLIC') == '1' else '%s\n%s' % (e, tb)
                sys.stderr.write('job %s failed:\n%s\n' % (self.id, tb))
                self.save()

    def _run(self):
        st = self.state
        st['status'] = 'running'
        cfg, th = pipeline_config(self.spec)
        st['config'], st['thresholds'] = cfg, th
        mode_code = self.spec.get('mode') == 'code'
        code, spec = prepare_code(self.spec) if mode_code else builder.generate(self.spec)
        name = spec['name']
        preset_sets = dict(spec.get('sets') or {}, **(self.spec.get('sets') or {}))
        if preset_sets:  # optimizer or user overrides become the source defaults; neighbours then centre on them
            code = bake(code, preset_sets)
            spec['sets'] = {}
            spec['baked'] = preset_sets
        mq5 = os.path.join(self.dir, name + '.mq5')
        open(mq5, 'w').write(code)
        if mode_code:  # uploaded code: our CTrade & co. next to it unless the terminal's files are used (stdlib.py)
            st['stdlib'] = stdlib.install(self.dir)
        json.dump(spec, open(os.path.join(self.dir, 'spec.json'), 'w'), indent=1)
        st['name'], st['spec'] = name, spec
        if not (cfg['ticks'] and tick_ok(spec['symbol'])):
            self.stage('ticks', 'skip', 'только полная проверка' if not cfg['ticks'] else 'нет реальных тиков для ' + spec['symbol'])
        self.log('%s: %s.mq5 (%d строк), проверка «%s»' % ('Код загружен' if mode_code else 'Советник собран', name, code.count('\n'), cfg['preset']), 3)
        ds = config.dataset(spec['symbol'])
        if not ds:
            raise RuntimeError('нет истории для %s; есть: %s' % (spec['symbol'], ', '.join(sorted(datasets()))))
        extra = []
        for x in (spec.get('symbols') or [])[1:]:
            d_ = config.dataset(x)
            if not d_:
                raise RuntimeError('нет истории для %s; есть: %s' % (x, ', '.join(sorted(datasets()))))
            extra.append(d_)
        multi = bool(extra)
        st['symbols'] = [ds['symbol']] + [x['symbol'] for x in extra]
        if multi:
            self.stage('ticks', 'skip', 'реальные тики только для одного символа')
        # several symbols: only the dates all of them have
        frm = self.spec.get('from') or max([ds['from']] + [x['from'] for x in extra])
        to = self.spec.get('to') or min([ds['to']] + [x['to'] for x in extra])
        dep = float(self.spec.get('deposit') or 10000)
        tf = spec['timeframe']
        base_sets = spec.get('sets') or {}
        t_a, t_b = parse_time(frm.replace('.', '-')), parse_time(to.replace('.', '-'))

        # 1. base
        self.stage('base', 'now')
        self.log('Бэктест %s %s %s..%s (M1 OHLC)' % (spec['symbol'], tf, frm, to), 5)
        t0 = time.time()
        trades, rep, out = _bt(mq5, ds, tf, frm, to, os.path.join(self.dir, 'base'), sets=base_sets, deposit=dep, extra=extra)
        if not trades:
            raise RuntimeError('0 сделок за весь период. Проверьте входы, символ и таймфрейм. Конец журнала bt:\n' + out[-1500:])
        save_trades(os.path.join(self.dir, 'trades.json'), trades)
        self.stage('base', 'done', '%d' % len(trades))
        self.log('База: %d сделок за %.0f с' % (len(trades), time.time() - t0), 22)
        if multi:
            st['by_symbol'] = by_symbol(trades, st['symbols'], dep)
            self.log('По символам: ' + ', '.join('%s %d сделок PF %.2f' % (r['sym'], r['n'], r['pf'] or 0) for r in st['by_symbol']['rows']))

        # 2. audit + 3. split / costs / Monte Carlo
        self.stage('audit', 'now')
        meta = dict(kind='tester', deposit=dep, symbol=spec['symbol'], source='bt', quality='bt M1 OHLC')
        ev = audit.evaluate(trades, meta)
        st['base'] = _slim(ev)
        self.stage('audit', 'done', ev['grade'])
        self.stage('oos', 'now')
        cut = t_a + (t_b - t_a) * 0.65
        ins, oos = M.split_at(trades, cut)
        st['split'] = dict(cut=fmt_time(cut)[:10], is_=_short(M.compute(ins, dep)), oos=_short(M.compute(oos, dep)))
        sel = self.spec.get('selection') or spec.get('selection')
        if sel and int(sel.get('trials') or 0) > 1:
            yrs_is = max(0.25, (cut - t_a) / (365.25 * 86400))
            d = robust.deflated(robust.sharpe_stats(ins, yrs_is), int(sel['trials']), float(sel.get('var_sr_ann') or 0))
            if d:
                st['selection'] = dict(d, source=sel.get('source'))
                self.log('Поправка на перебор (%s, %d вариантов): вероятность настоящего преимущества %d%%'
                         % (sel.get('source') or 'поиск', d['trials'], round(d['prob'] * 100)))
        cost = spread_cost(ds, trades)
        stressed = [dict(t, profit=t['profit'] - c) for t, c in zip(trades, cost)]
        st['costs'] = dict(spread_pts=ds.get('median_spread_pts'), extra=round(sum(cost), 2), stressed=_short(M.compute(stressed, dep)))
        if cfg['mc']:
            st['mc'] = dict(skip=robust.mc_skip(trades, 0.1), worse=robust.mc_worse(trades, 0.1), shuffle=st['base']['m'].get('mc'))
        st['sizing'] = robust.sizing_for(ev, trades)
        self.stage('oos', 'done', '%.2f' % (st['split']['oos'].get('pf') or 0))
        self.log('IS/OOS: PF %.2f -> %.2f' % (st['split']['is_'].get('pf') or 0, st['split']['oos'].get('pf') or 0), 25)

        # 4-6. one pool for every extra bt run
        sets = neighbours(code, n=int(cfg['sets']) - 1, base=base_sets, skip=spec.get('fixed') or (), spread=0.25)
        tasks = [('set', i, s_) for i, s_ in enumerate(sets)]
        if cfg['delay'] and not mode_code:
            tasks.append(('delay', 0, dict(base_sets, SignalDelay=1)))
        if cfg['tfs']:
            tasks += [('tf', x, base_sets) for x in neighbour_tfs(tf)]
        if cfg['markets'] and not multi:
            tasks += [('sym', x, base_sets) for x in neighbour_markets(spec['symbol'], int(cfg['markets']))]
        n_noisy = int(cfg['noisy']) if not multi else 0
        if n_noisy and free_gb() < 2.0:
            self.log('Мало места на диске (%.1f ГБ): зашумлённая история пропущена' % free_gb())
            n_noisy = 0
        tasks += [('noisy', k, base_sets) for k in range(n_noisy)]
        self.stage('space', 'now', '0/%d' % len(sets))
        if any(t_[0] != 'set' for t_ in tasks):
            self.stage('robust', 'now')
        results = {}
        done = [0, 0]
        lock = threading.Lock()

        def one(task):
            kind, key, sset = task
            out_dir = os.path.join(self.dir, 'x_%s_%s' % (kind, key))
            try:
                if kind == 'set':
                    tr = _bt(mq5, ds, tf, frm, to, out_dir, sets=sset, deposit=dep, extra=extra)[0]
                elif kind == 'delay':
                    tr = _bt(mq5, ds, tf, frm, to, out_dir, sets=sset, deposit=dep, extra=extra)[0]
                elif kind == 'tf':
                    tr = _bt(mq5, ds, key, frm, to, out_dir, sets=sset, deposit=dep, extra=extra)[0]
                elif kind == 'sym':
                    d2 = config.dataset(key)
                    tr = _bt(mq5, d2, tf, d2['from'], d2['to'], out_dir, sets=sset, deposit=dep)[0]
                else:
                    nb_path = os.path.join(self.dir, 'noisy_%d.m1bin' % key)
                    robust.noisy_bars(ds['bars'], nb_path, t_a, t_b, seed=100 + key)
                    try:
                        tr = _bt(mq5, ds, tf, frm, to, out_dir, sets=sset, deposit=dep, bars=nb_path)[0]
                    finally:
                        os.remove(nb_path)
                err = None
            except Exception as e:  # one failed side test must not kill the job
                tr, err = [], str(e)[-400:]
            subprocess.run(['rm', '-rf', out_dir])
            with lock:
                results[(kind, key)] = (tr, err)
                done[0] += 1
                if kind == 'set':
                    done[1] += 1
                    self.stage('space', 'now' if done[1] < len(sets) else 'done', '%d/%d' % (done[1], len(sets)))
                self.log('%s %s: %s' % ({'set': 'Набор', 'delay': 'Вход на бар позже', 'tf': 'Таймфрейм', 'sym': 'Символ', 'noisy': 'Шум'}[kind], key,
                                        'ошибка' if err else 'PF %.2f, %d сделок' % (M.pf([t['profit'] for t in tr]), len(tr))),
                         25 + int(65 * done[0] / max(1, len(tasks))))

        with ThreadPoolExecutor(max_workers=config.WORKERS) as ex:
            list(ex.map(one, tasks))

        # parameter space: base first, then the random sets
        space = [trades] + [results[('set', i)][0] for i in range(len(sets))]
        st['neighbours'] = [dict(sets=sets[i], **_short(M.compute(results[('set', i)][0], dep))) for i in range(len(sets))]
        st['spp'] = robust.spp(space)
        self.stage('space', 'done', '%.2f' % (st['spp']['median_pf'] if st['spp'] else 0))
        if cfg['wf']:
            self.stage('wf', 'now')
            st['wf'] = robust.wf_matrix(space, t_a, t_b)
            self.stage('wf', 'done', '%d/%d' % (st['wf']['passed'], st['wf']['total']))
        else:
            self.stage('wf', 'skip')
        rb = {}
        if ('delay', 0) in results:
            tr = results[('delay', 0)][0]
            rb['delay'] = _short(M.compute(tr, dep))
        rb['tfs'] = [dict(tf=k, **_short(M.compute(results[('tf', k)][0], dep))) for (kind, k) in results if kind == 'tf']
        rb['markets'] = [dict(sym=k, **_short(M.compute(results[('sym', k)][0], dep))) for (kind, k) in results if kind == 'sym']
        rb['noisy'] = [_short(M.compute(results[('noisy', k)][0], dep)) for (kind, k) in sorted(results) if kind == 'noisy']
        st['robust'] = rb
        self.stage('robust', 'done' if any(rb.values()) else 'skip')

        # 7. real ticks (gold, full preset)
        if cfg['ticks'] and tick_ok(spec['symbol']) and not multi:
            from . import ticks as TK
            gold = spec['symbol'] == 'XAUUSD' and os.path.exists(TICK_CACHE)
            win = tick_span(TICK_WINDOW if gold else TK.window(spec['symbol']), (spec.get('pipeline') or {}).get('tick_period'))
            self.stage('ticks', 'now')
            self.log('Реальные тики %s %s..%s (несколько минут)' % ('брокера' if gold else 'Exness, спред IC', win[0], win[1]), 92)
            try:
                tw = tb = None
                if not gold:
                    tw = os.path.join(self.dir, 'tw')
                    TK.write_window(spec['symbol'], win[0], win[1], tw)
                    tw, tb = tw + '.ticks', tw + '.m1bin'
                tr4 = _bt(mq5, ds, tf, win[0], win[1], os.path.join(self.dir, 'ticks'), sets=base_sets, deposit=dep, model='4', ticks=tw, bars=tb)[0]
                a4, b4 = parse_time(win[0].replace('.', '-')), parse_time(win[1].replace('.', '-'))
                m1_same = [t for t in trades if a4 <= t['ot'] < b4]
                st['ticks'] = dict(window=win, source='broker' if gold else 'exness', real=_short(M.compute(tr4, dep)), m1=_short(M.compute(m1_same, dep)))
                self.stage('ticks', 'done', '%.2f' % (st['ticks']['real'].get('pf') or 0))
            except Exception as e:
                st['ticks'] = dict(error=str(e)[-400:])
                self.stage('ticks', 'skip', 'ошибка')
            subprocess.run(['rm', '-rf', os.path.join(self.dir, 'ticks'), os.path.join(self.dir, 'tw.ticks'), os.path.join(self.dir, 'tw.m1bin')])

        st['verdict'] = verdict(st, th)
        st['status'] = 'done'
        st['progress'] = 100
        st['finished'] = time.time()
        self.log('Готово: %s (%d из %d)' % (st['verdict']['label'], st['verdict']['passed'], st['verdict']['total']), 100)


def _short(m):
    if not m or not m.get('n'):
        return dict(n=0)
    return {k: m.get(k) for k in ('n', 'net', 'pf', 'win', 'dd', 'dd_pct', 'per_year', 'payoff', 'recovery')}


def _slim(ev):
    m = dict(ev['m'])
    return dict(score=ev['score'], grade=ev['grade'], verdict_ru=ev['verdict_ru'], verdict_en=ev['verdict_en'],
                flags=ev['flags'], m=m, post=ev.get('post'), compare=ev.get('compare'), integrity=ev.get('integrity'))


USER_LIMITS = ('max_dd_pct', 'min_per_year', 'min_recovery', 'min_years_share', 'max_worst_pct')


def limits_check(m, th, deposit):
    """the user's own hard limits (0 = off) on a metrics dict -> list of (key, ok, value, ru, en)"""
    out = []
    f2 = lambda x: ('%g' % x).replace('.', ',')
    if th.get('max_dd_pct'):
        v = (m.get('dd') or 0) / float(deposit or 10000) * 100
        out.append(('max_dd_pct', v <= th['max_dd_pct'], round(v, 1), 'Просадка не больше %s%% депозита' % f2(th['max_dd_pct']), 'Drawdown at most %g%% of the deposit' % th['max_dd_pct']))
    if th.get('min_per_year'):
        v = m.get('per_year') or 0
        out.append(('min_per_year', v >= th['min_per_year'], v, 'Не меньше %s сделок в год' % f2(th['min_per_year']), 'At least %g trades a year' % th['min_per_year']))
    if th.get('min_recovery'):
        v = m.get('recovery') or 0
        out.append(('min_recovery', v >= th['min_recovery'], v, 'Фактор восстановления от %s' % f2(th['min_recovery']), 'Recovery factor of %g+' % th['min_recovery']))
    if th.get('min_years_share') and m.get('n_years'):
        v = m.get('pos_years', 0) / float(m['n_years'])
        out.append(('min_years_share', v >= th['min_years_share'], '%d/%d' % (m.get('pos_years', 0), m['n_years']),
                    'В плюсе не меньше %d%% лет' % round(th['min_years_share'] * 100), 'At least %d%% of years positive' % round(th['min_years_share'] * 100)))
    if th.get('max_worst_pct'):
        v = abs(min(0, m.get('worst') or 0)) / float(deposit or 10000) * 100
        out.append(('max_worst_pct', v <= th['max_worst_pct'], round(v, 2), 'Худшая сделка не больше %s%% депозита' % f2(th['max_worst_pct']), 'Worst trade at most %g%% of the deposit' % th['max_worst_pct']))
    return out


def verdict(st, th=None):
    """lab gates: the edge must exist, repeat out of sample, live in its parameter space and walk-forward windows,
    and survive costs, missed trades, noise, a late entry, other markets and real ticks. Core gates decide PASS/WEAK."""
    th = th or THRESHOLDS
    gates = []
    base = st['base']['m']
    oos = st['split']['oos']
    nb = [x for x in st.get('neighbours') or [] if x.get('n')]
    good_nb = sum(1 for x in nb if (x.get('pf') or 0) > th['nb_pf'])
    cs = st['costs']['stressed']

    def g(key, ok, ru, en, val, core=False):
        gates.append(dict(key=key, ok=bool(ok), ru=ru, en=en, val=val, core=core))

    f2 = lambda x: ('%g' % x).replace('.', ',')
    g('trades', base.get('n', 0) >= th['min_trades'], 'Не меньше %d сделок' % th['min_trades'], 'At least %d trades' % th['min_trades'], base.get('n', 0), True)
    g('pf', (base.get('pf') or 0) >= th['pf_full'], 'PF за всю историю от %s' % f2(th['pf_full']), 'Full-history PF of %g+' % th['pf_full'], base.get('pf'), True)
    g('oos', (oos.get('pf') or 0) >= th['pf_oos'] and oos.get('n', 0) >= th['oos_trades'],
      'PF вне выборки от %s на %d+ сделках' % (f2(th['pf_oos']), th['oos_trades']), 'Out-of-sample PF of %g+ on %d+ trades' % (th['pf_oos'], th['oos_trades']), oos.get('pf'), True)
    g('space', nb and good_nb >= th['nb_share'] * len(nb), 'У %d%% наборов параметров PF выше %s' % (th['nb_share'] * 100, f2(th['nb_pf'])),
      '%d%% of parameter sets above PF %g' % (th['nb_share'] * 100, th['nb_pf']), '%d/%d' % (good_nb, len(nb)))
    if st.get('wf'):
        w = st['wf']
        g('wf', w['share'] >= th['wf_share'], 'Walk-forward: пройдено %d%% ячеек матрицы' % (th['wf_share'] * 100),
          'Walk-forward: %d%% of matrix cells pass' % (th['wf_share'] * 100), '%d/%d' % (w['passed'], w['total']))
    g('spread', (cs.get('pf') or 0) >= th['pf_spread'], 'PF с двойным спредом от %s' % f2(th['pf_spread']), 'PF of %g+ with a doubled spread' % th['pf_spread'], cs.get('pf'))
    mc = (st.get('mc') or {}).get('skip')
    if mc:
        g('mc', mc['lose_share'] <= th['mc_lose'], 'Пропуск 10%% сделок: в убытке не больше %d%% прогонов' % (th['mc_lose'] * 100),
          '10%% of trades missed: at most %d%% of runs lose' % (th['mc_lose'] * 100), '%d%%' % round(mc['lose_share'] * 100))
    rb = st.get('robust') or {}
    if rb.get('noisy'):
        worst = min(x.get('pf') or 0 for x in rb['noisy'])
        g('noisy', worst >= th['noisy_pf'], 'Зашумлённая история: PF от %s' % f2(th['noisy_pf']), 'Noisy history: PF of %g+' % th['noisy_pf'], round(worst, 2))
    if rb.get('delay'):
        g('delay', (rb['delay'].get('pf') or 0) >= th['delay_pf'], 'Вход на бар позже: PF от %s' % f2(th['delay_pf']), 'Entry one bar late: PF of %g+' % th['delay_pf'], rb['delay'].get('pf'))
    # an EA that pins its own timeframe or symbol trades identically on another chart: that run proves nothing
    same = lambda x: x.get('n') == base.get('n') and abs((x.get('net') or 0) - (base.get('net') or 0)) < 0.01
    others = [x for x in (rb.get('markets') or []) + (rb.get('tfs') or []) if not same(x)]
    if others:
        ok = sum(1 for x in others if (x.get('pf') or 0) > 1.0)
        g('markets', ok >= th['markets_share'] * len(others), 'Другие рынки и таймфреймы: в плюсе %d%%' % (th['markets_share'] * 100),
          'Other markets and timeframes: %d%% profitable' % (th['markets_share'] * 100), '%d/%d' % (ok, len(others)))
    sel = st.get('selection')
    if sel:
        g('dsr', sel['prob'] >= th.get('dsr', 0.9), 'Поправка на перебор (%d вариантов): преимущество настоящее с вероятностью от %d%%' % (sel['trials'], th.get('dsr', 0.9) * 100),
          'Selection bias (%d variants): edge is real with probability %d%%+' % (sel['trials'], th.get('dsr', 0.9) * 100), '%d%%' % round(sel['prob'] * 100))
    tk = st.get('ticks') or {}
    if tk.get('real'):
        r, m1 = tk['real'].get('pf') or 0, tk['m1'].get('pf') or 0
        g('ticks', r >= th['ticks_pf'] and (m1 <= 0 or r >= th['ticks_ratio'] * m1), 'Реальные тики: PF от %s и не ниже %d%% от минутного' % (f2(th['ticks_pf']), th['ticks_ratio'] * 100),
          'Real ticks: PF of %g+ and at least %d%% of the M1 result' % (th['ticks_pf'], th['ticks_ratio'] * 100), '%.2f / %.2f' % (r, m1))
    dep = (base.get('deposit') or (st.get('spec') or {}).get('deposit') or 10000)
    for key, ok, val, ru, en in limits_check(base, th, dep):
        g(key, ok, ru, en, val, core=True)  # the user's own limits are hard: failing one cannot be "borderline"
    g('audit', st['base']['grade'] in ('A', 'B', 'C'), 'Аудит без красных находок', 'Audit with no red findings', st['base']['grade'])
    passed = sum(1 for x in gates if x['ok'])
    core_ok = all(x['ok'] for x in gates if x['core'])
    if passed == len(gates):
        label = 'PASS'
    elif core_ok and passed >= 0.7 * len(gates):
        label = 'WEAK'
    else:
        label = 'FAIL'
    return dict(label=label, gates=gates, passed=passed, total=len(gates))


def bank():
    """every finished lab test as one row of the strategy databank"""
    rows = []
    for d in sorted(os.listdir(config.JOBS), reverse=True):
        st = load(d)
        if not st:
            continue
        sp = st.get('spec') or {}
        row = dict(id=st['id'], name=st.get('name'), dd_pct=None, status=st['status'], created=st.get('created'), symbol=sp.get('symbol'), tf=sp.get('timeframe'),
                   mode=sp.get('mode') or 'rules', preset=(st.get('config') or {}).get('preset'), gen=(st.get('spec') or {}).get('name', '').startswith('Gen_'))
        if st['status'] == 'done' and st.get('base'):
            m, v = st['base']['m'], st.get('verdict') or {}
            row.update(verdict=v.get('label'), passed=v.get('passed'), total=v.get('total'), n=m.get('n'), net=m.get('net'), pf=m.get('pf'),
                       dd=m.get('dd'), per_year=m.get('per_year'), grade=st['base'].get('grade'),
                       dd_pct=round((m.get('dd') or 0) / float(m.get('deposit') or (st.get('spec') or {}).get('deposit') or 10000) * 100, 2),
                       pf_oos=(st.get('split') or {}).get('oos', {}).get('pf'), wf=(st.get('wf') or {}).get('share'),
                       spp=(st.get('spp') or {}).get('median_pf'), has_trades=os.path.exists(os.path.join(config.JOBS, d, 'trades.json')))
        rows.append(row)
    return rows


def start(spec, client=None):
    """queue a lab job; refuses when the queue is full, the client already has one waiting, or the disk is low"""
    admit(client)
    if spec.get('mode') == 'code':
        prepare_code(spec)  # fail fast in the request
    else:
        builder.validate(spec)
    job = Job(spec)
    _waiting.append(job.id)
    if client:
        _owner[job.id] = client
    threading.Thread(target=job.run, daemon=True).start()
    return job.id


def admit(client=None):
    if len(_waiting) >= QUEUE_MAX:
        raise Busy('Очередь проверок заполнена (%d). Попробуйте через несколько минут.' % QUEUE_MAX)
    if client and sum(1 for o in _owner.values() if o == client) >= PER_CLIENT:
        raise Busy('Ваша предыдущая проверка ещё в очереди или идёт. Дождитесь её результата.')
    if free_gb() < MIN_FREE_GB:
        raise Busy('На сервере мало места на диске (%.1f ГБ). Проверки временно не принимаются.' % free_gb())


def mark_orphans():
    """at server start nothing runs yet, so a job still 'queued' or 'running' was cut off by a restart"""
    import glob
    n = 0
    pats = [os.path.join(config.JOBS, '*', 'job.json'), os.path.join(config.HOME, 'gen', '*', 'gen.json'),
            os.path.join(config.HOME, 'opt', '*', 'opt.json')]
    for p in [f for pat in pats for f in glob.glob(pat)]:
        try:
            st = json.load(open(p))
            if st.get('status') in ('queued', 'running'):
                st.update(status='error', error='прервано: сервер перезапускался во время проверки')
                json.dump(st, open(p, 'w'))
                n += 1
        except (OSError, ValueError):
            pass
    return n


def load(jid):
    p = os.path.join(config.JOBS, re.sub(r'[^\w]', '', jid), 'job.json')
    return json.load(open(p)) if os.path.exists(p) else None


def mq5_path(jid):
    st = load(jid)
    if not st or not st.get('name'):
        return None
    return os.path.join(config.JOBS, st['id'], st['name'] + '.mq5')
