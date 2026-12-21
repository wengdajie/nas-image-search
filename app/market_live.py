"""Small independent caches for world clocks, indicative quotes and new phones."""
from datetime import datetime,timedelta,timezone
import json
import logging
import math
from pathlib import Path
import re
from threading import Thread
import time

from .phone_case_feed import FEED_ERRORS,fetch,rss

BOC='https://www.boc.cn/sourcedb/whpj/'
DAILY='https://open.er-api.com/v6/latest/CNY'
CURRENCIES={'美元':'USD','欧元':'EUR','英镑':'GBP','墨西哥比索':'MXN','巴西雷亚尔':'BRL',
            '加拿大元':'CAD','日元':'JPY','澳大利亚元':'AUD','韩国元':'KRW','印尼卢比':'IDR','菲律宾比索':'PHP'}
NEWS={'IT之家':'https://www.ithome.com/rss/', 'GSMArena':'https://www.gsmarena.com/rss-news-reviews.php3',
      'Gizmochina':'https://www.gizmochina.com/feed/', 'FoneArena':'https://www.fonearena.com/blog/feed'}
BRANDS={'苹果':'iphone|苹果手机','三星':r'galaxy|samsung|三星','谷歌':'pixel','小米':'xiaomi|redmi|poco|小米|红米',
        '荣耀':'honor|荣耀','华为':'huawei|华为|pura','OPPO':r'oppo|reno\d','一加':'oneplus|一加',
        'vivo':'vivo|iqoo','摩托罗拉':'motorola|moto |摩托罗拉','真我':'realme|真我',
        '传音':'infinix|tecno|itel |传音','中兴':'zte |nubia|redmagic|红魔|努比亚',
        'Nothing':'nothing phone|cmf phone','索尼':'xperia'}
EXCLUDE=re.compile(r'tablet|laptop|smartwatch|earbuds|chromebook|macbook|ipad|monitor|headphone|tv\b|'
                   r'\b(?:watch|buds|tab|pad|book|band|review|poll|speaker|deal|discount|showcase)\b|手机版|平板|耳机|手表|笔记本|电视|音箱',re.I)
ANNOUNCE=re.compile(r'发布|上市|开售|登场|亮相|首发|推出|launch|unveil|announc|goes official|introduc|debuts?|'
                    r'pre.?order|available|unpacked|arrives?|first look|goes on sale',re.I)
PREVIEW=re.compile(r'预告|预热|即将|将于|将发布|定档|teaser|teased|previewed|ahead of|set to|launch(?:es|ing)? (?:on|tomorrow|next)|coming soon|invitation',re.I)
RUMOR=re.compile(r'曝光|爆料|谍照|渲染图|疑似|据传|传闻|rumou?r|leak|reportedly|tipped|render|specs surface|expected to',re.I)


def quotes(raw):
    rates={}
    for row in re.findall(r'<tr\b[^>]*>(.*?)</tr>',raw.decode('utf8'),re.I|re.S):
        cells=[s.strip() for s in re.findall(r'<td\b[^>]*>(.*?)</td>',row,re.I|re.S)]
        if len(cells)<8 or cells[0] not in CURRENCIES:
            continue
        code=CURRENCIES[cells[0]]
        cash=not (cells[1] and cells[3])
        try:
            bid,ask=(float(cells[i]) for i in ((2,4) if cash else (1,3)))
            stamp=datetime.strptime(cells[6][:10]+' '+cells[7],'%Y/%m/%d %H:%M:%S')
            if 0<bid<=ask and math.isfinite(ask):
                rates[code]=dict(value=(bid+ask)/200,source='现钞' if cash else '现汇',
                                 time=int(stamp.replace(tzinfo=timezone(timedelta(hours=8))).timestamp()))
        except ValueError:
            continue
    return rates


def daily(data):
    if data['base_code']!='CNY':
        return {}
    return {code:dict(value=1/v,source='每日',time=int(data['time_last_update_unix']))
            for code,v in data['rates'].items() if code in CURRENCIES.values() and v>0 and math.isfinite(v)}


def update_rates(old):
    now=int(time.time())
    rates=old.get('rates',{}).copy()
    try:
        new=quotes(fetch(BOC,'text/html'))
    except FEED_ERRORS:
        new={}
    last=old.get('daily_check',0)
    if len(new)<len(CURRENCIES) and now-last>=3600:
        try:
            for code,row in daily(json.loads(fetch(DAILY,'application/json'))).items():
                new.setdefault(code,row)
            last=now
        except FEED_ERRORS:
            pass
    for code,row in new.items():
        previous=rates.get(code)
        if previous:
            if row['time']<previous['time'] and row['source']=='每日':
                continue
            if row['source']==previous['source']:
                if row['time']<=previous['time']:
                    continue
                row['change']=round((row['value']/previous['value']-1)*100,4)
        rates[code]=row
    return dict(rates=rates,daily_check=last,checked=now)


def classify(row):
    title=row['title']
    brand=next((k for k,rx in BRANDS.items() if re.search(rx,title,re.I)),'')
    if EXCLUDE.search(title) or not (brand or re.search(r'手机|smartphone|\bphone\b',title,re.I)):
        return None
    if RUMOR.search(title):
        kind='爆料待核实'
    elif PREVIEW.search(title) or ('将' in title and '发布' in title):
        kind='新品预告'
    elif ANNOUNCE.search(title):
        kind='发布报道'
    else:
        return None
    return dict(row,brand=brand or '其他',kind=kind)


def update_phones(old):
    now=int(time.time())
    stories={item['url']:item for item in old.get('items',[]) if 0<=now-item['time']<90*86400 and classify(item)}
    active=[]
    for source,url in NEWS.items():
        try:
            rows=rss(url,source)
        except FEED_ERRORS:
            continue
        if rows:
            active.append(source)
        for row in rows:
            if 0<=now-row['time']<90*86400 and (item:=classify(row)):
                stories[item['url']]=item
    return dict(items=sorted(stories.values(),key=lambda r:-r['time'])[:400],active=active,
                updated=now if active else old.get('updated'),checked=now)


def read(path):
    try:
        return json.loads(path.read_bytes())
    except (OSError,ValueError):
        return {}


def save(path,result):
    tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(result,ensure_ascii=False),encoding='utf8')
    tmp.replace(path)


def bind_market_live(app):
    from flask import jsonify
    root=Path(app.config['DATA_DIR'])
    jobs={'fx':(update_rates,300),'launches':(update_phones,1800)}
    def cache(key):
        return root/('market-'+key+'.json')

    @app.get('/api/market-live')
    def data():
        return jsonify({key:read(cache(key)) for key in jobs})

    def worker():
        while True:
            for key,(update,interval) in jobs.items():
                try:
                    path=cache(key)
                    old=read(path)
                    if time.time()-old.get('checked',0)>=interval:
                        save(path,update(old))
                except Exception as exc:
                    logging.getLogger(__name__).warning('%s sync: %s',key,type(exc).__name__)
            time.sleep(30)

    if app.config['START_SCANNER']:
        Thread(target=worker,daemon=True,name='market-live').start()
