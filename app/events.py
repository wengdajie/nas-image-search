"""Market calendars and the gallery's daily overview."""
import json
import logging
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from http.client import HTTPException
from pathlib import Path
from threading import Thread
from time import sleep, time
from urllib.request import Request, build_opener
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import jsonify, request

from .pinterest_public import NoRedirect

SHANGHAI = timezone(timedelta(hours=8))
MARKETS = {
    'GB': ('英国', 'Europe/London'), 'US': ('美国', 'America/New_York'),
    'MX': ('墨西哥', 'America/Mexico_City'), 'BR': ('巴西', 'America/Sao_Paulo'),
    'DE': ('德国', 'Europe/Berlin'), 'FR': ('法国', 'Europe/Paris'),
    'CA': ('加拿大', 'America/Toronto'), 'JP': ('日本', 'Asia/Tokyo'),
}
COUNTRY_DATES = {
    'GB': [(12, 26, '节礼日', 'Boxing Day', '礼盒、冬季促销', '🎁'),
           (11, 5, '篝火之夜', 'Bonfire Night', '烟花、暖橙、夜空', '🎇'),
           (4, 23, '圣乔治日', 'St George’s Day', '红白配色、英格兰主题', '🌹')],
    'US': [(7, 4, '美国独立日', 'Independence Day', '红白蓝、星条、烟花', '🎆'),
           (6, 19, '六月节纪念日', 'Juneteenth', '节日纪念、地方文化', '📅'),
           (3, 17, '圣帕特里克节', 'St Patrick’s Day', '三叶草、绿色图案', '☘️')],
    'MX': [(9, 16, '墨西哥独立日', 'Día de la Independencia', '国旗配色、彩旗', '🎉'),
           (11, 1, '亡灵节前夜', 'Día de Todos los Santos', '万寿菊、剪纸', '🏵️'),
           (11, 2, '亡灵节', 'Día de Muertos', '万寿菊、剪纸、骷髅图案', '💀'),
           (1, 6, '三王节', 'Día de Reyes', '星星、王冠、礼物', '👑'),
           (4, 30, '墨西哥儿童节', 'Día del Niño', '童趣涂鸦、糖果色', '🧸'),
           (5, 10, '墨西哥母亲节', 'Día de las Madres', '花束、暖色礼盒', '💐'),
           (12, 16, '圣诞巡游季开始', 'Las Posadas', '星形彩饰、烛光', '🕯️')],
    'BR': [(9, 7, '巴西独立日', 'Independência do Brasil', '绿黄蓝、庆祝', '🇧🇷'),
           (6, 24, '六月节', 'Festas Juninas', '彩旗、格纹、民俗图案', '🎊'),
           (6, 12, '巴西情人节', 'Dia dos Namorados', '爱心、对壳、定制名字', '💝'),
           (10, 12, '巴西儿童节', 'Dia das Crianças', '童趣撞色、卡通图案', '🧸')],
    'DE': [(10, 3, '德国统一日', 'Tag der Deutschen Einheit', '黑红金、德国城市', '🇩🇪'),
           (12, 6, '圣尼古拉斯节', 'Nikolaustag', '红靴、松枝、冬季礼物', '🎁'),
           (11, 11, '圣马丁节', 'Martinstag', '灯笼、秋日暖色', '🏮')],
    'FR': [(7, 14, '法国国庆日', 'Fête nationale', '蓝白红、烟花、法式复古', '🎆'),
           (1, 6, '主显节', 'Épiphanie', '金色、王冠、法式礼物', '👑'),
           (6, 21, '音乐节', 'Fête de la Musique', '音符、霓虹、夏日撞色', '🎵')],
    'CA': [(7, 1, '加拿大国庆日', 'Canada Day', '枫叶、红白配色', '🍁'),
           (12, 26, '节礼日', 'Boxing Day', '冬季促销、礼盒', '🎁')],
    'JP': [(3, 3, '女儿节', 'ひな祭り', '桃花、和风、人偶', '🎎'),
           (5, 5, '日本儿童节', 'こどもの日', '鲤鱼旗、青绿配色', '🎏'),
           (3, 14, '白色情人节', 'ホワイトデー', '白色、淡彩、对壳', '🤍'),
           (7, 7, '七夕', '七夕', '星空、竹叶、心愿纸条', '🎋'),
           (8, 15, '盂兰盆节', 'お盆', '灯笼、夏夜与传统纹样', '🏮'),
           (11, 15, '七五三', '七五三', '和风、祝福、传统图案', '🎎')],
}


