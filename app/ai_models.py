"""GRS AI model metadata with an atomic last-good cache."""
import html
import json
import logging
import re
from contextlib import closing
from pathlib import Path
from threading import Lock, Thread
from time import sleep, time
from urllib.request import Request, build_opener

from .pinterest_public import NoRedirect

SOURCE = 'https://grsai.ai/models'
NAME = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9._-]{1,99}')
DEFAULT = {'draw': 'gpt-image-2', 'chat': 'gpt-6.1-sol'}


def parse_models(document):
    result = {}
    for block in re.split(r'<h4\b[^>]*>',document)[1:]:
        heading, separator, content = block.partition('</h4>')
        name = html.unescape(re.sub(r'<[^>]+>','',heading)).strip()
        if not separator or not NAME.fullmatch(name):
            continue
        plain = html.unescape(re.sub(r'<[^>]+>',' ',content.split('<script',1)[0]))
        text = ' '.join(plain.split())
        kind = 'draw' if text.startswith('Image ') else 'chat' if text.startswith('Text ') else None
        if kind is None:
            continue
        sizes = list(dict.fromkeys(value.upper() for value in re.findall(r'\b([124][kK])\b',text)))
        credits = re.search(r'([\d,]+)\s+credits',text) if kind == 'draw' else None
        result[name] = dict(type=kind,sizes=sizes or ['1K'],
                            maintenance='Under Maintenance' in text or '维护中' in text,
                            credits=int(credits[1].replace(',','')) if credits else None)
    return result


def fetch_models():
    req = Request(SOURCE,headers={'Accept':'text/html','Accept-Language':'en-US,en;q=0.9','User-Agent':'NAS-Gallery/1.0'})
    with build_opener(NoRedirect()).open(req,timeout=16) as response:
        raw = response.read(2_000_001)
    if len(raw)>2_000_000:
        raise ValueError('Model directory is too large')
    return parse_models(raw.decode('utf8',errors='replace'))


class ModelCatalog:
    def __init__(self,library,*,automatic=False):
        self.library = library
        self.lock = Lock()
        self.snapshot = json.loads(Path(__file__).with_name('ai_models_seed.json').read_text('utf8'))
        self.updated = None
        self.running = False
        self.error = ''
        with closing(library.connect()) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS ai_model_catalog(id INTEGER PRIMARY KEY, models TEXT NOT NULL, updated INTEGER NOT NULL)')
            row = db.execute('SELECT models,updated FROM ai_model_catalog WHERE id=1').fetchone()
        if row:
            try:
                models = json.loads(row[0])
                self.validate(models)
                self.snapshot,self.updated = models,row[1]
            except (TypeError,ValueError):
                logging.getLogger(__name__).warning('Invalid cached AI model metadata')
        if automatic:
            Thread(target=self.schedule,daemon=True,name='ai-model-schedule').start()

    @staticmethod
    def validate(models):
        if not isinstance(models,dict) or not 8 <= len(models) <= 400:
            raise ValueError('Invalid model count')
        if not all(NAME.fullmatch(name) and isinstance(info,dict) and info.get('type') in DEFAULT
                   and type(info.get('maintenance')) is bool for name,info in models.items()):
            raise ValueError('Invalid model metadata')
        if any(sum(model['type']==kind and not model['maintenance'] for model in models.values())<2 for kind in DEFAULT):
            raise ValueError('Model capability groups are incomplete')

    def describe(self):
        with self.lock:
            models = self.snapshot
            active = {kind:sorted((name for name,m in models.items() if m['type']==kind and not m['maintenance']),
                                  key=lambda name:(name!=DEFAULT[kind],name))
                      for kind in DEFAULT}
            info = dict(source=SOURCE, updated=self.updated, running=self.running,error=self.error,
                        counts={kind:len(names) for kind,names in active.items()})
        return active,models,info

    def refresh(self):
        with self.lock:
            if self.running:
                return False
            self.running = True
            self.error = ''
        Thread(target=self._refresh,daemon=True,name='ai-model-sync').start()
        return True

    def _refresh(self):
        try:
            models = fetch_models()
            self.validate(models)
            previous = self.describe()[0]
            for kind,names in previous.items():
                if sum(info['type']==kind for info in models.values()) < len(names)//2:
                    raise ValueError('Provider returned a partial catalog')
            updated = int(time())
            with closing(self.library.connect()) as db, db:
                db.execute('INSERT OR REPLACE INTO ai_model_catalog VALUES (1,?,?)',(json.dumps(models),updated))
            with self.lock:
                self.snapshot,self.updated = models,updated
        except (OSError,ValueError,TypeError):
            with self.lock:
                self.error = '同步失败，继续使用最近可用的模型目录。'
        except Exception:
            logging.getLogger(__name__).exception('Could not persist AI model catalog')
            with self.lock:
                self.error = '模型目录暂时无法更新。'
        finally:
            with self.lock:
                self.running = False

    def schedule(self):
        while True:
            state = self.describe()[2]
            if not state['updated'] or time()-state['updated']>=86400:
                self.refresh()
            sleep(3600)
