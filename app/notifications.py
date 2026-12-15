"""Persist daily Webhook deliveries separately from the gallery scan."""
import base64
import hmac
import json
import logging
import re
from contextlib import closing
from datetime import datetime
from http.client import HTTPException
from threading import Event, Lock, Thread
from time import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener

from flask import jsonify, request

from .pinterest_public import NoRedirect
from .events import SHANGHAI, gallery_today, MARKETS

ENDPOINTS = {
    'dingtalk': r'https://oapi\.dingtalk\.com/robot/send\?access_token=[A-Za-z0-9_-]+',
    'wecom': r'https://qyapi\.weixin\.qq\.com/cgi-bin/webhook/send\?key=[A-Za-z0-9_-]+',
    'feishu': r'https://open\.feishu\.cn/open-apis/bot/v2/hook/[A-Za-z0-9_-]+',
}
TOPICS = ('gallery', 'pinterest', 'radar')


def send_message(channel, message, now):
    url, platform, secret = (channel[key] for key in ('url', 'platform', 'secret'))
    if platform == 'feishu':
        payload = dict(msg_type='text', content=dict(text=message))
        if secret:
            stamp = str(int(now))
            signature = hmac.digest((stamp + '\n' + secret).encode(), b'', 'sha256')
            payload.update(timestamp=stamp, sign=base64.b64encode(signature).decode())
    else:
        payload = dict(msgtype='text', text=dict(content=message))
        if platform == 'dingtalk' and secret:
            stamp = str(int(now * 1000))
            signature = hmac.digest(secret.encode(), (stamp + '\n' + secret).encode(), 'sha256')
            url += '&' + urlencode(dict(timestamp=stamp, sign=base64.b64encode(signature).decode()))
    outbound = Request(url, data=json.dumps(payload, ensure_ascii=False).encode(),
                       headers={'Content-Type': 'application/json'})
    with build_opener(NoRedirect()).open(outbound, timeout=8) as response:
        data = json.loads(response.read(8192))
    code = data.get('code', data.get('StatusCode')) if platform == 'feishu' else data.get('errcode')
    if type(code) is not int or code != 0:
        return f'平台返回错误码 {code}' if type(code) is int else '平台回执格式无效'
    return ''