def local_day(market):
    try:
        return datetime.now(ZoneInfo(MARKETS[market][1])).date()
    except ZoneInfoNotFoundError:
        return datetime.now(timezone.utc).date()


def first_weekday(year, month, weekday):
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7)


def planning_events(market, year):
    entries = [(1, 1, '元旦', 'New Year', '焰火、金色、翻页日历', '🎉'),
               (10, 31, '万圣节', 'Halloween', '南瓜、夜色、橙紫配色', '🎃'),
               (12, 25, '圣诞节', 'Christmas', '松枝、雪花、红绿图案', '🎄'),
               (12, 31, '跨年夜', 'New Year’s Eve', '金银色、烟花、派对', '🎆')]
    if market != 'BR':
        entries.append((2, 14, '情人节', 'Valentine’s Day', '心形、玫瑰、丝带', '💝'))
    entries += COUNTRY_DATES[market]
    rows = [dict(date=date(year, month, day).isoformat(), name=name, local=local, themes=themes,
                 kind='节日活动', emoji=emoji) for month, day, name, local, themes, emoji in entries]
    def add(day, name, local, theme, emoji, kind='节日活动'):
        rows.append(dict(date=day.isoformat(), name=name, local=local, themes=theme, kind=kind, emoji=emoji))
    thanksgiving = first_weekday(year, 11, 3) + timedelta(weeks=3)
    if market == 'US':
        add(thanksgiving, '感恩节', 'Thanksgiving', '秋叶、南瓜、暖棕色', '🦃')
    if market == 'CA':
        add(first_weekday(year, 10, 0) + timedelta(weeks=1), '加拿大感恩节', 'Thanksgiving', '枫叶、秋色', '🍁')
    if market in ('US', 'CA', 'BR', 'DE', 'JP'):
        add(first_weekday(year, 5, 6) + timedelta(weeks=1), '母亲节', "Mother’s Day", '花卉、礼盒、定制文字', '💐')
    if market in ('US', 'CA', 'GB', 'MX', 'JP', 'FR'):
        add(first_weekday(year, 6, 6) + timedelta(weeks=2), '父亲节', "Father’s Day", '沉稳配色、户外、防摔', '🎁')
    if market == 'BR':
        add(first_weekday(year, 8, 6) + timedelta(weeks=1), '巴西父亲节', 'Dia dos Pais', '定制文字、户外', '🎁')
    if market != 'JP':
        add(thanksgiving + timedelta(days=1), '黑色星期五', 'Black Friday', '黑金配色、大促视觉', '🛒', '营销节点')
        add(thanksgiving + timedelta(days=4), '网络星期一', 'Cyber Monday', '科技纹样、促销套装', '💻', '营销节点')
    if market in ('US', 'GB', 'CA', 'DE', 'FR'):
        add(date(year, 8, 15), '返校季策划', 'Back-to-school planning', '学院风、格纹、个性化姓名', '🎒', '备货参考')
    dated_campaigns = {
        ('MX', 2026): ((5, 25, 'HOT SALE · 5 月 25 日–6 月 2 日', 'HOT SALE México', '手机配件组合、大促物料', '🛒', '营销节点'),
                       (11, 13, 'El Buen Fin · 11 月 13–17 日', 'El Buen Fin', '套装优惠、促销视觉', '🛍️', '营销节点')),
        ('DE', 2027): ((9, 18, '慕尼黑啤酒节 · 9 月 18 日–10 月 3 日', 'Oktoberfest', '巴伐利亚蓝白菱格、限定图案', '🍺', '节日活动'),),
    }
    for month,day,name,local,theme,emoji,kind in dated_campaigns.get((market, year), ()):
        add(date(year, month, day), name, local, theme, emoji, kind)
    return rows


def official_events(payload, market):
    categories = {'Public': '公共假日', 'Bank': '银行假日', 'Observance': '纪念日',
                  'Optional': '地方纪念日', 'School': '学校假日', 'Authorities': '机构假日'}
    return [dict(date=date.fromisoformat(row['date']).isoformat(), name=row['name'][:120], local='',
                 themes='', emoji='🏛️' if row['nationalHoliday'] else '📍',
                 kind=next((label for key, label in categories.items() if key in row['holidayTypes']), '假日'),
                 regions=[] if row['nationalHoliday'] else (row.get('subdivisionCodes') or []))
            for row in payload if row['countryCode'] == market and row['name']]


