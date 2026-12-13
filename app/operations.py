"""Cached public feeds for the cross-border operations homepage."""
import json
import logging
import re
from contextlib import closing
from pathlib import Path
from threading import Thread
from time import sleep, time
from urllib.parse import parse_qsl, urlsplit

from flask import jsonify, request

from .events import MARKETS, local_day
from .markets import CASE_KEYWORDS
from .phone_case_feed import (CASE_SIGNAL, FEED_ERRORS, LOCALES, case_news, fetch, plain,
                              public_url, rss, timestamp)

RADAR_PAGES = 'https://baodan168.github.io/kj-news-radar/data/latest-24h.json'
RADAR_CONTENTS = 'https://api.github.com/repos/Baodan168/kj-news-radar/contents/data/latest-24h.json'
CASE_MIRROR = 'https://raw.githubusercontent.com/wengdajie/nas-image-search/operations-data/phone-cases.json'
CASE_CONTENTS = 'https://api.github.com/repos/wengdajie/nas-image-search/contents/phone-cases.json?ref=operations-data'
PHONE_FEEDS = {
    'Apple': 'https://www.apple.com/newsroom/rss-feed.rss',
    'Samsung': 'https://news.samsung.com/global/feed',
    'Google': 'https://blog.google/products-and-platforms/devices/pixel/rss/',
}
MARKET_TAGS = {'GB': ('uk', 'gb'), 'US': ('us',), 'MX': ('mx', 'latam'), 'BR': ('br', 'latam'),
               'DE': ('de', 'eu'), 'FR': ('fr', 'eu'), 'CA': ('ca',), 'JP': ('jp',)}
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


def normalize_cases(snapshot):
    updated = snapshot.get('updated')
    if type(updated) is not int or not 0 <= time() - updated <= 7*86400:
        raise ValueError('No recent phone case feed')
    return updated,{
        market:[dict(title=plain(row['title']), url=public_url(row['url']), time=row['time'], source=plain(row['source'], 72))
                for row in entries[:15] if type(row.get('time')) is int and public_url(row.get('url'))
                and CASE_SIGNAL.search(plain(row.get('title'))) and plain(row.get('source'))]
        for market,entries in snapshot['markets'].items() if market in MARKETS
    }


def mirror_cases():
    try:
        payload = fetch(CASE_MIRROR, 'application/json', 128_000)
    except FEED_ERRORS:
        payload = fetch(CASE_CONTENTS, 'application/vnd.github.raw+json', 128_000)
    return normalize_cases(json.loads(payload))[1]


def unique_stories(rows):
    seen = set()
    for row in rows:
        parts = urlsplit(row['url'])
        params = tuple(sorted((key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
                              if not key.lower().startswith('utm_') and key.lower() not in ('gclid', 'fbclid')))
        identity = (parts.netloc.lower(), parts.path.rstrip('/'), params)
        if identity not in seen:
            seen.add(identity)
            yield row


def bind_operations(app, library):
    with closing(library.connect()) as db, db:
        db.execute('''CREATE TABLE IF NOT EXISTS operations_feeds (
                     id TEXT PRIMARY KEY,items TEXT NOT NULL,updated INTEGER,attempted INTEGER NOT NULL)''')
        try:
            updated, seed = normalize_cases(json.loads(Path(__file__).with_name('phone_case_seed.json').read_text(encoding='utf-8')))
        except FEED_ERRORS:
            pass
        else:
            for market,items in seed.items():
                if items:
                    db.execute("""INSERT INTO operations_feeds VALUES (?,?,?,0)
                                  ON CONFLICT(id) DO UPDATE SET items=excluded.items,updated=excluded.updated
                                  WHERE operations_feeds.updated IS NULL""",
                               ('case:' + market, json.dumps(items, ensure_ascii=False), updated))

    def refresh():
        mirrored = None
        def regional(market):
            nonlocal mirrored
            if mirrored is None:
                try:
                    mirrored = mirror_cases()
                except FEED_ERRORS:
                    mirrored = {}
            return mirrored.get(market) or case_news(market)

        jobs = [('crossborder', crossborder), *[(f'phone:{brand}', lambda b=brand, u=url: [
            row for row in rss(u, b) if MODEL_SIGNAL.search(row['title']) and RELEASE_SIGNAL.search(row['title'])
        ]) for brand,url in PHONE_FEEDS.items()],
                *[(f'case:{market}', lambda m=market: regional(m)) for market in MARKETS]]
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
            data = {row['id']: (json.loads(row['items']), row['updated'], row['attempted']) for row in db.execute(
                "SELECT id,items,updated,attempted FROM operations_feeds WHERE id IN ('crossborder',?) OR id LIKE 'phone:%'",
                ('case:' + market,))}
        news, news_updated, news_attempted = data.get('crossborder', ([], None, 0))
        now = int(time())
        latest_news = max((row['time'] for row in news if row['time'] <= now), default=None)
        news = [row for row in news if now - 86400 <= row['time'] <= now]
        tagged = [row for row in news if set(row['sites']) & set(MARKET_TAGS[market])]
        general = [row for row in news if not row['sites'] or 'global' in row['sites']]
        recent = list(unique_stories(sorted(tagged, key=lambda row: -row['time'])
                                     + sorted(general, key=lambda row: -row['time'])))
        cfg = app.extensions['market_config']()
        words = json.loads(cfg['keywords']) or list(CASE_KEYWORDS)
        term_match = lambda text: any(word.casefold() in text.casefold() for word in words)
        pins = [row for row in json.loads(cfg['items']) if CASE_SIGNAL.search(row['name']) or term_match(row['name'])]
        cases, cases_updated, cases_attempted = data.get('case:' + market, ([], None, 0))
        cases = list(unique_stories(sorted((row for row in cases if now - 7*86400 <= row['time'] <= now),
                                           key=lambda row: (not term_match(row['title']), -row['time']))))
        announcements = [row for key, (items, _, _) in data.items() if key.startswith('phone:') for row in items
                         if now - 60*86400 <= row['time'] <= now]
        upcoming, past = [], []
        today = local_day(market).isoformat()
        for event_date, brand, title, kind, note, url in PHONE_EVENTS:
            row = dict(date=event_date, title=title, source=brand, kind=kind, note=note, url=url)
            (upcoming if event_date >= today else past).append(row)
        return jsonify(market=market, today=today, latest_news=latest_news, news=recent[:16],
                       news_all=list(unique_stories(sorted(news, key=lambda row: -row['time'])))[:30],
                       news_updated=news_updated, news_retrying=news_attempted > (news_updated or 0),
                       trends=cases[:12], trends_updated=cases_updated,
                       trends_retrying=cases_attempted > (cases_updated or 0),
                       pins=pins, keywords=words, regional_query=LOCALES[market][2],
                       pin_source=cfg['source'], phone_upcoming=upcoming, phone_history=past,
                       phone_news=sorted(announcements, key=lambda row: -row['time'])[:8])
