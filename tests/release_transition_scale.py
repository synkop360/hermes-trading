"""Deterministic, entirely synthetic large SQLite state for LAT-207.

The database imitates the shape of a long-running paper worker history
(quotes, JSON journal entries and binary snapshots) so that hashing cost is
driven by real rows of mixed types, not by empty padding pages. Nothing is
copied from an installed state. Output must stay under ``.test-tmp*/``.

``python tests/release_transition_scale.py build PATH`` writes the database
and prints its description as JSON.
"""
import json
from pathlib import Path
import random
import sqlite3
import sys


TARGET_BYTES = 774_030_213
SEED = 207
BATCH = 10_000
ROW_BUDGET = 1_000_000
SYMBOLS = tuple(f'SYN{index:02d}/USD' for index in range(40))
KINDS = ('cycle', 'quote_check', 'fill', 'review', 'usage', 'renewal')


def _quotes(rng, start):
    for row in range(start, start+BATCH):
        mid = 100 + (row % 9973) / 7
        yield (row, SYMBOLS[row % len(SYMBOLS)], 1_767_225_600_000 + row*1000,
               round(mid - rng.random()/50, 6), round(mid + rng.random()/50, 6), rng.randrange(1, 10**7))


def _journal(rng, start):
    for row in range(start, start+BATCH):
        payload = dict(cycle=row, kind=KINDS[row % len(KINDS)], symbol=SYMBOLS[(row*7) % len(SYMBOLS)],
                       values=[round(rng.uniform(-1, 1), 8) for _ in range(rng.randrange(12, 36))],
                       note=''.join(rng.choice('abcdefghijklmnopqrstuvwxyz ') for _ in range(rng.randrange(40, 160))),
                       accepted=bool(row % 3))
        yield row, KINDS[row % len(KINDS)], json.dumps(payload, sort_keys=True, separators=(',', ':'))


def _snapshots(rng, start, count):
    for row in range(start, start+count):
        yield row, SYMBOLS[row % len(SYMBOLS)], rng.randbytes(rng.randrange(400, 2200)), None if row % 5 else row/3


def build(path, target_bytes=TARGET_BYTES, seed=SEED):
    """Fill quotes and journal to the row budget, then snapshots up to target."""
    path = Path(path).absolute()
    if not any(part.startswith('.test-tmp') for part in path.parts):
        raise ValueError('synthetic scale state must live under .test-tmp*/')
    if path.exists(): raise ValueError('refusing to overwrite an existing database')
    path.parent.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    with sqlite3.connect(path) as db:
        db.execute('PRAGMA journal_mode=DELETE')
        db.execute('PRAGMA synchronous=OFF')
        db.execute('CREATE TABLE synthetic_quotes(id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, at_ms INTEGER NOT NULL,'
                   ' bid REAL NOT NULL, ask REAL NOT NULL, size INTEGER NOT NULL)')
        db.execute('CREATE TABLE synthetic_journal(id INTEGER PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL)')
        db.execute('CREATE TABLE synthetic_snapshots(id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, body BLOB NOT NULL, mark REAL)')
        db.execute('CREATE INDEX synthetic_quotes_symbol ON synthetic_quotes(symbol, at_ms)')
        for start in range(0, ROW_BUDGET, BATCH):
            db.executemany('INSERT INTO synthetic_quotes VALUES (?,?,?,?,?,?)', _quotes(rng, start))
            db.executemany('INSERT INTO synthetic_journal VALUES (?,?,?)', _journal(rng, start))
        db.commit()
        start = 0
        while _size(db) < target_bytes and start < ROW_BUDGET:
            # Small batches keep the overshoot below one megabyte.
            db.executemany('INSERT INTO synthetic_snapshots VALUES (?,?,?,?)', _snapshots(rng, start, 500))
            db.commit(); start += 500
    return describe(path)


def _size(db):
    return db.execute('PRAGMA page_count').fetchone()[0]*db.execute('PRAGMA page_size').fetchone()[0]


def describe(path):
    with sqlite3.connect(Path(path).as_uri()+'?mode=ro', uri=True) as db:
        tables = {}
        for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
            count, payload = db.execute(f'SELECT count(*), sum({_payload_expression(db, name)}) FROM "{name}"').fetchone()
            tables[name] = dict(rows=count, payload_bytes=payload)
        return dict(path=str(path), file_bytes=Path(path).stat().st_size,
                    page_size=db.execute('PRAGMA page_size').fetchone()[0],
                    page_count=db.execute('PRAGMA page_count').fetchone()[0], tables=tables)


def _payload_expression(db, table):
    columns = [row[1] for row in db.execute(f'PRAGMA table_info("{table}")')]
    return '+'.join(f'coalesce(length(CAST("{c}" AS BLOB)),0)' for c in columns)


if __name__ == '__main__':
    if len(sys.argv) != 3 or sys.argv[1] != 'build': raise SystemExit('usage: build PATH')
    print(json.dumps(build(sys.argv[2]), indent=2))
