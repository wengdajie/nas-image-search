"""Market-local design directions inferred from seven Beijing days of TikTok samples."""
from collections import defaultdict
from contextlib import closing
import json
import sqlite3
from time import time

from .apify_trends import design_style, norm
from .daily_topics import SITES, days_at


def summarize(samples, days, styles):
    custom = [s.split('=', 1) for s in styles.splitlines() if '=' in s]
    coverage = defaultdict(set)
    history = defaultdict(dict)
    mapped = {}
    for day, rows in samples:
        for row in rows:
            tag = str(row.get('hashtag') or '').strip().lstrip('#')[:80]
            token = norm(tag)
            source = row.get('source')
            if not token or source not in ('topic', 'video', 'posts', 'apify'):
                continue
            coverage[source].add(day)
            if token not in mapped:
                mapped[token] = design_style(token, custom)
            style, motifs = mapped[token]
            if not style or not motifs.strip():
                continue
            rank = row.get('rank') if source == 'topic' else None
            history[style].setdefault(day, {})[source, token] = (tag, motifs.split()[:6], rank)
    cards = []
    available = set().union(*coverage.values())
    latest = max(available, default=None)
    for style, matches in history.items():
        if latest not in matches:
            continue
        previous = matches.get(days[days.index(latest)+1], {}) if latest != days[-1] else {}
        choices = []
        for key, (tag, motifs, rank) in matches[latest].items():
            old = previous.get(key, (None, None, None))[2]
            gain = old-rank if isinstance(old, int) and isinstance(rank, int) else 0
            choices.append((gain, -(rank or 99999), tag, motifs, rank, key[0]))
        gain, _, tag, motifs, rank, source = max(choices)
        signals = []
        if gain > 0:
            signals.append('rising')
        if len(matches) >= 3:
            signals.append('steady')
        if len(matches) == 1 and len(coverage[source]) >= 3:
            signals.append('new')
        cards.append(dict(tag=tag, style=style, motifs=motifs, signals=signals, days=len(matches),
                          source=source, rank=rank, gain=max(gain, 0), tags=len({k[1] for k in matches[latest]})))
    cards.sort(key=lambda c: (-c['gain'], -c['days'], -c['tags'], c['rank'] or 99999, c['tag']))
    return dict(date=latest, coverage=len(available), cards=cards)


def bind_directions(app, service):
    from flask import jsonify, request
    # One compact result per site. The daily importer replaces complete batches.
    cache = {}

    @app.get('/api/pattern-directions')
    def directions():
        site = request.args.get('site', '')
        if site not in SITES:
            return jsonify(error='无效站点'), 400
        days = days_at(time())
        params = (site, days[-1], days[0])
        where = ' WHERE site=? AND day BETWEEN ? AND ? '
        paid = where + "AND state='ok' AND rows IS NOT NULL "
        try:
            with closing(service.db()) as db:
                db.execute('PRAGMA busy_timeout=350')
                db.execute('BEGIN')
                config = db.execute('SELECT body FROM config WHERE id=1').fetchone()
                styles = json.loads(config[0]).get('styles', '') if config else ''
                version = (days[0], styles,
                           tuple(db.execute('SELECT day,source,version FROM daily_topics'+where, params)),
                           tuple(db.execute('SELECT day,updated FROM runs'+paid, params)))
                last = cache.get(site)
                if last and last[0] == version:
                    return jsonify(last[1])
                raw = list(db.execute('SELECT day,body FROM daily_topics'+where, params))
                runs = list(db.execute('SELECT day,rows FROM runs'+paid, params))
        except sqlite3.OperationalError:
            last = cache.get(site)
            if last and last[0][0] == days[0]:
                return jsonify(dict(last[1], cached=True))
            return jsonify(error='本站数据暂时繁忙，请稍后重试'), 503
        samples = [(day, json.loads(body)) for day, body in raw]
        for day, body in runs:
            samples.append((day, [dict(hashtag=r.get('hashtag'), source='apify') for r in json.loads(body)
                                  if isinstance(r, dict) and r.get('country') == site
                                  and str(r.get('period')) == '7' and r.get('status') == 'ok']))
        result = dict(site=site, sites=SITES, **summarize(samples, days, styles))
        cache[site] = (version, result)
        return jsonify(result)
