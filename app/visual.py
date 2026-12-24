"""Optional workstation search. The NAS is authoritative for IDs and evidence."""
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from http.client import HTTPConnection, HTTPSConnection
from ipaddress import ip_address
from io import BytesIO
import hmac
import secrets
import ssl
from functools import partial
import json
import logging
import math
import re
from threading import BoundedSemaphore
from time import monotonic
from urllib.parse import urlsplit

LOG = logging.getLogger(__name__)


def combine(local, visual, strongest):
    """Reciprocal rank fusion, favoring layout on near-duplicates."""
    if not visual:
        return local
    weight = .55 if strongest >= 85 else 1.55 if strongest < 75 else 1.12
    votes = {key:weight/(5+i) for i,key in enumerate(visual)}
    for i,key in enumerate(local):
        votes[key] = votes.get(key,0) + 1/(5+i)
    return sorted(votes,key=votes.get,reverse=True)


class VisualHits(dict):
    """Worker hints in addition to the ordinary ID-to-similarity mapping."""
    def __init__(self):
        super().__init__()
        self.print_ranks = {}


class VisualClient:
    def __init__(self, endpoint, token, minimum=0, cafile=None):
        url = urlsplit(endpoint)
        if (url.scheme not in ('http','https') or url.username or url.password or
                url.path not in ('','/') or url.query or url.fragment or not url.hostname):
            raise ValueError('Use the base URL of the private visual service')
        if url.scheme == 'http' and url.hostname not in ('search','localhost'):
            addr = ip_address(url.hostname)
            if not (addr.is_private or addr.is_loopback) or addr.is_link_local or addr.is_unspecified:
                raise ValueError('Plain HTTP is limited to the private network')
        if len(token)<32 or not token.isascii() or not token.isprintable():
            raise ValueError('Invalid visual token')
        self.connection = HTTPSConnection if url.scheme=='https' else HTTPConnection
        if cafile:
            if url.scheme != 'https':
                raise ValueError('Custom trust requires HTTPS')
            self.connection = partial(HTTPSConnection,context=ssl.create_default_context(cafile=cafile))
        self.host, self.port, self.token = url.hostname, url.port, token
        self.minimum = int(minimum)
        if self.minimum < 0:
            raise ValueError('Invalid minimum snapshot size')
        self.state = dict(mode='standby', indexed=None)
        self.worker = ThreadPoolExecutor(1,thread_name_prefix='visual')
        self.slot = BoundedSemaphore()
        self.retry_at = 0

    def submit(self, image):
        if monotonic() < self.retry_at or not self.slot.acquire(False):
            return None
        try:
            task = self.worker.submit(self._search,image.copy())
        except RuntimeError:
            self.slot.release()
            return None
        task.add_done_callback(lambda _:self.slot.release())
        return task

    def check(self, conn):
        # Authenticate this connection before sending a reference to a LAN host.
        nonce = secrets.token_hex(24)
        conn.request('GET','/healthz',headers={'X-Visual-Challenge':nonce})
        response = conn.getresponse()
        info = json.loads(response.read(4096))
        count = info.get('indexed')
        expected = hmac.digest(self.token.encode(),f'visual-v1/{nonce}/{count}'.encode(),'sha256').hex()
        if (response.status != 200 or response.will_close or conn.sock is None
                or info.get('ready') is not True or type(count) is not int
                or not hmac.compare_digest(info.get('proof',''),expected)):
            raise ValueError('Invalid worker response')
        if count < self.minimum:
            raise ValueError('Snapshot incomplete')
        return count

    def _search(self,image):
        conn = self.connection(self.host,self.port,timeout=1.5)
        try:
            if self.minimum:
                count = self.check(conn)
            data = BytesIO()
            image.convert('RGB').save(data,format='PNG',compress_level=1)
            conn.request('POST','/v1/search?limit=30',data.getvalue(),
                         {'Content-Type':'image/png','Authorization':'Bearer '+self.token})
            response = conn.getresponse()
            if response.status != 200:
                raise ValueError('Search unavailable')
            payload = json.loads(response.read(32768))
            if self.minimum and payload.get('indexed') != count:
                raise ValueError('Worker snapshot changed')
            hits = payload['items']
            ids = VisualHits()
            for row in hits[:30]:
                if re.fullmatch('[0-9a-f]{64}',row['id']) and math.isfinite(row['similarity']) and -1.01 <= row['similarity'] <= 1.01:
                    ids[row['id']] = row['similarity']
                    rank = row.get('print_rank')
                    if type(rank) is int and 1<=rank<=4:
                        ids.print_ranks[row['id']] = rank
            self.state = dict(mode='joint',indexed=payload.get('indexed'))
            return ids
        except Exception:
            self.state = dict(mode='local', indexed=None)
            self.retry_at = monotonic()+30
            LOG.warning('Visual service unavailable, using local results for 30 seconds')
            return {}
        finally:
            conn.close()

    @staticmethod
    def merge(task, result, library):
        if task is None:
            return 'skipped'
        try:
            ai = task.result(timeout=.45)
        except TimeoutError:
            return 'timeout'
        except Exception:
            LOG.warning('Visual lookup failed, retaining gallery results')
            return 'error'
        if not ai:
            return 'empty' if isinstance(ai, VisualHits) else 'unavailable'
        local = {row['thumbnail'].rsplit('/',1)[-1]:row for row in result['items']}
        preserved = [key for key,row in local.items() if row.get('evidence') in ('region','whole')]
        print_ranks = getattr(ai,'print_ranks',{})
        visible = library.visual_assets(list(ai))
        ai = {key:value for key,value in ai.items() if key in visible}
        if not ai:
            return 'stale'
        scores = [row['score'] for row in local.values()]
        order = combine(list(local),list(ai),max(scores,default=0))
        for key,score in ai.items():
            if key not in local:
                local[key] = dict(visible[key],score=round(100*max(0,min(score,1)),1),evidence='visual')
        # Keep the best verified local match first. Shared studio backgrounds
        # must not crowd the actual print out of the first row in similar mode.
        prints = sorted((k for k in print_ranks if k in ai),key=print_ranks.get)[:4]
        first = preserved[:1]+prints+preserved[1:] if len(preserved)>=3 else preserved
        result['items'] = [local[k] for k in dict.fromkeys(first+order)][:30]
        result['visual'] = True
        return 'joint'
