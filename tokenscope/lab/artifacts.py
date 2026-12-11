"""Explicit raw retention for trusted, non-sensitive result bytes only.
An instance is bound to a caller-authorised (project, profile, task). Never expose as an HTTP route.
"""
import csv
import hashlib
import hmac
import io
import json
import re
import sqlite3
import time
from pathlib import Path


class Artifacts:
    def __init__(self, db, scope, key, *, retention=86400, capacity=8_000_000):
        if len(key) < 32 or not isinstance(scope, tuple) or len(scope) != 3 or not all(type(s) is str and s for s in scope):
            raise ValueError('trusted scope and private 32-byte key required')
        self.key = hmac.digest(key, json.dumps(scope).encode(), 'sha256')
        self.scope = self._id(b'scope')
        self.db, self.retention, self.capacity = Path(db), retention, capacity
        with self._open() as c:
            c.execute('pragma journal_mode=wal')
            c.execute('create table if not exists blobs(scope text,id text,expires real,body blob,primary key(scope,id))')

    def _id(self, data):
        return hmac.digest(self.key, data, 'sha256').hex()

    def _open(self):
        from contextlib import contextmanager
        @contextmanager
        def connection():
            c = sqlite3.connect(self.db)
            try:
                with c:
                    yield c
            finally:
                c.close()
        return connection()

    def put(self, raw, *, approved=False, kind='log'):
        if not approved or kind not in ('log','json','csv','search','html','terminal'):
            raise PermissionError('raw result storage requires explicit approval and supported result type')
        if type(raw) is not bytes or not 0 < len(raw) <= min(self.capacity, 1_000_000):
            raise ValueError('artifact size outside limit')
        text = raw.decode('utf-8', 'strict')
        ident = self._id(raw)
        with self._open() as c:
            c.execute('begin immediate')
            c.execute('delete from blobs where expires<=?', (time.time(),))
            if not c.execute('select 1 from blobs where scope=? and id=?',(self.scope,ident)).fetchone():
                used, = c.execute('select coalesce(sum(length(body)),0) from blobs').fetchone()
                if used + len(raw) > self.capacity:
                    raise OverflowError('store full; keep original result')
            c.execute('insert into blobs values(?,?,?,?) on conflict(scope,id) do update set expires=excluded.expires',(self.scope,ident,time.time()+self.retention,raw))
        lines = text.splitlines()
        important = re.compile(r'error|exception|failed|traceback|^\s+File |https?://|exit code', re.I)
        hits = [i for i,l in enumerate(lines) if important.search(l)]
        selected = sorted(set([0,len(lines)-1]+hits)) if lines else []
        # Do not hide diagnostic evidence to fit an excerpt budget; abstain instead.
        preview = [(i+1,lines[i]) for i in selected]
        if kind in ('json','csv','html','search') or sum(len(l)+16 for _,l in preview)>2048:
            preview = None
        return {'artifact':ident,'bytes':len(raw),'lines':len(lines),'excerpt':preview,'abstain':preview is None,'complete':False,'recovery':'Artifacts.get(artifact) returns original bytes within the originating scope and retention window.'}

    def get(self, ident):
        if type(ident) is not str or not re.fullmatch('[0-9a-f]{64}',ident): raise KeyError('invalid artifact id')
        with self._open() as c:
            row=c.execute('select body from blobs where scope=? and id=? and expires>?',(self.scope,ident,time.time())).fetchone()
        if not row: raise KeyError('unavailable')
        if not hmac.compare_digest(ident,self._id(row[0])): raise ValueError('integrity check failed')
        return row[0]

    def lines(self, ident, first, last):
        if not 1<=first<=last or last-first>=200: raise ValueError('use a 1-based inclusive range of up to 200 lines')
        return self.get(ident).decode().splitlines()[first-1:last]

    def search(self, ident, literal):
        if not literal: raise ValueError('empty search')
        return [(i,l) for i,l in enumerate(self.get(ident).decode().splitlines(),1) if literal in l][:100]

    def fields(self, ident, columns):
        return [{k:row[k] for k in columns} for row in csv.DictReader(io.StringIO(self.get(ident).decode(),newline=''))]

    def json_path(self, ident, keys):
        node=json.loads(self.get(ident))
        for k in keys: node=node[k]
        return node
