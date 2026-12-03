"""The GRS AI chat, asynchronous generation and result protocol."""
import base64
import io
import ipaddress
import json
import socket
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener

from PIL import Image

from .pinterest_public import NoRedirect

API_NODES = ('https://grsai.dakka.com.cn/v1', 'https://grsaiapi.com/v1')
RATIOS = {'1:1': '1024x1024',
 '16:9': '1672x941',
 '9:16': '941x1672',
 '4:3': '1443x1090',
 '3:4': '1090x1443',
 '3:2': '1536x1024',
 '2:3': '1024x1536',
 '5:4': '1408x1120',
 '4:5': '1120x1408',
 '21:9': '1920x832',
 '9:21': '832x1920',
 '2:1': '1792x896',
 '1:2': '896x1792'}
VIP_RATIOS = {'1K': {'auto': '1024x1024',
        '1:1': '1024x1024',
        '16:9': '1280x720',
        '9:16': '720x1280',
        '4:3': '1152x864',
        '3:4': '864x1152',
        '3:2': '1536x1024',
        '2:3': '1024x1536',
        '5:4': '1120x896',
        '4:5': '896x1120',
        '21:9': '1456x624',
        '9:21': '624x1456',
        '2:1': '1536x768',
        '1:2': '768x1536'},
 '2K': {'auto': '2048x2048',
        '1:1': '2048x2048',
        '16:9': '2048x1152',
        '9:16': '1152x2048',
        '4:3': '2304x1728',
        '3:4': '1728x2304',
        '3:2': '2048x1360',
        '2:3': '1360x2048',
        '5:4': '2240x1792',
        '4:5': '1792x2240',
        '21:9': '2912x1248',
        '9:21': '1248x2912',
        '3:1': '2048x688',
        '1:3': '688x2048',
        '2:1': '3072x1536',
        '1:2': '1536x3072'},
 '4K': {'auto': '2880x2880',
        '1:1': '2880x2880',
        '16:9': '3840x2160',
        '9:16': '2160x3840',
        '4:3': '3264x2448',
        '3:4': '2448x3264',
        '3:2': '3504x2336',
        '2:3': '2336x3504',
        '5:4': '3200x2560',
        '4:5': '2560x3200',
        '21:9': '3840x1648',
        '9:21': '1648x3840',
        '3:1': '3840x1280',
        '1:3': '1280x3840',
        '2:1': '3840x1920',
        '1:2': '1920x3840'}}
MAX_IMAGE = 32 * 1024**2


class ProviderError(ValueError):
    def __init__(self,message,*,stop_batch=False):
        super().__init__(message)
        self.stop_batch = stop_batch


def http_request(url, *, key=None, payload=None, limit=MAX_IMAGE, timeout=45):
    headers = {'Accept': 'application/json' if key else 'image/*'}
    if key:
        headers['Authorization'] = 'Bearer ' + key
    body = json.dumps(payload).encode() if payload is not None else None
    if body is not None:
        headers['Content-Type'] = 'application/json'
    try:
        with build_opener(NoRedirect()).open(Request(url, data=body, headers=headers), timeout=timeout) as response:
            data = response.read(limit + 1)
    except HTTPError as error:
        raise ProviderError(f'接口返回 HTTP {error.code}，请检查权限、额度和接口节点。',
                            stop_batch=error.code in (401,403,429) or (body is not None and error.code>=500)) from None
    except (URLError, TimeoutError, OSError):
        message = '任务提交结果未确认，请先核对服务商记录。' if body is not None else '接口暂时无法访问。'
        raise ProviderError(message,stop_batch=body is not None) from None
    if len(data) > limit:
        raise ProviderError('接口响应超过大小限制。')
    return data


def api_json(node, key, endpoint, body=None):
    try:
        data = json.loads(http_request(node+endpoint, key=key, payload=body, timeout=180 if body else 35))
        if not isinstance(data, dict):
            raise ValueError()
        return data
    except (ValueError, UnicodeError) as error:
        if isinstance(error, ProviderError):
            raise
        raise ProviderError('接口返回了无法识别的数据。') from None


