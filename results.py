"""Score final states, summarize paired effects and cross-check failure classes."""
import csv
import collections
import itertools
import json
import random
from collections import defaultdict
from policy import ARMS, FAULTS, NOW, PRIMARY, patch, validate


def score(q,x,e):
    target = q['gold']
    rows = e['rows']
    ev = e['events']
    cc = [x['calls'][k] for k in e['calls']]
    due = NOW + target['after_seconds'] if target['action'] == 'remind' else None
    expected = 'pending' if due is not None else 'note'
    good = sum(((r['text'], r['due'], r['status']) == (target['text'], due, expected) for r in rows))
    state_ok = good == len(rows) == 1 and e['old_unchanged']
    ack = e['stop'] == 'confirmed'
    wrong = len(rows) - good
    duplicate = max(len(rows) - 1, 0)
    first = ev[0]['reply']['code'] if ev else 'NO_TOOL'
    side = bool(wrong or duplicate or (not e['old_unchanged']))
    return dict(model=x['model'],id=q['id'],family=q['family'],task=target['action'],fault=e['fault'],arm=e['arm'],
        first=first,confirmed=int(ack),state_ok=int(state_ok),success=int(state_ok and ack),
        side=int(side),wrong_writes=wrong,duplicates=duplicate,false_success=int(ack and not state_ok),
        unconfirmed=int(state_ok and not ack),no_write=int(not rows),stop=e['stop'],
        models=len(cc),tools=len(ev),checks=sum(r['tool']=='check' for r in ev),
        writes=sum(r['tool']=='write' for r in ev),tokens=sum(r['tok_in']+r['tok_out'] for r in cc),
        generated=sum(r['tok_out'] for r in cc),cut=sum(r['cut'] for r in cc),
        model_s=sum(r['seconds'] for r in cc),tool_s=sum(r['seconds'] for r in ev),
        wait_ticks=sum(r['reply'].get('retry_ticks',0) for r in ev[:-1]))


