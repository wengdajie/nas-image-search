"""Cache official market feeds locally; only the scheduler contacts providers."""
import json
import logging
from http.client import HTTPException
from contextlib import closing
from threading import Event, Lock, Thread
from time import time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from flask import jsonify, request

MARKETS = {'US': '美国', 'DE': '德国', 'FR': '法国', 'ES': '西班牙', 'IT': '意大利',
           'BR': '巴西', 'MX': '墨西哥', 'MY': '马来西亚', 'PH': '菲律宾', 'TH': '泰国'}
SOURCES = ('pinterest', 'kalodata')


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_feed(source, region, key):
    if source == 'pinterest':
        req = Request(f'https://api.pinterest.com/v5/trends/keywords/{region}/top/growing?limit=10',
                      headers={'Authorization': 'Bearer ' + key})
    else:
        query = dict(region=region, language='zh-CN', currency='USD', date_range='last7Day',
                     sort_field={'field': 'revenue', 'type': 'DESC'}, page_size=10, page_number=1)
        req = Request('https://www.kalodata.com/openapi/v1/tiktok/product/rank',
                      data=json.dumps(query).encode(), headers={'Content-Type': 'application/json', 'secret-key': key})
    with build_opener(NoRedirect()).open(req, timeout=15) as response:
        raw = response.read(2_000_001)
    if len(raw) > 2_000_000:
        raise ValueError('response too large')
    result = json.loads(raw)
    if source == 'kalodata' and result.get('success') is not True:
        raise ValueError('provider rejected request')
    rows = result['trends' if source == 'pinterest' else 'data']
    if not isinstance(rows, list):
        raise ValueError('invalid response')
    if source == 'pinterest':
        return [dict(name=row['keyword'], growth=row.get('pct_growth_wow')) for row in rows[:10]]
    return [dict(name=row['product_name'], revenue=row.get('revenue'), sales=row.get('sales_volumn'))
            for row in rows[:10]]


def bind_markets(app, library):
    with closing(library.connect()) as db, db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS market_config (
                id INTEGER PRIMARY KEY, pinterest TEXT, kalodata TEXT, hours INTEGER,
                regions TEXT, revision INTEGER NOT NULL DEFAULT 0);
            INSERT OR IGNORE INTO market_config VALUES (1,'','',24,'["US"]',0);
            CREATE TABLE IF NOT EXISTS market_cache (
                region TEXT, source TEXT, items TEXT, updated INTEGER, attempted INTEGER, error TEXT,
                PRIMARY KEY(region,source));
        """)
    wake = Event()
    gate = Lock()

    def config():
        with closing(library.connect()) as db:
            return dict(db.execute('SELECT * FROM market_config WHERE id=1').fetchone())

    def tick():
        with gate:
            cfg = config()
            for region in json.loads(cfg['regions']):
                for source in SOURCES:
                    if not cfg[source]:
                        continue
                    with closing(library.connect()) as db:
                        prev = db.execute('SELECT attempted,error FROM market_cache WHERE region=? AND source=?',
                                          (region, source)).fetchone()
                    delay = min(cfg['hours'] * 3600, 1800) if prev and prev['error'] else cfg['hours'] * 3600
                    if prev and prev['attempted'] + delay > time():
                        continue
                    items, error = None, ''
                    try:
                        items = json.dumps(fetch_feed(source, region, cfg[source]), ensure_ascii=False, allow_nan=False)
                    except HTTPError as exc:
                        error = f'数据源返回 HTTP {exc.code}，请管理员检查凭据、权限或额度。'
                    except (HTTPException, OSError, ValueError, TypeError, KeyError, AttributeError):
                        error = '更新失败，请检查网络、接口权限或额度。'
                    now = int(time())
                    with closing(library.connect()) as db, db:
                        db.execute('BEGIN IMMEDIATE')
                        if db.execute('SELECT revision FROM market_config').fetchone()[0] != cfg['revision']:
                            return
                        db.execute("""INSERT INTO market_cache VALUES (?,?,?,?,?,?)
                            ON CONFLICT(region,source) DO UPDATE SET
                            items=COALESCE(excluded.items,items), updated=COALESCE(excluded.updated,updated),
                            attempted=excluded.attempted,error=excluded.error""",
                                   (region, source, items, now if items is not None else None, now, error))

    def worker():
        while True:
            wake.clear()
            try:
                tick()
            except Exception:
                logging.getLogger(__name__).exception('Market scheduler failed')
            wake.wait(60)

    app.extensions['market_tick'] = tick
    if app.config['START_SCANNER']:
        Thread(target=worker, daemon=True, name='market-updates').start()

    @app.get('/api/market')
    def market():
        cfg = config()
        allowed = json.loads(cfg['regions'])
        region = request.args.get('region') or allowed[0]
        if region not in allowed:
            return jsonify(error='该国家未启用'), 400
        feeds = {}
        with closing(library.connect()) as db:
            for source in SOURCES:
                row = db.execute('SELECT * FROM market_cache WHERE region=? AND source=?', (region, source)).fetchone()
                feeds[source] = dict(configured=bool(cfg[source]), items=json.loads(row['items'] or '[]') if row else [],
                                     updated=row['updated'] if row else None, error=row['error'] if row else '')
        return jsonify(region=region, regions={k: MARKETS[k] for k in allowed}, feeds=feeds)

    @app.route('/api/admin/market', methods=['GET', 'POST'])
    def market_settings():
        if request.method == 'POST':
            data = request.get_json(silent=True)
            if not isinstance(data, dict):
                return jsonify(error='设置格式无效'), 400
            regions, hours = data.get('regions'), data.get('hours')
            if (not isinstance(regions, list) or not regions or len(regions) > len(MARKETS)
                    or any(not isinstance(r, str) or r not in MARKETS for r in regions)
                    or type(hours) is not int or not 1 <= hours <= 168):
                return jsonify(error='请选择国家，并设置 1 至 168 小时的更新间隔'), 400
            changes = {s: data[s] for s in SOURCES if s in data}
            if any(not isinstance(k, str) or len(k) > 8192 or (k and (not k.isascii() or not k.isprintable()))
                   for k in changes.values()):
                return jsonify(error='凭据格式无效'), 400
            with closing(library.connect()) as db, db:
                db.execute('BEGIN IMMEDIATE')
                db.execute('UPDATE market_config SET hours=?, regions=?, revision=revision+1 WHERE id=1',
                           (hours, json.dumps(list(dict.fromkeys(regions)))))
                for source, key in changes.items():
                    db.execute(f'UPDATE market_config SET {source}=? WHERE id=1', (key.strip(),))
                    if key.strip():
                        db.execute('UPDATE market_cache SET attempted=0 WHERE source=?', (source,))
                    else:
                        db.execute('DELETE FROM market_cache WHERE source=?', (source,))
            wake.set()
        cfg = config()
        return jsonify(hours=cfg['hours'], regions=json.loads(cfg['regions']), markets=MARKETS,
                       configured={s: bool(cfg[s]) for s in SOURCES})

    @app.post('/api/admin/market/refresh')
    def refresh_market():
        with closing(library.connect()) as db, db:
            db.execute('UPDATE market_cache SET attempted=0')
        wake.set()
        return jsonify(ok=True), 202