def bind_notifications(app, library):
    with closing(library.connect()) as db, db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS webhook_channels (
              id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, platform TEXT NOT NULL,
              url TEXT NOT NULL, secret TEXT NOT NULL, daily TEXT NOT NULL, enabled INTEGER NOT NULL,
              topics TEXT NOT NULL, item_limit INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS webhook_deliveries (
              id INTEGER PRIMARY KEY, channel INTEGER NOT NULL REFERENCES webhook_channels(id) ON DELETE CASCADE,
              day TEXT, message TEXT NOT NULL, created INTEGER NOT NULL, due INTEGER NOT NULL,
              attempts INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'waiting', error TEXT NOT NULL DEFAULT '',
              UNIQUE(channel,day));
            CREATE INDEX IF NOT EXISTS webhook_due ON webhook_deliveries(state,due);
            UPDATE webhook_deliveries SET state='failed', error='容器重启，发送结果未知' WHERE state='sending';
        """)
        if 'markets' not in {r[1] for r in db.execute('PRAGMA table_info(webhook_channels)')}:
            db.execute("ALTER TABLE webhook_channels ADD COLUMN markets TEXT NOT NULL DEFAULT '[\"GB\"]'")
    wake, gate = Event(), Lock()

    def compose(channel, current):
        topics = json.loads(channel['topics'])
        limit = channel['item_limit']
        lines = [f'NAS 图库简报 · {current.date().isoformat()}']
        if 'gallery' in topics:
            with closing(library.connect()) as db:
                count = gallery_today(db, current)
            lines.append(f'今日入库图片 {count:,} 张')
        if 'pinterest' in topics:
            cfg = app.extensions['market_config']()
            items = json.loads(cfg['items'])[:limit]
            words = json.loads(cfg['keywords'])[:limit]
            source = 'Google Trends' if cfg['source'] == 'google' else 'Pinterest Trends'
            label = source + ('（缓存）' if cfg['error'] or not cfg['enabled'] else '')
            if items:
                lines.append(label + ' · ' + '、'.join(item['name'] for item in items))
            elif not words:
                lines.append('Pinterest 暂无趋势快照')
            if words:
                lines.append('Pinterest 关注关键词 · ' + '、'.join(words))
            lines.append('https://trends.pinterest.com/')
        if 'radar' in topics:
            markets = json.loads(channel['markets'])
            # Leave room for every site within the shortest platform limit.
            prefix = '\n'.join(lines).encode()
            if len(prefix) > 760:
                lines = [prefix[:757].decode(errors='ignore') + '…']
            budget = (1890 - len('\n'.join(lines).encode())) // len(markets) - 1
            for market in markets:
                events = app.extensions['events_calendar'](market)['items'][:limit]
                title = MARKETS[market][0] + '活动与节日 · '
                line = title
                for event in events:
                    new = line + ('、' if line != title else '') + event['date'][5:] + ' ' + event['name']
                    if len(new.encode()) > budget:
                        if line == title:
                            line = new.encode()[:budget-3].decode(errors='ignore') + '…'
                        break
                    line = new
                lines.append(line if events else title + '暂无活动')
        message = '\n'.join(lines).encode()
        return message.decode() if len(message) <= 1900 else message[:1897].decode(errors='ignore') + '…'

    def tick(now=None):
        with gate:
            now = int(time() if now is None else now)
            current = datetime.fromtimestamp(now, SHANGHAI)
            day = current.date().isoformat()
            clock = current.strftime('%H:%M')
            with closing(library.connect()) as db:
                channels = db.execute('''SELECT * FROM webhook_channels c WHERE enabled=1 AND daily<=?
                    AND NOT EXISTS (SELECT 1 FROM webhook_deliveries WHERE channel=c.id AND day=?)''',
                                      (clock, day)).fetchall()
            for channel in channels:
                message = compose(channel, current)
                with closing(library.connect()) as db, db:
                    db.execute("""INSERT OR IGNORE INTO webhook_deliveries(channel,day,message,created,due)
                                  SELECT id,?,?,?,? FROM webhook_channels WHERE id=? AND enabled=1 AND daily<=?""",
                               (day, message, now, now, channel['id'], clock))
            with closing(library.connect()) as db, db:
                expired = now - 30*86400
                if db.execute("SELECT 1 FROM webhook_deliveries WHERE created<? LIMIT 1", (expired,)).fetchone():
                    db.execute("DELETE FROM webhook_deliveries WHERE created<?", (expired,))
                job = db.execute('''SELECT d.id AS delivery,d.created,d.message,d.attempts,c.* FROM webhook_deliveries d
                    JOIN webhook_channels c ON c.id=d.channel WHERE d.state='waiting' AND d.due<=?
                    AND (c.enabled=1 OR d.day IS NULL) ORDER BY d.due,d.id LIMIT 1''', (now,)).fetchone()
                if not job:
                    return False
                claimed = db.execute("""UPDATE webhook_deliveries SET state='sending',attempts=attempts+1
                    WHERE id=? AND channel=? AND created=? AND state='waiting' AND due<=?
                    AND EXISTS (SELECT 1 FROM webhook_channels c WHERE c.id=webhook_deliveries.channel
                                AND c.url=? AND c.secret=? AND (webhook_deliveries.day IS NULL OR c.enabled=1))""",
                                     (job['delivery'], job['id'], job['created'], now, job['url'], job['secret'])).rowcount
                if not claimed:
                    return False
            retry = False
            try:
                error = send_message(job, job['message'], now)
            except HTTPError as exc:
                error, retry = f'HTTP {exc.code}', exc.code == 429 or exc.code >= 500
            except (HTTPException, OSError):
                error, retry = '连接异常或超时', True
            except (ValueError, AttributeError):
                error = '平台回执格式无效'
            again = retry and job['attempts'] < 2
            with closing(library.connect()) as db, db:
                db.execute('UPDATE webhook_deliveries SET state=?,error=?,due=? WHERE id=?',
                           ('waiting' if again else 'failed' if error else 'sent', error,
                            now + 60 * (2 ** job['attempts']), job['delivery']))
            return True

    def worker():
        while True:
            wake.clear()
            try:
                if tick():
                    wake.wait(2)
                    continue
            except Exception:
                logging.getLogger(__name__).exception('Webhook scheduler failed')
            wake.wait(30)

    app.extensions['webhook_tick'] = tick
    if app.config['START_SCANNER']:
        Thread(target=worker, daemon=True, name='webhooks').start()

    @app.route('/api/admin/webhooks', methods=['GET', 'POST'])
    def webhooks():
        with closing(library.connect()) as db, db:
            if request.method == 'GET':
                channels = db.execute('''SELECT id,name,platform,daily,enabled,topics,item_limit,markets
                                         FROM webhook_channels ORDER BY id''')
                history = db.execute('''SELECT channel,day,created,attempts,state,error FROM webhook_deliveries
                                        ORDER BY id DESC LIMIT 25''')
                return jsonify(channels=[dict(row, topics=json.loads(row['topics']), markets=json.loads(row['markets'])) for row in channels],
                               history=[dict(row) for row in history])
            data = request.get_json(silent=True)
            if not isinstance(data, dict):
                return jsonify(error='请填写推送设置'), 400
            key, platform, topics = (data.get(field) for field in ('id', 'platform', 'topics'))
            name, url, secret, daily = (data.get(field, '') for field in ('name', 'url', 'secret', 'daily'))
            enabled, limit = data.get('enabled'), data.get('item_limit')
            if not (isinstance(platform, str) and platform in ENDPOINTS and type(enabled) is bool
                    and all(isinstance(value, str) for value in (name, url, secret, daily))
                    and 1 <= len(name.strip()) <= 80 and len(url) <= 512 and len(secret) <= 256
                    and re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', daily)
                    and type(limit) is int and 1 <= limit <= 12
                    and isinstance(topics, list) and 1 <= len(topics) <= len(TOPICS)
                    and all(topic in TOPICS for topic in topics)):
                return jsonify(error='请检查频道、北京时间和推送内容'), 400
            markets = data.get('markets', ['GB'])
            if (not isinstance(markets, list) or len(markets)>len(MARKETS)
                    or any(not isinstance(m,str) or m not in MARKETS for m in markets)
                    or ('radar' in topics and not markets)):
                return jsonify(error='请至少选择一个有效的节日站点'), 400
            if key is not None:
                previous = db.execute('SELECT platform,url,secret FROM webhook_channels WHERE id=?',
                                      (key,)).fetchone() if type(key) is int else None
                if not previous:
                    return jsonify(error='频道不存在'), 404
                if previous['platform'] == platform and not url:
                    url, secret = previous['url'], secret or previous['secret']
            if not re.fullmatch(ENDPOINTS[platform], url) or not urlsplit(url).hostname:
                return jsonify(error='请填写该平台的官方群机器人 Webhook 地址'), 400
            fields = (name.strip(), platform, url, secret.strip(), daily, enabled, json.dumps(topics), limit, json.dumps(list(dict.fromkeys(markets)) or ['GB']))
            if key is None:
                if db.execute('SELECT count(*) FROM webhook_channels').fetchone()[0] >= 12:
                    return jsonify(error='最多设置 12 个推送频道'), 400
                key = db.execute('INSERT INTO webhook_channels VALUES (NULL,?,?,?,?,?,?,?,?,?)', fields).lastrowid
            else:
                db.execute('''UPDATE webhook_channels SET name=?,platform=?,url=?,secret=?,daily=?,
                              enabled=?,topics=?,item_limit=?,markets=? WHERE id=?''', (*fields, key))
        wake.set()
        return jsonify(id=key)

    @app.route('/api/admin/webhooks/<int:key>', methods=['POST', 'DELETE'])
    def webhook_action(key):
        now = int(time())
        with closing(library.connect()) as db, db:
            if request.method == 'DELETE':
                db.execute('DELETE FROM webhook_channels WHERE id=?', (key,))
                return jsonify(ok=True)
            db.execute('BEGIN IMMEDIATE')
            if not db.execute('SELECT 1 FROM webhook_channels WHERE id=?', (key,)).fetchone():
                return jsonify(error='频道不存在'), 404
            if db.execute('SELECT 1 FROM webhook_deliveries WHERE channel=? AND day IS NULL AND created>?',
                          (key, now - 30)).fetchone():
                return jsonify(error='请在 30 秒后再发送测试'), 429
            db.execute('''INSERT INTO webhook_deliveries(channel,message,created,due)
                          VALUES (?,'NAS 图库 · Webhook 测试消息',?,?)''', (key, now, now))
        wake.set()
        return jsonify(ok=True), 202
