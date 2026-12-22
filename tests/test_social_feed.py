"""No network or credentials required."""
from contextlib import closing
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest

from flask import Flask
from app import tiktok_feed as tk
from app.social_board import enrich, valid
from app.social_feed import WEEK, post_topics, x_chart


class SocialTests(unittest.TestCase):
    def test_public_sources(self):
        row = dict(source='Instagram', title='#Ocean #ocean - Instagram', time=999,
                   url='https://news.google.com/rss/articles/example')
        section = post_topics([row, row, dict(row,title='Beach #Ocean'),
                               dict(row,source='Elsewhere',title='Not here #Ocean'),
                               dict(row,time=1001,title='future #Ocean')], 'instagram', 1000)
        self.assertEqual(section['items'][0]['count'], 2)
        self.assertEqual(section['sample'], 2)
        self.assertFalse(post_topics([row], 'instagram', WEEK+999)['items'])
        table = b'<tbody><td class="main"><a href="/trend/A/">A &amp; B</a><span>3K tweets</span></td></tbody>'
        trend = x_chart(table, 1000)['items'][0]
        self.assertEqual((trend['title'],trend['volume']), ('A & B','3K'))
        self.assertIn('%26', trend['url'])

    def test_local_cache(self):
        now = int(time.time())
        chart = dict(updated=now, source='GetDayTrends', items=[
            dict(title='test', url='https://x.com/search?q=test'),
            dict(title='bad', url='javascript:bad')])
        raw = {'MX':{'x':chart}}
        self.assertFalse(valid(raw,now+WEEK))
        with TemporaryDirectory() as root:
            Path(root,'social-live.json').write_text(json.dumps(raw))
            app = Flask(__name__)
            app.config.update(DATA_DIR=root,START_SCANNER=False)
            tk.bind_tiktok_feed(app)
            client = app.test_client()
            self.assertEqual(len(client.get('/api/social?site=MX').json['groups']['x']['items']),1)
            self.assertEqual(client.get('/api/social?site=US').json['groups'],{})
            self.assertEqual(client.get('/api/social?site=invalid').status_code,400)

    def test_daily_extra(self):
        a = dict(ItemId='1',ItemName='#Art #art #Blue', PlayCount=70)
        b = dict(ItemId='2',ItemName='New #ART',PlayCount=10)
        creator = dict(UniqueId='store',ProfileVideoList=[a,b,b])
        result = enrich([a],[creator])
        self.assertEqual(len(result['video']),1)
        self.assertEqual(result['video'][0]['url'],'https://www.tiktok.com/@store/video/2')
        self.assertEqual((result['topic'][0]['count'],result['topic'][0]['plays']),(2,80))
        with TemporaryDirectory() as root:
            feed = tk.Feed(root)
            now = int(time.time())
            with closing(feed.connect()) as db,db:
                for kind,site,doc in [('topic','MX',dict(status_code=231,status_msg='invalid')),
                                      ('topic','GB',dict(TrendingTopics=[dict(Title='Art')])),
                                      ('creator','MX',dict(TrendingCreators=[creator])),
                                      ('video','MX',dict(TrendingVideos=[a]))]:
                    db.execute('INSERT INTO snapshots VALUES (?,?,?,?,?,?,?)',
                               (site+kind,kind,site,tk.window(now)[0],now,*tk.pack(kind,doc)))
            rows = json.loads(gzip.decompress(feed.latest()))
            mx = next(r for r in rows if r['site']=='MX' and r['kind']=='topic')
            self.assertEqual(mx['items'],[])
            self.assertEqual(mx['extra'],result['topic'])
            self.assertEqual(next(r for r in rows if r['site']=='GB')['extra'],[])


if __name__ == '__main__':
    unittest.main()
