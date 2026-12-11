"""Cached public feeds for the cross-border operations homepage."""
import json
import logging
import re
from contextlib import closing
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from threading import Thread
from time import sleep, time
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener
from xml.etree import ElementTree

from flask import jsonify, request

from .events import MARKETS
from .markets import CASE_KEYWORDS
from .pinterest_public import NoRedirect

RADAR_PAGES = 'https://baodan168.github.io/kj-news-radar/data/latest-24h.json'
RADAR_CONTENTS = 'https://api.github.com/repos/Baodan168/kj-news-radar/contents/data/latest-24h.json'
PHONE_FEEDS = {
    'Apple': 'https://www.apple.com/newsroom/rss-feed.rss',
    'Samsung': 'https://news.samsung.com/global/feed',
    'Google': 'https://blog.google/products-and-platforms/devices/pixel/rss/',
}
MARKET_TAGS = {'GB': ('uk', 'gb'), 'US': ('us',), 'MX': ('mx', 'latam'), 'BR': ('br', 'latam'),
               'DE': ('de', 'eu'), 'FR': ('fr', 'eu'), 'CA': ('ca',), 'JP': ('jp',)}
LOCALES = {'GB': ('en-GB', 'en', 'phone case'), 'US': ('en-US', 'en', 'phone case'),
           'MX': ('es-419', 'es-419', 'funda celular'), 'BR': ('pt-BR', 'pt-419', 'capa celular'),
           'DE': ('de', 'de', 'Handyhülle'), 'FR': ('fr', 'fr', 'coque téléphone'),
           'CA': ('en-CA', 'en', 'phone case'), 'JP': ('ja', 'ja', 'スマホケース')}
CASE_SIGNAL = re.compile(r'phone cases?|pixel cases?|iphone cases?|galaxy cases?|magsafe case|手机壳|手机保护壳|'
                         r'funda[s]?.{0,20}(celular|iphone|móvil)|capa[s]?.{0,20}(celular|iphone)|'
                         r'handyhüll|coque[s]?.{0,20}(iphone|téléphone)|スマホケース', re.I)
RELEASE_SIGNAL = re.compile(r'launch|introduc|unveil|announc|unpacked|arriv|pre.order|available|first look', re.I)
MODEL_SIGNAL = re.compile(r'\biPhone\b|\bPixel (?:[0-9]|Fold)|\bGalaxy (?:Unpacked|[SZAMF][0-9]|Z (?:Fold|Flip))', re.I)
PHONE_EVENTS = (
    ('2026-12-10', 'Huawei', 'HUAWEI Pura X Max 全球发布会', '品牌发布', '宽折叠屏、铰链保护与外屏开孔',
     'https://consumer.huawei.com/en/press/events/2026/huawei-innovative-product-launch-december-10/'),
    ('2026-11-17', 'Xiaomi', 'Xiaomi 18 Pro / Pro Max 国际发布', '品牌发布', '双屏背板、后摄开孔',
     'https://ir.mi.com/static-files/c5e93e1b-97ce-4412-947b-6a8b988ce8b1#page=16'),
    ('2026-09-09', 'Apple', 'iPhone Duo / iPhone 18 Pro 系列发布会', '品牌发布', '折叠结构、磁吸和相机区适配',
     'https://www.apple.com/apple-events/'),
    ('2026-08-27', 'Samsung', 'Galaxy S26 FE 发布', '品牌发布', 'FE 版本开孔与其他 S26 型号分别核对',
     'https://news.samsung.com/global/samsung-galaxy-s26-fe-delivering-the-latest-flagship-experience-focused-on-what-matters-most'),
    ('2026-08-12', 'Google', 'Made by Google · Pixel 11 系列', '品牌发布', '直板与折叠版分别核对后摄模组',
     'https://blog.google/products-and-platforms/devices/pixel/made-by-google-2026/'),
    ('2026-07-22', 'Samsung', 'Galaxy Unpacked · Fold8 / Flip8 系列', '品牌发布', '折叠铰链与外屏周边适配',
     'https://news.samsung.com/global/infographic-galaxy-unpacked-july-2026-highlights-from-galaxy-unpacked'),
    ('2027-01-06', 'CES', 'CES 2027 · 1 月 6–9 日', '行业活动', '关注新品原型和配件生态',
     'https://www.ces.tech/press-releases/cta-announces-expanded-official-ces-2027-media-days-schedule'),
    ('2027-03-01', 'MWC', 'MWC Barcelona 2027 · 3 月 1–4 日', '行业活动', '关注手机新品与移动配件',
     'https://www.mwcbarcelona.com/about/location-venue'),
)
FEED_ERRORS = (HTTPException, OSError, ValueError, TypeError, KeyError, AttributeError, ElementTree.ParseError)


def timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        try:
            stamp = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
    return int(stamp.timestamp()) if stamp.tzinfo is not None else None


def public_url(value):
    if not isinstance(value, str):
        return ''
    try:
        parts = urlsplit(value)
        return value if parts.scheme == 'https' and parts.hostname and parts.username is None else ''
    except ValueError:
        return ''


def plain(value, limit=200):
    return ' '.join(value.split())[:limit] if isinstance(value, str) else ''


def fetch(url, accept, limit=900_000):
    resource = Request(url, headers={'User-Agent': 'NAS-Gallery/1.0', 'Accept': accept})
    with build_opener(NoRedirect()).open(resource, timeout=8) as response:
        raw = response.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('Response exceeded limit')
    return raw


def crossborder():
    try:
        raw = fetch(RADAR_PAGES, 'application/json')
    except FEED_ERRORS:
        raw = fetch(RADAR_CONTENTS, 'application/vnd.github.raw+json')
    payload = json.loads(raw)
    rows = []
    for entry in payload['items'][:100]:
        published = timestamp(entry.get('published_at'))
        observed = published or timestamp(entry.get('first_seen_at'))
        url = public_url(entry.get('url'))
        title = plain(entry.get('title_zh') or entry.get('title'))
        if observed and url and title:
            rows.append(dict(title=title, url=url, time=observed, published=bool(published),
                             source=plain(entry.get('site_name'), 36), note=plain(entry.get('cross_why'), 80),
                             sites=entry.get('cross_sites') or [], category=plain(entry.get('cross_label'), 32)))
    return rows


def rss(url, source):
    root = ElementTree.fromstring(fetch(url, 'application/rss+xml, application/atom+xml, application/xml'))
    rows = []
    for entry in [*root.findall('./channel/item'), *root.findall('{*}entry')][:50]:
        title = plain(entry.findtext('{*}title'))
        node = entry.find('{*}link')
        link = public_url(node.get('href') or node.text) if node is not None else ''
        when = timestamp(entry.findtext('{*}pubDate') or entry.findtext('{*}published') or entry.findtext('{*}updated'))
        label = plain(entry.findtext('{*}source'), 72) or source
        if title and link and when:
            rows.append(dict(title=title, url=link, time=when, source=label))
    return rows


def case_news(market):
    locale, edition, phrase = LOCALES[market]
    params = urlencode(dict(q=phrase + ' when:7d', hl=locale, gl=market, ceid=f'{market}:{edition}'))
    return [row for row in rss('https://news.google.com/rss/search?' + params, 'Google 新闻')
            if CASE_SIGNAL.search(row['title'])][:15]


