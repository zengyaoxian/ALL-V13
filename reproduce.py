"""Offline reproduction of the A4 controlled-failure experiment."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from analysis import cost
from harness import replay
from policy import PRIMARY
from results import analyze, diagnostics, score


HERE = Path(__file__).resolve().parent


def check(folder, hashes):
    for name, expected in hashes.items():
        observed = hashlib.sha256((folder / name).read_bytes()).hexdigest()
        if observed != expected:
            raise ValueError(f"Checksum mismatch in {name}")


def variants(folder, questions, records):
    with (folder / 'ablation.csv').open('w', newline='', encoding='utf8') as stream:
        writer = csv.writer(stream)
        writer.writerow(['model','id','fault','only','success','wrong','missing_call'])
        for keep in ('text', 'time'):
            for m in ('9b', '35b'):
                for q in questions:
                    key = (m, q['id'])
                    trial = replay(q, records[key], keep, PRIMARY + ('clean',))
                    for episode in trial['episodes']:
                        r = score(q, trial, episode)
                        writer.writerow([*key, r['fault'], keep, r['success'], r['wrong_writes'], ''])
    # This post hoc variant has no influence on the main scores.
    for m, expected in [('9b', 387), ('35b', 377)]:
        total = 0
        for q in questions:
            trial = replay(q, records[m, q['id']], 'intent', PRIMARY)
            total += sum(score(q, trial, e)['success'] for e in trial['episodes'])
        assert total == expected
        print(m, 'exploratory action check:', total, '/ 480')


def run(folder):
    checks = json.loads((HERE / 'checks.json').read_text(encoding='utf8'))
    check(HERE, checks['inputs'])
    design = json.loads((HERE / 'design.json').read_text(encoding='utf8'))
    with (HERE / 'records.jsonl').open(encoding='utf8') as stream:
        records = {(x['model'], x['id']): x for x in map(json.loads, stream)}
    assert len(records) == 192
    bundles = {(m,q['id']): replay(q, records[m,q['id']])
               for m in design['models'] for q in design['questions']}
    assert sum(len(x['calls']) for x in bundles.values()) == 1739
    (folder / 'run').mkdir()
    (folder / 'analysis').mkdir()
    for line in analyze(folder / 'run', design, bundles):
        print(line)
    variants(folder / 'analysis', design['questions'], records)
    diagnostics(folder, design['questions'], bundles)
    cost.verify(folder / 'run', design, bundles)
    check(folder, checks['outputs'])
    print("PASS | 8 regenerated files agree byte for byte.")


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('Assertions must be enabled. Remove -O or -OO.')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, help='Keep the eight files in a new directory')
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=False)
        run(args.out)
    else:
        with TemporaryDirectory() as tmp:
            run(Path(tmp))
