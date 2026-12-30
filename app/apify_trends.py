"""Daily Creative Center observations. Store no gallery data on Apify."""
from contextlib import closing, contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from threading import Lock, Thread
from urllib.request import Request, build_opener, HTTPRedirectHandler
import json
import logging
import os
import re
import sqlite3
import time
import unicodedata

ACTOR = 'cliqtomedia~tiktok-creative-center'
MARKETS = {'US':'美国', 'MX':'墨西哥', 'BR':'巴西', 'DE':'德国', 'CA':'加拿大', 'FR':'法国', 'JP':'日本'}
DEFAULTS = dict(enabled=True, sites=list(MARKETS)[:4], devices='', styles='')
CAP = 36  # thousandths of a dollar reserved per request, even if no response arrives
BUDGET = 4500
INDUSTRIES = ['Tech & Electronics', 'Apparel & Accessories', 'Beauty & Personal Care',
              'Games', 'News & Entertainment', 'Pets', 'Sports & Outdoor', 'Travel']
DEVICES = ['iphone duo','infinix note 60','galaxy z flip','galaxy z fold','google pixel']
STYLES = [
    ('noel|natale|クリスマス|크리스마스|nochebuena|snowflake|雪景','winter','圣诞 雪景 针织'),
    ('newyear|felizano|capodanno|silvester|年越し|新年|새해','celebration','星辰 闪粉 复古'),
    ('baseball|golf|tennis|boxing|volley|calcio|motorsport|rugby|fussball|축구|야구|복싱|野球|サッカー','sporty','条纹 几何 复古'),
    ('foodie|baking|recipe|cooking|receta|ricetta|kuliner|ベーキング|スイーツ|베이킹|먹방','bakery','手绘 糖果 草莓'),
    ('fruit|cherry|cerise|ciliegia|frutas|フルーツ|いちご|딸기','fruity','樱桃 草莓 果冻色'),
    ('concert|kpop|dance|singer|music|rapper|choir|musique|rapfr|konser|ガールズグループ|ライブ|歌ってみた|聴いた歌|アイドル|ダンス|콘서트|댄스|가요대전|메들리|무대','music','星辰 闪粉 霓虹'),
    ('straykids|イコールラブ|イコラブ|推し活|応援グッズ|스트레이키즈|방탄소년단|fanchant|lightstick','fandom','爱心 蝴蝶结 星辰'),
    ('nailart|nails|nailtech|unhas|nagelstudio|nageldesign|manicura|ネイル|네일','nail art','晕染 闪粉 花卉'),
    ('mariage|mariee|wedding|boda(s|$)|novia|casamento|hochzeit|結婚式|웨딩','bridal','蕾丝 花卉 爱心'),
    ('sticker|autocollant|pegatina|adesivo|aufkleber|ステッカー|스티커','sticker','手绘 果冻色 立体'),
    ('cocina|postres|sobremesa|confeitaria|patisserie|dolci|masakan|dessert|お菓子|디저트','bakery','手绘 糖果 草莓'),
    ('tecnologia|dicastech|smartphone|^android$|digitalart|technologie|ガジェット|테크','digital','几何 霓虹 极简'),
    ('^dog$|^dogs$|perritos|cagnolini|ワンコ|犬のいる暮らし|강아지','puppy','小狗 手绘'),
    ('decorideas|^deko$|einrichtung|interiores|dekorasi|暮らし|집꾸미기','interior','极简 植物 几何'),
    ('illustration|artwork|drawing|sketch|dibujo|dessin|イラスト|アニメ|그림','illustration','手绘 复古 几何'),
    ('gamer|gaming|videogame|gameplay|pixelart|ゲーム|게임','pixel','几何 复古 星空'),
    ('猫咪|ねこ|にゃんこ|고양이|gattini|chaton','cat','猫咪 手绘'),
    ('aura|gradient|aurora','aura','晕染 极光 梦幻'),
    ('coquette|bowcore|bows|ribbon|balletcore','coquette','蝴蝶结 蕾丝 爱心'),
    ('y2k|chrome|cyberpunk|cameradigital','y2k','复古 闪粉 星辰'),
    ('creamglue|decoden','decoden','立体 糖果 果冻色'),
    ('strawberry|fresa|morango|erdbeere','strawberry','草莓 樱桃 花卉'),
    ('mermaid|seashell|beach|ferias|praia|playa','mermaidcore','海岸 海浪 极光'),
    ('floral|flower|flores|blumen|sakura|daisy','floral','花卉 植物 樱花'),
    ('christmas|navidad|natal|weihnacht|winter|snow|invierno|naviden|weihnachts','winter','圣诞 雪景 针织'),
    ('valentine|heartcore|corazon','hearts','爱心 酒红 蝴蝶结'),
    ('plaid|gingham|pajamaday|pajamas|pijama','plaid','格纹 棋盘格 针织'),
    ('leopard|cheetah|animalprint','leopard','豹纹 虎纹 斑马纹'),
    ('polkadot|dots|lunares','polka dot','波点 极简 几何'),
    ('katzen|catcartoon|kitten|catsoftiktok|catlover|gatos|catcore','cat','猫咪 手绘'),
    ('puppy|americanbully|dogsoftiktok|doglover|perros|cachorro','puppy','小狗 手绘'),
    ('pastel|kawaii|cute|pink|barbiecore','pastel','梦幻 糖果 果冻色'),
    ('spiritweek|sportcore|football|soccer|futbol|futebol|basketball|sneaker|jersey','sporty','条纹 几何 复古'),
    ('goth|darkacademia|vampire','gothic','酒红 蕾丝 星辰'),
    ('magsafe|magneticcase|phonecase|iphonecase|^iphone$|handyhulle|capinha|fundapara','minimal','极简 几何'),
    ('anime|manga|cosplay','anime','手绘 星空 梦幻'),
    ('streetwear|outfit|ootd|moda|lookdodia|tenuedujour|コーデ|패션','fashion','条纹 格纹 复古'),
    ('homedecor|interiordesign|decoracao|inredning|インテリア','interior','极简 植物 几何'),
    ('wallpaper|fondodepantalla|papeldeparede|壁紙','wallpaper','梦幻 星空 极光'),
    ('landscape|naturephotography|naturaleza|paisagem|sonnenuntergang','landscape','自然风光 山景 夕阳'),
    ('meme|core$|aesthetic|vibe','doodle','手绘 抽象 复古'),
]
IP = {'izukumidoriya':'My Hero Academia','katsukibakugou':'My Hero Academia',
      'myheroacademia':'My Hero Academia','naruto':'Naruto','pompompurin':'Sanrio',
      'sanrio':'Sanrio','hellokitty':'Sanrio','shopkins':'Shopkins','silverpalace':'Silver Palace','avengers':'Avengers','genshin':'Genshin Impact'}


