"""Resumable low-memory NAS encoder. Run in a dedicated folder beside encoder.py.
The gallery DB stays read-only. Publish only after a complete verification pass.
"""
from pathlib import Path
from io import BytesIO
from itertools import islice
from contextlib import closing
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time




if __name__ != '__main__' or sys.argv[1:] != ['run']:
    import numpy as np
    from PIL import Image
    if __package__:
        from . import encoder
    else:
        import encoder
    KEY = encoder.PIPELINE + '-' + encoder.FILES['fp32'][1]
    QUEUE = np.dtype([('row','<i8'),('id','V32'),('need','u1')])
BANKS = ('features.sqlite3','detail.sqlite3')
SOURCE = 'file:/source/gallery.sqlite3?mode=ro'
STATE = Path('progress.json')


def save(data):
    tmp = STATE.with_suffix('.tmp')
    tmp.write_text(json.dumps(dict(data, updated=int(time.time()))),encoding='utf8')
    tmp.replace(STATE)


def wait_ready():
    while True:
        free = int(Path('/proc/meminfo').read_text().split('MemAvailable:')[1].split()[0])
        st = os.statvfs('.')
        if not Path('PAUSE').exists() and free >= 170*1024 and st.f_bavail*st.f_frsize >= 10*1024**3:
            return
        time.sleep(30)


def connect(name):
    db = sqlite3.connect(name,uri=True,timeout=20)
    db.execute('pragma cache_size=-2048')
    db.execute('pragma temp_store=file')
    if name in BANKS:
        db.execute('pragma journal_mode=wal')
        db.execute('pragma synchronous=NORMAL')
        db.execute('pragma wal_autocheckpoint=512')
    return db


def blocks(rows, size=2048):
    rows = iter(rows)
    while chunk := list(islice(rows,size)):
        wait_ready()
        yield chunk


