"""Protect identity, failure and metadata repair semantics of the compact scan."""
from contextlib import closing
import sqlite3

from app.library import Library


def compare(manual, uploads=False):
    with closing(sqlite3.connect(':memory:')) as db, db:
        db.executescript("""
            CREATE TABLE asset_catalog(path TEXT PRIMARY KEY,id TEXT NOT NULL,
                mtime INTEGER,ctime INTEGER,size INTEGER,error TEXT,added_at INTEGER);
            CREATE TABLE regions(id TEXT PRIMARY KEY);
            CREATE TEMP TABLE scan_seen(path TEXT PRIMARY KEY,suffix TEXT,mtime INTEGER,
                ctime INTEGER,size INTEGER,arrived INTEGER) WITHOUT ROWID;
            INSERT INTO asset_catalog VALUES
                ('same','0001',1,2,3,NULL,4),('changed','0002',1,2,3,NULL,4),
                ('error','0003',1,2,3,'',4),('metadata','0004',1,2,3,NULL,NULL),
                ('repair','0005',1,2,3,NULL,4),('deleted','0006',1,2,3,NULL,4);
            INSERT INTO regions SELECT id FROM asset_catalog WHERE path!='repair';
        """)
        if not uploads:
            db.execute("""INSERT INTO scan_seen SELECT path,'.png',1,2,3+(path='changed'),5
                          FROM asset_catalog WHERE path!='deleted'""")
            db.execute("INSERT INTO scan_seen VALUES ('new','.png',1,2,3,5)")
        Library._compare_scan(db, manual, uploads)
        return {row[0]: row[7:] for row in Library._scan_work(db)}


expected = {'changed': ('0002', 0, 5), 'new': (None, 0, 5), 'metadata': ('0004', 1, 5)}
assert compare(False) == expected
assert compare(True) == {**expected, 'error': ('0003', 0, 5), 'repair': ('0005', 0, 5)}
assert compare(False, True) == {}
