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
WALL_TOPICS = {'landscape':'风景壁纸', 'nature':'自然风光', 'flowers':'花卉', 'abstract':'抽象', 'illustration':'插画'}
SCENES = {'neon':'霓虹街景','minimalism':'极简构图','watercolor':'水彩插画',
          'architecture':'建筑线条','macro':'微距纹理','pastel':'柔和色系'}
SEASONS = {
    'hearts':("valentine's day",'情人节布景'), 'flowers':('cherry blossoms','春日花园'),
    'green':('forest','林间光影'), 'summer':('beach','海岸度假'),
    'check':('books','书桌与校园'), 'autumn':('autumn','秋叶与暖光'),
    'spooky':('halloween','南瓜与夜色'), 'winter':('christmas','圣诞布景'),
    'velvet':('fireworks','烟花庆典'), 'casely':('balloons','气球派对'),
    'easter':('easter','彩蛋与春日'), 'carnival':('carnival','嘉年华'),
    'roses':('roses','玫瑰花束'), 'starry':('starry sky','星空'),
    'dove':('white dove','白鸽'), 'sky':('sun rays clouds','云隙光'),
    'patriot':('fireworks city','城市庆典'), 'heritage':('traditional festival','民俗节庆'),
    'dad':('mountains','户外山野'), 'gold':('black gold','黑金质感'),
    'digital':('circuit board','数码线条'), 'candle':('candles','烛光礼赠'),
    'marigold':('marigold','万寿菊'), 'skull':('day of the dead','亡灵节彩绘'),
    'clover':('clover','三叶草'), 'maple':('maple leaves','枫叶'),
    'snow':('snow','雪景'), 'candy':('candy','糖果色'), 'pumpkin':('pumpkin','南瓜'),
}
INSPIRATION = {
    **{'scene_'+q: ('scenes', 'Wallhaven') for q in SCENES},
    **{'wallhaven_'+q: ('wallpapers', 'Wallhaven') for q in WALL_TOPICS},
    'spoonflower': ('motifs', 'Spoonflower'),
    'society6': ('illustration', 'Society6'),
    'urbanoutfitters': ('fashion', 'Urban Outfitters'),
    'anthropologie': ('fashion', 'Anthropologie'),
    'westelm': ('home', 'West Elm'),
    'designmilk': ('home', 'Design Milk'),
    'patternbank': ('motifs', 'Patternbank'),
    'wallpaperdirect': ('motifs', 'Wallpaperdirect'),
    'designbundles': ('motifs', 'Design Bundles'),
    'wallpaperscraft': ('wallpapers', 'WallpapersCraft'),
    'wallpapersclan': ('wallpapers', 'Wallpapers Clan'),
}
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
    '蕾丝': 'lace', '星辰': r'stars?\b|celestial', '海岸': 'beach|shells|seashore|coastal',
    '小熊': 'teddy|bear', '小鸭': 'duck', '鹿纹': 'deer print', '小狗': 'dogs?|dachshund',
    '果冻色': 'jelly', '晕染': 'aura|gradient|tie dye',
    '闪粉': 'glitter|sparkle', '雪景': 'snow|winter', '圣诞': 'christmas|gingerbread|ornament|peppermint',
    '万圣': 'halloween|spooky|ghost|pumpkin', '酒红': 'burgundy', '樱桃': 'cherry',
    '针织': 'sweater|knit', '糖果': 'candy', '咖啡': 'coffee|latte',
    '几何': 'geometr|angular|graphic grid|abstract shape', '抽象': 'abstract|brushstroke',
    '复古': 'vintage|retro|nostalg|y2k', '手绘': 'hand.drawn|doodle|sketch|painterly',
    '水彩': 'watercolou?r', '植物': 'foliage|botanic|leaves|leaf|palm tree|meadow',
    '飞鸟': 'bird|macaw|parrot|swallow', '猫咪': 'cats?\\b|kitten|kitty',
    '海浪': 'waves?\\b|ocean|seascape', '极光': 'aurora|northern lights',
    '云朵': 'cloud', '夕阳': 'sunset|sunrise', '山景': 'mountain|alpine',
    '星空': 'galaxy|nebula|night sky|milky way', '彩虹': 'rainbow',
    '梦幻': 'dreamy|fantasy|pastel', '极简': 'minimal|monochrome',
    '立体': '3d|clay style|emboss', '霓虹': 'neon|cyberpunk',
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


