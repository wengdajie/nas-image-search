"""Run in the gallery container via stdin. No model or third-party imports."""
from contextlib import closing
import hashlib
from pathlib import Path
import re
import sqlite3
import sys

ID = re.compile('[a-f0-9]{64}')


def export(database, output):
    digest = hashlib.sha256()
    count = 0
    with closing(sqlite3.connect(Path(database).resolve().as_uri()+'?mode=ro',uri=True)) as db:
        # One statement provides a consistent view of the active gallery, even mid-scan.
        for (identity,) in db.execute('SELECT id FROM asset_catalog WHERE error IS NULL'):
            if not ID.fullmatch(identity):
                raise ValueError('Unexpected gallery ID')
            digest.update(bytes.fromhex(identity))
            output.write(identity+'\n')
            count += 1
    output.write(f'END {count} {digest.hexdigest()}\n')


def selected(source, manifest):
    digest = hashlib.sha256()
    count = 0
    with Path(manifest).open(encoding='utf-8-sig') as stream:
        for line in stream:
            identity = line.strip()
            if not ID.fullmatch(identity):
                if identity==f'END {count} {digest.hexdigest()}' and not stream.readline():
                    return
                break
            digest.update(bytes.fromhex(identity))
            count += 1
            yield source/(identity+'.png')
    raise ValueError('Incomplete or altered gallery manifest. Existing snapshot retained.')


if __name__=='__main__':
    export('/data/gallery.sqlite3',sys.stdout)
