"""Trade journals of every kind -> one list of closed trades.

A trade is a dict:
  ot, ct     open / close time, epoch seconds (broker clock as given by the source)
  sym        symbol, upper case, no suffix separators
  side       +1 buy / -1 sell
  lots, op, cp, sl, tp   (sl/tp None = unknown, 0 = none)
  profit     net money result (profit + commission + swap)
  swap, comm money parts (0 when unknown)
  mae        worst floating money result of the trade (negative) or None
  reason     'sl' | 'tp' | '' exit reason when the source tells it
Loaders return (trades, meta). meta always has 'source' and may have 'deposit', 'quality', 'model', 'symbol', ...
"""
import calendar
import csv
import datetime as _dt
import html
import io
import json
import re

EPOCH = _dt.datetime(1970, 1, 1)
_FAST = re.compile(r'^(\d{4})[.\-/](\d\d)[.\-/](\d\d)(?:[ T](\d\d):(\d\d)(?::(\d\d))?(?:\.\d+)?)?$')


# ----------------------------------------------------------------------------- helpers
def _num(s):
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return float(s)
    s = str(s).replace('\xa0', '').replace(' ', '').replace('$', '').replace('%', '').replace(',', '')
    if s in ('', '-', '--'):
        return None
    try:
        return float(s)
    except ValueError:
        return None


_TFMT = ['%Y.%m.%d %H:%M:%S', '%Y.%m.%d %H:%M', '%Y-%m-%d %H:%M:%S', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%d %H:%M',
         '%m/%d/%Y %H:%M:%S', '%m/%d/%Y %H:%M', '%d.%m.%Y %H:%M:%S', '%d.%m.%Y %H:%M', '%Y.%m.%d', '%Y-%m-%d',
         '%d/%m/%Y %H:%M:%S', '%d/%m/%Y %H:%M']


def parse_time(s):
    """Any common journal date -> epoch seconds (naive, the source's own clock)."""
    if s is None:
        return None
    if isinstance(s, (int, float)):
        v = float(s)
        return v / 1000.0 if v > 1e11 else v
    s = str(s).strip()
    if not s:
        return None
    m = _FAST.match(s)
    if m:  # YYYY.MM.DD / YYYY-MM-DD / YYYY/MM/DD [HH:MM[:SS]] - the common case, no strptime
        y, mo, d, h, mi, se = (int(x) if x else 0 for x in m.groups())
        try:
            return float(calendar.timegm((y, mo, d, h, mi, se)))
        except (ValueError, OverflowError):
            return None
    if re.match(r'^\d{9,13}(\.\d+)?$', s):
        v = float(s)
        return v / 1000.0 if v > 1e11 else v
    s2 = s.split('.')[0] if re.match(r'.*:\d\d\.\d+$', s) else s
    s2 = s2.replace('Z', '').split('+')[0] if 'T' in s2 else s2
    for f in _TFMT:
        try:
            return (_dt.datetime.strptime(s2, f) - EPOCH).total_seconds()
        except ValueError:
            pass
    return None


def fmt_time(t):
    return (EPOCH + _dt.timedelta(seconds=t)).strftime('%Y-%m-%d %H:%M')


def clean_sym(s):
    s = (s or '').upper().replace('/', '').replace('@', '').strip()
    s = re.sub(r'[._#!-]+[A-Z0-9]{0,4}$', '', s) if re.match(r'^[A-Z]{6}[._#!-]', s) else s
    return s


def _side(s):
    s = (s or '').strip().lower()
    if s.startswith('buy') or s in ('long', 'b', '0'):
        return 1
    if s.startswith('sell') or s in ('short', 's', '1'):
        return -1
    return 0


def _read_text(path_or_bytes):
    raw = path_or_bytes if isinstance(path_or_bytes, bytes) else open(path_or_bytes, 'rb').read()
    if raw[:2] in (b'\xff\xfe', b'\xfe\xff'):
        return raw.decode('utf-16', errors='ignore')
    if raw[:3] == b'\xef\xbb\xbf':
        return raw[3:].decode('utf-8', errors='ignore')
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError:
        return raw.decode('latin-1', errors='ignore')


def _cells(row):
    return [html.unescape(re.sub(r'<[^>]+>', '', x)).replace('\xa0', ' ').strip()
            for x in re.findall(r'<t[dh][^>]*>(.*?)</t[dh]>', row, re.S)]