def pins(raw, now, feed='pinterest'):
    rows = []
    for item in ElementTree.fromstring(raw).findall('./channel/item')[:30]:
        stamp = timestamp(item.findtext('pubDate'))
        if not stamp or not now - 30*86400 <= stamp <= now:
            continue
        url = item.findtext('link') or ''
        match = re.search(r'<img[^>]+src="(https://i\.pinimg\.com/[\w/.-]+)"', unescape(item.findtext('description') or ''))
        if not match or not re.fullmatch(r'https://www\.pinterest\.com/pin/\d+/?', url):
            continue
        title = plain(item.findtext('title'), 140)
        if feed in INSPIRATION:
            kind, _ = INSPIRATION[feed]
            description = unescape(re.sub('<[^>]*>', '', item.findtext('description') or ''))
            text = title or plain(description,140)
            if not text.strip() and feed == 'wallpapersclan':
                text = '手机壁纸 · ' + url.rstrip('/').split('/')[-1][-6:]
            if not text.strip() or re.search(r'nsfw|nude|desktop wallpaper|pc wallpaper|room makeover|workshop|tutorial|bathroom|coupon|prizes?|giveaway|gift cards?|coming soon', text, re.I):
                continue
            context = (text + ' ' + description[:350]).lower()
            if kind in ('home','fashion','illustration') and not re.search({
                    'home': r'interior|living room|sofa|furnish|furniture|lighting|chair|decor|rug\b|bedroom|table|cushion|pillow|vase|kitchen|home\b',
                    'fashion': r'\b(dress|outfit|blouse|skirt|denim|jacket|coat|top|shirt|sweater|knit|fashion|wear|jeans|cardigan|pants|scarf|boots|hoodie|pullover)',
                    'illustration': r'illustrat|print|artwork|art\b|drawing|paint|poster|artist',
            }[kind], context):
                continue
            motifs = tags(context)
            if kind == 'motifs' and not motifs:
                continue
            if len(rows) >= 12 and (kind in ('home','fashion','illustration') or feed in ('spoonflower','wallpapersclan')):
                break
            rows.append(dict(title=text,image=match[1],source='Pinterest',url=url,time=stamp,tags=motifs))
            continue
        if not title or re.search('power pod|power bank|charger|airpod|giveaway|wallpaper|grips?', title, re.I):
            continue
        rows.append(dict(title=title, image=match[1], source='Pinterest', url=url, time=stamp, tags=tags(title)))
    return rows


def wallpapers(now, topic, *, recent=False):
    url = 'https://wallhaven.cc/api/v1/search?sorting=toplist&topRange=1M&ratios=portrait&purity=100&categories=100'
    if recent:
        url = url.replace('sorting=toplist&topRange=1M', 'sorting=date_added')
    rows = []
    for entry in json.loads(fetch(url+'&q='+topic,'application/json'))['data'][:24]:
        identity = entry['id']
        created = timestamp(entry['created_at']+'+00:00')
        if (not re.fullmatch('[a-z0-9]{6}',identity) or entry['purity']!='sfw' or entry['category']!='general'
                or not created or not now-30*86400 <= created <= now or entry['dimension_y'] < (1.24 if recent else 1.35) * entry['dimension_x']):
            continue
        palette = [c for c in entry['colors'][:5] if re.fullmatch('#[0-9a-fA-F]{6}',c)]
        rows.append(dict(source='Wallhaven',url='https://wallhaven.cc/w/'+identity,
                         image=f'https://th.wallhaven.cc/orig/{identity[:2]}/{identity}.jpg',
                         title=WALL_TOPICS[topic]+' · '+entry['resolution'],tags=[],time=created,
                         favorites=int(entry['favorites']),palette=palette))
    return rows