def fetch_holidays(market, year):
    url = f'https://nagerholidays.com/api/v4/Holidays/{market}/{year}'
    message = Request(url, headers={'User-Agent': 'NAS-Gallery/1.0', 'Accept': 'application/json'})
    with build_opener(NoRedirect()).open(message, timeout=7) as response:
        payload = json.loads(response.read(96_000))
    if not isinstance(payload, list) or not payload:
        raise ValueError('No holiday data')
    return official_events(payload, market)


def gallery_today(db, now):
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    day = int(midnight.timestamp()) * 10**9
    return db.execute('''SELECT count(*) FROM asset_catalog WHERE error IS NULL
                         AND COALESCE(added_at,mtime)>=? AND COALESCE(added_at,mtime)<?''',
                      (day, day + 86400 * 10**9)).fetchone()[0]


def bind_events(app, library):
    with closing(library.connect()) as db, db:
        db.execute('''CREATE TABLE IF NOT EXISTS event_calendar_full (
                           market TEXT NOT NULL,year INTEGER NOT NULL,payload TEXT NOT NULL,
                           updated INTEGER NOT NULL,PRIMARY KEY(market,year))''')
        seed = json.loads(Path(__file__).with_name('event_seed.json').read_text(encoding='utf-8'))
        db.executemany('INSERT OR IGNORE INTO event_calendar_full VALUES (?,?,?,0)',
                       ((key[:2], int(key[3:]), json.dumps(value, ensure_ascii=False)) for key,value in seed.items()))

    def refresh():
        now = int(time())
        with closing(library.connect()) as db:
            fresh = set(map(tuple, db.execute('SELECT market,year FROM event_calendar_full WHERE updated>=?', (now - 86400,))))
        for market in MARKETS:
            current_year = local_day(market).year
            for year in (current_year, current_year + 1):
                if (market, year) in fresh:
                    continue
                try:
                    items = fetch_holidays(market, year)
                except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError):
                    continue
                with closing(library.connect()) as db, db:
                    db.execute('INSERT OR REPLACE INTO event_calendar_full VALUES (?,?,?,?)',
                               (market, year, json.dumps(items, ensure_ascii=False), now))

    def worker():
        while True:
            try:
                refresh()
            except Exception:
                logging.getLogger(__name__).exception('Calendar refresh failed')
            sleep(3600)

    def calendar(market, year=None, *, horizon=180):
        today = local_day(market)
        years = (today.year, today.year + 1)
        with closing(library.connect()) as db:
            cached = db.execute('SELECT payload,updated FROM event_calendar_full WHERE market=? AND year IN (?,?)',
                                (market, *years)).fetchall()
        planned = [event for year in years for event in planning_events(market, year)]
        def identity(event, name):
            text = event[name].casefold().replace('’', "'").strip()
            aliases = {'christmas day': 'christmas', "new year's day": 'new year', 'new years day': 'new year'}
            return event['date'], aliases.get(text, text)
        events = {identity(event, 'local'): event for event in planned}
        for row in cached:
            for event in json.loads(row['payload']):
                key = identity(event, 'name')
                if key in events and events[key].get('themes'):
                    events[key]['holiday'] = event['kind']
                else:
                    events.setdefault(key, event)
        upcoming = []
        for event in sorted(events.values(), key=lambda event: event['date']):
            days = (date.fromisoformat(event['date']) - today).days
            if (year is None and 0 <= days <= horizon) or (year is not None and event['date'][:4] == str(year)):
                upcoming.append(dict(event, days=days))
        return dict(items=upcoming, today=today.isoformat(),
                    years=list(years), updated=max((r['updated'] for r in cached), default=None), has_holidays=bool(cached))

    app.extensions['events_refresh'] = refresh
    app.extensions['events_calendar'] = calendar
    if app.config['START_SCANNER']:
        Thread(target=worker, daemon=True, name='market-calendars').start()

    @app.get('/api/events')
    def events():
        market = request.args.get('market', 'GB')
        if market not in MARKETS:
            return jsonify(error='请选择支持的站点'), 400
        today = local_day(market)
        year = request.args.get('year', type=int)
        if 'year' in request.args and year not in (today.year, today.year + 1):
            return jsonify(error='请选择本年或下一年'), 400
        status = library.status()
        with closing(library.connect()) as db:
            count = gallery_today(db, datetime.now(SHANGHAI))
        return jsonify(**calendar(market, year), market=market, gallery=dict(today=count, indexed=status['indexed'],
                       failed=status['failed'], checked=status['checked'], running=status['running'],
                       finished_at=status['finished_at']))
