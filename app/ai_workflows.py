"""Run the desktop AI workflows and archive each completed result."""
import base64
import io
import json
import os
import re
import secrets
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from threading import BoundedSemaphore
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

from flask import jsonify, request, send_file, session
from PIL import Image, ImageOps

from .ai_provider import API_NODES, RATIOS, ask, draw, image_result
from .library import open_scoped_file

PROMPTS = json.loads(Path(__file__).with_name('ai_prompts.json').read_text(encoding='utf8'))
TOOLS = dict(t2i='文生图专业版',titles='批量图生标题',fission='AI 裂变',alphabet='AI 风格化字母',
             pattern='POD 图案提取',lineart='黑白线条画')
DRAW_MODELS = ('gpt-image-2','gpt-image-2-vip','nano-banana','nano-banana-pro','nano-banana-2')
CHAT_MODELS = ('gpt-6.1-sol','gpt-5.5','gemini-3-flash-preview','gemini-3.1-pro-preview')
FISSION_NAMES = dict(zip(PROMPTS['fission']['modes'],('仅提示词','参考图重绘','替换主体','姿态变化','表情变化','季节变化','情侣套系','多联画')))
ARCHIVE_TZ = timezone(timedelta(hours=8))
XL_TYPE = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
TRANSPARENT_LETTER = " BACKGROUND OVERRIDE: transparent background, true alpha transparency, isolated letter and its original decorations only. No white or colored backdrop, no paper rectangle, no checkerboard pattern, no cast shadow outside the artwork. Preserve internal watercolor texture and soft edges. Output PNG with transparent background."
TITLE_FIELDS = ('product','selling_point','qty','scene','traffic','audience','longtail')


