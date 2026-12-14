"""Public phone-case references. Store URLs and evidence, never product originals."""
import json
import logging
import re
from html import unescape
from pathlib import Path
from time import sleep, time
from urllib.error import HTTPError
from urllib.parse import urlencode
from xml.etree import ElementTree

if __package__:
    from .phone_case_feed import FEED_ERRORS, fetch, plain, rss, timestamp
else:
    from phone_case_feed import FEED_ERRORS, fetch, plain, rss, timestamp

LOG = logging.getLogger(__name__)
VC = 'Velvet Caviar'
CS = 'Casely'
BRANDS = {VC: 'https://velvetcaviar.com', CS: 'https://www.getcasely.com'}
COLLECTIONS = {
    'velvet': (VC, 'best-sellers', 32),
    'casely': (CS, 'best-sellers', 16),
    'hearts': (CS, 'heart-phone-cases', 8),
    'flowers': (VC, 'floral-phone-cases', 10),
    'green': (CS, 'green-cases', 6),
    'summer': (CS, 'east-coast-summer-collection', 9),
    'check': (VC, 'checkered-cases', 6),
    'autumn': (VC, 'fall-phone-cases', 8),
    'spooky': (VC, 'halloween', 8),
    'winter': (VC, 'holiday-christmas-cases', 10),
}
STYLES = {
    '豹纹': r'leopard|cheetah', '斑马纹': 'zebra', '虎纹': 'tiger', '波点': r'polka|dots?',
    '棋盘格': 'check|gingham', '格纹': 'plaid|tartan', '条纹': 'stripe|pinstripe',
    '玳瑁纹': 'tortoise', '鳄鱼纹': 'croc', '蝴蝶结': 'bow|ribbon', '爱心': 'hearts?|valentine',
    '蝴蝶': 'butterfl', '樱花': 'cherry blossom', '花卉': 'floral|flower|blossom|garden|daisy|rose',
    '蕾丝': 'lace', '星辰': 'star|celestial', '海岸': 'beach|shells|seashore|coastal',
    '小熊': 'teddy|bear', '小鸭': 'duck', '鹿纹': 'deer print', '小狗': 'dogs?|dachshund',
    '果冻色': 'jelly', '晕染': 'aura|gradient|tie dye',
    '闪粉': 'glitter|sparkle', '雪景': 'snow|winter', '圣诞': 'christmas|gingerbread|ornament|peppermint',
    '万圣': 'halloween|spooky|ghost|pumpkin', '酒红': 'burgundy', '樱桃': 'cherry',
    '针织': 'sweater|knit', '糖果': 'candy', '咖啡': 'coffee|latte',
}
TAG_RULES = [(tag, re.compile(r'\b(?:' + expr + r')', re.I)) for tag, expr in STYLES.items()]
SEASONAL = re.compile(r'christmas|stocking stuffer|evergreen dreams|twinkling lights|santa|holiday|gingerbread|'
                      r'peppermint|ornament|halloween|valentine|black friday|cyber monday|thanksgiving|'
                      r'new year|easter|🎄|🎅|🎃|bogo|\d+% off|sitewide', re.I)


def tags(text):
    return [key for key, rule in TAG_RULES if key in text or rule.search(text)]


def products(raw, brand, limit):
    rows = []
    for p in json.loads(raw)['products'][:limit]:
        title = plain(p['title'], 110)
        handle = p['handle']
        if not re.fullmatch(r'[a-z0-9-]+', handle) or not p.get('images'):
            continue
        if not re.search(r'\bcases?\b', title, re.I) or re.search(
                r'airpods?|tablet|ipad|protector|wallet|laptop|charm|macbook|grip|charger', title, re.I):
            continue
        image = p['images'][0]['src']
        if not re.fullmatch(r'https://cdn\.shopify\.com/s/files/[\w./%+-]+\.(?:jpe?g|png|webp)(?:\?v=\d+)?', image, re.I):
            continue
        image += ('&' if '?' in image else '?') + 'width=400'
        name = re.sub(r' (?:iPhone |Phone )?Case$', '', title.split(' | ')[-1], flags=re.I)
        rows.append(dict(title=name, image=image, source=brand, url=BRANDS[brand] + '/products/' + handle,
                         tags=tags(title)))
    return rows