def scene_images(topic, now, seasonal):
    term, label = SEASONS[topic] if seasonal else (topic, SCENES[topic])
    params = dict(purity='100', categories='100', q=term, sorting='relevance' if seasonal else 'toplist')
    if not seasonal:
        params['topRange']='1M'
    raw = fetch('https://wallhaven.cc/api/v1/search?'+urlencode(params),'application/json')
    rows = []
    for entry in json.loads(raw)['data'][:24]:
        identity = entry['id']
        created = timestamp(entry['created_at']+'+00:00')
        if (not re.fullmatch('[a-z0-9]{6}',identity) or entry['purity']!='sfw'
                or entry['category']!='general' or not created or created>now
                or not seasonal and created<now-30*86400):
            continue
        rows.append(dict(source='Wallhaven', url='https://wallhaven.cc/w/'+identity,
                         image=f'https://th.wallhaven.cc/orig/{identity[:2]}/{identity}.jpg',
                         title=label+' · '+entry['resolution'],tags=[label],time=created,
                         favorites=int(entry['favorites']),kind='season' if seasonal else 'scenes',
                         palette=[c for c in entry['colors'][:5] if re.fullmatch('#[0-9a-fA-F]{6}',c)]))
        if len(rows) >= (5 if seasonal else 8):
            break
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
    fallback = {}
    paused = set()
    for key in [*COLLECTIONS, 'pinterest', 'signals', 'google', *INSPIRATION, *('season_'+k for k in SEASONS)]:
        try:
            if key.startswith(('scene_', 'season_')):
                sleep(1.8)
                rows = scene_images(key.split('_')[1],now,key.startswith('season_'))
            elif key.startswith('wallhaven_'):
                sleep(1)
                topic = key.split('_')[1]
                try:
                    rows = wallpapers(now, topic)
                except FEED_ERRORS as exc:
                    if isinstance(exc, HTTPError) and exc.code in (403, 429):
                        raise
                    rows = []
                if not rows:
                    sleep(1.8)
                    rows = wallpapers(now, topic, recent=True)
                    if rows:
                        fallback[key] = '按最新发布补充'
            elif key in INSPIRATION:
                sleep(1)
                rows = pins(fetch(f'https://www.pinterest.com/{key}/feed.rss','application/rss+xml'),now,key)
            elif key == 'pinterest':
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
            LOG.warning('Pattern source %s failed (%s)', key, getattr(exc, 'code', type(exc).__name__))
            failed.append(key)
    if 'wallpaperscraft' in failed and groups.get('wallpapersclan', {}).get('updated') == now:
        fallback['wallpaperscraft'] = 'Wallpapers Clan'
    if failed:
        LOG.info('Pattern feeds without new results: %s', ', '.join(failed))
    return dict(groups=groups, attempted=now, failed=failed, fallback=fallback)


def seed():
    return json.loads(Path(__file__).with_name('pattern_seed.json').read_text(encoding='utf-8'))


# A holiday only gets design references when there is a corresponding theme.
THEMES = [
    ('复活节|easter|ostern|pâques|pascua','easter'), ('狂欢节|carnival|carnaval','carnival'),
    ('母亲|母親|mother','roses'), ('情人|valentine|白色情', 'hearts'), ('母亲|女儿|母親|花|樱|mother|spring|easter|ostern|pâques|pascua', 'flowers'),
    ('圣帕特|patrick|green|植树|earth day', 'green'), ('万圣|亡灵|halloween', 'spooky'),
    ('圣诞|节礼|圣尼古拉|christmas|winter|boxing day', 'winter'),
    ('返校|格纹|啤酒节|学院|school|festa|六月节', 'check'), ('感恩|秋|thanksgiving|halloween|harvest', 'autumn'),
    ('国庆|独立|父亲|海洋|旗|夏|星|蓝|national day|independence|^memorial day|victoria day', 'summer'),
    ('儿童|童趣|糖果|女童|children', 'casely'), ('新年|元旦|跨年|营销|促销|烟花|灯|金|闪|音乐|carnival|carnaval', 'velvet'),
]


