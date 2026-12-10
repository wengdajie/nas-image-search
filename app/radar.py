"""Read-only integration with the public Product Radar snapshots."""
import json
import logging
import re
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from threading import Thread
from time import sleep, time
from urllib.error import HTTPError
from urllib.request import Request, build_opener

from flask import jsonify

from .pinterest_public import NoRedirect

SHANGHAI = timezone(timedelta(hours=8))
RAW = 'https://raw.githubusercontent.com/Baodan168/product-radar/main/data/'
CONTENTS = 'https://api.github.com/repos/Baodan168/product-radar/contents/data/'
PORTAL = 'https://baodan168.github.io/product-radar/'
FEEDS = ('discovery', 'bestsellers', 'categories')


def fetch_json(path):
    opener = build_opener(NoRedirect())
    try:
        with opener.open(RAW + path, timeout=8) as response:
            return json.loads(response.read(256_000))
    except HTTPError as error:
        if error.code == 404:
            raise
    except (HTTPException, OSError, ValueError):
        pass
    alternative = Request(CONTENTS + path + '?ref=main', headers={'Accept': 'application/vnd.github.raw+json'})
    with opener.open(alternative, timeout=10) as response:
        return json.loads(response.read(256_000))


def clean(value, length=160):
    return ' '.join(value.split())[:length] if isinstance(value, str) else ''


def fetch_snapshot(feed):
    if feed == 'discovery':
        today = datetime.now(SHANGHAI).date()
        for offset in range(7):
            day = (today - timedelta(days=offset)).isoformat()
            try:
                data = fetch_json(f'discovery/{day}.json')
                break
            except HTTPError as error:
                if error.code != 404:
                    raise
        else:
            raise ValueError('No recent discovery snapshot')
        items = []
        for row in data['insights'][:16]:
            name = clean(row.get('keyword_cn')) or clean(row.get('keyword'))
            if not name:
                continue
            items.append(dict(name=name, query=clean(row.get('amazon_keyword')) or name,
                              reason=clean(row.get('reason'), 260), direction=clean(row.get('trend_direction'), 32)))
        return dict(date=day, items=items, summary=clean(data.get('summary'), 260))
    if feed == 'bestsellers':
        data = fetch_json('bestseller_snapshots/trend_digest.json')
        items = [dict(name=clean(row.get('title')), category=clean(category, 32), asin=row['asin'])
                 for category, products in list(data['new_entries'].items())[:20] for row in products[:4]
                 if re.fullmatch(r'[A-Z0-9]{10}', str(row.get('asin', ''))) and clean(row.get('title'))]
        return dict(date=clean(data.get('date'), 32), items=items)
    data = fetch_json('category_trends/UK/_index.json')
    items = [dict(category=clean(row.get('category'), 32), name=clean(row.get('node')),
                  keywords=[clean(item.get('kw'), 80) for item in row.get('top_keywords', [])[:4] if clean(item.get('kw'))])
             for row in data['rows'][:30] if clean(row.get('category'))]
    return dict(date=clean(data.get('updated_at'), 32)[:10], items=items)


def bind_radar(app, library):
    with closing(library.connect()) as db, db:
        db.execute('''CREATE TABLE IF NOT EXISTS radar_snapshots (
                       feed TEXT PRIMARY KEY, payload TEXT NOT NULL, updated INTEGER, error TEXT NOT NULL)''')

    def refresh():
        for feed in FEEDS:
            try:
                payload = json.dumps(fetch_snapshot(feed), ensure_ascii=False)
            except (HTTPException, OSError, ValueError, KeyError, TypeError, AttributeError):
                with closing(library.connect()) as db, db:
                    db.execute("""INSERT INTO radar_snapshots VALUES (?, '{}', NULL, '暂时无法同步')
                                  ON CONFLICT(feed) DO UPDATE SET error=excluded.error""", (feed,))
            else:
                with closing(library.connect()) as db, db:
                    db.execute("INSERT OR REPLACE INTO radar_snapshots VALUES (?, ?, ?, '')",
                               (feed, payload, int(time())))

    def worker():
        while True:
            try:
                refresh()
            except Exception:
                logging.getLogger(__name__).exception('Product Radar refresh failed')
            sleep(3600)

    def snapshot():
        with closing(library.connect()) as db:
            return {row['feed']: dict(json.loads(row['payload']), updated=row['updated'], error=row['error'])
                    for row in db.execute('SELECT * FROM radar_snapshots')}

    app.extensions['radar_refresh'] = refresh
    app.extensions['radar_snapshot'] = snapshot
    if app.config['START_SCANNER']:
        Thread(target=worker, daemon=True, name='product-radar').start()

    @app.get('/api/radar')
    def radar():
        return jsonify(feeds=snapshot(), url=PORTAL)