def pins(raw, now):
    rows = []
    for item in ElementTree.fromstring(raw).findall('./channel/item')[:30]:
        stamp = timestamp(item.findtext('pubDate'))
        if not stamp or not now - 30*86400 <= stamp <= now:
            continue
        url = item.findtext('link') or ''
        match = re.search(r'<img[^>]+src="(https://i\.pinimg\.com/[\w/.-]+)"', unescape(item.findtext('description') or ''))
        if not match or not re.fullmatch(r'https://www\.pinterest\.com/pin/\d+/?', url):
            continue
        title = plain(item.findtext('title'), 100)
        if not title or re.search('power pod|power bank|charger|airpod|giveaway|wallpaper|grips?', title, re.I):
            continue
        rows.append(dict(title=title, image=match[1], source='Pinterest', url=url, time=stamp, tags=tags(title)))
    return rows


def signals():
    # Public coverage is a motif signal, not platform sales or view counts.
    params = urlencode(dict(q='("phone case" OR "iphone case") (Amazon OR TikTok) when:30d',
                            hl='en-US', gl='US', ceid='US:en'))
    rows = []
    for item in rss('https://news.google.com/rss/search?' + params, 'Google News'):
        text = item['title']
        platforms = re.findall(r'\b(Amazon|TikTok)\b', text, re.I)
        if platforms and tags(text) and re.search(r'\b(?:iphone|phone) cases?\b', text, re.I):
            rows.append(dict(tags=tags(text), source=platforms[0], time=item['time'], url=item['url']))
    return rows[:24]


def google_topics(now):
    raw = fetch('https://trends.google.com/trending/rss?geo=US', 'application/rss+xml')
    rows = []
    for entry in ElementTree.fromstring(raw).findall('./channel/item')[:40]:
        name = plain(entry.findtext('title'), 96)
        if tags(name):
            rows.append(dict(tags=tags(name), time=now, source='Google Trends · 美国',
                             url='https://trends.google.com/trends/explore?' + urlencode(dict(geo='US', q=name))))
    return rows


def collect(previous=None, now=None):
    now = now or int(time())
    groups = dict((previous or {}).get('groups', {}))
    failed = []
    paused = set()
    for key in [*COLLECTIONS, 'pinterest', 'signals', 'google']:
        try:
            if key == 'pinterest':
                rows = pins(fetch('https://www.pinterest.com/getcasely/feed.rss', 'application/rss+xml'), now)
            elif key == 'signals':
                rows = signals()
            elif key == 'google':
                rows = google_topics(now)
            else:
                brand, slug, limit = COLLECTIONS[key]
                if brand in paused:
                    failed.append(key)
                    continue
                if key not in ('velvet', 'casely'):
                    sleep(2)
                url = f'{BRANDS[brand]}/collections/{slug}/products.json?limit={limit}'
                rows = products(fetch(url, 'application/json', 4_000_000), brand, limit)
            if rows or key in ('signals', 'google'):
                groups[key] = dict(updated=now, items=rows)
            else:
                failed.append(key)
        except (FEED_ERRORS + (IndexError,)) as exc:
            if key in COLLECTIONS and isinstance(exc, HTTPError) and exc.code in (403, 429):
                paused.add(brand)
            failed.append(key)
    if failed:
        LOG.info('Pattern feeds without new results: %s', ', '.join(failed))
    return dict(groups=groups, attempted=now, failed=failed)


def seed():
    return json.loads(Path(__file__).with_name('pattern_seed.json').read_text(encoding='utf-8'))


# A holiday only gets design references when there is a corresponding theme.
THEMES = [
    ('情人|valentine|白色情', 'hearts'), ('母亲|女儿|母親|花|樱|mother|spring|easter|ostern|pâques|pascua', 'flowers'),
    ('圣帕特|patrick|green|植树|earth day', 'green'), ('万圣|亡灵|halloween', 'spooky'),
    ('圣诞|节礼|圣尼古拉|christmas|winter|boxing day', 'winter'),
    ('返校|格纹|啤酒节|学院|school|festa|六月节', 'check'), ('感恩|秋|thanksgiving|halloween|harvest', 'autumn'),
    ('国庆|独立|父亲|海洋|旗|夏|星|蓝|national day|independence|^memorial day|victoria day', 'summer'),
    ('儿童|童趣|糖果|女童|children', 'casely'), ('新年|元旦|跨年|营销|促销|烟花|灯|金|闪|音乐|carnival|carnaval', 'velvet'),
]