# Prioritize the actual event name over generic words in the planning notes.
SPECIAL = [
    ('mountain day|山の日', 'dad green maple'),
    ('marine day|islander day|海の日', 'summer starry green'),
    ('autumnal equinox', 'maple autumn green'),
    ('shōwa day|showa day|昭和の日', 'heritage flowers check'),
    ('family day', 'hearts check roses'),
    ('women.s day', 'roses flowers hearts'),
    ('presidents day|lincoln.s birthday|truman day|juárez|tiradentes|louis riel|foundation day', 'patriot heritage gold'),
    ('indigenous|aboriginal|heritage day|black awareness', 'heritage green maple'),
    ('columbus|discovery day', 'summer dad starry'),
    ('boyne|orangemen|saint andrew', 'heritage check autumn'),
    ('st. stephen|saint stephen', 'winter snow candle'),
    ('saint george', 'roses heritage flowers'),
    ('patriots|national holiday|civic holiday|parade day', 'patriot carnival velvet'),
    ('ascension', 'sky dad starry'),
    ('pentecost', 'dove roses candle'),
    ('whit monday', 'green sky flowers'),
    ('corpus christi|maundy', 'flowers candle heritage'),
    ('reformation day', 'check autumn gold'),
    ('repentance|all souls|all saints', 'candle maple roses'),
    ('assumption|aparecida', 'dove sky starry'),
    ('easter monday', 'easter candy green'),
    ('easter sunday', 'easter flowers roses'),
    ('summer bank holiday', 'summer green dad'),
    ('spring bank holiday', 'flowers green clover'),
    ('七五三|文化日|成人の日|coming of age|culture day', 'heritage flowers candy'),
    ('respect for the aged|敬老|grandparents', 'maple flowers roses'),
    ('veterans|remembrance|armistice|memorial day|anzac', 'candle patriot roses'),
    ('sports day|体育|olympi', 'summer dad heritage'),
    ('victory day|victory in europe|unity day|brazilian independence|republic day|republic|constitution|liberation day|revolution|federal|national foundation|emperor', 'patriot heritage velvet'),
    ('solstice|equinox|spring festival', 'flowers green summer'),
    ('亡灵节前夜|todos los santos', 'marigold flowers candle'),
    ('亡灵|muertos', 'skull marigold spooky'),
    ('圣诞巡游|posadas', 'candle starry winter'),
    ('圣尼古拉|节礼|boxing day', 'snow candle winter'),
    ('圣马丁|盂兰盆|martinstag', 'candle autumn velvet'),
    ('圣乔治', 'roses heritage'),
    ('父亲|father', 'dad green summer'),
    ('加拿大国庆|canada day|加拿大感恩', 'maple autumn patriot'),
    ('国庆|独立|统一日|national day|memorial day|victoria day|independence|bastille', 'patriot velvet starry'),
    ('三王节|主显节|epiphany', 'gold starry candy'),
    ('白色情人', 'hearts snow flowers'),
    ('七夕|tanabata', 'starry green hearts'),
    ('黑色星期五|black friday', 'gold starry velvet'),
    ('网络星期一|cyber monday', 'digital starry velvet'),
    ('圣帕特|patrick', 'clover green flowers'),
    ('篝火|跨年|音乐节', 'velvet starry carnival'),
    ('六月节|juneteenth|民俗', 'heritage check carnival'),
    ('劳动节|labour day|labor day|may day|bank holiday', 'green summer flowers'),
    ('耶稣|受难|good friday|saints', 'candle flowers snow'),
    ('british columbia|saskatchewan|new brunswick|natal day', 'maple dad summer'),
]
SECONDARY = dict(hearts='roses', roses='flowers', winter='snow', spooky='pumpkin',
                 casely='candy', velvet='starry', carnival='velvet', easter='flowers',
                 autumn='pumpkin', green='flowers', summer='starry', check='autumn', flowers='green')
PRODUCT_TAGS = dict(winter=('雪景','圣诞'), autumn=('针织','咖啡','酒红'), check=('棋盘格','格纹'),
                    spooky=('万圣',), velvet=('星辰','闪粉','果冻色','晕染'), casely=('小熊','小鸭','条纹','棋盘格'))


def holiday_pool(event, groups):
    name = event['name'] + ' ' + event['local']
    text = name + ' ' + event['themes'] + ' ' + event.get('kind', '')
    special = next((keys.split() for expr, keys in SPECIAL if re.search(expr, name, re.I)), None)
    if special:
        keys = special
    else:
        main = next((key for target in (name, text) for expr, key in THEMES if re.search(expr, target, re.I)), None)
        if main:
            keys = [main, SECONDARY[main]]
        else:
            # No known iconography. Offer a labelled colour study, never invented customs.
            keys = ['palette', 'sky', 'starry', 'green']
    layers = [groups.get('season_'+key, {}).get('items', []) for key in keys]
    accents = {'sky':'pastel', 'digital':'neon', 'patriot':'architecture',
               'heritage':'watercolor', 'gold':'minimalism', 'palette':'macro'}
    if keys[0] in accents:
        layers.append([dict(row, kind='season') for row in
                       groups.get('scene_'+accents[keys[0]], {}).get('items', [])])
    product_key = next((key for key in keys if key in COLLECTIONS), keys[0])
    products = groups.get(product_key, {}).get('items', [])
    if product_key in PRODUCT_TAGS and (not products or product_key in ('velvet', 'casely')):
        products = [r for k in ('velvet', 'casely') for r in groups.get(k, {}).get('items', [])
                    if set(PRODUCT_TAGS[product_key]).intersection(r['tags'])]
    if product_key not in ('winter', 'spooky'):
        products = [r for r in products if not SEASONAL.search(r['title'])]
    layers.append(products)
    pool = {}
    for i in range(max(map(len, layers))):
        for layer in layers:
            if i < len(layer):
                row = layer[i]
                pool.setdefault(row['image'].split('?')[0], row)
    return keys[0], list(pool.values())


