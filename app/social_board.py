"""Daily TikTok enrichment and a small, read-only social snapshot for the NAS."""
from collections import defaultdict
import json
import logging
from pathlib import Path
from threading import Thread
import time
from urllib.parse import quote, urlsplit
import zlib

from .market_live import read, save
from .phone_case_feed import FEED_ERRORS, fetch
from .social_feed import REGIONS, SITES, TAG, WEEK

MIRROR = 'https://raw.githubusercontent.com/wengdajie/nas-image-search/operations-data/social.json'


def number(value):
    try:
        return max(int(value), 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def enrich(videos, creators):
    """Deduplicate by video ID before counting a hashtag once per video."""
    clips = {}
    for owner in creators:
        for row in owner.get('ProfileVideoList') or []:
            if isinstance(row, dict):
                clips.setdefault(str(row.get('ItemId') or ''), (row, owner.get('UniqueId')))
    featured = set()
    for row in videos:
        uid = str(row.get('ItemId') or '')
        featured.add(uid)
        clips[uid] = (row, row.get('UniqueId') or (row.get('Author') or {}).get('UniqueId'))
    tags, extra = {}, []
    for uid, (row, name) in clips.items():
        if not uid.isdigit():
            continue
        title = str(row.get('ItemName') or '')
        plays = number(row.get('PlayCount'))
        for key, tag in {tag.casefold():tag for tag in TAG.findall(title)}.items():
            item = tags.setdefault(key, dict(title='#'+tag, count=0, plays=0,
                                             url='https://www.tiktok.com/tag/'+quote(tag,safe='')))
            item['count'] += 1
            item['plays'] += plays
        if uid not in featured and name:
            extra.append(dict(title=title[:128] or '@'+name, plays=plays, author=name,
                              url='https://www.tiktok.com/@'+quote(name,safe='')+'/video/'+uid))
    return dict(video=sorted(extra,key=lambda r:-r['plays'])[:24],
                topic=sorted(tags.values(),key=lambda r:(-r['count'],-r['plays']))[:24])


def add_extras(db, groups, loaded=None):
    samples = {}
    for group in groups:
        if group['kind'] == 'creator':
            continue
        key = group['site'], group['date']
        if key not in samples:
            def rows(kind):
                if loaded and (*key,kind) in loaded:
                    return loaded[*key,kind]
                result = db.execute('SELECT content FROM snapshots WHERE site=? AND date=? '
                                    'AND kind=? AND n>0 ORDER BY stamp DESC LIMIT 1', (*key,kind)).fetchone()
                return json.loads(zlib.decompress(result[0])) if result else []
            samples[key] = enrich(rows('video'), rows('creator'))
        existing = {str(r.get('Title') or '').strip('#').casefold() for r in group['items']}
        group['extra'] = [r for r in samples[key][group['kind']]
                          if group['kind']=='video' or r['title'][1:].casefold() not in existing]


def valid(raw, now):
    result = defaultdict(dict)
    for site, groups in raw.items():
        if site not in REGIONS:
            continue
        for key, group in groups.items():
            if key not in SITES or not 0 <= now-number(group.get('updated')) < WEEK:
                continue
            items = []
            for row in group.get('items',[])[:20]:
                link = urlsplit(row.get('url',''))
                if link.scheme!='https' or link.hostname not in ('x.com','news.google.com') or link.username:
                    continue
                if 'time' in row and not 0 <= now-number(row['time']) < WEEK:
                    continue
                if isinstance(row.get('title'), str) and row['title']:
                    items.append(row)
            if items:
                result[site][key] = dict(group, items=items)
    return result


def bind_social(app):
    from flask import jsonify, request
    path = Path(app.config['DATA_DIR'])/'social-live.json'

    @app.get('/api/social')
    def social():
        site = request.args.get('site','US')
        if site not in REGIONS:
            return jsonify(error='未知站点'), 400
        snapshot = read(path)
        groups = valid({site:snapshot.get(site,{})},int(time.time()))
        return jsonify(site=site, groups=groups.get(site,{}))

    def worker():
        while True:
            try:
                raw = json.loads(fetch(MIRROR, 'application/json', 1000000))
                now = int(time.time())
                fresh = valid(raw, now)
                if fresh:
                    merged = valid(read(path), now)
                    for site, groups in fresh.items():
                        for key, group in groups.items():
                            if group['updated'] >= merged[site].get(key,{}).get('updated',0):
                                merged[site][key] = group
                    save(path, merged)
            except FEED_ERRORS as exc:
                logging.getLogger(__name__).warning('Social snapshot: %s',type(exc).__name__)
            time.sleep(900)

    if app.config['START_SCANNER']:
        Thread(target=worker,daemon=True,name='social-trends').start()
