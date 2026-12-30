"""Seven Beijing calendar days of design briefs, independent of paid collection."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from threading import Thread
import time
import zlib

from .apify_trends import analyze, norm
from .market_live import read
from .social_board import enrich, number

SITES = dict(US='美国',GB='英国',MX='墨西哥',BR='巴西',DE='德国',CA='加拿大',FR='法国',JP='日本',
             AU='澳大利亚',IT='意大利',ES='西班牙',KR='韩国',PH='菲律宾',ID='印尼')
BJ = timezone(timedelta(hours=8))


def days_at(now):
    today = datetime.fromtimestamp(now, BJ).date()
    return [(today-timedelta(days=i)).isoformat() for i in range(7)]


def social_days(section):
    if 'days' in section:
        return section['days']
    # Legacy snapshots carry only the most recent example, not a daily total.
    result = {}
    for item in section.get('items', []):
        if item.get('time'):
            date = days_at(item['time'])[0]
            result.setdefault(date, []).append(dict(title=item['title'], count=1, time=item['time']))
    return result


class SyncDeferred(Exception):
    pass


class DailyTopics:
    def __init__(self, service):
        self.service = service
        self.root = service.path.parent
        with closing(service.db()) as db:
            db.execute('''CREATE TABLE IF NOT EXISTS daily_topics (
                day TEXT, site TEXT, source TEXT, version TEXT, body TEXT,
                PRIMARY KEY(day,site,source))''')

    def sync(self, now):
        try:
            self._sync(now)
        except SyncDeferred:
            return False
        except sqlite3.OperationalError as exc:
            if getattr(exc, 'sqlite_errorcode', 0) & 255 not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            return False
        return True

    def _sync(self, now):
        days = days_at(now)
        with closing(self.service.db()) as db:
            versions = {(d,s,k):v for d,s,k,v in db.execute(
                'SELECT day,site,source,version FROM daily_topics')}
        if any(not days[-1] <= day <= days[0] for day, _, _ in versions):
            with self.service.write(background=True) as db:
                if db is None:
                    raise SyncDeferred
                db.execute('DELETE FROM daily_topics WHERE day < ? OR day > ?', (days[-1],days[0]))

        pending = []

        def flush():
            if pending:
                with self.service.write(background=True) as db:
                    if db is None:
                        raise SyncDeferred
                    db.executemany('INSERT OR REPLACE INTO daily_topics VALUES (?,?,?,?,?)',pending)
                pending.clear()

        def store(key, version, rows):
            if rows and versions.get(key) != version:
                pending.append((*key,version,json.dumps(rows,ensure_ascii=False)))
                if len(pending)>=14:
                    flush()

        for site, groups in read(self.root/'social-live.json').items():
            if site not in SITES:
                continue
            section = groups.get('tiktok',{})
            for date, posts in social_days(section).items():
                if date not in days:
                    continue
                rows = [dict(hashtag=p['title'],posts=number(p['count']),source='posts')
                        for p in posts if p.get('title','').startswith('#')
                        and days_at(number(p.get('time')))[0] == date]
                store((date,site,'posts'),str(section.get('updated')),rows)

        flush()
        path = self.root/'tiktok-feed.sqlite3'
        if not path.is_file():
            return
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as feed:
            # Read at most one batch per category. Unchanged days need no decompression.
            latest = {}
            for date,site,kind,path in feed.execute(
                    'SELECT date,site,kind,path FROM snapshots WHERE n>0 AND date BETWEEN ? AND ? '
                    'ORDER BY date DESC,stamp DESC',(days[-1],days[0])):
                if site in SITES:
                    latest.setdefault((date,site),{}).setdefault(kind,path)
            for (date,site), paths in latest.items():
                key = (date,site,'feed')
                version = json.dumps(paths,sort_keys=True)
                if versions.get(key)==version:
                    continue

                def batch(kind):
                    if kind not in paths:
                        return []
                    blob = feed.execute('SELECT content FROM snapshots WHERE path=?',(paths[kind],)).fetchone()
                    return json.loads(zlib.decompress(blob[0])) if blob else []

                rows = [dict(hashtag=r['Title'],views=number(r.get('Play')),rank=i,source='topic')
                        for i,r in enumerate(batch('topic'),1) if r.get('Title')]
                clips = enrich(batch('video'),batch('creator'))
                rows.extend(dict(hashtag=r['title'],views=r['plays'],posts=r['count'],source='video')
                            for r in clips['topic'])
                store(key,version,rows)
        flush()

    def get(self, site, date, now):
        days = days_at(now)
        date = date or days[0]
        if site not in SITES or date not in days:
            raise ValueError
        cfg = self.service.settings()
        with closing(self.service.db()) as db:
            available = {r[0] for r in db.execute('SELECT day FROM daily_topics WHERE site=? AND day>=?',
                                                  (site,days[-1]))}
            raw = [r for (body,) in db.execute('SELECT body FROM daily_topics WHERE day=? AND site=? '
                                             'ORDER BY source',(date,site)) for r in json.loads(body)]
            paid = dict(db.execute("SELECT day,rows FROM runs WHERE site=? AND day BETWEEN ? AND ? "
                                   "AND state='ok' AND rows IS NOT NULL",(site,days[-1],days[0])))
        available.update(paid)
        cards = analyze(json.loads(paid[date]),site,cfg,{}) if date in paid else []
        seen = {norm(c['tag']) for c in cards}
        cards.extend(c for c in analyze(raw,site,cfg,{},public=True) if norm(c['tag']) not in seen)
        return dict(site=site,sites=SITES,date=date,days=days,available=sorted(available),cards=cards)


def bind_daily(app,service):
    from flask import jsonify, request
    from .pattern_directions import bind_directions
    bind_directions(app, service)
    daily = DailyTopics(service)
    app.extensions['daily_topics'] = daily

    @app.get('/api/daily-topics')
    def topics():
        try:
            return jsonify(daily.get(request.args.get('site','US'), request.args.get('date'), time.time()))
        except ValueError:
            return jsonify(error='请选择有效站点及近七日日期'),400

    def worker():
        while True:
            try:
                if not daily.sync(time.time()):
                    app.logger.warning('Daily design sync deferred due to database contention')
            except Exception:
                app.logger.exception('Daily design topics sync failed')
            time.sleep(300)

    if app.config['START_SCANNER']:
        Thread(target=worker,daemon=True,name='daily-topics').start()