# ----------------------------------------------------------------------------- deal pairing
def pair_deals(deals, sl_by_order=None):
    """MT5 deal list (time, symbol, type buy/sell, direction in/out/inout, volume, price, commission, swap,
    profit, order, comment) -> closed trades, FIFO per symbol. Partial closes split the opening deal."""
    sl_by_order = sl_by_order or {}
    open_q = {}  # sym -> list of [deal, remaining volume]
    out = []
    for d in deals:
        typ = (d.get('type') or '').lower()
        if typ not in ('buy', 'sell'):
            continue
        sym = clean_sym(d.get('symbol') or 'SYM')
        dr = (d.get('direction') or '').lower()
        vol = d.get('volume') or 0.0
        side = 1 if typ == 'buy' else -1
        q = open_q.setdefault(sym, [])
        if dr == 'in':
            q.append([d, vol, side])
            continue
        if dr not in ('out', 'inout', 'out by'):
            continue
        # an out deal of side s closes positions of side -s
        rem = vol
        total_vol = vol if vol else 1.0
        tot_profit = (d.get('profit') or 0.0)
        tot_comm = (d.get('commission') or 0.0)
        tot_swap = (d.get('swap') or 0.0)
        comment = (d.get('comment') or '').lower()
        reason = 'sl' if comment.startswith('sl') else 'tp' if comment.startswith('tp') else ''
        i = 0
        while rem > 1e-9 and i < len(q):
            od, ovol, oside = q[i]
            if oside != -side:
                i += 1
                continue
            take = min(ovol, rem)
            frac = take / total_vol
            ofrac = take / (od.get('volume') or take)
            slv, tpv = sl_by_order.get(od.get('order'), (None, None))
            if reason == 'sl' and not slv:
                slv = d.get('price')  # a server stop closed it, so there was one (set after entry)
            if reason == 'tp' and not tpv:
                tpv = d.get('price')
            out.append(dict(pos=od.get('deal') or od.get('order') or id(od), ot=parse_time(od['time']), ct=parse_time(d['time']), sym=sym, side=oside, lots=take,
                            op=od.get('price'), cp=d.get('price'), sl=slv, tp=tpv,
                            profit=tot_profit * frac + tot_comm * frac + tot_swap * frac + (od.get('commission') or 0.0) * ofrac,
                            swap=tot_swap * frac, comm=tot_comm * frac + (od.get('commission') or 0.0) * ofrac,
                            mae=None, reason=reason))
            q[i][1] -= take
            rem -= take
            if q[i][1] <= 1e-9:
                q.pop(i)
        if dr == 'inout' and rem > 1e-9:
            q.append([dict(d, volume=rem, commission=0.0), rem, side])
    out.sort(key=lambda t: (t['ct'], t['ot']))
    return out


# ----------------------------------------------------------------------------- MT5 html reports
def load_mt5_html(path_or_bytes):
    txt = _read_text(path_or_bytes)
    # the account history report has a Positions section; the tester report only Orders + Deals
    if re.search(r'>\s*Positions\s*<', txt):
        return _load_history_positions(txt)
    return _load_tester_report(txt)


def _summary(head):
    cells = [c.strip() for c in html.unescape(re.sub(r'<[^>]+>', '\t', head)).split('\t') if c.strip()]
    summ = {}
    for i, c in enumerate(cells):
        if c.endswith(':') and i + 1 < len(cells) and c[:-1] not in summ:
            summ[c[:-1]] = cells[i + 1]
    return summ


def _load_tester_report(txt):
    io_ = txt.find('>Orders<')
    id_ = txt.find('>Deals<')
    summ = _summary(txt[:io_ if io_ > 0 else len(txt)])
    sl_by_order = {}
    seg = txt[io_:id_] if 0 <= io_ < id_ else ''
    for r in re.findall(r'<tr[^>]*>(.*?)</tr>', seg, re.S):
        c = _cells(r)
        if len(c) >= 11 and re.match(r'\d{4}\.\d\d\.\d\d', c[0]):
            try:
                sl_by_order[int(c[1])] = (_num(c[6]) or 0.0, _num(c[7]) or 0.0)
            except ValueError:
                pass
    deals = []
    for r in re.findall(r'<tr[^>]*>(.*?)</tr>', txt[id_:] if id_ >= 0 else '', re.S):
        c = _cells(r)
        if len(c) < 13 or not re.match(r'\d{4}\.\d\d\.\d\d', c[0]):
            continue
        deals.append(dict(time=c[0], symbol=c[2], type=c[3], direction=c[4], volume=_num(c[5]), price=_num(c[6]),
                          order=int(c[7]) if c[7].isdigit() else 0, commission=_num(c[8]) or 0.0, swap=_num(c[9]) or 0.0,
                          profit=_num(c[10]) or 0.0, balance=_num(c[11]), comment=c[12]))
    trades = pair_deals(deals, sl_by_order)
    dep = _num((summ.get('Initial Deposit') or '').split('(')[0])
    meta = dict(source='mt5_tester', kind='tester', summary=summ, deposit=dep, symbol=summ.get('Symbol'),
                expert=summ.get('Expert'), quality=summ.get('History Quality'), period=summ.get('Period'),
                company=summ.get('Company'), deals=deals)
    return trades, meta


