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
    'GB': [(12, 26, '节礼日', 'Boxing Day', '礼盒、冬季促销'), (11, 5, '篝火之夜', 'Bonfire Night', '烟花、暖橙、夜空')],
    'US': [(7, 4, '美国独立日', 'Independence Day', '红白蓝、星条、烟花')],
    'MX': [(9, 16, '墨西哥独立日', 'Día de la Independencia', '国旗配色、彩旗'),
           (11, 2, '亡灵节', 'Día de Muertos', '万寿菊、剪纸、骷髅图案')],
    'BR': [(9, 7, '巴西独立日', 'Independência do Brasil', '绿黄蓝、庆祝'),
           (6, 24, '六月节', 'Festas Juninas', '彩旗、格纹、民俗图案')],
    'DE': [(10, 3, '德国统一日', 'Tag der Deutschen Einheit', '黑红金、德国城市'),
           (12, 6, '圣尼古拉斯节', 'Nikolaustag', '红靴、松枝、冬季礼物')],
    'FR': [(7, 14, '法国国庆日', 'Fête nationale', '蓝白红、烟花、法式复古')],
    'CA': [(7, 1, '加拿大国庆日', 'Canada Day', '枫叶、红白配色')],
    'JP': [(3, 3, '女儿节', 'ひな祭り', '桃花、和风、人偶'), (5, 5, '日本儿童节', 'こどもの日', '鲤鱼旗、青绿配色')],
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
    entries = [(1, 1, '元旦', 'New Year', '焰火、金色、翻页日历'),
               (2, 14, '情人节', 'Valentine’s Day', '心形、玫瑰、丝带'),
               (10, 31, '万圣节', 'Halloween', '南瓜、夜色、橙紫配色'),
               (12, 25, '圣诞节', 'Christmas', '松枝、雪花、红绿节日图案'),
               (12, 31, '跨年夜', 'New Year’s Eve', '金银色、烟花、派对')]
    entries += COUNTRY_DATES[market]
    rows = [dict(date=date(year, month, day).isoformat(), name=name, local=local, themes=themes, kind='活动策划')
            for month, day, name, local, themes in entries]
    thanksgiving = first_weekday(year, 11, 3) + timedelta(weeks=3)
    if market == 'US':
        rows.append(dict(date=thanksgiving.isoformat(), name='感恩节', local='Thanksgiving',
                         themes='秋叶、南瓜、暖棕色', kind='活动策划'))
    if market != 'JP':
        rows.append(dict(date=(thanksgiving + timedelta(days=1)).isoformat(), name='黑色星期五',
                         local='Black Friday', themes='黑金配色、大促视觉', kind='活动策划'))
    return rows


def fetch_holidays(market, year):
    url = f'https://nagerholidays.com/api/v4/Holidays/{market}/{year}'
    message = Request(url, headers={'User-Agent': 'NAS-Gallery/1.0', 'Accept': 'application/json'})
    with build_opener(NoRedirect()).open(message, timeout=7) as response:
        payload = json.loads(response.read(96_000))
    if not isinstance(payload, list) or not payload:
        raise ValueError('No holiday data')
    return [dict(date=date.fromisoformat(row['date']).isoformat(), name=row['name'][:120],
                 local='', themes='', kind='公共假日')
            for row in payload if row['countryCode'] == market and 'Public' in row['holidayTypes']
            and row['nationalHoliday'] is True and row['name']]


def gallery_today(db, now):
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    day = int(midnight.timestamp()) * 10**9
    return db.execute('''SELECT count(*) FROM asset_catalog WHERE error IS NULL
                         AND COALESCE(added_at,mtime)>=? AND COALESCE(added_at,mtime)<?''',
                      (day, day + 86400 * 10**9)).fetchone()[0]


def bind_events(app, library):
    with closing(library.connect()) as db, db:
        db.execute('''CREATE TABLE IF NOT EXISTS event_calendar (
                           market TEXT NOT NULL,year INTEGER NOT NULL,payload TEXT NOT NULL,
                           updated INTEGER NOT NULL,PRIMARY KEY(market,year))''')
        seed = json.loads(Path(__file__).with_name('event_seed.json').read_text(encoding='utf-8'))
        db.executemany('INSERT OR IGNORE INTO event_calendar VALUES (?,?,?,0)',
                       ((key[:2], int(key[3:]), json.dumps(value, ensure_ascii=False)) for key,value in seed.items()))

    def refresh():
        now = int(time())
        with closing(library.connect()) as db:
            fresh = set(map(tuple, db.execute('SELECT market,year FROM event_calendar WHERE updated>=?', (now - 86400,))))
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
                    db.execute('INSERT OR REPLACE INTO event_calendar VALUES (?,?,?,?)',
                               (market, year, json.dumps(items, ensure_ascii=False), now))

    def worker():
        while True:
            try:
                refresh()
            except Exception:
                logging.getLogger(__name__).exception('Calendar refresh failed')
            sleep(3600)

    def calendar(market):
        today = local_day(market)
        years = (today.year, today.year + 1)
        with closing(library.connect()) as db:
            cached = db.execute('SELECT payload,updated FROM event_calendar WHERE market=? AND year IN (?,?)',
                                (market, *years)).fetchall()
        planned = [event for year in years for event in planning_events(market, year)]
        events = {event['date']: event for event in planned}
        for row in cached:
            for event in json.loads(row['payload']):
                events.setdefault(event['date'], event)
        upcoming = []
        for event in sorted(events.values(), key=lambda event: event['date']):
            days = (date.fromisoformat(event['date']) - today).days
            if 0 <= days <= 180:
                upcoming.append(dict(event, days=days))
        return dict(items=upcoming, today=today.isoformat(),
                    updated=max((r['updated'] for r in cached), default=None), has_holidays=bool(cached))

    app.extensions['events_refresh'] = refresh
    app.extensions['events_calendar'] = calendar
    if app.config['START_SCANNER']:
        Thread(target=worker, daemon=True, name='market-calendars').start()

    @app.get('/api/events')
    def events():
        market = request.args.get('market', 'GB')
        if market not in MARKETS:
            return jsonify(error='请选择支持的站点'), 400
        status = library.status()
        with closing(library.connect()) as db:
            count = gallery_today(db, datetime.now(SHANGHAI))
        return jsonify(**calendar(market), market=market, gallery=dict(today=count, indexed=status['indexed'],
                       failed=status['failed'], checked=status['checked'], running=status['running'],
                       finished_at=status['finished_at']))
