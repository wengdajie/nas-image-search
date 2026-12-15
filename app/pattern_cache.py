"""Keep visual trend metadata off the request path and outside the gallery WAL."""
import json
import logging
from pathlib import Path
from time import time
from urllib.parse import urlsplit

from .pattern_feed import BRANDS, COLLECTIONS, INSPIRATION, seed
from .phone_case_feed import FEED_ERRORS, fetch

MIRROR = 'https://raw.githubusercontent.com/wengdajie/nas-image-search/pinterest-data/patterns.json'
SITES = {**BRANDS, 'Pinterest': 'https://www.pinterest.com'}


def valid_url(url, origins):
    parts = urlsplit(url)
    return parts.scheme == 'https' and parts.netloc in origins and len(url) < 1500


def parse_packet(raw):
    packet = json.loads(raw)
    now = int(time())
    if not isinstance(packet.get('attempted'), int) or packet['attempted'] > now + 300:
        raise ValueError('Invalid refresh date')
    for name, group in packet['groups'].items():
        if name not in (*COLLECTIONS, *INSPIRATION, 'pinterest', 'signals', 'google'):
            raise ValueError('Unknown public source')
        if not isinstance(group['updated'], int) or group['updated'] > now + 300:
            raise ValueError('Invalid source time')
        if not isinstance(group['items'], list) or len(group['items']) > 60:
            raise ValueError('Invalid image group')
        for row in group['items']:
            if not isinstance(row['tags'], list) or not all(isinstance(t,str) for t in row['tags']):
                raise ValueError('Invalid tags')
            if name in ('signals', 'google', 'pinterest', *INSPIRATION) and not isinstance(row['time'], int):
                raise ValueError('Missing publication date')
            if name in ('signals', 'google'):
                if not isinstance(row['source'], str) or not valid_url(row['url'], ('news.google.com','trends.google.com')):
                    raise ValueError('Unsupported topic')
                continue
            if name.startswith('wallhaven_'):
                if (row['source']!='Wallhaven' or not isinstance(row['title'],str)
                        or not isinstance(row['favorites'],int) or not isinstance(row['palette'],list)
                        or not valid_url(row['url'], ('wallhaven.cc',))
                        or not valid_url(row['image'], ('th.wallhaven.cc',))):
                    raise ValueError('Unsupported wallpaper')
                continue
            brand = 'Pinterest' if name == 'pinterest' or name in INSPIRATION else COLLECTIONS[name][0]
            if (row['source'] != brand or not isinstance(row['title'], str)
                    or not valid_url(row['url'], (urlsplit(SITES[brand]).netloc,))
                    or not valid_url(row['image'], ('cdn.shopify.com', 'i.pinimg.com'))):
                raise ValueError('Unsupported public image')
    return packet


class PatternCache:
    def __init__(self, data):
        self.path = Path(data) / 'pattern-cache.json'
        self.snapshot = seed()
        self.checked = 0
        try:
            self.merge(parse_packet(self.path.read_bytes()))
        except FEED_ERRORS:
            pass

    def merge(self, other):
        current = self.snapshot
        groups = dict(current['groups'])
        for name, group in other['groups'].items():
            if group['updated'] >= groups.get(name, {}).get('updated', 0):
                groups[name] = group
        self.snapshot = dict(groups=groups, attempted=max(current['attempted'], other['attempted']),
                             failed=other.get('failed', []))

    def refresh(self, cfg):
        now = int(time())
        if cfg['attempted'] != -1 and (not cfg['enabled'] or now - self.checked < cfg['hours'] * 3600):
            return
        try:
            self.merge(parse_packet(fetch(MIRROR, 'application/json', 350_000)))
            temp = self.path.with_suffix('.tmp')
            temp.write_text(json.dumps(self.snapshot, ensure_ascii=False), encoding='utf8')
            temp.replace(self.path)
            self.checked = now
        except FEED_ERRORS:
            logging.getLogger(__name__).warning('Pattern snapshot unavailable, retaining last good image references')
            self.checked = now - cfg['hours'] * 3600 + 1800
