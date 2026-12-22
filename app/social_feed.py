"""Public-only snapshot producer. Runs in CI with the Python standard library."""
from datetime import datetime, timezone, timedelta
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from html import unescape
import json
import re
import time
from urllib.parse import urlencode, quote

if __package__:
    from .phone_case_feed import FEED_ERRORS, LOCALES, fetch, rss
else:
    from phone_case_feed import FEED_ERRORS, LOCALES, fetch, rss

REGIONS = dict(US='united-states', GB='united-kingdom', MX='mexico', BR='brazil',
               DE='germany', CA='canada', FR='france', JP='japan', AU='australia',
               IT='italy', ES='spain', KR='south-korea', PH='philippines', ID='indonesia')
LANG = dict(AU=('en-AU','en'), IT=('it','it'), ES=('es','es'), KR=('ko','ko'),
            PH=('en-PH','en'), ID=('id','id'))
SITES = ('x','facebook','instagram','tiktok')
WEEK = 7*86400
TAG = re.compile(r'[#＃]([^\W_]\w{1,63})')
IGNORE = set("""instagram facebook reels reel tiktok twitter video videos official viral fyp foryou
trending follow posts post today view comments like likes share more link profile watch live breaking
this that your have they from with will what about happy than just their when first been after before
there more over social into these here last todos nuestra para este esta como sobre hoy años desde
mais você pela pelo muito nossa para por avec pour cette nous vous dans votre vous heute dieser
über eine sind nicht sich mehr auch wird delle della alla las los dos das stories news
photo photos account media source page channel details story storytime world thank thanks year
merry best take content click full platform update because please want know love people only
real now back read listen look come next just also every time find where never would still
make partir nuevo nueva esta esto nuevas nossa nuevo hoje depois todos mais foto jetzt
cómo sigue servicio quando cuando hoje grupo não são suivez merci unsere menschen feliz dicembre そして 함께 안내 판매 december officialreels reelsinstagram parati fürdich futbolviral
publicación compartida publicación cuenta publicações フォロワー いいね""".split())


def post_topics(rows, platform, now):
    """Count mentions in unique public headlines, never infer platform views."""
    hits = defaultdict(set)
    display, links, stamps, seen = {}, {}, {}, set()
    for row in rows:
        if not 0 <= now-row['time'] < WEEK or platform not in row['source'].lower():
            continue
        title = re.sub(r'\s+-\s+[\w. ]+$', '', row['title']).strip()
        if platform == 'facebook' and '. . ' in title:
            title = title.split('. . ',1)[1]
        ident = re.sub(r'\W+', '', title.casefold())
        if not ident or ident in seen:
            continue
        seen.add(ident)
        tags = TAG.findall(title)
        words = re.findall(r"(?<![\w@#])(?:[A-ZÀ-Þ][\w'-]{2,}|[一-鿿ぁ-ヿ가-힣]{2,10})(?!\w)", title)
        names = re.findall(r'\b[A-ZÀ-Þ][\w-]{1,20} [A-ZÀ-Þ][\w-]{1,20}\b', title)
        for term in tags + names + [w for w in words if len(w)>=5 or not w.isascii()]:
            key = term.casefold()
            if key in IGNORE or key.isnumeric() or len(key)>48:
                continue
            hits[key].add(ident)
            if term in tags or key not in display:
                display[key] = ('#' if term in tags else '') + term
            if row['time'] > stamps.get(key, 0):
                stamps[key], links[key] = row['time'], row['url']
    items = []
    for key in sorted(hits, key=lambda k: (len(hits[k]), display[k].startswith('#'), ' ' in k, stamps[k]), reverse=True):
        if len(hits[key]) < 2 and not display[key].startswith('#'):
            continue
        if not display[key].startswith('#') and any(hits[key] == hits[other] and key in other.split() and key != other for other in hits):
            continue
        items.append(dict(title=display[key], count=len(hits[key]), url=links[key], time=stamps[key]))
    return dict(items=items[:20], sample=len(seen), source='Google News', updated=now)


def x_chart(raw, now):
    body = raw.decode().split('<tbody>',1)[-1].split('</tbody>',1)[0]
    items = []
    for cell in re.findall(r'<td class="main">(.*?)</td>',body,re.S):
        match = re.search(r'<a [^>]*href="[^"]*/trend/[^"]*"[^>]*>([^<]+)</a>',cell)
        if not match:
            continue
        title = unescape(match[1]).strip()[:90]
        volume = re.search(r'>([\d.,]+[KM]?) tweets?<',cell,re.I)
        items.append(dict(title=title, volume=volume[1] if volume else '',
                          url='https://x.com/search?q='+quote(title,safe='')))
    return dict(items=items[:20],source='GetDayTrends',updated=now)


def collect(job):
    code, platform = job
    now = int(time.time())
    if platform == 'x':
        try:
            page = fetch('https://getdaytrends.com/'+REGIONS[code]+'/', 'text/html')
            chart = x_chart(page, now)
            if chart['items']:
                return job,chart
        except FEED_ERRORS:
            pass
    hl,edition = (LOCALES.get(code) or LANG[code])[:2]
    rows = []
    for path in (('/reel','') if platform in ('instagram','facebook') else ('',)):
        params = urlencode(dict(q=f'site:{platform}.com{path} when:7d',hl=hl,gl=code,ceid=f'{code}:{edition}'))
        try:
            rows.extend(rss('https://news.google.com/rss/search?'+params, platform))
        except FEED_ERRORS:
            continue
    if platform == 'x':
        rows = [r for r in rows if r['source'].casefold() in ('x','x.com')]
    result = post_topics(rows,platform,now)
    if platform == 'tiktok':
        # Retain the actual post day. Never copy a weekly total into a daily cell.
        days = defaultdict(list)
        for row in rows:
            day = datetime.fromtimestamp(row['time'],timezone(timedelta(hours=8))).date()
            days[day.isoformat()].append(row)
        result['days'] = {day:[dict(title=r['title'],count=r['count'],time=r['time'])
                             for r in post_topics(posts,platform,now)['items']]
                          for day,posts in days.items()}
    return job,result


def generate():
    jobs = [(code, platform) for code in REGIONS for platform in SITES]
    snapshot = {code:{} for code in REGIONS}
    with ThreadPoolExecutor(4) as pool:
        for (code,platform), section in pool.map(collect, jobs):
            if section.get('items'):
                snapshot[code][platform] = section
    return snapshot


if __name__ == '__main__':
    print(json.dumps(generate(),ensure_ascii=False,separators=(',',':')))
