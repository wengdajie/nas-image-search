"""Fetch public phone-case news without requiring the gallery runtime."""
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from time import time
from urllib.parse import urlencode, urlsplit, unquote
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        return None


LOCALES = {'GB': ('en-GB', 'en', 'phone case'), 'US': ('en-US', 'en', 'phone case'),
           'MX': ('es-419', 'es-419', 'funda celular'), 'BR': ('pt-BR', 'pt-419', 'capa celular'),
           'DE': ('de', 'de', 'Handyhülle'), 'FR': ('fr', 'fr', 'coque téléphone'),
           'CA': ('en-CA', 'en', 'phone case'), 'JP': ('ja', 'ja', 'スマホケース')}
CASE_SIGNAL = re.compile(r'phone cases?|pixel cases?|iphone cases?|galaxy cases?|magsafe[- ]case|手机壳|手机保护壳|'
                         r'funda[s]?.{0,20}(celular|iphone|móvil)|capa[s]?.{0,20}(celular|iphone)|'
                         r'(?:handy|smartphone|iphone|galaxy)[- ]?(?:schutz)?hüll|hüllen? fürs? iphone|'
                         r'coque[s]?.{0,20}(iphone|téléphone)|スマホケース', re.I)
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
    if market == 'DE':
        phrase += ' OR Smartphone-Hülle OR iPhone-Hülle'
    params = urlencode(dict(q=phrase + ' when:7d', hl=locale, gl=market, ceid=f'{market}:{edition}'))
    return [row for row in rss('https://news.google.com/rss/search?' + params, 'Google 新闻')
            if CASE_SIGNAL.search(row['title'])][:15]


SHOP_SIGNAL = re.compile(r'tik\s*tok[\s-]*shop|ティックトックショップ', re.I)
COUPON = re.compile(r'promo code|coupon code|código promocional|cupom de desconto|gutscheincode|code promo', re.I)


def shop_news(market):
    locale, edition, _ = LOCALES[market]
    params = urlencode(dict(q='"TikTok Shop" when:7d', hl=locale, gl=market, ceid=f'{market}:{edition}'))
    rows = rss('https://news.google.com/rss/search?' + params, 'Google News')
    now = time()
    return sorted((r for r in rows if SHOP_SIGNAL.search(r['title']) and not COUPON.search(r['title'])
                   and now-7*86400 <= r['time'] <= now),
                  key=lambda r: -r['time'])[:12]


NEWSROOM = {'GB':'en-GB','US':'en','MX':'es-419','BR':'pt-BR','DE':'de-DE','FR':'fr','CA':'en-CA','JP':'ja-JP'}
TRADE = {'GB':'ecommerce shipping OR customs OR import VAT','US':'ecommerce tariffs OR de minimis OR shipping',
         'MX':'comercio electrónico aduanas OR aranceles','BR':'comércio eletrônico imposto OR importação',
         'DE':'Onlinehandel Zoll OR Einfuhrsteuer','FR':'e-commerce douane OR colis',
         'CA':'ecommerce tariffs OR customs','JP':'越境EC 関税 OR 物流'}


def newsroom(market):
    lang = NEWSROOM[market]
    base = 'https://newsroom.tiktok.com/'
    html = fetch(base+'?lang='+lang,'text/html',1500000).decode()
    match = re.search(r'data-ttark="__remixContext">(.+?)</script>',html,re.S)
    if not match:
        return []
    article = json.loads(unquote(match[1]))['state']['loaderData']['routes/_app._index']['mainArticle']
    stamp = timestamp(article.get('firstPublishedDate'))
    slug = article.get('id','')
    if not stamp or not re.fullmatch('[a-zA-Z0-9_-]{1,350}',slug) or not plain(article.get('title')):
        return []
    return [dict(title=plain(article['title']), time=stamp, url=base+slug+'?lang='+lang,source='TikTok Newsroom')]


def trade_news(market):
    locale,edition,_=LOCALES[market]
    params=urlencode(dict(q=TRADE[market]+' when:7d',hl=locale,gl=market,ceid=f'{market}:{edition}'))
    return [r for r in rss('https://news.google.com/rss/search?'+params,'Google News')
            if not COUPON.search(r['title']) and 0<=time()-r['time']<7*86400][:6]


def main():
    markets, shop, official, trade = {}, {}, {}, {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [(target, market, pool.submit(fn, market))
                for target, fn in [(markets, case_news), (shop, shop_news), (official, newsroom), (trade,trade_news)] for market in LOCALES]
        for target, market, job in jobs:
            try:
                rows = job.result()
                if rows:
                    target[market] = rows
            except FEED_ERRORS:
                continue
    print(json.dumps(dict(updated=int(time()), markets=markets, shop=shop, official=official, trade=trade), ensure_ascii=False))


if __name__ == '__main__':
    main()
