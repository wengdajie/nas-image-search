"""Cache the public Pinterest Trends preview without API credentials."""
import json
import logging
from contextlib import closing
from html.parser import HTMLParser
from http.client import HTTPException
from threading import Event, Lock, Thread
from time import time
from urllib.request import HTTPRedirectHandler, Request, build_opener

from flask import jsonify, request

TRENDS_URL = 'https://trends.pinterest.com/?trendsForPins=1'
DESIGN_TERMS = ('wallpaper', 'lockscreen', 'background', 'aesthetic', 'color', 'pattern', 'texture',
                'christmas', 'holiday', 'winter', 'summer', 'halloween', 'spring', 'fall',
                '壁纸', '锁屏', '背景', '图案', '圣诞', '春节')


class TrendRows(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.row = None
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == 'tr':
            self.row = []
        if tag in ('td', 'th') and self.row is not None:
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ('td', 'th') and self.row is not None and self.cell is not None:
            self.row.append(' '.join(''.join(self.cell).split()))
            self.cell = None
        if tag == 'tr' and self.row is not None:
            self.rows.append(self.row)
            self.row = None
            self.cell = None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def parse_trends(html):
    parser = TrendRows()
    parser.feed(html)
    rows = {}
    for row in parser.rows:
        if len(row) < 2:
            continue
        name, weekly = row[:2]
        if 1 <= len(name) <= 120 and len(weekly) <= 20 and '%' in weekly and any(ch.isdigit() for ch in weekly):
            rows.setdefault(name.casefold(), dict(name=name, weekly=weekly))
    if not rows:
        raise ValueError('No public keyword rows in Pinterest preview')
    return sorted(rows.values(), key=lambda row: not any(term in row['name'].casefold() for term in DESIGN_TERMS))[:10]


def fetch_feed():
    request_ = Request(TRENDS_URL, headers={'Accept': 'text/html', 'Accept-Language': 'en-US,en;q=0.9',
                                            'User-Agent': 'NAS-Gallery/1.0'})
    with build_opener(NoRedirect()).open(request_, timeout=12) as response:
        raw = response.read(4_000_001)
    if len(raw) > 4_000_000:
        raise ValueError('Public preview exceeded response limit')
    return parse_trends(raw.decode('utf-8', errors='replace'))


def bind_markets(app, library):
    with closing(library.connect()) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS public_trends (
                id INTEGER PRIMARY KEY, hours INTEGER NOT NULL, enabled INTEGER NOT NULL,
                items TEXT NOT NULL, updated INTEGER, attempted INTEGER NOT NULL, error TEXT, revision INTEGER NOT NULL);
            INSERT OR IGNORE INTO public_trends VALUES (1,24,1,'[]',NULL,0,'',0);
        """)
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
            try:
                items = json.dumps(fetch_feed(), ensure_ascii=False)
            except (HTTPException, OSError, ValueError):
                error = '暂时无法刷新 Pinterest 公开趋势。'
            now = int(time())
            with closing(library.connect()) as db, db:
                db.execute("""UPDATE public_trends SET items=COALESCE(?,items), updated=COALESCE(?,updated),
                              attempted=?, error=? WHERE id=1 AND revision=?""",
                           (items, now if items is not None else None, now, error, cfg['revision']))

    def worker():
        while True:
            wake.clear()
            try:
                tick()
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
                       enabled=bool(cfg['enabled']), url=TRENDS_URL)

    @app.route('/api/admin/market', methods=['GET', 'POST'])
    def market_settings():
        if request.method == 'POST':
            data = request.get_json(silent=True)
            hours, enabled = ((data.get('hours'), data.get('enabled')) if isinstance(data, dict) else (None, None))
            if type(hours) is not int or not 1 <= hours <= 168 or type(enabled) is not bool:
                return jsonify(error='更新间隔应为 1 至 168 小时'), 400
            with closing(library.connect()) as db, db:
                db.execute('UPDATE public_trends SET hours=?, enabled=?, revision=revision+1 WHERE id=1',
                           (hours, enabled))
            wake.set()
        cfg = config()
        return jsonify(hours=cfg['hours'], enabled=bool(cfg['enabled']))

    @app.post('/api/admin/market/refresh')
    def refresh_market():
        with closing(library.connect()) as db, db:
            db.execute('UPDATE public_trends SET attempted=-1,revision=revision+1 WHERE id=1')
        wake.set()
        return jsonify(ok=True), 202
