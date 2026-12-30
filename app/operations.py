"""Cached public feeds for the cross-border operations homepage."""
import json
import logging
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from threading import Thread
from time import sleep, time
from urllib.parse import parse_qsl, urlsplit

from flask import jsonify, request

from .events import MARKETS, local_day
from .markets import CASE_KEYWORDS
from .pattern_feed import board
from .apify_trends import bind_apify
from .tiktok_feed import bind_tiktok_feed
from .market_live import bind_market_live
from .pinterest_public import TRENDS_URL
from .phone_case_feed import (CASE_SIGNAL, FEED_ERRORS, LOCALES, case_news, fetch, plain,
                              public_url, rss, timestamp, SHOP_SIGNAL, shop_news, newsroom, trade_news)

# Editorial references are kept separate from timestamped, automatically fetched news.
SHOP_GUIDES = {
    'MX': ('墨西哥大促复盘 · El Buen Fin 到黑五', 'del-buen-fin-a-black-friday-tiktok-shop-mxico-alcanza-mximos-histricos-de-venta-durante-un-mes-completo-de-promociones?lang=es-419'),
    'BR': ('巴西站首年回顾 · 直播与内容电商', 'tiktok-shop-cresce-102-vezes-em-seu-primeiro-ano-no-brasil?lang=pt-BR'),
    'US': ('美国站假日购物季 · 消费者如何发现好物', 'whats-shaping-the-holiday-season-on-tiktok-shop?lang=en'),
    'GB': ('英国直播购物报告 · 实时零售', 'tiktokshoplivereport?lang=en-GB'),
    'FR': ('法国站上线 · 从短视频到购买', 'ouverture-tiktok-shop-france-2025?lang=fr'),
    'DE': ('德国站首年回顾 · 中小商家与品牌', 'tiktokshop-1-jahr?lang=de-DE'),
    'CA': ('加拿大站开通计划 · 2027 年上半年', 'tiktok-shop-expanding-to-canada-in-2027?lang=en-CA'),
    'JP': ('日本站首年回顾 · 消费趋势与案例', 'tiktok-shop-japan-1st-year-anniversary?lang=ja-JP'),
}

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
    for url, accept in ((CASE_MIRROR, 'application/json'),
                        (CASE_CONTENTS, 'application/vnd.github.raw+json'),
                        ('https://cdn.jsdelivr.net/gh/wengdajie/nas-image-search@operations-data/phone-cases.json',
                         'application/json')):
        try:
            snapshot = json.loads(fetch(url, accept, 512_000))
            if 0 <= time() - snapshot['updated'] <= 6*3600:
                return regional_packet(snapshot)
        except FEED_ERRORS:
            continue
    raise ValueError('No recent operations snapshot')


def regional_packet(snapshot):
    updated, cases = normalize_cases(snapshot)
    result = {'case:' + market: rows for market, rows in cases.items()}
    if time() - updated < 6*3600:
        for market, rows in snapshot.get('shop', {}).items():
            if market in MARKETS:
                result['shop:' + market] = clean_shop(rows, time())
        for section in ('official','trade'):
            for market, rows in snapshot.get(section,{}).items():
                if market in MARKETS:
                    result[section+':'+market] = clean_updates(section, rows, time())
    return result


def clean_updates(section,rows,now):
    official = section=='official'
    host = 'newsroom.tiktok.com' if official else 'news.google.com'
    fresh = []
    for row in rows[:20]:
        if not isinstance(row,dict):
            continue
        stamp, url = row.get('time'),public_url(row.get('url'))
        title = plain(row.get('title'))
        if (type(stamp) is int and 0<=now-stamp<=(45 if official else 7)*86400
                and url and urlsplit(url).netloc==host and title):
            fresh.append(dict(title=title,time=stamp,url=url,source='TikTok Newsroom' if official
                              else plain(row.get('source'),72) or 'Google News',fresh=now-stamp<=86400))
    return list(unique_stories(sorted(fresh,key=lambda r:-r['time'])))[:8]