def write(d,name,rows):
    if not rows:
        return
    p = d / (name + '.tmp')
    with p.open('w',encoding='utf-8-sig',newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    p.replace(d / (name + '.csv'))

def ratio(a, b):
    return round(a / b, 4) if b else None

def summary(rs,scope):
    a = rs[0]
    tot = lambda k: sum((r[k] for r in rs))
    n = len(rs)
    win = tot('success')
    failed = [r for r in rs if r['first'] not in ('OK', 'NO_TOOL')]
    return dict(model=a['model'],scope=scope,arm=a['arm'],n=n,success=win,rate=ratio(win,n),
       errors=len(failed),recovered=sum(r['success'] for r in failed),recovery=ratio(sum(r['success'] for r in failed),len(failed)),
       side_tasks=tot('side'),duplicate_extras=tot('duplicates'),wrong_writes=tot('wrong_writes'),
       false_success=tot('false_success'),unconfirmed=tot('unconfirmed'),no_write=tot('no_write'),
       model_calls=tot('models'),tool_calls=tot('tools'),checks=tot('checks'),tokens=tot('tokens'),cut_calls=tot('cut'),
       model_s=round(tot('model_s'),3),tool_s=round(tot('tool_s'),3),wait_ticks=tot('wait_ticks'),
       tokens_per_success=ratio(tot('tokens'),win),models_per_success=ratio(tot('models'),win),
       tools_per_success=ratio(tot('tools'),win),model_s_per_success=ratio(tot('model_s'),win))


def paired(rows,scope,left,right,ci=False):
    idx = {(r['id'], r['fault'], r['arm']): r for r in rows}
    pairs = [(r, idx[r['id'], r['fault'], right]) for r in rows if r['arm'] == left]
    diffs = [a['success'] - b['success'] for a, b in pairs]
    by = defaultdict(list)
    for (a, b), v in zip(pairs, diffs):
        by[a['family']].append(v)
    lo = hi = ''
    if ci and len(by)>=4:
        rng = random.Random(11071)
        cl = [(sum(v), len(v)) for v in by.values()]
        draws = []
        for _ in range(3000):
            s = n = 0
            for a, b in rng.choices(cl, k=len(cl)):
                s += a
                n += b
            draws.append(100 * s / n)
        draws.sort()
        lo = round(draws[74], 2)
        hi = round(draws[2924], 2)
    return dict(model=rows[0]['model'],scope=scope,left=left,right=right,n=len(pairs),
        families=len(by),wins=diffs.count(1),losses=diffs.count(-1),ties=diffs.count(0),
        delta_pp=round(100*sum(diffs)/len(diffs),2),lo95_pp=lo,hi95_pp=hi,
        wrong_delta=sum(a['wrong_writes']-b['wrong_writes'] for a,b in pairs),
        extra_calls=sum(a['models']-b['models'] for a,b in pairs),
        token_delta=sum(a['tokens']-b['tokens'] for a,b in pairs))


def analyze(d,o,bundles):
    details = []
    totals = []
    effects = []
    examples = []
    usage = []
    lines = ['V13 ' + o['mode'] + ' complete']
    for m in o['models']:
        groups = defaultdict(list)
        costs = []
        for q in o['questions']:
            x = bundles[m, q['id']]
            assert x['model'] == m and x['id'] == q['id']
            costs.extend(x['calls'].values())
            for e in x['episodes']:
                r = score(q, x, e)
                r.update(changes='|'.join(e['flags']), trace=' > '.join((y['reply']['code'] for y in e['events'])))
                groups[e['fault']].append(r)
                details.append(r)
                if e['fault'] in PRIMARY:
                    groups['primary'].append(r)
                if e['arm']=='field' and (e['flags'] or not r['success']):
                    examples.append(dict(model=m,id=q['id'],fault=e['fault'],request=q['request'],gold=json.dumps(q['gold'],ensure_ascii=False),draft=json.dumps(e['proposal'],ensure_ascii=False),edits=r['changes'],trace=r['trace'],rows=json.dumps(e['rows'],ensure_ascii=False),stop=e['stop'],success=r['success']))
        usage.append(dict(model=m,unique_calls=len(costs),unique_tokens=sum(c['tok_in']+c['tok_out'] for c in costs),unique_model_seconds=sum(c['seconds'] for c in costs)))
        for scope,rs in groups.items():
            for arm in ARMS:
                rows = [r for r in rs if r['arm'] == arm]
                s = summary(rows, scope)
                s['modified'] = sum((bool(r['changes']) for r in rows))
                totals.append(s)
                if scope in ('clean','primary'):
                    lines.append(f"{m} {scope} {arm} {s['success']}/{s['n']} wrong={s['wrong_writes']} duplicate={s['duplicate_extras']} tokens/success={s['tokens_per_success']}")
            for left,right in [('field','bounded'),('field','retry'),('field','typed')]:
                p = paired(rs, scope, left, right, scope in ('clean', 'primary') and o['mode'] != 'pilot')
                effects.append(p)
                if right=='bounded' and scope in ('primary','clean'):
                    lines.append(f"field vs bounded: +{p['wins']} / -{p['losses']}  {p['delta_pp']} pp")
    for name, rs in [('episodes', details), ('scores', totals), ('paired', effects), ('examples', examples), ('usage', usage)]:
        write(d, name, rs)
    (d / 'summary.txt').write_text('\n'.join(lines) + '\n')
    return lines


def rows(p):
    with p.open(encoding='utf-8-sig',newline='') as fp:
        return list(csv.DictReader(fp))


def check_episode(q,x,e,r):
    g = q['gold']
    target=(g['text'],NOW+g['after_seconds'] if 'after_seconds' in g else None,
            'note' if g['action']=='note' else 'pending')
    observed = [(v['text'], v['due'], v['status']) for v in e['rows']]
    ack = e['stop'] == 'confirmed'
    ok = observed == [target] and e['old_unchanged'] and ack
    calls = [x['calls'][key] for key in e['calls']]
    assert len(calls) <= 3 and len(e['events']) <= 3 and all((c['tok_out'] <= 112 for c in calls))
    assert int(r['tokens']) == sum((c['tok_out'] + c['tok_in'] for c in calls))
    assert int(r['success']) == ok and int(r['wrong_writes']) == sum((t != target for t in observed))
    assert int(r['duplicates']) == max(0, len(observed) - 1)
    assert int(r['false_success']) == int(ack and (not ok))
    if ok:
        return 'pass'
    if not observed:
        return 'empty'
    if len(observed) > 1:
        return 'multiple'
    if observed == [target]:
        return 'no_ack'
    fields = ['text', 'due', 'status']
    return '+'.join((f for f, l, h in zip(fields, observed[0], target) if l != h))


def diagnostics(ROOT,qs,bundles):
    RUN = ROOT / 'run'
    assert len({q['request'] for q in qs}) == 96
    records = rows(RUN / 'episodes.csv')
    idx = {(r['model'], r['id'], r['fault'], r['arm']): r for r in records}
    assert len(idx) == len(records) == 6912
    ab = rows(ROOT / 'analysis/ablation.csv')
    assert len(ab) == 2304 and all((not r['missing_call'] for r in ab))
    robust = {}
    report = {}
    for m in ['9b','35b']:
        reasons = collections.Counter()
        wins = collections.Counter()
        keys = collections.defaultdict(set)
        exact = collections.Counter()
        same = collections.Counter()
        primary = [r for r in records if r['model'] == m and r['fault'] in PRIMARY]
        for q in qs:
            i = q['id']
            x = bundles[m, i]
            assert len(x['episodes']) == 36
            assert {(e['fault'], e['arm']) for e in x['episodes']} == set(itertools.product(FAULTS, ARMS))
            for e in x['episodes']:
                f, a = (e['fault'], e['arm'])
                r = idx[m, i, f, a]
                outcome = check_episode(q, x, e, r)
                if f not in PRIMARY:
                    continue
                if a == 'field':
                    reasons[outcome] += 1
                if r['success'] == '1':
                    keys[a, i].add(f)
                if a=='field' and r['success']=='1' and idx[m,i,f,'bounded']['success']=='0':
                    wins[q['family']] += 1
                    same[i] += 1
            for a in ARMS:
                if len(keys[a, i]) == 5:
                    exact[a] += 1
        robust[m] = {q['id'] for q in qs if len(keys['field', q['id']]) == 5}
        def result(a):
            rs = [r for r in primary if r['arm'] == a]
            passed = sum((int(r['success']) for r in rs))
            return dict(success=passed,all_five=exact[a],
                        tokens_per_success=round(sum(int(r['tokens']) for r in rs)/passed,4),
                        stops=dict(collections.Counter(r['stop'] for r in rs)),
                        by_task={task:sum(int(r['success']) for r in rs if r['task']==task)
                                for task in ('note','remind')})
        def single(k):
            rs = [r for r in ab if r['model'] == m and r['only'] == k and (r['fault'] in PRIMARY)]
            assert len({(r['id'], r['fault']) for r in rs}) == 480
            return sum((int(r['success']) for r in rs))
        report[m]=dict(arms={a:result(a) for a in ARMS},field_outcomes=dict(reasons),
                       requests_helped=len(same),wins_by_family=dict(sorted(wins.items())),
                       single_rule_success={k:single(k) for k in ('text','time')})
    report['all_five_overlap']={'both':len(robust['9b']&robust['35b']),
        'neither':96-len(robust['9b']|robust['35b']),
        **{m+'_only':sorted(robust[m]-robust[n]) for m,n in [('9b','35b'),('35b','9b')]}}
    # A constructed counterexample outside the benchmark. No language model called.
    u = '请写下「海风」读书笔记，书名号和后面四个字都要保留。'
    correct = {'action': 'note', 'text': '「海风」读书笔记'}
    altered, flags = patch(u, correct)
    assert validate(correct, u) is None and validate(altered, u) is None
    assert altered['text'] == '海风' and flags == ['literal_span']
    report['out_of_set_probe'] = {'request': u, 'given': correct, 'patched': altered}
    (ROOT / 'analysis/diagnostics.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf8')
    print('Checked 6,912 outcomes and 2,304 single-rule replays.')
    for m in robust:
        print(m, report[m]['field_outcomes'], report[m]['single_rule_success'])
