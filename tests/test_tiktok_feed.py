"""Network-free tests for the public trend snapshot cache."""
from contextlib import closing
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from datetime import datetime, timezone

from flask import Flask
from app import tiktok_feed as tk


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        folder=TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.feed=tk.Feed(folder.name)
        self.root=folder.name
        self.now=int(datetime(2026,12,21,4,30,tzinfo=timezone.utc).timestamp())
        timer=patch.object(tk.time,'time',return_value=self.now)
        timer.start()
        self.addCleanup(timer.stop)
        self.path='data/topic/GB/history/2026-12-21_04-21-17.json'
        self.listing={'siblings':[{'rfilename':self.path}]}

    def test_local_dates_and_path_validation(self):
        paths=[self.path,self.path.replace('21_04-21-17','14_16-00-00'),
               self.path.replace('21_04-21-17','14_15-59-59'),self.path.replace('21_04','22_04'),
               'data/topic/GB/latest.json','../../etc/passwd']
        files=tk.manifest({'siblings':[dict(rfilename=p) for p in paths]},self.now)
        self.assertEqual(list(files),paths[:2])
        self.assertEqual(files[paths[1]][2],'2026-12-15')

    def test_all_rows_repeats_incremental_and_expiration(self):
        rows=[{'Title':'Other #'+str(i)} for i in range(61)]
        rows.append(rows[0])
        with patch.object(tk,'fetch',side_effect=[self.listing,{'TrendingTopics':rows},self.listing,
                                                 OSError(),OSError()]) as fetch:
            self.assertTrue(self.feed.refresh())
            self.assertTrue(self.feed.refresh())
            self.assertEqual(fetch.call_count,3)
            self.assertFalse(self.feed.refresh())
        self.assertEqual(self.feed.read('GB','topic')['items'],rows)
        with patch.object(tk.time,'time',return_value=self.now+7*86400),patch.object(tk,'fetch',side_effect=OSError()):
            self.assertFalse(self.feed.refresh())
            self.assertEqual(self.feed.read('GB','topic')['items'],[])
            with closing(self.feed.connect()) as db:
                self.assertEqual(db.execute('select count(*) from snapshots').fetchone()[0],0)

    def test_snapshot_switch_and_source_error(self):
        old=self.path.replace('04-21-17','02-21-17')
        self.listing['siblings'].append({'rfilename':old})
        def fetch(url):
            if '/api/' in url:
                return self.listing
            if url.endswith(old):
                return {'TrendingTopics':[{'Title':'Earlier'}]}
            return {'status_code':231,'status_msg':'Unavailable'}
        with patch.object(tk,'fetch',side_effect=fetch):
            self.assertTrue(self.feed.refresh())
        app=Flask(__name__)
        app.config.update(DATA_DIR=self.root,START_SCANNER=False)
        tk.bind_tiktok_feed(app)
        client=app.test_client()
        url='/api/tiktok-feed?site=GB&kind=topic'
        result=client.get(url).json
        self.assertEqual(result['items'][0]['Title'],'Earlier')
        newest=result['batches'][result['date']][0]
        self.assertTrue(newest['error'])
        self.assertEqual(client.get(url+'&stamp='+str(newest['stamp'])).json['items'],[])
        for extra in ['&date=2000-01-02','&stamp=abc','&stamp=123']:
            self.assertEqual(client.get(url+extra).status_code,400)
        self.assertEqual(client.get('/api/tiktok-feed?site=ZZ').status_code,400)

    def test_bundle_revalidation_and_rollover(self):
        app=Flask(__name__)
        app.config.update(DATA_DIR=self.root,START_SCANNER=False)
        tk.bind_tiktok_feed(app)
        client=app.test_client()
        url='/api/tiktok-feed/latest'
        first=client.get(url)
        headers={'If-None-Match':first.headers['ETag']}
        self.assertEqual(client.get(url,headers=headers).status_code,304)
        with patch.object(tk,'fetch',side_effect=[self.listing,{'TrendingTopics':[{'Title':'new'}]}]):
            self.feed.refresh()
        changed=client.get(url,headers=headers)
        self.assertEqual(changed.status_code,200)
        self.assertEqual(changed.json[0]['items'][0]['Title'],'new')
        headers['If-None-Match']=changed.headers['ETag']
        with patch.object(tk.Feed,'connect',side_effect=AssertionError('unnecessary database access')):
            self.assertEqual(client.get(url,headers=headers).status_code,304)
        with patch.object(tk.time,'time',return_value=self.now+86400*7):
            self.assertEqual(client.get(url,headers=headers).json,[])

    def test_creator_videos_intact(self):
        import zlib,json
        rows=[{'ProfileVideoList':[{'ItemId':str(i)} for i in range(6)]}]
        n,blob=tk.pack('creator',{'TrendingCreators':rows})
        self.assertEqual(n,1)
        self.assertEqual(json.loads(zlib.decompress(blob)),rows)
        with self.assertRaises(ValueError):
            tk.pack('video',{})


if __name__=='__main__':
    unittest.main()
