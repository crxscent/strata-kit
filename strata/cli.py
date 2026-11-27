"""strata command line - the same engine the web page uses, for people who build EAs with an AI agent.

  strata serve [--port 8790]                 the web platform
  strata build spec.json [-o out.mq5]        spec -> MQL5 expert
  strata test spec.json                      build + bt + IS/OOS + neighbours + costs -> verdict (needs bt)
  strata test MyEA.mq5 --symbol EURUSD --tf H1 [--set Input=V] [--fixed Input]   the same for your own expert
  strata audit report.htm|journal.csv [--pub 2025-06-01] [--compare live.csv] [--deposit 10000] [--json]
  strata rating                              rebuild the rating from the crawled sources
  strata tgbot                               Telegram audit bot (token in data/telegram.token)
  strata export-rating [-o dir]              static rating page for publishing (not published by this command)
"""
import argparse
import json
import time
import os
import sys


def _print_audit(ev, lang='ru'):
    m = ev['m']
    print('%s  score %d  grade %s' % (ev.get('file') or '', ev['score'], ev['grade']))
    print(ev['verdict_' + lang])
    print('trades %d  net %.2f  PF %.2f  win %.0f%%  DD %.2f  %.1f trades/yr  years %d/%d positive'
          % (m['n'], m['net'], m['pf'], m['win'] * 100, m['dd'], m['per_year'], m['pos_years'], m['n_years']))
    mark = {'red': '[!!]', 'yellow': '[ ! ]', 'green': '[ok]', 'info': '[ i ]'}
    for f in ev['flags']:
        print('  %s %s: %s' % (mark[f['level']], f[lang + '_t'], f[lang]))
    if ev.get('post'):
        print('  after release %(date)s: %(n_after)d trades, PF %(pf_after).2f (before %(pf_before).2f)' % ev['post'])


def main(argv=None):
    ap = argparse.ArgumentParser(prog='strata', description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest='cmd')
    p = sp.add_parser('serve'); p.add_argument('--port', type=int, default=8790); p.add_argument('--host', default='127.0.0.1')
    p = sp.add_parser('build'); p.add_argument('spec'); p.add_argument('-o')
    p = sp.add_parser('test'); p.add_argument('spec', help='spec.json or a finished .mq5'); p.add_argument('--json', action='store_true')
    p.add_argument('--symbol', default='XAUUSD'); p.add_argument('--tf', default='H1'); p.add_argument('--from', dest='frm')
    p.add_argument('--set', action='append', default=[], metavar='Input=Value'); p.add_argument('--fixed', action='append', default=[], metavar='Input')
    p = sp.add_parser('audit'); p.add_argument('file'); p.add_argument('--pub'); p.add_argument('--compare'); p.add_argument('--deposit', type=float)
    p.add_argument('--json', action='store_true'); p.add_argument('--en', action='store_true'); p.add_argument('--no-bars', action='store_true')
    sp.add_parser('rating')
    sp.add_parser('tgbot')
    sp.add_parser('sandbox-check')
    p = sp.add_parser('export-rating'); p.add_argument('-o', default=None)
    sp.add_parser('stats', help='daily visits by source, checks, shares, orders');
    p = sp.add_parser('key', help='access keys that lift the free limits'); p.add_argument('action', choices=['add', 'list'])
    p.add_argument('--days', type=int, default=30); p.add_argument('--plan', default='pro'); p.add_argument('--note', default='')
    p = sp.add_parser('ticks', help='real ticks from Exness for the lab'); p.add_argument('action', choices=['fetch', 'bars', 'info']); p.add_argument('syms', nargs='*')
    p = sp.add_parser('mcp', help='MCP server on stdio for Claude Desktop / Claude Code')
    a = ap.parse_args(argv)
    if a.cmd == 'ticks':
        from . import ticks
        ticks.main([a.action] + a.syms)
        return 0
    if a.cmd == 'mcp':
        from . import mcp
        mcp.stdio()
        return 0
    if a.cmd == 'stats':
        from . import stats
        print(stats.report(30))
        return
    if a.cmd == 'key':
        from . import limits
        if a.action == 'add':
            k, rec = limits.add_key(a.days, a.plan, a.note)
            print(k, 'until', time.strftime('%Y-%m-%d', time.gmtime(rec['until'])))
        else:
            for k, rec in sorted(limits.list_keys().items(), key=lambda x: x[1].get('until', 0)):
                print(k, rec.get('plan'), time.strftime('%Y-%m-%d', time.gmtime(rec.get('until', 0))), rec.get('note', ''))
        return 0
    if a.cmd == 'sandbox-check':
        from . import sandbox
        r = sandbox.selfcheck()
        print(sandbox.status(), r)
        return 0 if all(r.values()) else 1
    if a.cmd == 'serve':
        from .server import serve
        return serve(a.port, a.host)
    if a.cmd == 'build':
        from .builder import generate
        code, spec = generate(json.load(open(a.spec)))
        out = a.o or spec['name'] + '.mq5'
        open(out, 'w').write(code)
        print(out)
        return
    if a.cmd == 'test':
        from . import lab
        if a.spec.lower().endswith(('.mq5', '.mq4')):  # a finished expert: test it as uploaded code
            req = dict(mode='code', code=open(a.spec, encoding='utf-8', errors='ignore').read(), name=os.path.basename(a.spec),
                       symbol=a.symbol, timeframe=a.tf, sets=dict(x.split('=', 1) for x in a.set), fixed=a.fixed)
            if a.frm:
                req['from'] = a.frm
        else:
            req = json.load(open(a.spec))
        j = lab.Job(req)
        j.run()
        st = j.state
        if a.json:
            print(json.dumps(st, ensure_ascii=False, default=str, indent=1))
            return
        if st['status'] != 'done':
            print(st.get('error'))
            sys.exit(1)
        v = st['verdict']
        print('%s  (%d/%d gates)' % (v['label'], v['passed'], v['total']))
        for g in v['gates']:
            print('  %s %s: %s' % ('ok ' if g['ok'] else 'NO ', g.get('en') or g.get('ru') or g.get('key'), g.get('val')))
        print('EA: %s' % os.path.join(j.dir, st['name'] + '.mq5'))
        return
    if a.cmd == 'audit':
        from . import audit, config
        from .trades import load_any, parse_time
        tr, meta = load_any(a.file, open(a.file, 'rb').read())
        if a.deposit:
            meta['deposit'] = a.deposit
        cmp_ = load_any(a.compare, open(a.compare, 'rb').read())[0] if a.compare else None
        bars = None if a.no_bars else config.bars_lookup()
        ev = audit.evaluate(tr, meta, pub_date=parse_time(a.pub) if a.pub else None, compare=cmp_, bars=bars)
        ev['file'] = os.path.basename(a.file)
        if a.json:
            ev['m'].pop('curve', None)
            print(json.dumps(ev, ensure_ascii=False, default=str, indent=1))
        else:
            _print_audit(ev, 'en' if a.en else 'ru')
        return
    if a.cmd == 'rating':
        from . import rating
        return rating.build()
    if a.cmd == 'tgbot':
        from . import tgbot
        return tgbot.run()
    if a.cmd == 'export-rating':
        from . import static_rating
        print(static_rating.export(a.o))
        return
    ap.print_help()


if __name__ == '__main__':
    main()