def _load_history_positions(txt):
    a = txt.find('>Positions<')
    b = txt.find('>Orders<', a + 1)
    seg = txt[a:b if b > a else len(txt)]
    summ = _summary(txt[:a])
    trades = []
    for r in re.findall(r'<tr[^>]*>(.*?)</tr>', seg, re.S):
        c = [x for x in _cells(r)]
        if len(c) < 13 or not re.match(r'\d{4}\.\d\d\.\d\d', c[0]):
            continue
        side = _side(c[3])
        if not side:
            continue
        # some exports carry an empty spacer cell before the close price block
        if not re.match(r'\d{4}\.\d\d\.\d\d', c[8]) and len(c) > 13 and re.match(r'\d{4}\.\d\d\.\d\d', c[9]):
            c = c[:8] + c[9:]
        comm, swap, prof = _num(c[10]) or 0.0, _num(c[11]) or 0.0, _num(c[12]) or 0.0
        trades.append(dict(ot=parse_time(c[0]), ct=parse_time(c[8]), sym=clean_sym(c[2]), side=side, lots=_num(c[4]) or 0.0,
                           op=_num(c[5]), cp=_num(c[9]), sl=_num(c[6]) or 0.0, tp=_num(c[7]) or 0.0,
                           profit=prof + comm + swap, swap=swap, comm=comm, mae=None, reason=''))
    trades = [t for t in trades if t['ot'] and t['ct']]
    trades.sort(key=lambda t: (t['ct'], t['ot']))
    return trades, dict(source='mt5_history', kind='live', summary=summ, company=summ.get('Company'),
                        account=summ.get('Account'))


# ----------------------------------------------------------------------------- CSV journals
ALIASES = {
    'ot': ['open date', 'open time', 'opentime', 'open_time', 'time open', 'entry time', 'opened', 'dateopen', 'time'],
    'ct': ['close date', 'close time', 'closetime', 'close_time', 'time close', 'exit time', 'closed', 'dateclosed'],
    'sym': ['symbol', 'instrument', 'currency', 'pair', 'item', 'market', 'sym'],
    'side': ['action', 'type', 'side', 'direction', 'tradetype', 'buy/sell', 'act'],
    'lots': ['units/lots', 'lots', 'lot', 'volume', 'size', 'quantity', 'quant', 'units'],
    'op': ['open price', 'openprice', 'open_price', 'entry price', 'price open', 'priceopen', 'entry', 'avgentry', 'p'],
    'cp': ['close price', 'closeprice', 'close_price', 'exit price', 'price close', 'priceclosed', 'exit', 'avgexit', 'p2'],
    'sl': ['sl', 's/l', 'stop loss', 'stoploss', 'stop_loss'],
    'tp': ['tp', 't/p', 'take profit', 'takeprofit', 'take_profit'],
    'profit': ['profit', 'net profit', 'netpnl', 'pnl', 'p/l', 'result', 'pldollars', 'profit/loss', 'net'],
    'comm': ['commission', 'commissions', 'comm', 'fee', 'fees'],
    'swap': ['swap', 'swaps', 'interest', 'rollover'],
    'mae': ['min(usd)', 'mae', 'worst', 'max adverse', 'worstdrawdown'],
}


def _header_map(header):
    h = [x.strip().lower().replace('﻿', '') for x in header]
    m = {}
    # MQL5 signal "positions.csv": Time;Type;Volume;Symbol;Price;[S/L;T/P;]Volume;Time;Price;Commission;Swap;Profit
    if h.count('time') == 2 and h.count('price') == 2:
        ti = [i for i, x in enumerate(h) if x == 'time']
        pi = [i for i, x in enumerate(h) if x == 'price']
        m.update(ot=ti[0], ct=ti[1], op=pi[0], cp=pi[1])
    for key, names in ALIASES.items():
        if key in m:
            continue
        for n in names:
            if n in h:
                m[key] = h.index(n)
                break
    return m