def norm(value):
    # Fold Latin accents without splitting Hangul or losing kana voicing marks.
    text = unicodedata.normalize('NFKC', value.casefold())
    return ''.join(c for letter in text
                   for c in (unicodedata.normalize('NFD', letter) if not letter.isascii() and 'LATIN' in unicodedata.name(letter, '') else letter)
                   if c.isalnum())


def model(tag, devices):
    match = re.search(r'iphone(\d{2})(promax|pro|plus|mini|air|e)?',tag)
    if match:
        return ('iphone '+match[1]+' '+(match[2] or '').replace('promax','pro max')).strip()
    match = re.search(r'(?:samsung|galaxy)?s(2\d)(ultra|plus|fe)?',tag)
    if match:
        return ('samsung s'+match[1]+' '+(match[2] or '')).strip()
    return next((m for m in sorted(devices+DEVICES,key=len,reverse=True) if norm(m) in tag),'')


def curve(rows):
    points = {}
    for point in rows:
        try:
            day = date.fromisoformat(point['date'])
            value = float(point['value'])
            if 0 <= value <= 100:
                points[day] = round(value,2)
        except (TypeError, KeyError, ValueError):
            continue
    days = sorted(points)[-7:]
    series = [points[d] for d in days]
    if len(days) != 7 or (days[-1]-days[0]).days != 6:
        return series,None
    # Compare two-day means to limit the effect of a single spike.
    return series,round((sum(series[-2:])-sum(series[2:4]))/2,2)


def design_style(tag, custom):
    style,motifs = next(((k,v) for k,v in custom if norm(k) and norm(k) in tag), ('',''))
    if not style:
        style,motifs = next(((s,m) for regex,s,m in STYLES if re.search(regex,tag)),('',''))
    return style, motifs


