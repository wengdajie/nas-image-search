from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
from threading import Event
from unittest.mock import patch
from zipfile import ZipFile
from PIL import Image
from app import create_app
from app.ai_provider import ProviderError
import json

with TemporaryDirectory() as tmp:
    root=Path(tmp)
    share=root/'share'; share.mkdir()
    app=create_app(dict(LIBRARY_ROOT=share,DATA_DIR=root/'data',START_SCANNER=False))
    client=app.test_client()
    session=client.post('/api/account/login',json=dict(username='admin',password='adminadmin')).json
    csrf={'X-NAS-CSRF':session['csrf']}
    cfg=client.get('/api/admin/ai').json
    endpoint = '/api/ai/mockup-score'
    assert client.post(endpoint).status_code == 403
    assert client.post(endpoint, headers=csrf).status_code == 409
    assert client.post('/api/admin/ai',json=dict(node=cfg['node'],folders=cfg['folders'],token='test-only'),headers=csrf).status_code==200
    options = client.get(endpoint).json
    model = options['models'][0]
    assert options['configured'] and sum(options['weights'].values()) == 100
    def preview(color):
        buf=BytesIO()
        Image.new('RGB',(50,80),color).save(buf,'PNG')
        buf.seek(0)
        return buf, 'sample.png'
    assert client.post('/api/catalog/templates', headers=csrf, data=dict(
        templates=[preview('blue'),preview('red')], x='0', y='0', width='100', height='100',
        radius='0', layer='back', fit='cover')).status_code==201
    ids=[str(t['id']) for t in client.get('/api/catalog').json['templates']]
    prompts='/api/admin/studio-prompts'
    assert client.post(prompts,headers=csrf,json={'score':'','product':'a'}).status_code==400
    assert client.post(prompts,headers=csrf,json={'score':'关注色温','product':'窗边静物'}).status_code==200
    assert client.get(prompts).json['values']['score']=='关注色温'
    def score(items):
        return client.post(endpoint,headers=csrf,data=dict(model=model,art=preview('white'),
                           ids=items,renders=[preview('green') for i in items]))
    answer=dict(motif='绿叶',style='清新',audience='通勤',items=[
        dict(index=i,color=90,style=80,layout=70,audience=60,reason='冷色协调',suggestion='降低饱和度') for i in (2,1)])
    with patch('app.mockup_review.ask',return_value=json.dumps(answer)) as ask_score:
        assert score(ids*3).status_code==400 and score(ids[:1]*2).status_code==400
        assert score(['9999']).status_code==409 and not ask_score.called
        result=score(ids)
        assert result.status_code==200 and result.json['items'][0]['id']==int(ids[1])
        assert result.json['items'][0]['score']==79 and ask_score.call_args.args[4].startswith('data:image/jpeg;base64,')
        assert client.post('/api/catalog/straps',headers=csrf,data=dict(
            images=preview('orange'),name='橙色挂绳',mode='overlay')).status_code==400
        assert client.post('/api/catalog/straps',headers=csrf,data=dict(
            images=preview('orange'),name='橙色挂绳',mode='side',audience='女性')).status_code==200
        strap = str(client.get('/api/catalog').json['straps'][0]['id'])
        def combinations(accessories, versions):
            return client.post(endpoint,headers=csrf,data=dict(model=model,art=preview('white'),ids=ids[:1]*2,
                               straps=accessories, versions=versions, renders=[preview('blue'),preview('red')]))
        assert combinations(['0',strap],['1-0','1-2']).status_code==409
        assert combinations([strap,strap],['1-1','1-1']).status_code==400
        combo = combinations(['0',strap],['1-0','1-1'])
        assert combo.status_code==200 and [r['strap_id'] for r in combo.json['items']]==[int(strap),0]
        assert json.loads(ask_score.call_args.args[3])[1]['strap']=='橙色挂绳'
        assert json.loads(ask_score.call_args.args[3])[1]['audience']=='女性'
        assert '关注色温' in ask_score.call_args.args[5]
        answer['items'][0]['color']=110
        ask_score.return_value=json.dumps(answer)
        assert score(ids).status_code==502
    seed=json.loads(Path('app/ai_models_seed.json').read_text('utf8'))
    seed['test-model']=dict(type='draw',maintenance=False,sizes=['1K','2K'],credits=10)
    def synced():
        for _ in range(160):
            state=client.get('/api/ai/workflows').json
            if not state['model_status']['running']:return state
            sleep(.02)
        raise AssertionError('sync still pending')
    with patch('app.ai_models.fetch_models',return_value=seed):
        assert client.post('/api/admin/ai/models/sync',headers=csrf).status_code==202
        updated=synced()
        assert 'test-model' in updated['draw'] and updated['model_status']['updated']
    with patch('app.ai_models.fetch_models',side_effect=OSError()):
        client.post('/api/admin/ai/models/sync',headers=csrf)
        partial=synced()
        assert 'test-model' in partial['draw'] and partial['model_status']['error']

    raster=BytesIO()
    Image.new('RGB',(90,160),'blue').save(raster,'PNG')
    png=raster.getvalue()
    def submit(*names):
        response=client.post('/api/ai/jobs',data={'tool':'lineart','images':[(BytesIO(png),n) for n in names]},headers=csrf)
        assert response.status_code==202,response.json
        return response.json['id']
    def get(id,wait=True):
        for _ in range(160):
            row=next(row for row in client.get('/api/ai/jobs').json['jobs'] if row['id']==id)
            if not wait or row['state'] not in ('running','queued'):return row
            sleep(.03)
        raise AssertionError(row)
    with patch('app.ai_workflows.ask',return_value='红花') as vision, \
         patch('app.ai_workflows.draw',return_value=['stub']) as generate, \
         patch('app.ai_workflows.image_result',return_value=(png,'.png')):
        r=client.post('/api/ai/jobs',headers=csrf,data=dict(tool='t2i',product='1',ratio='9:16',
                       images=[preview('red'),preview('blue')]))
        assert r.status_code==202, r.json
        job=get(r.json['id'])
        assert job['state']=='done' and vision.call_count==1,job
        args=generate.call_args.args
        assert '窗边静物' in args[3] and '红花' in args[3] and len(args[4])==2 and args[5]=='1:1'
        status=client.get('/api/ai/jobs/'+job['id']+'/status').json
        with client.get(status['url']) as result:
            assert Image.open(BytesIO(result.data)).size==(160,160)
    with patch('app.ai_workflows.draw',side_effect=[['one'],ProviderError('one rejected'),['three']]) as draw, \
         patch('app.ai_workflows.image_result',return_value=(png,'.png')):
        batch=submit('one.png','two.png','three.png')
        job=get(batch)
        assert job['state']=='partial' and job['done']==2 and draw.call_count==3
        assert [item['state'] for item in job['entries']]==['done','error','done']
        with client.get(f'/api/ai/jobs/{batch}/archive') as response:
            assert response.status_code==200
            with ZipFile(BytesIO(response.data)) as archive:
                assert len(archive.namelist())==2 and archive.testzip() is None
        member=app.test_client()
        member.post('/api/account/register',json=dict(username='worker',password='x'))
        assert member.get(f'/api/ai/jobs/{batch}/archive').status_code==404

    with patch('app.ai_workflows.ask',side_effect=['蓝绿色','Teal & White Phone Case']):
        response=client.post('/api/ai/jobs',data=dict(tool='titles',images=(BytesIO(png),'case.png')),
                             headers=csrf)
        assert response.status_code==202,response.json
        title_id=response.json['id']
        assert get(title_id)['state']=='done'
        title_path=f'/api/ai/jobs/{title_id}/titles'
        assert client.get(title_path).json['rows']==[['case.png','蓝绿色','蓝绿色','Teal & White Phone Case']]
        assert member.get(title_path).status_code==404

    form_rows=[dict(name='a.png',qty='2',unit='pcs',product='Phone Case',selling_point='Slim shell'),
               dict(name='b.png',product='Tablet Cover',selling_point='Folding stand')]
    with patch('app.ai_workflows.ask',side_effect=['Floral, floral, blossom','Wave']) as vision:
        resp=client.post('/api/ai/jobs',data=dict(tool='titles',stage='vision',rows=json.dumps(form_rows),
                         images=[(BytesIO(png),'a.png'),(BytesIO(png),'b.png')]),headers=csrf)
        assert resp.status_code==202,resp.json
        recognized=get(resp.json['id'])
        assert not recognized['artifacts'] and vision.call_count==2
        first,second=(entry['values'] for entry in recognized['entries'])
        assert first['basic']=='2 pcs Phone Case Slim shell Floral, blossom Pattern'
        assert second['basic']=='Tablet Cover Folding stand Wave Pattern'
    with patch('app.ai_workflows.ask',side_effect=['Optimized A','Optimized B']) as optimize:
        row_payload=[dict(first,name='a.png'),dict(second,name='b.png')]
        resp=client.post('/api/ai/jobs',data=dict(tool='titles',stage='optimize',rows=json.dumps(row_payload)),headers=csrf)
        assert resp.status_code==202,resp.json
        job=get(resp.json['id'])
        assert job['artifacts'][0]['name'].endswith('.xlsx')
        assert [entry['values']['optimized'] for entry in job['entries']]==['Optimized A','Optimized B']
        assert 'Slim shell' in optimize.call_args_list[0].args[3]
        assert 'Folding stand' in optimize.call_args_list[1].args[3]
        assert all(call.args[4] is None for call in optimize.call_args_list)
    assert client.post('/api/admin/ai',json=dict(node=cfg['node'],folders=cfg['folders'],token=''),headers=csrf).status_code==200
    with patch('app.ai_workflows.ask') as provider:
        resp=client.post('/api/ai/jobs',data=dict(tool='titles',stage='export',rows=json.dumps(row_payload)),headers=csrf)
        assert resp.status_code==202,resp.json
        assert get(resp.json['id'])['artifacts'] and not provider.called
    assert client.post('/api/admin/ai',json=dict(node=cfg['node'],folders=cfg['folders'],token='test-only'),headers=csrf).status_code==200

    waiting=Event(); release=Event()
    def slow(*args):
        waiting.set()
        assert release.wait(5)
        return ['done']
    with patch('app.ai_workflows.draw',side_effect=slow) as draw,patch('app.ai_workflows.image_result',return_value=(png,'.png')):
        running=submit('a.png','b.png')
        assert waiting.wait(4)
        cancelled=submit('c.png')
        for job in (cancelled,running):
            assert client.post(f'/api/ai/jobs/{job}/stop',headers=csrf).status_code==200
        release.set()
        assert get(running)['state']=='cancelled' and len(get(running)['artifacts'])==1
        assert get(cancelled)['state']=='cancelled' and get(cancelled)['artifacts']==[]
        assert draw.call_count==1
print('Model synchronization, fallback, per-file isolation, ZIP access, queued cancellation, and stop-after-current passed')
