"""Public Creator Studio snapshots. No Apify or gallery credentials required."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import json
import logging
import re
import sqlite3
import time
import zlib

ROOT = '/datasets/EinzzCookie/TikTok-Trends'
HOSTS = ('https://huggingface.co', 'https://hf-mirror.com')
KINDS = {'topic':'TrendingTopics', 'video':'TrendingVideos', 'creator':'TrendingCreators'}
SITES = {'US':'美国','MX':'墨西哥','BR':'巴西','DE':'德国','GB':'英国','CA':'加拿大',
         'FR':'法国','AU':'澳大利亚','ES':'西班牙','IT':'意大利','KR':'韩国','ID':'印度尼西亚','PH':'菲律宾'}
PATTERN = re.compile(r'data/(topic|creator|video)/([A-Z]{2})/history/(\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d)\.json')
BEIJING = timezone(timedelta(hours=8))
LOG = logging.getLogger(__name__)


def window(now):
    today = datetime.fromtimestamp(now, BEIJING).date()
    return [(today-timedelta(days=i)).isoformat() for i in range(7)]


def manifest(document, now):
    days = set(window(now))
    files = {}
    for item in document['siblings']:
        path = item['rfilename']
        match = PATTERN.fullmatch(path)
        if not match:
            continue
        kind, site, stamp = match.groups()
        at = datetime.strptime(stamp,'%Y-%m-%d_%H-%M-%S').replace(tzinfo=timezone.utc)
        date = at.astimezone(BEIJING).date().isoformat()
        if date in days and at.timestamp() <= now:
            files[path] = (kind,site,date,int(at.timestamp()))
    return files


def fetch(url):
    with urlopen(Request(url,headers={'User-Agent':'NAS-Gallery/1.0'}),timeout=15) as response:
        raw = response.read(4_194_305)
        if len(raw)>4_194_304:
            raise ValueError('Snapshot too large')
        return json.loads(raw)


def pack(kind, document):
    items = document.get(KINDS[kind])
    # Some published snapshots contain only a TikTok error (e.g. 231).
    # They are immutable source files, not failed HTTP requests.
    if not items and document.get('status_code') not in (None,0,'0') and 'status_msg' in document:
        return -1,zlib.compress(b'[]')
    if not isinstance(items,list) or not all(isinstance(i,dict) for i in items):
        raise ValueError('Bad snapshot')
    # Preserve source order, repeats, score series and creator video lists.
    return len(items), zlib.compress(json.dumps(items,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode(),3)


class Feed:
    def __init__(self,root):
        self.path = Path(root)/'tiktok-feed.sqlite3'
        self.retry = {}
        with closing(self.connect()) as db:
            db.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS snapshots(
                  path TEXT PRIMARY KEY, kind TEXT, site TEXT, date TEXT, stamp INTEGER,
                  n INTEGER, content BLOB);
                CREATE INDEX IF NOT EXISTS list_batches ON snapshots(site,kind,date,stamp DESC);
                CREATE TABLE IF NOT EXISTS sync(id INTEGER PRIMARY KEY,checked INTEGER,expected INTEGER,source TEXT);
            ''')

    def connect(self):
        return sqlite3.connect(self.path,timeout=8)

    def download(self,job):
        path,kind,base = job
        if self.retry.get(base,0)>time.time():
            return None
        try:
            return pack(kind,fetch(base+ROOT+'/raw/main/'+path))
        except HTTPError as error:
            if error.code==429:
                wait=error.headers.get('Retry-After','')
                self.retry[base]=time.time()+max(60,int(wait) if wait.isdecimal() else 300)
        except (ValueError,KeyError,TypeError,OSError):
            pass
        return None

    def refresh(self):
        now = int(time.time())
        days = window(now)
        with closing(self.connect()) as db, db:
            db.execute('DELETE FROM snapshots WHERE date<? OR date>?',(days[-1],days[0]))
            existing = {row[0] for row in db.execute('SELECT path FROM snapshots')}
        for base in HOSTS:
            if self.retry.get(base,0)>now:
                continue
            try:
                files = manifest(fetch(base+'/api'+ROOT),now)
                if files:
                    break
            except (OSError,KeyError,ValueError,TypeError):
                continue
        else:
            return False
        # Complete the newest snapshot across markets first, then backfill older batches.
        jobs = sorted(files.keys()-existing,key=lambda path:-files[path][3])
        with closing(self.connect()) as db, ThreadPoolExecutor(max_workers=2) as pool:
            db.execute('INSERT OR REPLACE INTO sync VALUES(1,?,?,?)',(now,len(files),base))
            db.commit()
            failures = 0
            for i in range(0,len(jobs),2):
                batch = jobs[i:i+2]
                results = pool.map(self.download,[(p,files[p][0],base) for p in batch])
                for path,result in zip(batch,results):
                    if result is None:
                        failures+=1
                        continue
                    failures=0
                    db.execute('INSERT OR IGNORE INTO snapshots VALUES(?,?,?,?,?,?,?)',(path,*files[path],*result))
                    db.commit()
                if failures>=6 or self.retry.get(base,0)>time.time():
                    break
                time.sleep(.35)
            count = db.execute('SELECT count(*) FROM snapshots').fetchone()[0]
        return count>=len(files)

    def read(self,site,kind,date=None,stamp=None):
        days=window(time.time())
        with closing(self.connect()) as db:
            sites = dict(SITES)
            for code, in db.execute('SELECT DISTINCT site FROM snapshots WHERE date BETWEEN ? AND ?',(days[-1],days[0])):
                sites.setdefault(code,code)
            if site not in sites or kind not in KINDS or (date and date not in days):
                raise ValueError
            status=db.execute('SELECT checked,expected,source FROM sync WHERE id=1').fetchone()
            size=db.execute('SELECT count(*) FROM snapshots WHERE date BETWEEN ? AND ?',(days[-1],days[0])).fetchone()[0]
            batches={d:[] for d in days}
            for d,t,n in db.execute('SELECT date,stamp,n FROM snapshots WHERE site=? AND kind=? AND date BETWEEN ? AND ? ORDER BY stamp DESC',
                                      (site,kind,days[-1],days[0])):
                batches[d].append(dict(stamp=t,count=max(n,0),error=n<0))
            date=date or next((d for d in days if any(b['count'] for b in batches[d])),
                              next((d for d in days if batches[d]),days[0]))
            if stamp is not None and not any(b['stamp']==stamp for b in batches[date]):
                raise ValueError
            items=[]
            path=None
            if batches[date]:
                stamp=stamp or next((b['stamp'] for b in batches[date] if b['count']),batches[date][0]['stamp'])
                path,content=db.execute('SELECT path,content FROM snapshots WHERE site=? AND kind=? AND date=? AND stamp=?',
                                         (site,kind,date,stamp)).fetchone()
                items=json.loads(zlib.decompress(content))
        return dict(sites=sites,site=site,kind=kind,date=date,days=days,batches=batches,
                    stamp=stamp,items=items,path=path,checked=status[0] if status else None,
                    total=status[1] if status else None,cached=size)


def bind_tiktok_feed(app):
    from flask import jsonify, request
    feed=Feed(app.config['DATA_DIR'])

    @app.get('/api/tiktok-feed')
    def snapshots():
        params=request.args
        try:
            return jsonify(feed.read(params.get('site','US'),params.get('kind','topic'),params.get('date'),
                                      int(params['stamp']) if 'stamp' in params else None))
        except ValueError:
            return jsonify(error='请选择近七天内已有的站点和批次'),400

    def worker():
        while True:
            try:
                complete=feed.refresh()
            except Exception as exc:
                LOG.warning('TikTok dataset sync: %s',type(exc).__name__)
                complete=False
            time.sleep(3600 if complete else 300)

    if app.config['START_SCANNER']:
        Thread(target=worker,daemon=True,name='tiktok-snapshots').start()
