"""Offline checks for the dashboard and compact TikTok API."""
from contextlib import closing
import gzip
import json
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from flask import Flask
from app import market_live as market, tiktok_feed as tk


def quote_row(name, *prices):
    cells = [name, *prices, '0', '2026/12/21', '18:25:37']
    return ('<tr>' + ''.join('<td>' + v + '</td>' for v in cells) + '</tr>').encode()


class MarketTest(unittest.TestCase):
    def test_midpoints_and_daily(self):
        raw = (quote_row('美元', '700', '675', '704', '710') +
               quote_row('巴西雷亚尔', '', '120', '', '130') +
               quote_row('欧元', 'bad', '', '110', ''))
        rates = market.quotes(raw)
        self.assertEqual(set(rates), {'USD', 'BRL'})
        self.assertAlmostEqual(rates['USD']['value'], 7.02)
        self.assertEqual(rates['BRL']['value'], 1.25)
        self.assertEqual(rates['BRL']['source'], '现钞')
        old = {'rates': {'USD': dict(rates['USD'], time=1, value=7)}}
        fallback = {'base_code': 'CNY', 'rates': {'EUR': .125, 'USD': .15, 'JPY': 0},
                    'time_last_update_unix': 1000}
        with patch.object(market, 'fetch', side_effect=[raw, json.dumps(fallback)]):
            fresh = market.update_rates(old)
        self.assertEqual(fresh['rates']['EUR']['value'], 8)
        self.assertEqual(fresh['rates']['USD']['source'], '现汇')
        self.assertGreater(fresh['rates']['USD']['change'], 0)
        with patch.object(market, 'fetch', side_effect=TimeoutError):
            self.assertEqual(market.update_rates(fresh)['rates'], fresh['rates'])

    def test_news_and_outage(self):
        for title, kind in [('Honor Play11m goes official', '发布报道'),
                            ('OPPO A7 Ultra 手机将于12月24日发布', '新品预告'),
                            ('Redmi Note 18 series leaks', '爆料待核实')]:
            self.assertEqual(market.classify(dict(title=title))['kind'], kind)
        self.assertIsNone(market.classify(dict(title='Samsung Galaxy Tab launches')))
        now = int(time.time())
        story = dict(title='荣耀手机发布', time=now, url='story')
        with patch.object(market, 'rss', return_value=[story, dict(story, url='old', time=now-91*86400)]):
            fresh = market.update_phones({})
        self.assertEqual(len(fresh['items']), 1)
        with patch.object(market, 'rss', side_effect=TimeoutError):
            cached = market.update_phones(fresh)
        self.assertFalse(cached['active'])
        self.assertEqual(cached['updated'], fresh['updated'])
        self.assertEqual(cached['items'], fresh['items'])


class BundleTest(unittest.TestCase):
    def test_bundle_and_lazy_details(self):
        with TemporaryDirectory() as root:
            app = Flask(__name__)
            app.config.update(DATA_DIR=root, START_SCANNER=False)
            tk.bind_tiktok_feed(app)
            client = app.test_client()
            feed = tk.Feed(root)
            self.assertEqual(client.get('/api/tiktok-feed/latest').get_json(), [])
            now = int(time.time())
            today = tk.window(now)[0]
            video = dict(ItemId='1', CoverOrigin=['cover', 'extra'])
            creator = dict(UniqueId='a', ProfileVideoList=[video])
            with closing(feed.connect()) as db, db:
                for kind, site, doc in [
                    ('creator', 'US', dict(TrendingCreators=[creator, creator])),
                    ('topic', 'MX', dict(status_code=231, status_msg='The request param is invalid'))
                ]:
                    db.execute('INSERT INTO snapshots VALUES (?,?,?,?,?,?,?)',
                               (kind, kind, site, today, now, *tk.pack(kind, doc)))
            result = client.get('/api/tiktok-feed/latest', headers={'Accept-Encoding':'gzip'})
            self.assertEqual(result.headers['Content-Encoding'], 'gzip')
            groups = {r['site']: r for r in json.loads(gzip.decompress(result.data))}
            self.assertTrue(groups['MX']['batches'][today][0]['error'])
            self.assertEqual(groups['MX']['items'], [])
            url = '/api/tiktok-feed?site=US&kind=creator'
            summary = client.get(url+'&compact=1').get_json()['items']
            self.assertEqual(summary, groups['US']['items'])
            self.assertEqual(summary, [dict(UniqueId='a', CoverOrigin=['cover'])]*2)
            self.assertEqual(client.get(url+'&creator=1').get_json()['items'], [creator])
            self.assertEqual(client.get(url+'&creator=-1').status_code, 400)
            self.assertEqual(client.get(url).get_json()['items'], [creator]*2)


if __name__ == '__main__':
    unittest.main()