def load_csv(path_or_bytes):
    txt = _read_text(path_or_bytes)
    sample = txt[:4000]
    delim = max([',', ';', '\t'], key=lambda d: sample.split('\n')[0].count(d))
    rows = list(csv.reader(io.StringIO(txt), delimiter=delim))
    rows = [r for r in rows if any(x.strip() for x in r)]
    if not rows:
        return [], dict(source='csv', kind='unknown')
    header = [x.strip().lower() for x in rows[0]]
    # bt / MT5 deal list
    if 'direction' in header and 'deal' in header:
        idx = {k: header.index(k) for k in header}
        deals = []
        for r in rows[1:]:
            g = lambda k: r[idx[k]] if k in idx and idx[k] < len(r) else ''
            deals.append(dict(time=g('time'), symbol=g('symbol') or 'SYM', type=g('type'), direction=g('direction'),
                              volume=_num(g('volume')), price=_num(g('price')), order=int(g('order') or 0) if g('order').isdigit() else 0,
                              commission=_num(g('commission')) or 0.0, swap=_num(g('swap')) or 0.0,
                              profit=_num(g('profit')) or 0.0, balance=_num(g('balance')), comment=g('comment')))
        dep = None
        for d in deals:
            if d['type'] == 'balance':
                dep = d['profit']
                break
        return pair_deals(deals), dict(source='deals_csv', kind='tester', deposit=dep, deals=deals)
    m = _header_map(rows[0])
    need = {'ot', 'ct', 'side', 'profit'}
    if not need.issubset(m):
        raise ValueError('CSV: need open time, close time, side and profit columns; got %s' % rows[0])
    myfx = 'units/lots' in header or 'pips' in header and 'open date' in header
    mql5sig = header.count('time') == 2
    trades = []
    for r in rows[1:]:
        g = lambda k: r[m[k]] if k in m and m[k] < len(r) else None
        side = _side(g('side'))
        if not side:
            continue
        ot, ct = parse_time(g('ot')), parse_time(g('ct'))
        if not ot or not ct:
            continue
        prof = _num(g('profit')) or 0.0
        comm, swap = _num(g('comm')) or 0.0, _num(g('swap')) or 0.0
        # myfxbook "Profit" excludes commission+swap; MT5 positions likewise
        net = prof + comm + swap
        mae = _num(g('mae'))
        trades.append(dict(ot=ot, ct=ct, sym=clean_sym(g('sym')), side=side, lots=_num(g('lots')) or 0.0,
                           op=_num(g('op')), cp=_num(g('cp')), sl=_num(g('sl')) if 'sl' in m else None,
                           tp=_num(g('tp')) if 'tp' in m else None, profit=net, swap=swap, comm=comm,
                           mae=(mae if mae is None or mae <= 0 else -mae), reason=''))
    trades.sort(key=lambda t: (t['ct'], t['ot']))
    return trades, dict(source='myfxbook_csv' if myfx else 'mql5_signal_csv' if mql5sig else 'csv', kind='live')


def load_any(name, data):
    """Uploaded file -> (trades, meta). name decides nothing alone; content is sniffed."""
    head = data[:3000]
    txt = _read_text(head) if isinstance(head, bytes) else head
    if '<html' in txt.lower() or '<table' in txt.lower() or name.lower().endswith(('.htm', '.html')):
        return load_mt5_html(data)
    if name.lower().endswith('.json'):
        js = json.loads(_read_text(data))
        return from_records(js if isinstance(js, list) else js.get('trades', [])), dict(source='json', kind='live')
    return load_csv(data)


def from_records(recs):
    out = []
    for r in recs:
        out.append(dict(ot=parse_time(r.get('ot') or r.get('open_time')), ct=parse_time(r.get('ct') or r.get('close_time')),
                        sym=clean_sym(r.get('sym') or r.get('symbol')), side=r.get('side') if r.get('side') in (1, -1) else _side(r.get('side') or r.get('type')),
                        lots=_num(r.get('lots')) or 0.0, op=_num(r.get('op')), cp=_num(r.get('cp')), sl=_num(r.get('sl')),
                        tp=_num(r.get('tp')), profit=_num(r.get('profit')) or 0.0, swap=_num(r.get('swap')) or 0.0,
                        comm=_num(r.get('comm')) or 0.0, mae=_num(r.get('mae')), reason=r.get('reason') or ''))
    out = [t for t in out if t['ot'] and t['ct'] and t['side']]
    out.sort(key=lambda t: (t['ct'], t['ot']))
    return out