def bind_operations(app, library):
    with closing(library.connect()) as db, db:
        db.execute('''CREATE TABLE IF NOT EXISTS operations_feeds (
                     id TEXT PRIMARY KEY,items TEXT NOT NULL,updated INTEGER,attempted INTEGER NOT NULL)''')

    def refresh():
        jobs = [('crossborder', crossborder), *[(f'phone:{brand}', lambda b=brand, u=url: [
            row for row in rss(u, b) if MODEL_SIGNAL.search(row['title']) and RELEASE_SIGNAL.search(row['title'])
        ]) for brand,url in PHONE_FEEDS.items()],
                *[(f'case:{market}', lambda m=market: case_news(m)) for market in MARKETS]]
        for key, job in jobs:
            now = int(time())
            with closing(library.connect()) as db:
                previous = db.execute('SELECT updated,attempted FROM operations_feeds WHERE id=?', (key,)).fetchone()
            if previous and previous['attempted'] > now - (3600 if previous['updated'] == previous['attempted'] else 900):
                continue
            try:
                rows = job()
            except FEED_ERRORS:
                with closing(library.connect()) as db, db:
                    db.execute("""INSERT INTO operations_feeds VALUES (?, '[]', NULL, ?)
                                  ON CONFLICT(id) DO UPDATE SET attempted=excluded.attempted""", (key, now))
                continue
            with closing(library.connect()) as db, db:
                db.execute('INSERT OR REPLACE INTO operations_feeds VALUES (?,?,?,?)',
                           (key, json.dumps(rows, ensure_ascii=False), now, now))

    def worker():
        while True:
            try:
                refresh()
            except Exception:
                logging.getLogger(__name__).exception('Operations feeds refresh failed')
            sleep(900)

    app.extensions['operations_refresh'] = refresh
    if app.config['START_SCANNER']:
        Thread(target=worker, daemon=True, name='operations-feeds').start()

    @app.get('/api/operations')
    def operations():
        market = request.args.get('market', 'GB')
        if market not in MARKETS:
            return jsonify(error='请选择支持的站点'), 400
        with closing(library.connect()) as db:
            data = {row['id']: (json.loads(row['items']), row['updated']) for row in db.execute(
                "SELECT id,items,updated FROM operations_feeds WHERE id IN ('crossborder',?) OR id LIKE 'phone:%'",
                ('case:' + market,))}
        news, news_updated = data.get('crossborder', ([], None))
        now = int(time())
        news = [row for row in news if now - 86400 <= row['time'] <= now]
        tagged = [row for row in news if set(row['sites']) & set(MARKET_TAGS[market])]
        general = [row for row in news if not row['sites'] or 'global' in row['sites']]
        recent = sorted(tagged, key=lambda row: -row['time']) + sorted(general, key=lambda row: -row['time'])
        cfg = app.extensions['market_config']()
        words = json.loads(cfg['keywords']) or list(CASE_KEYWORDS)
        term_match = lambda text: any(word.casefold() in text.casefold() for word in words)
        pins = [row for row in json.loads(cfg['items']) if CASE_SIGNAL.search(row['name']) or term_match(row['name'])]
        cases, cases_updated = data.get('case:' + market, ([], None))
        cases = sorted((row for row in cases if now - 7*86400 <= row['time'] <= now),
                       key=lambda row: (not term_match(row['title']), -row['time']))
        announcements = [row for key, (items, _) in data.items() if key.startswith('phone:') for row in items
                         if now - 60*86400 <= row['time'] <= now]
        upcoming, past = [], []
        today = datetime.now(timezone.utc).date().isoformat()
        for event_date, brand, title, kind, note, url in PHONE_EVENTS:
            row = dict(date=event_date, title=title, source=brand, kind=kind, note=note, url=url)
            (upcoming if event_date >= today else past).append(row)
        return jsonify(news=recent[:16], news_all=sorted(news, key=lambda row: -row['time'])[:30],
                       news_updated=news_updated, trends=cases[:12],
                       trends_updated=cases_updated, pins=pins, keywords=words, regional_query=LOCALES[market][2],
                       pin_source=cfg['source'], phone_upcoming=upcoming, phone_history=past,
                       phone_news=sorted(announcements, key=lambda row: -row['time'])[:8])