def xlsx(rows):
    """Write inline strings so titles remain text even if they resemble formulas."""
    book = io.BytesIO()
    types = 'http://schemas.openxmlformats.org/package/2006/content-types'
    rel = 'http://schemas.openxmlformats.org/package/2006/relationships'
    doc = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
    ss = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
    sheet = []
    for i,row in enumerate(rows,1):
        cells = []
        for j,text in enumerate(row):
            value = escape(re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]','',str(text))[:32767])
            cells.append(f'<c r="{chr(65+j)}{i}" t="inlineStr"><is><t xml:space="preserve">{value}</t></is></c>')
        sheet.append(f'<row r="{i}">{"".join(cells)}</row>')
    with ZipFile(book,'w',ZIP_DEFLATED) as package:
        package.writestr('[Content_Types].xml',f'<Types xmlns="{types}"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>')
        package.writestr('_rels/.rels',f'<Relationships xmlns="{rel}"><Relationship Id="rId1" Type="{doc}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        package.writestr('xl/workbook.xml',f'<workbook xmlns="{ss}" xmlns:r="{doc}"><sheets><sheet name="标题" sheetId="1" r:id="rId1"/></sheets></workbook>')
        package.writestr('xl/_rels/workbook.xml.rels',f'<Relationships xmlns="{rel}"><Relationship Id="rId1" Type="{doc}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        package.writestr('xl/worksheets/sheet1.xml',f'<worksheet xmlns="{ss}"><sheetData>{"".join(sheet)}</sheetData></worksheet>')
    return book.getvalue()


def reference_image(path, side=1536):
    try:
        with Image.open(path, formats=('PNG','JPEG','WEBP','GIF','TIFF','BMP')) as source:
            if source.width * source.height > 32_000_000:
                raise ValueError('参考图不能超过 3200 万像素')
            image = ImageOps.exif_transpose(source)
            image.thumbnail((side,side))
            memory = io.BytesIO()
            image.convert('RGBA').save(memory,format='PNG')
    except (OSError,Image.DecompressionBombError):
        raise ValueError('参考图格式无效。请使用 PNG、JPG、WebP 或 TIFF。') from None
    return 'data:image/png;base64,'+base64.b64encode(memory.getvalue()).decode()


def task_options(data):
    options = {key:data.get(key,'').strip() for key in ('prompt',*TITLE_FIELDS)}
    if any(len(value)>30000 for value in options.values()):
        raise ValueError('任务输入过长')
    selections = {
        'draw_model':(DRAW_MODELS,'gpt-image-2'), 'chat_model':(CHAT_MODELS,'gpt-6.1-sol'),
        'ratio':(RATIOS,'1:1'), 'image_size':(('1K','2K','4K'),'1K'),
        'platform':(PROMPTS['title']['platforms'],'TEMU'), 'mode':(FISSION_NAMES,'prompt_only'),
        'extraction':(PROMPTS['pattern'],next(iter(PROMPTS['pattern']))),
        'style':(PROMPTS['alphabet']['styles'],'flat'),
    }
    for key,(allowed,default) in selections.items():
        options[key] = data.get(key,default)
        if options[key] not in allowed:
            raise ValueError('请选择有效的模型、画幅及工作流选项')
    options.update(transparent=data.get('transparent')=='yes',
                   letters=list(dict.fromkeys(re.findall('[A-Z]',data.get('letters','A').upper()))),
                   count=int(data.get('count','1')))
    if not 1 <= options['count'] <= 8:
        raise ValueError('每张图片可生成 1 至 8 个变体')
    return options


def run_tool(tool, form, inputs, ask_model, produce, save_table):
    prompt = form['prompt']
    if tool == 't2i':
        produce('生成',prompt,[reference_image(path) for _,path in inputs])
        yield
        return
    if tool == 'titles':
        columns = [('文件名','识别关键词','基础标题','优化标题')]
        for name,path in inputs:
            vision = ask_model(PROMPTS['title']['vision'],reference_image(path,1024)).strip('"').replace('。','')
            platform = form['platform']
            title = ' '.join(value for value in (form['product'],vision,form['selling_point'],form['qty']) if value)
            values = dict(platform=platform,output_language='Brazilian Portuguese' if platform=='Mercado Livre Brazil' else 'English',
                          platform_rule=PROMPTS['title']['platforms'][platform],title=title,pattern=vision,
                          **{key:form[key] for key in TITLE_FIELDS})
            optimize = re.sub(r'\{([a-z_]+)\}',lambda m: (values[m[1]] or 'Not provided') if m[1] in values else m[0],
                              PROMPTS['title']['optimize'])
            columns.append((name,vision,title,ask_model(optimize).strip('"')))
            save_table(xlsx(columns))
            yield
        return
    if tool == 'alphabet':
        ref = reference_image(inputs[0][1])
        description = prompt or ask_model(PROMPTS['alphabet']['analysis'],ref)
        for letter in form['letters']:
            final = (f"Typography design of a large capital letter '{letter}'. The letter is designed in the following style: "
                     f"{description}. The subject is strictly the letter '{letter}', ensure the shape is correct and legible. "
                     + PROMPTS['alphabet']['styles'][form['style']])
            final += (" Match the supplied reference artwork: preserve its lettering anatomy, medium, texture, palette, ornament density, placement and negative space. Change ONLY the character; do not embellish with extra flowers, foliage or flourishes. Rendering mode does not override the reference palette or decorative density.")
            if form['transparent']:
                final = final.replace('isolated on a plain background.','') + TRANSPARENT_LETTER
            produce(letter,final,[ref],'1K')
            yield
        return
    for serial,(name,path) in enumerate(inputs,1):
        ref = reference_image(path)
        stem = re.sub(r'[^\w .-]','_',Path(name).stem)[:75].strip(' .') or '图案'
        stem = f'{serial:02d}-{stem}'
        if tool == 'fission':
            mode = form['mode']
            description = prompt or ask_model('Analyze.',reference_image(path,1024),PROMPTS['fission']['analysis'])
            if not prompt:
                try:
                    parsed = json.loads(re.sub(r'^\s*\x60{3}(?:json)?\s*|\s*\x60{3}\s*$','',description))
                    description = parsed.get('image_prompt') or description
                except (ValueError,AttributeError):
                    pass
            for index in range(form['count']):
                final = PROMPTS['fission']['modes'][mode][index].replace('NASTOTAL',str(form['count'])).replace('NASBASEPROMPT',description)
                attached = mode == 'reference_recreate'
                final += ('\nGenerate the requested artwork using the attached source image as reference.' if attached
                          else '\nCreate and return the finished image now using the description above.')
                if form['transparent']:
                    final += '\n'+PROMPTS['fission']['transparent']
                produce(f'{stem}-{index+1:02d}',final,[ref] if attached else [])
                yield
        else:
            final = prompt or (PROMPTS['lineart'] if tool=='lineart' else PROMPTS['pattern'][form['extraction']]['prompt'])
            produce(stem,final,[ref],'2K' if tool=='pattern' else '1K')
            yield


def bind_ai_workflows(app, library):
    root_config = app.config.get('AI_ARCHIVE_ROOT')
    root = Path(root_config or library.db_path.parent/'ai-archives')
    if not root_config:
        root.mkdir(exist_ok=True)
    root = root.resolve()
    stages = library.db_path.parent/'ai-staging'
    stages.mkdir(exist_ok=True)
    slots = BoundedSemaphore(4)
    pool = ThreadPoolExecutor(max_workers=1,thread_name_prefix='gallery-ai')
    with closing(library.connect()) as db, db:
        db.executescript("""
          CREATE TABLE IF NOT EXISTS ai_settings (id INTEGER PRIMARY KEY, token TEXT NOT NULL, node TEXT NOT NULL, folders TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS ai_jobs (id TEXT PRIMARY KEY, user TEXT NOT NULL, tool TEXT NOT NULL,
            state TEXT NOT NULL, done INTEGER NOT NULL, total INTEGER NOT NULL, artifacts TEXT NOT NULL,
            problem TEXT NOT NULL, created INTEGER NOT NULL);
          CREATE INDEX IF NOT EXISTS ai_jobs_owner ON ai_jobs(user,created DESC);
        """)
        db.execute('INSERT OR IGNORE INTO ai_settings VALUES (1,?,?,?)',('',API_NODES[0],json.dumps(TOOLS)))
        db.execute("UPDATE ai_jobs SET state='error',problem='容器曾重启。已存档的文件可继续下载。' WHERE state IN ('queued','running')")

    def config():
        with closing(library.connect()) as db:
            return db.execute('SELECT token,node,folders FROM ai_settings WHERE id=1').fetchone()

    def normalize_path(value):
        path = PurePosixPath(value)
        if path.is_absolute():
            source = PurePosixPath(app.config.get('AI_ARCHIVE_SOURCE_ID') or '/ai-archives')
            if not path.is_relative_to(source) or '..' in path.parts:
                raise ValueError('绝对路径必须在已挂载的 AI 存档目录内')
            value = path.relative_to(source).as_posix()
        relative = library._normalize(value)
        target = root/relative
        if not target.resolve().is_relative_to(root):
            raise ValueError('存档路径超出了 AI 存档目录')
        return relative,target

    def update(job,state,done,outputs,problem=''):
        with closing(library.connect()) as db, db:
            db.execute('UPDATE ai_jobs SET state=?,done=?,artifacts=?,problem=? WHERE id=?',
                       (state,done,json.dumps(outputs,ensure_ascii=False),problem,job))

    def run(job,tool,form,inputs,staging,cfg,directory):
        outputs = []
        done = 0
        node,key = cfg['node'],cfg['token']

        def archive(name,payload):
            path = directory/name
            if not path.resolve().is_relative_to(root):
                raise ValueError('存档路径无效')
            with tempfile.NamedTemporaryFile(dir=directory,prefix='.ai-',delete=False) as temp:
                temporary = Path(temp.name)
            try:
                temporary.write_bytes(payload)
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
            relative = path.relative_to(root).as_posix()
            if relative not in outputs:
                outputs.append(relative)
            update(job,'running',done,outputs)

        def produce(stem,prompt,refs,force_size=None):
            sources = draw(node,key,form['draw_model'],prompt,refs,form['ratio'],
                           force_size or form['image_size'],form['transparent'])
            for index,source in enumerate(sources,1):
                data,suffix = image_result(source)
                archive(f'{stem}-{job[:10]}-{index:02d}{suffix}',data)

        def ask_model(text,ref=None,system=None):
            return ask(node,key,form['chat_model'],text,ref,system)

        try:
            update(job,'running',0,outputs)
            for _ in run_tool(tool,form,inputs,ask_model,produce,lambda payload:archive(f'商品标题-{job[:10]}.xlsx',payload)):
                done += 1
                update(job,'running',done,outputs)
            update(job,'done',done,outputs)
        except (ValueError,OSError) as error:
            problem = str(error) if isinstance(error,ValueError) else '存档读写失败，请检查目录权限或剩余空间。'
            update(job,'error',done,outputs,problem)
        except Exception:
            app.logger.exception('AI workflow failure')
            update(job,'error',done,outputs,'任务中断，请查看容器日志。')
        finally:
            shutil.rmtree(staging,ignore_errors=True)
            slots.release()

    @app.get('/api/ai/workflows')
    def workflows():
        return jsonify(tools=TOOLS,draw=DRAW_MODELS,chat=CHAT_MODELS,ratios=list(RATIOS),configured=bool(config()['token']),
                       presets=PROMPTS['t2i'],fission=FISSION_NAMES,patterns={key:d['label'] for key,d in PROMPTS['pattern'].items()},
                       platforms=list(PROMPTS['title']['platforms']))

    @app.route('/api/admin/ai',methods=['GET','POST'])
    def ai_settings():
        if request.method == 'POST':
            data = request.get_json(silent=True)
            if not isinstance(data,dict) or data.get('node') not in API_NODES or not isinstance(data.get('folders'),dict):
                return jsonify(error='请选择接口并填写六项存档路径'),400
            token = data.get('token')
            if token is not None and (not isinstance(token,str) or len(token)>4096 or
                                      (token and (not token.isascii() or not token.isprintable()))):
                return jsonify(error='API Key 格式无效'),400
            try:
                paths = {}
                for tool in TOOLS:
                    value = data['folders'].get(tool)
                    if not isinstance(value,str) or not value.strip():
                        raise ValueError('请填写六项存档路径')
                    relative,target = normalize_path(value.strip())
                    target.mkdir(parents=True,exist_ok=True)
                    if not os.access(target,os.W_OK|os.X_OK):
                        raise ValueError('存档目录不可写，请检查 NAS 权限')
                    paths[tool] = relative
            except (OSError,ValueError) as error:
                return jsonify(error=str(error) if isinstance(error,ValueError) else '无法写入存档文件夹'),400
            with closing(library.connect()) as db, db:
                db.execute('UPDATE ai_settings SET token=COALESCE(?,token),node=?,folders=? WHERE id=1',
                           (token.strip() if token is not None else None,data['node'],json.dumps(paths)))
        cfg = config()
        return jsonify(node=cfg['node'],nodes=API_NODES,configured=bool(cfg['token']),folders=json.loads(cfg['folders']),
                       archive=app.config.get('AI_ARCHIVE_SOURCE_ID') or 'data/ai-archives')

    @app.route('/api/ai/jobs',methods=['GET','POST'])
    def ai_jobs():
        user = session['user']
        if request.method == 'GET':
            with closing(library.connect()) as db:
                rows = [dict(row) for row in db.execute('SELECT * FROM ai_jobs WHERE user=? ORDER BY created DESC LIMIT 50',(user,))]
            for row in rows:
                row['artifacts'] = [dict(name=Path(path).name,url=f"/api/ai/jobs/{row['id']}/{i}")
                                    for i,path in enumerate(json.loads(row['artifacts']))]
            return jsonify(jobs=rows)
        tool = request.form.get('tool')
        cfg = config()
        if tool not in TOOLS:
            return jsonify(error='请选择有效的 AI 功能'),400
        if not cfg['token']:
            return jsonify(error='请管理员先在管理设置配置 AI API Key'),409
        uploads = [file for file in request.files.getlist('images') if file.filename]
        if len(uploads)>12 or (tool=='alphabet' and len(uploads)!=1) or (tool!='t2i' and not uploads):
            return jsonify(error='请提供所需的参考图，每批最多 12 张，字母工具使用 1 张'),400
        try:
            form = task_options(request.form)
            if (tool=='t2i' and not form['prompt']) or (tool=='alphabet' and not form['letters']):
                raise ValueError('请填写提示词或字母')
            total = (1 if tool=='t2i' else len(form['letters']) if tool=='alphabet' else
                     len(uploads)*form['count'] if tool=='fission' else len(uploads))
            if total > 32:
                raise ValueError('每个任务最多生成 32 个结果')
            _,location = normalize_path(json.loads(cfg['folders'])[tool])
            directory = location/datetime.now(ARCHIVE_TZ).date().isoformat()
            if not directory.resolve().is_relative_to(root):
                raise ValueError('存档路径无效')
            directory.mkdir(parents=True,exist_ok=True)
            if not os.access(directory,os.W_OK|os.X_OK):
                raise ValueError('存档目录不可写')
        except (ValueError,OSError) as error:
            return jsonify(error=str(error) if isinstance(error,ValueError) else '无法创建存档目录'),400
        if not slots.acquire(blocking=False):
            return jsonify(error='当前 AI 队列已满，请等候现有任务'),429
        job = secrets.token_hex(16)
        staging = None
        try:
            staging = tempfile.mkdtemp(prefix=job+'-',dir=stages)
            inputs = []
            for index,upload in enumerate(uploads):
                target = Path(staging)/str(index)
                upload.save(target)
                inputs.append((Path(upload.filename).name,target))
            with closing(library.connect()) as db, db:
                db.execute("INSERT INTO ai_jobs VALUES (?,?,?,'queued',0,?,'[]','',unixepoch())",(job,user,tool,total))
            pool.submit(run,job,tool,form,inputs,staging,dict(cfg),directory)
        except Exception:
            slots.release()
            if staging:
                shutil.rmtree(staging,ignore_errors=True)
            app.logger.exception('Unable to queue AI workflow')
            return jsonify(error='任务未成功加入队列'),503
        return jsonify(id=job),202

    @app.get('/api/ai/jobs/<identity>/<int:index>')
    def ai_artifact(identity,index):
        with closing(library.connect()) as db:
            row = db.execute('SELECT artifacts FROM ai_jobs WHERE id=? AND user=?',(identity,session['user'])).fetchone()
        names = json.loads(row[0]) if row else []
        if index>=len(names):
            return jsonify(error='找不到此文件'),404
        path = names[index]
        try:
            source = open_scoped_file(root,path)
        except (ValueError,OSError):
            return jsonify(error='找不到此文件'),404
        media = {'.png':'image/png','.jpg':'image/jpeg','.webp':'image/webp','.gif':'image/gif','.xlsx':XL_TYPE}
        return send_file(source,mimetype=media[Path(path).suffix],download_name=Path(path).name,
                         as_attachment=request.args.get('download')=='1' or path.endswith('.xlsx'))