def clean_shop(rows, now):
    stories = []
    for row in rows[:50]:
        if not isinstance(row, dict):
            continue
        stamp = row.get('time')
        title = plain(row.get('title'))
        url = public_url(row.get('url'))
        if (type(stamp) is int and now-7*86400 <= stamp <= now and SHOP_SIGNAL.search(title)
                and url and urlsplit(url).hostname == 'news.google.com'):
            stories.append(dict(title=title, time=stamp, url=url, source=plain(row.get('source'), 72) or 'Google News'))
    seen = set()
    result = []
    for row in unique_stories(sorted(stories, key=lambda r: -r['time'])):
        title = row['title'].removesuffix(' - ' + row['source']).casefold()
        if title not in seen:
            seen.add(title)
            result.append(row)
    return result[:12]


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
    bind_apify(app)
    bind_tiktok_feed(app)
    bind_market_live(app)
    # Feed writes must remain independent of the multi-hour asset scan.
    feed_path = Path(app.config['DATA_DIR']) / 'operations.sqlite3'

    def connect():
        return sqlite3.connect(feed_path, timeout=5)

    with closing(connect()) as db, db:
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('''CREATE TABLE IF NOT EXISTS operations_feeds (
                     id TEXT PRIMARY KEY,items TEXT NOT NULL,updated INTEGER,attempted INTEGER NOT NULL)''')
        if not db.execute('PRAGMA user_version').fetchone()[0]:
            with closing(library.connect()) as old:
                if old.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='operations_feeds'").fetchone():
                    db.executemany('INSERT OR IGNORE INTO operations_feeds VALUES (?,?,?,?)',
                                   old.execute('SELECT id,items,updated,attempted FROM operations_feeds'))
            db.execute('PRAGMA user_version=1')
        try:
            snapshot = json.loads(Path(__file__).with_name('phone_case_seed.json').read_bytes())
            updated, cases = normalize_cases(snapshot)
            seed = {'case:'+m:items for m,items in cases.items()}
            if app.config['START_SCANNER']:
                seed.update(regional_packet(snapshot))
        except FEED_ERRORS:
            pass
        else:
            for market,items in seed.items():
                if items:
                    db.execute("""INSERT INTO operations_feeds VALUES (?,?,?,0)
                                  ON CONFLICT(id) DO UPDATE SET items=excluded.items,updated=excluded.updated
                                  WHERE operations_feeds.updated IS NULL""",
                               (market, json.dumps(items, ensure_ascii=False), updated))

    def refresh():
        # Reopening the last WAL connection for each market can trigger a
        # checkpoint per source. Each job still commits before the next fetch.
        with closing(connect()) as db:
            refresh_feeds(db)

    def refresh_feeds(db):
        mirrored = None
        next_try = 0
        def regional(market, kind):
            nonlocal mirrored, next_try
            if mirrored is None or (not mirrored and time() >= next_try):
                try:
                    mirrored = mirror_cases()
                except FEED_ERRORS:
                    mirrored = {}
                    next_try = time()+60
            cached = mirrored.get(kind + ':' + market)
            if cached:
                return cached
            return {'shop':shop_news,'case':case_news,'official':newsroom,'trade':trade_news}[kind](market)

        jobs = [*[(f'shop:{market}', lambda m=market: regional(m, 'shop')) for market in MARKETS],
                ('crossborder', crossborder),
                *[(f'{kind}:{market}',lambda m=market,k=kind:regional(m,k))
                  for kind in ('official','trade') for market in MARKETS], *[(f'phone:{brand}', lambda b=brand, u=url: [
            row for row in rss(u, b) if MODEL_SIGNAL.search(row['title']) and RELEASE_SIGNAL.search(row['title'])
        ]) for brand,url in PHONE_FEEDS.items()],
                *[(f'case:{market}', lambda m=market: regional(m, 'case')) for market in MARKETS]]
        # Complete regional feeds from a single public snapshot before
        # attempting slower independent RSS endpoints.
        jobs.sort(key=lambda item: not item[0].startswith(('shop:','trade:','official:','case:')))
        previous = {key:(updated,attempted) for key,updated,attempted in db.execute(
            'SELECT id,updated,attempted FROM operations_feeds')}
        for key, job in jobs:
            now = int(time())
            updated, attempted = previous.get(key,(None,0))
            if attempted > now - (1800 if updated == attempted else 600):
                continue
            try:
                rows = job()
                if key.startswith(('trade:', 'official:')):
                    rows=clean_updates(key.split(':')[0],rows,now)
                if not rows or (key=='crossborder' and not any(0<=now-r['time']<=86400 for r in rows)):
                    raise ValueError('No current results')
            except FEED_ERRORS:
                with db:
                    db.execute("""INSERT INTO operations_feeds VALUES (?, '[]', NULL, ?)
                                  ON CONFLICT(id) DO UPDATE SET attempted=excluded.attempted""", (key, now))
                continue
            with db:
                db.execute('INSERT OR REPLACE INTO operations_feeds VALUES (?,?,?,?)',
                           (key, json.dumps(rows, ensure_ascii=False), now, now))

    def worker():
        while True:
            try:
                refresh()
            except Exception:
                logging.getLogger(__name__).exception('Operations feeds refresh failed')
            sleep(300)

    app.extensions['operations_refresh'] = refresh
    if app.config['START_SCANNER']:
        Thread(target=worker, daemon=True, name='operations-feeds').start()

    @app.get('/api/operations')
    def operations():
        market = request.args.get('market', 'GB')
        if market not in MARKETS:
            return jsonify(error='请选择支持的站点'), 400
        with closing(connect()) as db:
            db.row_factory = sqlite3.Row
            data = {row['id']: (json.loads(row['items']), row['updated'], row['attempted']) for row in db.execute(
                "SELECT id,items,updated,attempted FROM operations_feeds WHERE id IN ('crossborder',?,?,?,?) OR id LIKE 'phone:%'",
                ('case:' + market, 'shop:' + market,'official:'+market,'trade:'+market))}
        news, news_updated, news_attempted = data.get('crossborder', ([], None, 0))
        now = int(time())
        shop, shop_updated, shop_attempted = data.get('shop:' + market, ([], None, 0))
        shop = clean_shop(shop, now)
        extras={}
        for section in ('official','trade'):
            rows,updated,attempted=data.get(section+':'+market,([],None,0))
            extras[section]=dict(rows=clean_updates(section,rows,now),updated=updated,retrying=attempted>(updated or 0))
        guide, slug = SHOP_GUIDES[market]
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
        terms = []
        if (cfg['updated'] or 0) >= now - 7*86400:
            google = cfg['source'] == 'google'
            terms = [dict(name=row['name'], source='Google Trends' if google else 'Pinterest Trends',
                          url='https://trends.google.com/trending' if google else TRENDS_URL)
                     for row in json.loads(cfg['items'])]
        patterns = board(app.extensions['pattern_cache'].snapshot,
                         app.extensions['events_calendar'](market, horizon=365)['items'], words, cases, terms, now)
        announcements = [row for key, (items, _, _) in data.items() if key.startswith('phone:') for row in items
                         if now - 60*86400 <= row['time'] <= now]
        upcoming, past = [], []
        today = local_day(market).isoformat()
        for event_date, brand, title, kind, note, url in PHONE_EVENTS:
            row = dict(date=event_date, title=title, source=brand, kind=kind, note=note, url=url)
            (upcoming if event_date >= today else past).append(row)
        response = jsonify(market=market, today=today, sources=extras, latest_news=latest_news, news=recent[:16],
                       shop=[dict(row, fresh=row['time'] >= now-86400) for row in shop],
                       shop_updated=shop_updated, shop_retrying=shop_attempted > (shop_updated or 0),
                       shop_guide=dict(title=guide, url='https://newsroom.tiktok.com/' + slug),
                       news_all=list(unique_stories(sorted(news, key=lambda row: -row['time'])))[:30],
                       news_updated=news_updated, news_retrying=news_attempted > (news_updated or 0),
                       apify=[] if request.args.get('view') == 'home' else app.extensions['apify'].board(patterns),
                       patterns=patterns, trends=cases[:12], trends_updated=cases_updated,
                       trends_retrying=cases_attempted > (cases_updated or 0),
                       pins=pins, keywords=words, regional_query=LOCALES[market][2],
                       pin_source=cfg['source'], phone_upcoming=upcoming, phone_history=past,
                       phone_news=sorted(announcements, key=lambda row: -row['time'])[:8])
        if request.args.get('view') == 'home':
            # Validate the rendered representation, including rolling freshness
            # windows, local calendars and keywords, not only source timestamps.
            response.add_etag()
            response.make_conditional(request)
        return response
