"""Strategy generator: random + genetic search over builder specs.

Every candidate is an ordinary builder spec, compiled by bt and run on the IN-SAMPLE part of the history only
(the first 65%, the same cut the lab uses). The lab's out-of-sample, walk-forward and robustness stages are
then the honest judge of what the generator found - the generator never sees the out-of-sample years.

Blocks: a trigger (an event: a cross or a break) plus 0-2 filters (states: trend, momentum, ADX), random exits,
an optional session window. Selection: fitness = net / drawdown with a trade-count factor; elitism + mutation
+ crossover for a few generations; duplicates by trade fingerprint are dropped.
"""
import json
import os
import random
import re
import subprocess
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor

from . import builder, config, lab, robust, sandbox
from . import metrics as M
from .trades import parse_time, fmt_time

GEN = os.path.join(config.HOME, 'gen')
CACHE = os.path.join(GEN, 'structs')
os.makedirs(CACHE, exist_ok=True)
_INPUT_RX = re.compile(r'^(\s*input\s+(?:int|double|bool|long)\s+(\w+)\s*=\s*)([^;]+);', re.M)
_struct_locks = {}
_struct_guard = threading.Lock()


def structure(code, name):
    """one compiled expert per rule structure: candidates that differ only in numbers share the binary and pass
    their values with --set (compiling is 15 s, a run 3-6 s). Returns (struct name, path, input values)."""
    import hashlib
    neutral = code.replace(name, 'PBSTRUCT')
    skel = _INPUT_RX.sub(lambda m: m.group(1) + 'X;', neutral)
    sname = 'PbS_' + hashlib.md5(skel.encode()).hexdigest()[:10]
    path = os.path.join(CACHE, sname + '.mq5')
    vals = {m.group(2): m.group(3).strip() for m in _INPUT_RX.finditer(code)}
    with _struct_guard:
        lk = _struct_locks.setdefault(sname, threading.Lock())
    with lk:  # first user writes and builds it; parallel users wait instead of racing the bt build
        if not os.path.exists(path):
            open(path, 'w').write(neutral.replace('PBSTRUCT', sname))
            sandbox.run([config.BT, 'build', path], [CACHE], 600, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    os.utime(path, None)
    return sname, path, vals


def prune_structs(keep=150):
    """keep the bt build cache small: drop the least recently used structures beyond `keep`"""
    files = sorted((os.path.getmtime(os.path.join(CACHE, f)), f) for f in os.listdir(CACHE) if f.endswith('.mq5'))
    for _, f in files[:-keep]:
        os.remove(os.path.join(CACHE, f))
        subprocess.run(['rm', '-rf', os.path.join(BUILD_DIR, f[:-4])])
BUILD_DIR = os.path.expanduser('~/tools/mt5sim/build')


def _r(rnd, a, b, step=1):
    if isinstance(step, int) and step >= 1:
        return rnd.randrange(a, b + 1, step)
    return round(rnd.uniform(a, b) / step) * step


# ----------------------------------------------------------------------------- blocks -> spec fragments
TRIGGERS = ['ma_cross', 'rsi_cross', 'bb_break', 'bb_revert', 'don_break', 'macd_cross', 'stoch_cross', 'cci_cross']
FILTERS = ['price_ma', 'rsi_state', 'adx_trend', 'mom', 'price_ma_slow']


def block(kind, rnd, n):
    """-> (indicators, long rules, params) with ids suffixed by n so blocks never clash."""
    i = lambda base: '%s%d' % (base, n)
    if kind == 'ma_cross':
        f = _r(rnd, 5, 30); s = f * _r(rnd, 2, 5)
        return [dict(id=i('f'), type='EMA', period=f), dict(id=i('s'), type='EMA', period=s)], [dict(a=i('f'), op='cross_above', b=i('s'))]
    if kind == 'rsi_cross':
        p = _r(rnd, 5, 21); lv = rnd.choice([_r(rnd, 20, 40), _r(rnd, 52, 65)])
        return [dict(id=i('rsi'), type='RSI', period=p)], [dict(a=i('rsi'), op='cross_above', b=lv)]
    if kind == 'bb_break':
        p = _r(rnd, 14, 40); d = _r(rnd, 1.5, 2.6, 0.1)
        return [dict(id=i('bb'), type='BANDS', period=p, dev=d)], [dict(a='price.close', op='cross_above', b=i('bb') + '.upper')]
    if kind == 'bb_revert':
        p = _r(rnd, 14, 40); d = _r(rnd, 1.8, 2.8, 0.1)
        return [dict(id=i('bb'), type='BANDS', period=p, dev=d)], [dict(a='price.close', op='cross_below', b=i('bb') + '.lower')]
    if kind == 'don_break':
        p = _r(rnd, 10, 72)
        return [dict(id=i('don'), type='DONCHIAN', period=p)], [dict(a='price.close', op='>', b=i('don') + '.upper')]
    if kind == 'macd_cross':
        f = _r(rnd, 8, 16); s = _r(rnd, 20, 40); g = _r(rnd, 5, 12)
        return [dict(id=i('macd'), type='MACD', fast=f, slow=s, signal=g)], [dict(a=i('macd') + '.main', op='cross_above', b=i('macd') + '.signal')]
    if kind == 'stoch_cross':
        k = _r(rnd, 5, 21); lv = _r(rnd, 15, 35)
        return [dict(id=i('st'), type='STOCH', k=k, d=3, slowing=3)], [dict(a=i('st') + '.k', op='cross_above', b=lv)]
    if kind == 'cci_cross':
        p = _r(rnd, 10, 40); lv = rnd.choice([-_r(rnd, 60, 160, 10), _r(rnd, 60, 160, 10)])
        return [dict(id=i('cci'), type='CCI', period=p)], [dict(a=i('cci'), op='cross_above', b=lv)]
    if kind == 'price_ma':
        p = _r(rnd, 30, 120)
        return [dict(id=i('ma'), type='EMA', period=p)], [dict(a='price.close', op='>', b=i('ma'))]
    if kind == 'price_ma_slow':
        p = _r(rnd, 150, 300)
        return [dict(id=i('sma'), type='SMA', period=p)], [dict(a='price.close', op='>', b=i('sma'))]
    if kind == 'rsi_state':
        p = _r(rnd, 7, 21); lv = _r(rnd, 50, 60)
        return [dict(id=i('rs'), type='RSI', period=p)], [dict(a=i('rs'), op='>', b=lv)]
    if kind == 'adx_trend':
        p = _r(rnd, 10, 20); lv = _r(rnd, 16, 30)
        return [dict(id=i('adx'), type='ADX', period=p)], [dict(a=i('adx'), op='>', b=lv), dict(a=i('adx') + '.plus', op='>', b=i('adx') + '.minus')]
    if kind == 'mom':
        p = _r(rnd, 5, 30)
        return [dict(id=i('mom'), type='MOMENTUM', period=p)], [dict(a=i('mom'), op='>', b=100)]
    raise ValueError(kind)


def random_exit(rnd):
    ex = dict(sl=dict(mode='atr', value=_r(rnd, 1.0, 3.5, 0.25)))
    r = rnd.random()
    if r < 0.5:
        ex['tp'] = dict(mode='rr', value=_r(rnd, 0.8, 3.0, 0.1))
    elif r < 0.75:
        ex['tp'] = dict(mode='atr', value=_r(rnd, 1.0, 5.0, 0.25))
    else:
        ex['tp'] = dict(mode='none', value=0)
        ex['trail'] = dict(value=_r(rnd, 1.0, 3.0, 0.25), start=_r(rnd, 0.5, 2.0, 0.25))
    if rnd.random() < 0.35:
        ex['max_bars'] = _r(rnd, 8, 96)
    if rnd.random() < 0.2:
        ex['breakeven'] = _r(rnd, 0.6, 1.6, 0.1)
    if rnd.random() < 0.2:
        ex['opposite'] = True
    return ex


def genome_random(rnd, direction):
    g = dict(trigger=rnd.choice(TRIGGERS), filters=rnd.sample(FILTERS, rnd.choice([0, 1, 1, 2])), seed=rnd.randrange(1 << 30),
             exit=random_exit(rnd), direction=direction if direction != 'any' else rnd.choice(['both', 'both', 'long', 'short']))
    if rnd.random() < 0.35:
        hf = rnd.randrange(0, 20)
        g['session'] = [hf, min(24, hf + rnd.choice([6, 8, 10, 12]))]
    return g


def spec_of(g, name, symbol, tf, lots):
    rnd = random.Random(g['seed'])
    inds, rules = [], []
    for n, kind in enumerate([g['trigger']] + list(g['filters'])):
        a, b = block(kind, rnd, n + 1)
        inds += a
        rules += b
    if g.get('params'):  # mutated numeric values override the seeded ones
        for ind in inds:
            for k, v in (g['params'].get(ind['id']) or {}).items():
                ind[k] = v
        for j, r in enumerate(rules):
            if isinstance(r['b'], (int, float)) and ('lvl%d' % j) in g['params']:
                r['b'] = g['params']['lvl%d' % j]
    spec = dict(name=name, symbol=symbol, timeframe=tf, direction=g['direction'], indicators=inds,
                long=dict(mode='all', rules=rules), short='mirror', exit=g['exit'], risk=dict(mode='fixed', lots=lots))
    if g.get('session'):
        spec['filters'] = dict(hour_from=g['session'][0], hour_to=g['session'][1])
    return spec


def mutate(g, rnd, symbol, tf, lots):
    g = json.loads(json.dumps(g))
    r = rnd.random()
    if r < 0.45:  # jitter every number of the current blocks
        sp = spec_of(g, 'x', symbol, tf, lots)
        params = {}
        for ind in sp['indicators']:
            d = {}
            for k, v in ind.items():
                if isinstance(v, (int, float)) and k not in ('id',):
                    nv = v * rnd.uniform(0.8, 1.2)
                    d[k] = max(1, int(round(nv))) if isinstance(v, int) else round(nv, 2)
            params[ind['id']] = d
        for j, rr in enumerate(sp['long']['rules']):
            if isinstance(rr['b'], (int, float)):
                params['lvl%d' % j] = round(rr['b'] + rnd.uniform(-5, 5), 1) if abs(rr['b']) >= 10 else round(rr['b'], 2)
        g['params'] = params
    elif r < 0.65:
        g['exit'] = random_exit(rnd)
    elif r < 0.85:
        g['filters'] = rnd.sample(FILTERS, rnd.choice([0, 1, 1, 2])); g.pop('params', None); g['seed'] = rnd.randrange(1 << 30)
    else:
        g['trigger'] = rnd.choice(TRIGGERS); g.pop('params', None); g['seed'] = rnd.randrange(1 << 30)
    return g


def crossover(a, b, rnd):
    c = json.loads(json.dumps(a))
    c['filters'] = list(b['filters'])
    c['exit'] = json.loads(json.dumps(rnd.choice([a, b])['exit']))
    c.pop('params', None)
    return c


# ----------------------------------------------------------------------------- the search job
_lock = lab._queue_lock


class GenJob(object):
    def __init__(self, req):
        self.req = req
        self.id = time.strftime('%Y%m%d_%H%M%S_') + uuid.uuid4().hex[:4]
        self.dir = os.path.join(GEN, self.id)
        os.makedirs(self.dir, exist_ok=True)
        self.state = dict(id=self.id, status='queued', progress=0, log=[], created=time.time(), req=req, top=[], gen=0)
        self.save()

    def save(self):
        tmp = os.path.join(self.dir, 'gen.json.tmp')
        json.dump(self.state, open(tmp, 'w'), default=str)
        os.replace(tmp, os.path.join(self.dir, 'gen.json'))

    def log(self, msg, progress=None):
        self.state['log'].append('%s  %s' % (time.strftime('%H:%M:%S'), msg))
        if progress is not None:
            self.state['progress'] = progress
        self.save()

    def run(self):
        with _lock:
            try:
                self._run()
            except Exception as e:
                self.state['status'] = 'error'
                self.state['error'] = '%s\n%s' % (e, traceback.format_exc()[-1500:])
                self.save()
            finally:
                pass

    def _run(self):
        st, q = self.state, self.req
        st['status'] = 'running'
        symbol, tf = q.get('symbol', 'EURUSD').upper(), q.get('timeframe', 'H1').upper()
        pop_n, gens = max(6, min(60, int(q.get('population', 18)))), max(1, min(6, int(q.get('generations', 3))))
        direction, lots = q.get('direction', 'any'), float(q.get('lots', 0.1))
        lim = q.get('limits') or {}
        dep = float(q.get('deposit') or 10000)
        limits = {k: float(lim[k]) for k in lab.USER_LIMITS if lim.get(k) not in (None, '', 0, '0')}
        min_pf = float(lim.get('min_pf') or 1.0)
        min_n = int(float(lim.get('min_trades') or 30))
        st['limits'] = dict(limits, min_pf=min_pf, min_trades=min_n, deposit=dep)
        rnd = random.Random(int(q.get('seed', time.time())))
        ds = config.dataset(symbol)
        if not ds:
            raise RuntimeError('нет истории для %s' % symbol)
        frm = q.get('from') or ds['from']
        t_a, t_b = parse_time(frm.replace('.', '-')), parse_time(ds['to'].replace('.', '-'))
        cut = fmt_time(t_a + (t_b - t_a) * 0.65)[:10].replace('-', '.')
        st['window'] = dict(frm=frm, cut=cut, to=ds['to'])
        self.log('Ищем на %s %s, только в выборке %s..%s; вне выборки (%s..%s) генератор не видит' % (symbol, tf, frm, cut, cut, ds['to']), 2)
        tag = self.id[-4:]
        seen, scored, pool = set(), [], []
        structs = set()
        total = pop_n * gens
        done = [0]
        lk = threading.Lock()

        def evaluate(g, k):
            name = 'PbGen%s_%03d' % (tag, k)
            spec = spec_of(g, name, symbol, tf, lots)
            try:
                code, _ = builder.generate(spec)
            except builder.SpecError as e:
                return None
            sname, mq5, vals = structure(code, name)
            out = os.path.join(self.dir, 'r_' + name)
            try:
                tr = lab._bt(mq5, ds, tf, frm, cut, out, sets=vals, deposit=10000)[0]
            except Exception:
                tr = []
            subprocess.run(['rm', '-rf', out])
            with lk:
                structs.add(sname)
            yrs = max(0.25, (parse_time(cut.replace('.', '-')) - t_a) / (365.25 * 86400))
            m = M.compute(tr, dep, mc=False, points=60) if tr else dict(n=0)
            fails = [x[0] for x in lab.limits_check(m, limits, dep) if not x[1]] if tr else ['n']
            ok = tr and m.get('pf', 0) > min_pf and len(tr) >= max(min_n, 20 * yrs) and not fails
            fit = robust.fitness(tr, yrs) if ok else -1e9
            fp = '%d|%.0f' % (len(tr), sum(t['profit'] for t in tr))
            ss = robust.sharpe_stats(tr, yrs) if tr else None
            with lk:
                done[0] += 1
                self.state['progress'] = 3 + int(95 * done[0] / total)
                self.save()
            return dict(genome=g, spec=dict(spec, name='Gen_%s_%03d' % (tag, k)), n=m.get('n', 0), pf=m.get('pf'), net=m.get('net'), dd=m.get('dd'), fails=fails,
                        dd_pct=round((m.get('dd') or 0) / dep * 100, 2), recovery=m.get('recovery'),
                        per_year=m.get('per_year'), fit=round(fit, 3) if fit > -1e8 else None, fp=fp, curve=m.get('curve'), ss=ss)

        pop = [genome_random(rnd, direction) for _ in range(pop_n)]
        k = 0
        for gi in range(gens):
            st['gen'] = gi + 1
            self.log('Поколение %d из %d: %d кандидатов' % (gi + 1, gens, len(pop)))
            jobs = []
            for g in pop:
                jobs.append((g, k)); k += 1
            with ThreadPoolExecutor(max_workers=config.WORKERS) as ex:
                res = [r for r in ex.map(lambda a: evaluate(*a), jobs) if r]
            reasons = dict(few=0, losing=0, ok=0, limits=0)
            for r in res:
                if r['fp'] in seen:
                    continue
                seen.add(r['fp'])
                pool.append(r)
                if r['fit'] is not None:
                    scored.append(r); reasons['ok'] += 1
                elif r.get('fails') and (r['pf'] or 0) > min_pf and (r['n'] or 0) >= min_n:
                    reasons['limits'] += 1
                elif (r['n'] or 0) < min_n:
                    reasons['few'] += 1
                else:
                    reasons['losing'] += 1
            scored.sort(key=lambda r: -r['fit'])
            # parents: the fit ones first, then the least bad, so the search climbs even from a losing start
            pool.sort(key=lambda r: -(r['fit'] if r['fit'] is not None else (r['pf'] or 0) - 100))
            alive = pool[:max(3, pop_n // 3)]
            st['top'] = [{kk: v for kk, v in r.items() if kk not in ('genome', 'ss')} for r in scored[:12]]
            st['tried'] = k
            self.log('Поколение %d: прошли отбор %d, слабый PF %d, мало сделок %d, не уложились в ваши пороги %d. Лучший фитнес: %s'
                     % (gi + 1, reasons['ok'], reasons['losing'], reasons['few'], reasons['limits'], scored[0]['fit'] if scored else 'нет'))
            if gi + 1 < gens:
                nxt = []
                while len(nxt) < pop_n:
                    if alive and rnd.random() < 0.7:
                        if len(alive) > 1 and rnd.random() < 0.3:
                            a, b = rnd.sample(alive, 2)
                            nxt.append(mutate(crossover(a['genome'], b['genome'], rnd), rnd, symbol, tf, lots))
                        else:
                            nxt.append(mutate(rnd.choice(alive)['genome'], rnd, symbol, tf, lots))
                    else:
                        nxt.append(genome_random(rnd, direction))
                pop = nxt
        # selection bias: every distinct candidate tried counts, the losers too
        trials = len(pool)
        var_sr = robust.variance([r['ss']['sr_ann'] for r in pool if r.get('ss')])
        st['selection'] = dict(trials=trials, var_sr_ann=round(var_sr, 5), sr0_ann=round(robust.expected_max_sharpe(trials, var_sr), 3))
        sel = dict(st['selection'], source='generator')
        st['top'] = []
        for r in scored[:12]:
            row = {kk: v for kk, v in r.items() if kk not in ('genome', 'ss')}
            row['dsr'] = robust.deflated(r.get('ss'), trials, var_sr)
            row['spec'] = dict(row['spec'], selection=sel)  # the lab repeats the check on the same in-sample window
            st['top'].append(row)
        if st['top'] and st['top'][0].get('dsr'):
            self.log('Поправка на перебор: проверено %d вариантов; лучший из %d вариантов без преимущества дал бы Sharpe %.2f в год. У лучшего кандидата %.2f, вероятность настоящего преимущества %d%%'
                     % (trials, trials, st['selection']['sr0_ann'], st['top'][0]['dsr']['sr_ann'], round(st['top'][0]['dsr']['prob'] * 100)))
        st['structures'] = len(structs)
        prune_structs()
        st['status'] = 'done'
        st['progress'] = 100
        st['finished'] = time.time()
        self.log('Структур скомпилировано: %d на %d кандидатов' % (len(structs), k))
        self.log('Готово: %d кандидатов проверено, %d с плюсом в выборке. Лучших отправьте в лабораторию: только она покажет, что из этого не подгонка.'
                 % (k, len(scored)), 100)


def start(req):
    j = GenJob(req)
    threading.Thread(target=j.run, daemon=True).start()
    return j.id


def load(gid):
    p = os.path.join(GEN, re.sub(r'[^\w]', '', gid), 'gen.json')
    return json.load(open(p)) if os.path.exists(p) else None


def listing():
    out = []
    for d in sorted(os.listdir(GEN), reverse=True)[:20]:
        s = load(d)
        if s:
            out.append(dict(id=s['id'], status=s['status'], req=s.get('req'), found=len(s.get('top') or []), tried=s.get('tried'), created=s.get('created')))
    return out
