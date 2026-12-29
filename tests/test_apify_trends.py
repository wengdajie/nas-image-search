"""Offline regression checks. No Apify credentials, network, or real gallery needed."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor

from app import apify_trends as feed, create_app


def sample(tag, values=(1,2,3,4,5,6,7)):
    return dict(country='US',period=7,status='ok',hashtag=tag,
                popularityCurve=[dict(date=f'2026-12-{n:02}',value=v) for n,v in enumerate(values,1)])


LIMITS = dict(monthlyUsageCycle=dict(startAt='2026-12-20',endAt='2027-01-19'),
              limits=dict(maxMonthlyUsageUsd=5),current=dict(monthlyUsageUsd=0))


class TestTrends(unittest.TestCase):
    def setUp(self):
        td=tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root=Path(td.name)
        self.service=feed.Trends(self.root)

    def test_direction_and_tag_union(self):
        rows=[sample('iPhone-17 Pro Max'),sample('coquette'),sample('Naruto',(9,8,7,6,5,4,2)),
              sample('meme',(2,)*7),sample('y2k',(1,2,3)),sample('travel'),sample('Coquette'),
              dict(sample('s25ultra'),country='JP')]
        items=feed.analyze(rows,'US',feed.DEFAULTS,dict(motifs=[dict(image='bow',tags=['蝴蝶结'])]))
        self.assertEqual([x['group'] for x in items].count('rising'),2)
        self.assertEqual(len(items),6)
        self.assertEqual(items[0]['phrase'],'iphone 17 pro max coquette phone case')
        self.assertEqual(items[0]['pics'],['bow'])
        self.assertEqual(items[1]['delta'],3)
        self.assertTrue(all('phrase' not in x for x in items if x['group']!='rising'))
        self.assertEqual(sum(x['group']=='watch' for x in items),3)

    def test_concurrent_reservations_and_limits(self):
        today='2026-12-20'
        with ThreadPoolExecutor(3) as pool:
            self.assertEqual(sum(pool.map(lambda _:self.service.reserve(today,'US',LIMITS),range(5))),1)
        for s in ('DE','BR','CA'):
            self.assertTrue(self.service.reserve(today,s,LIMITS))
        self.assertFalse(self.service.reserve(today,'MX',LIMITS))
        self.assertFalse(self.service.reserve('2026-12-21','US',dict(LIMITS,current=dict(monthlyUsageUsd=4.89))))
        self.assertFalse(self.service.reserve('2027-01-20','US',LIMITS))
        with patch.object(feed,'BUDGET',4*feed.CAP):
            self.assertFalse(self.service.reserve('2026-12-21','MX',LIMITS))

    def test_timeout_never_reposts_and_keeps_cache(self):
        self.service.save(dict(feed.DEFAULTS,sites=['US']))
        self.service.reserve('2026-12-20','US',LIMITS)
        self.service.update('2026-12-20','US','ok',rows=[sample('coquette')])
        def provider(token,path,body=None):
            if path=='users/me/limits':
                return dict(data=LIMITS)
            self.assertIn('maxTotalChargeUsd=0.036',path)
            self.assertEqual(body['countries'],['US'])
            self.assertLessEqual(body['maxItems'],50)
            raise TimeoutError
        self.service.secret.write_text('mock')
        with patch.object(feed,'call',side_effect=provider) as api,patch.object(feed,'day',return_value='2026-12-21'):
            self.service.refresh()
            self.service.refresh()
            result=self.service.snapshot('US',{})
            self.assertEqual(api.call_count,2)
            self.assertEqual(result['date'],'2026-12-20')
            self.assertEqual(result['state'],'unknown')

    def test_over_cap_only_checks_once_and_finishes_running_jobs(self):
        self.service.secret.write_text('mock')
        self.service.reserve('2026-12-21','BR',LIMITS)
        self.service.update('2026-12-21','BR','running','existing')
        def provider(token, path, body=None):
            self.assertIsNone(body)
            if path=='users/me/limits':
                return dict(data=dict(LIMITS,limits=dict(maxMonthlyUsageUsd=8)))
            self.assertIn('actor-runs/existing',path)
            return dict(data=dict(status='RUNNING'))
        with patch.object(feed,'call',side_effect=provider) as api,patch.object(feed,'day',return_value='2026-12-21'):
            self.service.refresh()
            self.assertEqual(api.call_count,2)
            self.assertEqual(self.service.budget()['reserved'],.036)

    def test_admin_and_home(self):
        (self.root/'library').mkdir()
        app=create_app(dict(LIBRARY_ROOT=self.root/'library',DATA_DIR=self.root/'data',START_SCANNER=False,
                            ADMIN_USERNAME='manager',ADMIN_PASSWORD='test',THUMBNAIL_DIR=self.root/'thumb'))
        app.testing=True
        client=app.test_client()
        url='/api/admin/apify'
        self.assertEqual(client.get(url).status_code,401)
        user=client.post('/api/account/register',json=dict(username='testmember',password='x'))
        self.assertEqual(user.status_code,201)
        self.assertEqual(client.get(url).status_code,403)
        admin=app.test_client()
        response=admin.post('/api/account/login',json=dict(username='manager',password='test'))
        headers={'X-NAS-CSRF':response.json['csrf']}
        self.assertEqual(admin.post(url,json=feed.DEFAULTS).status_code,403)
        self.assertEqual(admin.post(url,headers=headers,json=dict(feed.DEFAULTS,sites=['GB'])).status_code,400)
        response=admin.post(url,headers=headers,json=dict(feed.DEFAULTS,styles='test=蝴蝶结'))
        self.assertEqual(response.status_code,200)
        self.assertNotIn('token',response.json)
        full = client.get('/api/operations?market=GB').json
        self.assertEqual(len(full['apify']),4)
        with patch.object(feed.Trends,'board',side_effect=AssertionError('unused on homepage')):
            home = client.get('/api/operations?market=GB&view=home').json
        self.assertEqual(home['apify'],[])
        self.assertEqual(home['patterns'],full['patterns'])


if __name__=='__main__':
    unittest.main()