def manifest():
    p = Path('selected.txt')
    count = (p.stat().st_size//65)+1
    ids = np.empty(count,dtype='V32')
    digest = hashlib.sha256()
    with p.open('rb') as f:
        for i,line in enumerate(f):
            if line.startswith(b'END '):
                if line.strip() == f'END {i} {digest.hexdigest()}'.encode() and i and not f.read(1):
                    ids = ids[:i]
                    ids.sort()
                    if np.any(ids[1:]==ids[:-1]):
                        raise ValueError('Repeated gallery ID')
                    return ids,digest.hexdigest()
                break
            key = bytes.fromhex(line.decode().strip())
            if len(key)!=32:
                break
            ids[i] = key
            digest.update(key)
    raise ValueError('Bad manifest')


def positions(ids, keys):
    values = np.frombuffer(b''.join(bytes.fromhex(k) for k in keys),dtype='V32')
    slots = ids.searchsorted(values)
    ok = np.flatnonzero(slots<len(ids))
    valid = ok[ids[slots[ok]]==values[ok]]
    return slots[valid],valid


def plan():
    ids,signature = manifest()
    need = np.full(len(ids),3,dtype='u1')
    state = dict(phase='checking',total=len(ids),manifest=signature)
    save(state)
    for i,name in enumerate(BANKS):
        with closing(connect(name)) as db:
            db.execute('create table if not exists images(version text,id text,digest blob,primary key(version,id))')
            db.execute('create table if not exists vectors(version text,digest blob,data blob,primary key(version,digest))')
            if i==0:
                db.execute('create table if not exists print_tiles_v1(id text primary key,tile blob)')
            if db.execute('select 1 from images limit 1').fetchone() and not db.execute(
                    'select 1 from images where version=? limit 1',(KEY,)).fetchone():
                raise ValueError('Wrong checkpoint model')
            for block in blocks(db.execute('select id from images where version=? order by id',(KEY,))):
                idx,_ = positions(ids,(r[0] for r in block))
                need[idx] &= 3 ^ (1<<i)
        state[['full','detail'][i]] = int(np.count_nonzero((need & (1<<i))==0))
        print('Verified cache',name,state,flush=True)
        save(state)
    remaining = int(np.count_nonzero(need))
    state.update(phase='locating',pending=remaining,processed=0,failed=0,inferences=0)
    save(state)
    if remaining:
        # Scan the covering index once instead of probing hundreds of thousands of paths.
        rowids = np.zeros(len(ids),dtype='<i8')
        with closing(connect(SOURCE)) as db:
            for block in blocks(db.execute('select id,rowid from thumbnails order by id')):
                idx,valid = positions(ids,(r[0] for r in block))
                rowids[idx] = np.asarray([r[1] for r in block],dtype='<i8')[valid]
        missing = (need!=0) & (rowids==0)
        if np.any(missing):
            Path('missing.txt').write_text(''.join(v.tobytes().hex()+'\n' for v in ids[missing]))
            raise RuntimeError(f'{missing.sum()} thumbnails missing from gallery')
        work = np.flatnonzero(need)
        # Complete the full bank first. Reuse the same decoded preview when both banks need it.
        work = work[np.lexsort((rowids[work],(need[work]&1)==0))]
        with open('queue.tmp','wb') as f:
            for start in range(0,len(work),4096):
                pos = work[start:start+4096]
                items = np.empty(len(pos),dtype=QUEUE)
                items['id'],items['row'],items['need'] = ids[pos],rowids[pos],need[pos]
                items.tofile(f)
        Path('queue.tmp').replace('queue.bin')
    state.update(phase='encoding' if remaining else 'verified')
    save(state)


def model():
    import onnxruntime as ort
    path = Path('model.onnx')
    if not encoder.verified(path,encoder.FILES['fp32'][1]):
        raise ValueError('Model hash mismatch')
    opts = ort.SessionOptions()
    opts.enable_cpu_mem_arena = False
    opts.enable_mem_pattern = False
    opts.intra_op_num_threads = opts.inter_op_num_threads = 1
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
    opts.log_severity_level = 3
    worker = object.__new__(encoder.Encoder)
    worker.session = ort.InferenceSession(str(path),opts,providers=['CPUExecutionProvider'])
    return worker


def encode_one(worker, db, rgb, key, detail):
    image = encoder.canvas(rgb,detail)
    digest = hashlib.sha256(image).digest()
    found = db.execute('select 1 from vectors where version=? and digest=?',(KEY,digest)).fetchone()
    if not found:
        wait_ready()
        vector = worker.encode([image])[0].astype('<f2').tobytes()
        db.execute('insert into vectors values(?,?,?)',(KEY,digest,vector))
    if not detail:
        tile = rgb.resize((12,24),Image.Resampling.BILINEAR).tobytes()
        db.execute('insert or replace into print_tiles_v1 values(?,?)',(key,tile))
    db.execute('insert or replace into images values(?,?,?)',(KEY,key,digest))
    return int(not found)


def process():
    state = json.loads(STATE.read_text())
    worker = model()
    dbs = [connect(n) for n in BANKS]
    with closing(connect(SOURCE)) as src,open('queue.bin','rb') as queue:
        if os.fstat(queue.fileno()).st_size!=state['pending']*QUEUE.itemsize:
            raise RuntimeError('Incomplete queue')
        queue.seek(state['processed']*QUEUE.itemsize)
        while len(batch:=np.fromfile(queue,dtype=QUEUE,count=16)):
            wait_ready()
            for entry in batch:
                key = entry['id'].tobytes().hex()
                raw = src.execute('select image from thumbnails not indexed where rowid=? and id=?',
                                  (int(entry['row']),key)).fetchone()
                if not raw:
                    raw = src.execute('select image from thumbnails where id=?',(key,)).fetchone()
                try:
                    if not raw or not raw[0]:
                        raise ValueError('Changed snapshot')
                    rgb = encoder._rgb(BytesIO(raw[0]))
                except (OSError,ValueError,SyntaxError,Image.DecompressionBombError):
                    with open('failed-previews.txt','a') as f:
                        f.write(key+'\n')
                    state['failed'] += 1
                else:
                    for i,db in enumerate(dbs):
                        if int(entry['need']) & (1<<i):
                            state['inferences'] += encode_one(worker,db,rgb,key,bool(i))
                            state[['full','detail'][i]] += 1
                state['processed'] += 1
            for db in dbs:
                db.commit()
            save(state)
            if state['processed']%1024==0 or state['processed']==16:
                print('Progress',state,flush=True)
            time.sleep(.25)
    for db in dbs:
        db.close()
    if state['failed']:
        raise RuntimeError('Check failed-previews.txt before replanning')
    state['phase']='audit'
    save(state)


def supervise():
    import fcntl
    lock = open('nas.lock','a')
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    os.nice(15)
    retries = 0
    while True:
        wait_ready()
        state = json.loads(STATE.read_text()) if STATE.exists() else {}
        phase = state.get('phase','plan')
        step = 'process' if phase=='encoding' else 'plan'
        if phase=='verified':
            step = 'publish'
            if not Path(__file__).with_name('nas_publish.py').exists():
                time.sleep(60)
                continue
        if phase=='complete':
            print('All snapshots ready',flush=True)
            return
        print('Starting',step,flush=True)
        cmd = [str(Path(__file__).with_name('nas_publish.py'))] if step=='publish' else [__file__,step]
        rc = subprocess.call([sys.executable,'-u',*cmd])
        if rc:
            retries += 1
            if retries>=3:
                Path('PAUSE').touch()
                print('Paused after three errors',flush=True)
                retries = 0
            time.sleep(60)
        else:
            retries = 0


if __name__=='__main__':
    {'plan':plan,'process':process,'run':supervise}[sys.argv[1]]()