def analyze(rows, site, cfg, patterns, *, public=False):
    devices = cfg['devices'].splitlines()
    custom = [s.split('=',1) for s in cfg['styles'].splitlines() if '=' in s]
    cards = []
    seen = set()
    for r in rows:
        if not isinstance(r,dict):
            continue
        if not public and (r.get('country')!=site or str(r.get('period'))!='7' or r.get('status')!='ok'):
            continue
        word = str(r.get('hashtag') or '').lstrip('#')[:80]
        tag = norm(word)
        if not tag or tag in seen:
            continue
        seen.add(tag)
        series,delta = ([],None) if public else curve(r.get('popularityCurve') or [])
        device = model(tag,devices)
        ip = next((name for token,name in IP.items() if token in tag),'')
        style,motifs = design_style(tag, custom)
        if ip and not style:
            style,motifs = {'Avengers':('comic','几何 星空 立体'),'Silver Palace':('vintage','复古 建筑线条 蕾丝'),
                            'Sanrio':('pastel','糖果 梦幻 立体'),'Shopkins':('pastel','糖果 梦幻 立体')}.get(ip,('graphic','手绘 星空 几何'))
        kind = 'IP' if ip else '机型' if device else '风格' if style else ''
        group = ('rising' if delta is not None and delta>0 else 'watch') if kind else 'raw'
        if public and kind:
            group='daily'
        cards.append(dict(tag=word, device=device, ip=ip, style=style, motifs=motifs.split(),
                          curve=series, delta=delta, kind=kind, group=group,
                          source=r.get('source') if public else 'apify',
                          **{k:r.get(k) for k in ('rank','views','posts','industries')}))
    cards.sort(key=lambda c: (c['delta'] is not None,c['delta'] or 0),reverse=True)
    rising = [c for c in cards if c['group']=='rising']
    suggested_model = next((c['device'] for c in rising if c['device']), devices[0] if devices else 'iphone 17 pro max')
    partner = next((c for c in rising if c['style'] and not c['ip']),None)
    pool = [p for key in ('motifs','wallpapers','scenes','hot') for p in patterns.get(key,[]) if p.get('image')]
    for card in cards:
        if not card['kind']:
            continue
        style = card['style'] or (partner['style'] if partner else 'minimal')
        motifs = card['motifs'] or (partner['motifs'] if partner else ['极简','几何'])
        card['motifs'] = motifs
        # References are recommendations, never part of the TikTok measurements.
        ranked = sorted(pool,key=lambda p:sum(len(motifs)-i for i,t in enumerate(motifs)
                        if t in p['tags']),reverse=True)
        card['pics'] = []
        for p in ranked:
            if set(motifs).intersection(p['tags']) and p['image'] not in card['pics']:
                card['pics'].append(p['image'])
                if len(card['pics'])==2:
                    break
        if card['group'] not in ('rising','daily'):
            continue
        name = card['device'] or suggested_model
        noun = {'MX':'funda para','BR':'capinha para','DE':'Handyhülle für','FR':'coque pour','JP':'スマホケース','IT':'custodia per','ES':'funda para','KR':'폰케이스','ID':'casing HP'}.get(site)
        card['model_source'] = '标签机型' if card['device'] else '同站上升机型' if any(c['device'] for c in rising) else '预设机型'
        card['phrase'] = f'{noun} {name} {style}' if noun else f'{name} {style} phone case'
        card['caption'] = ' '.join(dict.fromkeys(['#'+card['tag'],'#'+norm(style)+'case','#phonecase',
                           '#decodenphonecase' if card['ip'] or style=='decoden' else '#customphonecase']))
    return cards


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None


def call(token,path,body=None):
    request = Request('https://api.apify.com/v2/'+path,headers={
        'Authorization':'Bearer '+token, 'Content-Type':'application/json'},
        data=json.dumps(body).encode() if body else None)
    with build_opener(NoRedirect).open(request,timeout=40) as response:
        return json.loads(response.read(1024*1024))


def day():
    return datetime.now(timezone.utc).date().isoformat()


