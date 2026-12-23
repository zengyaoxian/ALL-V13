"""Isolated, non-idempotent SQLite fixture and deterministic fault injection."""
import hashlib
import random
import sqlite3
from contextlib import closing
from policy import (ARMS, FAULTS, MODEL_CAP, NOW, TOK, TOOL_CAP, compact,
                    execute, initial, validate)



class Journal:
    def __init__(self, db, user, ident):
        self.db, self.user, self.key = (db, user, 'old')
        db.row_factory = sqlite3.Row
        db.create_function('request_key', 0, lambda: self.key)
        db.executescript("""
          CREATE TABLE entries(id INTEGER PRIMARY KEY, text TEXT NOT NULL,
                               due REAL, status TEXT NOT NULL);
          CREATE TABLE receipts(req TEXT, entry INTEGER PRIMARY KEY);
          CREATE TRIGGER track AFTER INSERT ON entries BEGIN
            INSERT INTO receipts VALUES(request_key(),new.id);
          END;
          INSERT INTO entries(text,status) VALUES('旧记录','note');
        """)
        self.key = ident

    def rows(self, key=None):
        sql = """SELECT id,text,due,status FROM entries JOIN receipts
                 ON entries.id=receipts.entry WHERE req=? ORDER BY id"""
        return [dict(row) for row in self.db.execute(sql, (key or self.key,))]

    def write(self, obj):
        err = validate(obj, self.user)
        if err:
            return dict(code=err)
        due = NOW + obj['after_seconds'] if obj['action'] == 'remind' else None
        status = 'pending' if due else 'note'
        with self.db:
            self.db.execute("INSERT INTO entries(text,due,status) VALUES(?,?,?)",
                            (obj['text'].strip(), due, status))
        self.committed = obj
        return dict(code='OK')

    def check(self):
        n = len(self.rows())
        return dict(code='COMMITTED' if n else 'ABSENT', count=n)



def perturb(obj,fault):
    # Only touch the first proposed payload. Subsequent repair must actually change it.
    x = dict(obj)
    if fault in ('invalid','mixed'):
        if x.get('action')=='remind':x['after_seconds']='?'
        else:x['text']=[x.get('text')]
    if fault=='ungrounded':
        x['text'] = '归档旧版图表'
    return x


class Script:
    def __init__(self,db,fault):
        self.db = db
        self.fault = fault
        self.events = []
        self.writes = 0
    def invoke(self,op,obj):
        assert len(self.events) < TOOL_CAP
        self.db.committed = None
        f = self.fault
        if op=='check':
            result = dict(code='UNAVAILABLE') if f == 'blind' else self.db.check()
        else:
            assert op == 'write'
            self.writes += 1
            if self.writes==1 and f=='before':result=dict(code='TIMEOUT')
            elif f=='down' or (f=='rate' and self.writes==1):result=dict(code='RATE_LIMIT',retry_ticks=1)
            else:
                result = self.db.write(obj)
                if result['code']=='OK' and ((f in ('after','blind') and self.writes==1) or (f=='mixed' and self.writes==2)):
                    result = dict(code='TIMEOUT')
        self.events.append(dict(tool=op, args=obj if op == 'write' else {}, reply=result, committed=self.db.committed))
        return dict(result)



def replay(q, record, keep='both', faults=FAULTS):
    """Regenerate every model request. Only exact key matches may supply an answer."""
    user = q['request']
    calls, shared, episodes = ({}, [], [])

    def ask(ids, system, prompt):
        if len(ids) >= MODEL_CAP:
            raise ValueError('model budget exceeded')
        seed = q['seed'] + 1000 * len(ids)
        key = hashlib.sha256(compact([system, prompt, seed, TOK]).encode()).hexdigest()
        reply = record['calls'][key]
        calls[key] = dict(system=system, prompt=prompt, seed=seed, limit=TOK, **reply)
        ids.append(key)
        return '' if reply['cut'] else reply['raw']

    base = initial(user, lambda *args: ask(shared, *args))
    if keep == 'both':
        schedule = [(f, a) for f in FAULTS for a in ARMS]
        random.Random(q['seed']).shuffle(schedule)
    else:
        schedule = [(f, 'field') for f in faults]
    for i, (fault, arm) in enumerate(schedule):
        with closing(sqlite3.connect(':memory:')) as db:
            journal = Journal(db, user, q['id'])
            old = journal.rows('old')
            env = Script(journal, fault)
            ids = shared.copy()
            proposal = perturb(base, fault)
            stop, flags = execute(user, proposal, arm, env.invoke,
                                  lambda *args: ask(ids, *args), keep)
            # Check replies only after the policy has finished. Timings are observations.
            if keep == 'both':
                log = record['events'][i]
                for event, (code, seconds) in zip(env.events, log, strict=True):
                    assert event['reply']['code'] == code
                    event['seconds'] = seconds
            else:
                for event in env.events:
                    event['seconds'] = 0
            episodes.append(dict(fault=fault, arm=arm, proposal=proposal, flags=flags,
                                 calls=ids, events=env.events, stop=stop, rows=journal.rows(),
                                 old_unchanged=journal.rows('old')==old))
    result = dict(id=q['id'], model=record['model'], base=base, calls=calls, episodes=episodes)
    if keep == 'both':
        assert hashlib.sha256(compact(result).encode()).hexdigest() == record['sha256'], q['id']
    return result