def event_groups(events, groups):
    output, collections, pools = [], {}, {}
    # The planning calendar and public feed sometimes name the same day in two languages.
    aliases = {'german unity day':'德国统一日', "children's day":'日本儿童节',
               'independence day':'独立日', 'bastille day':'法国国庆日'}
    planned = {(e['date'],e['name']) for e in events if e.get('themes')}
    for event in events:
        alias = aliases.get(event['name'].casefold().replace('’', "'"))
        if alias and not event.get('themes') and any(
                date == event['date'] and name.endswith(alias) for date, name in planned):
            continue
        if not 30 < event['days'] <= 365:
            continue
        theme, pool = holiday_pool(event, groups)
        if not pool:
            continue
        key = theme if theme not in pools else f"{theme}-{event['date']}-{len(pools)}"
        pools[key], collections[key] = pool, []
        output.append(dict(date=event['date'], days=event['days'], name=event['name'], local=event['local'],
                           emoji=event['emoji'], themes=event['themes'], theme=theme, collection=key))
    # Allocate scarce artwork first. Finish all first screens before filling extra pages.
    uses = {}
    order = sorted(pools, key=lambda k: len(pools[k]))
    for slot in range(15):
        for key in order:
            pool = pools[key]
            if not pool:
                continue
            candidates = [r for r in pool if r.get('kind') == 'season'] if not slot else pool
            pick = min(candidates or pool, key=lambda r: uses.get(r['image'].split('?')[0], 0))
            identity = pick['image'].split('?')[0]
            if slot >= 6 and uses.get(identity):
                pool.clear()
                continue
            uses[identity] = uses.get(identity, 0) + 1
            collections[key].append(pick)
            pool.remove(pick)
    return output, collections


def inspiration(groups, keywords, evidence, now):
    channels = dict(motifs=[], wallpapers=[], scenes=[], illustration=[], fashion=[], home=[])
    seen, counts, publishers, series = set(), {}, {}, set()
    preferred = set(tags(' '.join(keywords)))
    for key, (kind, publisher) in INSPIRATION.items():
        group = groups.get(key, {})
        for row in group.get('items', []):
            if not now-30*86400 <= row['time'] <= now or row['image'] in seen or SEASONAL.search(row['title']):
                continue
            edition = (key,row['title'][:55])
            if kind=='motifs' and edition in series:
                continue
            series.add(edition)
            seen.add(row['image'])
            motifs = list(row['tags'] or tags(row['title']))
            if key.startswith('wallhaven_'):
                motifs = [WALL_TOPICS[key.split('_')[1]]]
            if kind in ('home', 'fashion', 'illustration'):
                label = {'home':'家居', 'fashion':'服饰', 'illustration':'插画'}[kind]
                if label not in motifs:
                    motifs.append(label)
            if kind=='motifs' and not motifs:
                continue
            for tag in motifs:
                counts[tag] = counts.get(tag,0)+1
                publishers.setdefault(tag,set()).add(publisher)
            focused = bool(preferred.intersection(motifs)) or any(
                word.casefold() in row['title'].casefold() for word in keywords if word)
            channels[kind].append(dict(row, tags=motifs, kind=kind, publisher=publisher,
                                       updated=group['updated'], focused=focused))
    # Count unique images, not likes or sales. Cross-source recurrence beats a single publisher's series.
    for channel, rows in channels.items():
        for row in rows:
            row['tags'].sort(key=lambda tag:(-len(publishers[tag]),-counts[tag]))
            tag = next(iter(row['tags']),None)
            row['mentions'] = counts.get(tag,0)
            row['publishers'] = len(publishers.get(tag,()))
            row['evidence'] = next((evidence[t] for t in row['tags'] if t in evidence),None)
        rows.sort(key=lambda r:(r['focused'], r['publishers'] if channel=='motifs' else r.get('favorites',0),
                                bool(r['evidence']),r['time'],r['mentions']),reverse=True)
        repeats = {}
        for row in rows:
            key = next(iter(row['tags']),row['title'])
            row['variant'] = repeats.get(key,0)
            repeats[key] = row['variant'] + 1
        rows.sort(key=lambda r:(not r['focused'],r['variant'],r['publisher']!='Patternbank'))
    return channels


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
    return dict(hot=hot, events=holidays, collections=collections, **inspiration(groups,keywords,evidence,now),
                updated=max((x['updated'] for x in hot), default=None), failed=snapshot.get('failed', []),
                fallback=snapshot.get('fallback', {}))


if __name__ == '__main__':
    result = collect()
    print('Public image feeds:', {k:len(v['items']) for k,v in result['groups'].items()})
    print('Unavailable:', result['failed'])
    Path('patterns.json').write_text(json.dumps(result, ensure_ascii=False, separators=(',', ':')), encoding='utf8')
