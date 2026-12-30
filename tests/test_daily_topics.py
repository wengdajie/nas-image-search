"""Daily design selections use observed source days, never last-known paid data."""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from flask import Flask
from app import apify_trends as paid, daily_topics as daily, tiktok_feed as tk
from app.social_feed import collect, REGIONS


class DailyTest(unittest.TestCase):
    def setUp(self):
        folder=TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        self.now=int(datetime(2026,12,21,16,1,tzinfo=timezone.utc).timestamp())
        self.app=Flask(__name__)
        self.app.config.update(DATA_DIR=self.root,START_SCANNER=False)
        paid.bind_apify(self.app)
        self.worker=self.app.extensions['daily_topics']
        self.db=self.worker.service
        self.client=self.app.test_client()
        self.feed=tk.Feed(self.root)

    @patch('app.pattern_directions.time')
    def test_site_directions(self, clock):
        clock.return_value = self.now
        days = daily.days_at(self.now)
        url = '/api/pattern-directions?site='
        self.assertEqual(self.client.get(url+'ZZ').status_code, 400)
        with closing(self.db.db()) as db, db:
            for i, day in enumerate(days[:3]):
                rows = [dict(hashtag='Floral', rank=5+i, source='topic')]
                if not i:
                    rows.extend([dict(hashtag='#flower',source='video'),dict(hashtag='pixelart',source='topic')])
                db.execute('INSERT INTO daily_topics VALUES (?,?,?,?,?)', (day,'MX','feed','v1',json.dumps(rows)))
        result = self.client.get(url+'MX').json
        self.assertEqual(result['coverage'], 3)
        flowers, pixel = result['cards']
        self.assertEqual((flowers['days'],flowers['gain'],flowers['tags']), (3,1,2))
        self.assertEqual(flowers['signals'], ['rising','steady'])
        self.assertEqual(pixel['signals'], ['new'])
        self.assertFalse(self.client.get(url+'US').json['cards'])
        with closing(self.db.db()) as db, db:
            db.execute('DELETE FROM daily_topics WHERE day != ?', (days[0],))
        self.assertFalse(any(c['signals'] for c in self.client.get(url+'MX').json['cards']))

    def test_local_script_directions(self):
        for name, expected in [('ストライプコーデ','fashion'), ('今年イチバン聴いた歌','music'),
                               ('스트레이키즈','fandom'), ('가요대전','music'),
                               ('nailart','nail art'), ('mariée','bridal'), ('cocina','bakery')]:
            self.assertEqual(paid.design_style(paid.norm(name), [('#', 'invalid')])[0],expected)
        self.assertEqual(paid.norm('coração'), 'coracao')
        self.assertEqual(paid.norm('ｶﾞ'), 'ガ')

    def test_window_and_no_paid_fallback(self):
        days=daily.days_at(self.now)
        self.assertEqual((len(days),days[0],days[-1]),(7,'2026-12-22','2026-12-16'))
        with closing(self.db.db()) as db,db:
            db.execute("INSERT INTO runs(day,site,state,rows) VALUES (?,?,'ok',?)",
                       (days[1],'US',json.dumps([dict(status='ok',country='US',period=7,hashtag='coquette')])))
        with patch.object(daily.time,'time',return_value=self.now):
            req=self.client.get('/api/daily-topics?site=US').json
            self.assertEqual(set(req['sites']),set(REGIONS))
            self.assertFalse(req['cards'])
            self.assertEqual(req['available'],[days[1]])
            self.assertEqual(self.client.get('/api/daily-topics?site=US&date='+days[1]).json['cards'][0]['source'],'apify')
            for query in ['site=XX','date=2026-12-15','date=2026-12-23']:
                self.assertEqual(self.client.get('/api/daily-topics?'+query).status_code,400)

    def test_idle_sync_does_not_take_writer_lock(self):
        self.assertTrue(self.worker.sync(self.now))
        with patch.object(self.db, 'write', side_effect=AssertionError('unexpected write')):
            self.assertTrue(self.worker.sync(self.now))

    def test_busy_writer_defers_without_losing_next_sync(self):
        date = daily.days_at(self.now)[0]
        with closing(self.feed.connect()) as db, db:
            db.execute('INSERT INTO snapshots VALUES (?,?,?,?,?,?,?)',
                       ('batch','topic','US',date,self.now,*tk.pack('topic',dict(TrendingTopics=[dict(Title='snow')]))))
        with self.db.write():
            self.assertFalse(self.worker.sync(self.now))
        self.assertTrue(self.worker.sync(self.now))
        self.assertEqual(self.worker.get('US',date,self.now)['cards'][0]['tag'],'snow')
        with patch.object(self.db, 'write', side_effect=AssertionError('unchanged batch')):
            self.assertTrue(self.worker.sync(self.now))

    def test_feed_and_retention(self):
        date=daily.days_at(self.now)[0]
        with closing(self.feed.connect()) as db,db:
            for kind,doc in [('topic',dict(status_code=231,status_msg='invalid')),
                             ('video',dict(TrendingVideos=[dict(ItemId='7',ItemName='#Christmas',PlayCount=88)]))]:
                db.execute('INSERT INTO snapshots VALUES (?,?,?,?,?,?,?)',
                           (kind,kind,'GB',date,self.now,*tk.pack(kind,doc)))
        with patch.object(paid,'call',side_effect=AssertionError('No paid API allowed')):
            self.worker.sync(self.now)
            with patch.object(daily.zlib,'decompress',side_effect=AssertionError('Redundant read')):
                self.worker.sync(self.now)
            card,=self.worker.get('GB',date,self.now)['cards']
            self.assertEqual((card['group'],card['source'],card['views']),('daily','video',88))
            self.assertIn('圣诞',card['motifs'])
            self.assertIsNone(card['delta'])
            self.assertFalse(self.worker.get('CA',date,self.now)['cards'])
            with self.db.write():
                self.assertFalse(self.worker.sync(self.now+7*86400))
            self.assertTrue(self.worker.sync(self.now+7*86400))
            with closing(self.db.db()) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM daily_topics').fetchone()[0],0)

    def test_public_post_dates(self):
        rows=[dict(title='#kawaii '+str(i),time=self.now-i*86400,
                   url='https://news.google.com/'+str(i),source='TikTok') for i in range(7)]
        with patch('app.social_feed.rss',return_value=rows),patch('time.time',return_value=self.now):
            _,section=collect(('JP','tiktok'))
        (self.root/'social-live.json').write_text(json.dumps({'JP':dict(tiktok=section)}))
        self.worker.sync(self.now)
        for day in daily.days_at(self.now):
            result=self.worker.get('JP',day,self.now)
            card,=result['cards']
            self.assertEqual((card['posts'],card['source'],card['style']),(1,'posts','pastel'))
            self.assertIn('スマホケース',card['phrase'])


if __name__=='__main__':
    unittest.main()