class Trends:
    def __init__(self, root):
        self.write_gate = Lock()
        self.path = Path(root)/'apify.sqlite3'
        self.secret = Path(root)/'apify.token'
        with closing(self.db()) as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS config (id INTEGER PRIMARY KEY, body TEXT);
            CREATE TABLE IF NOT EXISTS runs (
              day TEXT, site TEXT, cycle TEXT, state TEXT, run TEXT, rows TEXT,
              updated INTEGER, PRIMARY KEY(day,site));
            ''')

    def db(self):
        return sqlite3.connect(self.path,timeout=5)

    @contextmanager
    def write(self, *, background=False):
        # Never hold this gate during network calls or JSON analysis. The daily
        # importer can yield to a payment reservation and retry on its next tick.
        if not self.write_gate.acquire(blocking=not background):
            yield None
            return
        try:
            with closing(self.db()) as db, db:
                yield db
        finally:
            self.write_gate.release()

    def token(self):
        if self.secret.exists():
            return self.secret.read_text(encoding='utf8').strip()
        return os.getenv('APIFY_TOKEN','').strip()

    def settings(self):
        with closing(self.db()) as db:
            row = db.execute('select body from config where id=1').fetchone()
        return json.loads(row[0]) if row else dict(DEFAULTS)

    def save(self,data):
        sites = data.get('sites')
        if not isinstance(sites,list) or not 1<=len(sites)<=4 or any(s not in MARKETS for s in sites) or len(set(sites))!=len(sites):
            raise ValueError('请选择 1 至 4 个不同站点')
        cfg = dict(enabled=data.get('enabled') is True,sites=sites)
        for key in ('devices','styles'):
            lines = [s.strip() for s in data.get(key,'').splitlines() if s.strip()]
            if len(lines)>50 or any(len(s)>80 or not norm(s.split('=')[0]) for s in lines):
                raise ValueError('每类最多 50 行，每行 1 至 80 字')
            if key=='styles' and any(s.count('=')!=1 or not s.split('=')[1].strip() for s in lines):
                raise ValueError('风格示例：ribbon=蝴蝶结 蕾丝')
            cfg[key]='\n'.join(lines)
        token = data.get('token','').strip()
        if token:
            if not re.fullmatch(r'apify_api_[\w-]{20,160}',token):
                raise ValueError('请检查令牌格式')
            tmp = self.secret.with_suffix('.'+os.urandom(8).hex()+'.tmp')
            with open(tmp,'w',opener=lambda p,f: os.open(p,f,0o600)) as f:
                f.write(token)
            tmp.replace(self.secret)
        with self.write() as db:
            db.execute('insert or replace into config values(1,?)',(json.dumps(cfg),))

    def reserve(self,today,site,limits):
        cycle = limits['monthlyUsageCycle']
        cap = Decimal(str(limits['limits']['maxMonthlyUsageUsd']))
        if cap > 5:  # Fail closed if the account moves away from the free cap.
            return False
        spent = Decimal(str(limits['current']['monthlyUsageUsd']))
        if cap<=0 or spent<0 or spent*1000+CAP > cap*1000-100:
            return False
        if not cycle['startAt'][:10]<=today<=cycle['endAt'][:10]:
            return False
        with self.write() as db:
            db.execute('begin immediate')
            # Reserve before POST. A network timeout never triggers a second paid request.
            count,total = db.execute('select count(*),coalesce(sum(day=?),0) from runs where cycle=?',
                                     (today,cycle['startAt'])).fetchone()
            if (count+1)*CAP>BUDGET or total>=4:
                return False
            return bool(db.execute('insert or ignore into runs values(?,?,?, ?,null,null,?)',
                         (today,site,cycle['startAt'],'starting',int(time.time()))).rowcount)

    def update(self,today,site,state,run=None,rows=None):
        with self.write() as db:
            db.execute('update runs set state=?,run=coalesce(?,run),rows=?,updated=? where day=? and site=?',
                       (state,run,json.dumps(rows) if rows is not None else None,int(time.time()),today,site))

    def collect(self,token,today,site,run=None):
        if not run:
            limits = self.account(token)
            if not self.reserve(today,site,limits):
                # This account-wide guard cannot change between sites in a
                # single poll. Continue checking already launched jobs.
                if Decimal(str(limits['limits']['maxMonthlyUsageUsd'])) > 5:
                    return 'over_cap'
                return
            payload = dict(countries=[site],periods=['7'],industries=INDUSTRIES,maxItems=20,
                           includePopularityCurve=True,includeTopCreators=False,outputFormat='nested')
            result = call(token,f'acts/{ACTOR}/runs?maxTotalChargeUsd={CAP/1000:.3f}&timeout=150',payload)['data']
            run = result['id']
            self.update(today,site,'running',run)
        status = call(token,'actor-runs/'+run+'?waitForFinish=25')['data']
        if status['status'] in ('READY','RUNNING','TIMING-OUT','ABORTING'):
            return
        if status['status']!='SUCCEEDED':
            self.update(today,site,'failed')
            return
        data = call(token,'datasets/'+status['defaultDatasetId']+'/items?clean=true&limit=20')
        rows = [{k:r.get(k) for k in ('country','period','status','rank','hashtag','views','posts','industries','popularityCurve')}
                for r in data if isinstance(r,dict) and r.get('country')==site and r.get('status')=='ok' and str(r.get('period'))=='7']
        self.update(today,site,'ok' if rows else 'empty',run,rows or None)

    def budget(self):
        with closing(self.db()) as db:
            row = db.execute('select body from config where id=2').fetchone()
            if not row:
                return None
            info = json.loads(row[0])
            n = db.execute('select count(*) from runs where cycle=?',(info['cycle'],)).fetchone()[0]
        return dict(info,reserved=n*CAP/1000)

    def account(self,token):
        info=call(token,'users/me/limits')['data']
        value=dict(cycle=info['monthlyUsageCycle']['startAt'],end=info['monthlyUsageCycle']['endAt'],
                   used=round(float(info['current']['monthlyUsageUsd']),4),
                   limit=float(info['limits']['maxMonthlyUsageUsd']),updated=int(time.time()))
        with self.write() as db:
            db.execute('insert or replace into config values(2,?)',(json.dumps(value),))
        return info

    def refresh(self):
        cfg,token,today = self.settings(),self.token(),day()
        if not cfg['enabled'] or not token:
            return
        ran=False
        over_cap=False
        for site in cfg['sites']:
            with closing(self.db()) as db:
                row = db.execute('select state,run from runs where day=? and site=?',(today,site)).fetchone()
            if (row and row[0]!='running') or (not row and over_cap):
                continue
            try:
                if self.collect(token,today,site,row[1] if row else None) == 'over_cap':
                    over_cap=True
                    continue
                ran=True
            except Exception as exc:
                # Provider exceptions can contain request data. Never log response bodies.
                logging.getLogger(__name__).warning('Apify %s: %s',site,type(exc).__name__)
                if not row:
                    with self.write() as db:
                        db.execute("update runs set state='unknown' where day=? and site=? and state='starting'",(today,site))

        if over_cap:
            return
        budget=self.budget()
        if ran or not budget or time.time()-budget['updated']>21600:
            self.account(token)

    def board(self,patterns):
        try:
            cfg = self.settings()
            with closing(self.db()) as db:
                return [self.snapshot(site,patterns,cfg,db) for site in cfg['sites']]
        except (sqlite3.Error,ValueError,TypeError,KeyError) as exc:
            logging.getLogger(__name__).warning('Apify cache: %s',type(exc).__name__)
            return []

    def snapshot(self,site,patterns,cfg=None,db=None):
        if db is None:
            with closing(self.db()) as conn:
                return self.snapshot(site,patterns,self.settings(),conn)
        sites = cfg['sites']
        if site not in sites:
            site=sites[0]
        row = db.execute("select day,updated,rows from runs where site=? and state='ok' order by day desc limit 1",(site,)).fetchone()
        state = db.execute('select state from runs where site=? and day=?',(site,day())).fetchone()
        return dict(site=site,sites={s:MARKETS[s] for s in sites},date=row[0] if row else None,
                    state='off' if not cfg['enabled'] else 'unset' if not (self.secret.is_file() or os.getenv('APIFY_TOKEN')) else state[0] if state else 'pending',
                    cards=analyze(json.loads(row[2]),site,cfg,patterns) if row else [])


def bind_apify(app):
    from flask import jsonify, request
    service = Trends(app.config['DATA_DIR'])
    from .daily_topics import bind_daily
    bind_daily(app,service)
    app.extensions['apify']=service

    @app.route('/api/admin/apify',methods=['GET','POST'])
    def configure():
        if request.method=='POST':
            try:
                service.save(request.get_json())
            except (ValueError,AttributeError,TypeError) as exc:
                return jsonify(error=str(exc) if isinstance(exc,ValueError) else '请检查设置'),400
        with closing(service.db()) as db:
            recent = db.execute('select day, site, state from runs order by updated desc limit 4').fetchall()
        return jsonify(**service.settings(),configured=bool(service.token()),markets=MARKETS,recent=recent,budget=service.budget())

    def worker():
        while True:
            try:
                service.refresh()
            except Exception as exc:
                app.logger.warning('Apify worker: %s',type(exc).__name__)
            time.sleep(300)

    if app.config['START_SCANNER']:
        Thread(target=worker,daemon=True,name='apify-trends').start()
