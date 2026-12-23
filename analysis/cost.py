"""Recompute model and token accounting from raw calls. Does not write to the archive."""
import csv, json

from collections import Counter
from itertools import product
from math import isclose

def rows(name):
    with (root/name).open(encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))

def total(records):
    sums = Counter()
    for record in records:
        sums.update(record)
    return sums

def percent(x,y):
    return 100 * (1 - y / x)

def run(m):
    master = {(r['id'], r['arm'], r['fault']): r for r in rows('episodes.csv') if r['model'] == m}
    assert len(master) == 3456
    scores = {r['arm']: r for r in rows('scores.csv') if r['model'] == m and r['scope'] == 'primary'}
    stats = {}
    for q in design['questions']:
        obs = bundles[m, q['id']]
        for e in obs['episodes']:
            a, f = (e['arm'], e['fault'])
            ids = e['calls']
            item = master[q['id'], a, f]
            v=dict(inp=sum(obs['calls'][k]['tok_in'] for k in ids),
                   out=sum(obs['calls'][k]['tok_out'] for k in ids),
                   models=len(ids),tools=len(e['events']),n=1,success=int(item['success']),
                   seconds=sum(obs['calls'][k]['seconds'] for k in ids))
            v['tokens'] = v['inp'] + v['out']
            assert int(item['tokens']) == v['tokens'] and int(item['generated']) == v['out']
            assert int(item['models']) == len(ids) and int(item['tools']) == v['tools']
            assert isclose(float(item['model_s']), v['seconds'], abs_tol=1e-06)
            stats[q['id'], a, f] = v
    assert len(stats) == len(master)
    print('\nModel', m)
    for label,fs in [('Primary', main),('Without unrelated text', main-{'ungrounded'}),('Clean',{'clean'})]:
        print(label, '| n, passes, model calls, tool calls, input, output, total, tokens/pass, model s/pass')
        def group(a):
            return total((v for (q, b, f), v in stats.items() if a == b and f in fs))
        for a in ('bounded','field'):
            x = group(a)
            assert x['n'] == 96 * len(fs)
            if fs==main:
                for k in ('tokens','success','n'):
                    assert x[k] == int(scores[a][k])
            print(a,*(x[k] for k in ('n','success','models','tools','inp','out','tokens')),
                round(x['tokens']/x['success'],3), round(x['seconds']/x['success'],3))
        b, z = (group('bounded'), group('field'))
        print('Avoided model calls',b['models']-z['models'],'| additional passes',z['success']-b['success'],
            '| token reduction %.2f%% | tokens/pass reduction %.2f%%' %
            (percent(b['tokens'],z['tokens']),percent(b['tokens']/b['success'],z['tokens']/z['success'])))
        if b['tokens']!=z['tokens']:
            print('Input share of net token savings %.2f%%' % (100 * (b['inp'] - z['inp']) / (b['tokens'] - z['tokens'])))
        pairs = [(stats[q['id'], 'bounded', f], stats[q['id'], 'field', f]) for q, f in product(design['questions'], fs)]
        print('Changes in model calls, paths with fewer / same / more:',
              *(sum(cmp(i['models'],j['models']) for i,j in pairs) for cmp in (int.__gt__,int.__eq__,int.__lt__)))


def verify(folder, inputs, archive):
    global root, design, main, bundles
    root, design, bundles = (folder, inputs, archive)
    main = set(design['primary'])
    for m in ('9b','35b'):
        run(m)
    pilot = {0, 6, 11, 12, 16, 19, 21, 23}
    print('Excluding every family represented by the optional pilot:', sorted(pilot))
    data = rows('episodes.csv')
    for m in ('9b','35b'):
        for a in ('bounded','field'):
            sub = [x for x in data if x['model'] == m and x['arm'] == a and (x['fault'] in main) and (int(x['family']) not in pilot)]
            assert len(sub) == 320
            print(m, a, sum((int(x['success']) for x in sub)), '/', len(sub))
