"""Cache the public Pinterest Trends preview without API credentials."""
import json
import logging
from contextlib import closing
from http.client import HTTPException
from threading import Event, Lock, Thread
from time import time
from urllib.request import build_opener

from flask import jsonify, request

from .pinterest_public import NoRedirect, TRENDS_URL, fetch_feed
from .pattern_cache import PatternCache
from .pattern_reference import bind_references

MIRROR_URL = 'https://raw.githubusercontent.com/wengdajie/nas-image-search/pinterest-data/latest.json'
PUBLIC_FAILURES = (HTTPException, OSError, ValueError)
CASE_KEYWORDS = ('磁吸手机壳', 'MagSafe case', '透明防摔壳', '折叠屏铰链保护', '带支架手机壳', '相机镜头保护', '定制印花手机壳')


def mirror_feed():
    with build_opener(NoRedirect()).open(MIRROR_URL, timeout=12) as response:
        data = json.loads(response.read(64_000))
    if not isinstance(data,dict) or type(data.get('updated')) is not int:
        raise ValueError('Bad public trend mirror')
    if not 0 <= time()-data['updated'] <= 7*86400:
        raise ValueError('No recent mirror data')
    items = data.get('items')
    if not isinstance(items,list) or not 1 <= len(items) <= 10 or not all(
            isinstance(item,dict) and isinstance(item.get('name'),str) and 1 <= len(item['name']) <= 120
            and isinstance(item.get('weekly'),str) and len(item['weekly']) <= 20 for item in items):
        raise ValueError('Bad public trend items')
    source = data.get('source','pinterest')
    if source not in ('pinterest','google'):
        raise ValueError('Unknown mirrored source')
    return items,data['updated'],source


def bind_markets(app, library):
    patterns = app.extensions['pattern_cache'] = PatternCache(app.config['DATA_DIR'])
    bind_references(app, patterns)
    with closing(library.connect()) as db, db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS public_trends (
                id INTEGER PRIMARY KEY, hours INTEGER NOT NULL, enabled INTEGER NOT NULL,
                items TEXT NOT NULL, updated INTEGER, attempted INTEGER NOT NULL, error TEXT, revision INTEGER NOT NULL);
            INSERT OR IGNORE INTO public_trends(id,hours,enabled,items,updated,attempted,error,revision) VALUES (1,24,1,'[]',NULL,0,'',0);
        """)
        db.execute('BEGIN IMMEDIATE')
        columns = {row['name'] for row in db.execute('PRAGMA table_info(public_trends)')}
        if 'source' not in columns:
            db.execute("ALTER TABLE public_trends ADD COLUMN source TEXT NOT NULL DEFAULT 'pinterest'")
        if 'keywords' not in columns:
            db.execute("ALTER TABLE public_trends ADD COLUMN keywords TEXT NOT NULL DEFAULT '[]'")
    wake = Event()
    gate = Lock()

    def config():
        with closing(library.connect()) as db:
            return dict(db.execute('SELECT * FROM public_trends WHERE id=1').fetchone())

    def tick():
        with gate:
            cfg = config()
            interval = min(cfg['hours'] * 3600, 1800) if cfg['error'] else cfg['hours'] * 3600
            if cfg['attempted'] != -1 and (not cfg['enabled'] or cfg['attempted'] + interval > time()):
                return
            items = None
            error = ''
            updated = None
            source = None
            try:
                items = json.dumps(fetch_feed(), ensure_ascii=False)
                updated = int(time())
                source = 'pinterest'
            except PUBLIC_FAILURES:
                try:
                    published, updated, source = mirror_feed()
                    items = json.dumps(published,ensure_ascii=False)
                except PUBLIC_FAILURES:
                    error = '暂时无法刷新 Pinterest 公开趋势。'
            now = int(time())
            with closing(library.connect()) as db, db:
                db.execute("""UPDATE public_trends SET items=COALESCE(?,items), updated=COALESCE(?,updated),
                              attempted=?, error=?, source=COALESCE(?,source) WHERE id=1 AND revision=?""",
                           (items, updated, now, error, source, cfg['revision']))

    def worker():
        while True:
            wake.clear()
            try:
                settings = config()
                tick()
                patterns.refresh(settings)
            except Exception:
                logging.getLogger(__name__).exception('Public trend refresh failed')
            wake.wait(60)

    app.extensions['market_tick'] = tick
    if app.config['START_SCANNER']:
        Thread(target=worker, daemon=True, name='public-trends').start()

    @app.get('/api/market')
    def market():
        cfg = config()
        return jsonify(items=json.loads(cfg['items']), updated=cfg['updated'], error=cfg['error'],
                       enabled=bool(cfg['enabled']), url=TRENDS_URL, source=cfg['source'],
                       keywords=json.loads(cfg['keywords']))

    app.extensions['market_config'] = config

    @app.route('/api/admin/market', methods=['GET', 'POST'])
    def market_settings():
        if request.method == 'POST':
            data = request.get_json(silent=True)
            hours, enabled = ((data.get('hours'), data.get('enabled')) if isinstance(data, dict) else (None, None))
            if type(hours) is not int or not 1 <= hours <= 168 or type(enabled) is not bool:
                return jsonify(error='更新间隔应为 1 至 168 小时'), 400
            words = data.get('keywords', json.loads(config()['keywords']))
            if not isinstance(words, list) or len(words) > 30 or any(
                    not isinstance(word, str) or not 1 <= len(word.strip()) <= 80 for word in words):
                return jsonify(error='最多设置 30 个关键词，每个 1 至 80 字'), 400
            words = list(dict.fromkeys(word.strip() for word in words))
            with closing(library.connect()) as db, db:
                db.execute('''UPDATE public_trends SET hours=?, enabled=?, keywords=?, revision=revision+1
                              WHERE id=1''', (hours, enabled, json.dumps(words, ensure_ascii=False)))
            wake.set()
        cfg = config()
        return jsonify(hours=cfg['hours'], enabled=bool(cfg['enabled']), keywords=json.loads(cfg['keywords']),
                       defaults=CASE_KEYWORDS)

    @app.post('/api/admin/market/refresh')
    def refresh_market():
        with closing(library.connect()) as db, db:
            db.execute('UPDATE public_trends SET attempted=-1,revision=revision+1 WHERE id=1')
        wake.set()
        return jsonify(ok=True), 202