def ask(node, key, model, text, image=None, system=None):
    content = ([{'type':'text','text':text}, {'type':'image_url','image_url':{'url':image}}]
               if image else text)
    messages = ([{'role':'system','content':system}] if system else []) + [{'role':'user','content':content}]
    reply = api_json(node,key,'/chat/completions',dict(model=model,messages=messages,max_tokens=4096))
    try:
        answer = reply['choices'][0]['message']['content']
    except (KeyError, IndexError, TypeError):
        answer = None
    if not isinstance(answer,str) or not answer.strip():
        raise ProviderError('模型没有返回有效文本。')
    return answer.strip()


def draw(node, key, model, prompt, references, ratio, size, transparent):
    image2 = model.startswith('gpt-image-2')
    aspect = RATIOS[ratio] if image2 else ratio
    if image2 and (model.endswith('-vip') or size!='1K'):
        table = VIP_RATIOS[size]
        aspect = table.get(ratio,table['auto'])
    payload = dict(model=model,prompt=prompt,images=references,replyType='async',aspectRatio=aspect,webHook='-1')
    if image2:
        payload['quality'] = 'auto'
        if transparent:
            payload.update(background='transparent', outputFormat='png')
    else:
        payload['imageSize'] = size
    response = api_json(node,key,'/api/generate',payload)
    if response.get('code') not in (None,0):
        raise ProviderError('平台拒绝了绘图任务，请检查模型和额度。')
    result = response.get('data') or response
    if not isinstance(result,dict):
        raise ProviderError('提交结果未确认，请先核对服务商记录。',stop_batch=True)
    task = result.get('id') or result.get('taskId') or result.get('task_id')
    deadline = time.monotonic() + 720
    while True:
        state = str(result.get('status','')).lower()
        if state in ('failed','error','cancelled','canceled','rejected'):
            raise ProviderError('平台报告绘图任务失败。')
        results = result.get('results') or result.get('images')
        if isinstance(results,list) and results:
            sources = [entry if isinstance(entry,str) else entry.get('url')
                       for entry in results if isinstance(entry,(str,dict))]
            if any(sources):
                return [source for source in sources if isinstance(source,str)]
        if not task or time.monotonic() >= deadline:
            raise ProviderError('绘图任务尚未确认完成，请核对服务商任务记录。',stop_batch=True)
        time.sleep(4)
        response = api_json(node,key,'/api/result?'+urlencode(dict(id=task)))
        result = response.get('data') or response
        if not isinstance(result,dict):
            raise ProviderError('绘图任务状态响应无效。')


def image_result(source):
    if source.startswith('data:image/') and ';base64,' in source:
        if len(source) > MAX_IMAGE*2:
            raise ProviderError('生成图片超过大小限制。')
        try:
            data = base64.b64decode(source.split(',',1)[1],validate=True)
        except ValueError:
            raise ProviderError('生成图片编码无效。') from None
    else:
        route = urlsplit(source)
        if route.scheme != 'https' or not route.hostname or route.username or route.password or route.port not in (443,None):
            raise ProviderError('生成图片的下载地址不可用。')
        try:
            if not all(ipaddress.ip_address(record[4][0]).is_global
                       for record in socket.getaddrinfo(route.hostname,443,type=socket.SOCK_STREAM)):
                raise ProviderError('生成图片地址不在公网。')
        except OSError:
            raise ProviderError('无法解析生成图片的地址。') from None
        data = http_request(source)
    if len(data) > MAX_IMAGE:
        raise ProviderError('生成图片超过大小限制。')
    try:
        with Image.open(io.BytesIO(data), formats=('PNG','JPEG','WEBP','GIF')) as image:
            suffix = {'PNG':'.png','JPEG':'.jpg','WEBP':'.webp','GIF':'.gif'}[image.format]
            image.verify()
    except (OSError,ValueError,Image.DecompressionBombError):
        raise ProviderError('接口返回了不可读取的图片。') from None
    return data,suffix