def event_groups(events, groups):
    output = []
    collections = {}
    for event in events:
        if not 30 < event['days'] <= 365:
            continue
        text = ' '.join(event.get(k, '') for k in ('name', 'local', 'themes', 'kind'))
        key = next((key for expr, key in THEMES if re.search(expr, text, re.I)), None)
        if not key:
            continue
        rows = groups.get(key, {}).get('items', [])
        if key not in ('winter','spooky'):
            rows = [row for row in rows if not SEASONAL.search(row['title'])]
        if not rows and key in ('winter', 'autumn', 'check', 'spooky'):
            wanted = {'winter':('雪景','圣诞'), 'autumn':('针织','咖啡','酒红'),
                      'check':('棋盘格','格纹'), 'spooky':('万圣',)}[key]
            rows = [r for source in ('velvet', 'casely') for r in groups.get(source, {}).get('items', [])
                    if set(wanted).intersection(r['tags'])]
        if key in ('velvet', 'casely'):
            motifs = ('星辰','闪粉','果冻色','晕染') if key == 'velvet' else ('小熊','小鸭','条纹','棋盘格')
            rows = [r for r in rows if set(motifs).intersection(r['tags'])]
        if rows:
            collections[key] = rows[:8]
            output.append(dict(date=event['date'], days=event['days'], name=event['name'], local=event['local'],
                               emoji=event['emoji'], themes=event['themes'], collection=key))
    return output, collections


def board(snapshot, events, keywords, local_news, public_terms, now):
    groups = snapshot['groups']
    evidence = {}
    for row in groups.get('google', {}).get('items', []):
        if now - 86400 <= row['time'] <= now:
            for tag in row['tags']:
                evidence[tag] = dict(label=row['source'], url=row['url'])
    for row in groups.get('signals', {}).get('items', []):
        if now - 30*86400 <= row['time'] <= now:
            for tag in row['tags']:
                evidence.setdefault(tag, dict(label=row['source'] + ' · Google 新闻', url=row['url']))
    for row in local_news:
        for tag in tags(row['title']):
            evidence[tag] = dict(label='本站 Google 新闻', url=row['url'])
    for row in public_terms:
        for tag in tags(row['name']):
            evidence[tag] = dict(label=row['source'], url=row['url'])
    preferred = set(tags(' '.join(keywords)))
    by_source = []
    brands = {}
    for key in ('velvet', 'casely', 'pinterest'):
        group = groups.get(key)
        if not group:
            continue
        items = []
        for row in group['items']:
            if key == 'pinterest' and not now - 30*86400 <= row['time'] <= now:
                continue
            motifs = tags(row['title']) or row['tags']
            if SEASONAL.search(row['title']) or not motifs:
                continue
            hit = next((evidence[t] for t in motifs if t in evidence), None)
            if key != 'pinterest':
                for motif in motifs:
                    brands.setdefault(motif, set()).add(key)
            focused = bool(preferred.intersection(motifs)) or any(
                term.casefold() in row['title'].casefold() for term in keywords)
            items.append(dict(row, tags=motifs, updated=group['updated'], evidence=hit, focused=focused))
        by_source.append(items)
    hot = []
    seen = set()
    for i in range(max(map(len, by_source), default=0)):
        for items in by_source:
            if i < len(items) and items[i]['image'] not in seen:
                hot.append(items[i])
                seen.add(items[i]['image'])
    # Show distinct motifs before repeating another color of the same motif.
    variants = {}
    for item in hot:
        motif = item['tags'][0]
        item['shared'] = motif != '酒红' and len(brands.get(motif, ())) > 1
        item['variant'] = variants.get(motif, 0)
        variants[motif] = item['variant'] + 1
    hot.sort(key=lambda item: (not item['focused'], item['variant'], not item['shared'], not item['evidence'],
                               item['source'] == 'Pinterest'))
    holidays, collections = event_groups(events, groups)
    return dict(hot=hot, events=holidays, collections=collections,
                updated=max((x['updated'] for x in hot), default=None), failed=snapshot.get('failed', []))


if __name__ == '__main__':
    result = collect()
    print('Public image feeds:', {k:len(v['items']) for k,v in result['groups'].items()})
    print('Unavailable:', result['failed'])
    Path('patterns.json').write_text(json.dumps(result, ensure_ascii=False, separators=(',', ':')), encoding='utf8')
