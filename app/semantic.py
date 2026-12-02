"""Local Chinese-CLIP inference and a persistent visual embedding index."""

import hashlib
import logging
import os
from contextlib import closing
from pathlib import Path
from threading import Lock, Thread
from time import sleep
from urllib.request import Request, urlopen

import numpy as np
from PIL import Image

from .imaging import search_images
from .library import _asset


LOG = logging.getLogger(__name__)
REVISION = 'f26904860903e70e050b8f48255e5f48401816e9'
ORIGIN = 'https://huggingface.co/Xenova/chinese-clip-vit-base-patch16/resolve/' + REVISION
MODEL_SIZE = 190842404
MODEL_SHA256 = 'a2c2849329eafb24100acec5a9421a39f8cb445296444c5c98855b69e5e7a751'
VOCAB_SIZE = 109540
VOCAB_SHA256 = '45bbac6b341c319adc98a532532882e91a9cefc0329aa57bac9ae761c27b291c'
VECTOR_DIMENSIONS = 512
MEAN = np.array([.48145466, .4578275, .40821073], dtype=np.float32)[:, None, None]
STD = np.array([.26862954, .26130258, .27577711], dtype=np.float32)[:, None, None]


def _model_file(directory, base_url, remote, size, digest):
    path = directory / remote.rsplit('/', 1)[-1]
    if path.is_file() and path.stat().st_size == size and _sha256(path) == digest:
        return path
    partial = path.with_suffix('.part')
    received = partial.stat().st_size if partial.is_file() else 0
    if received > size:
        partial.unlink()
        received = 0
    if received < size:
        headers = {'Range': f'bytes={received}-'} if received else {}
        download = Request(base_url.rstrip('/') + '/' + remote, headers=headers)
        with urlopen(download, timeout=35) as response:
            if response.status != 206:
                received = 0
            elif not response.headers.get('Content-Range', '').startswith(f'bytes {received}-'):
                raise OSError('Invalid model download range')
            with partial.open('ab' if received else 'wb') as output:
                while block := response.read(1024**2):
                    received += len(block)
                    if received > size:
                        output.truncate(0)
                        raise OSError('Model exceeds its expected size')
                    output.write(block)
    if received != size:
        raise OSError('Model download incomplete')
    if _sha256(partial) != digest:
        partial.unlink()
        raise OSError('Model file integrity check failed')
    os.replace(partial, path)
    return path


def _sha256(path):
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


class ChineseClip:
    def __init__(self, cache, base_url=ORIGIN):
        import onnxruntime as ort
        from tokenizers import BertWordPieceTokenizer

        cache.mkdir(parents=True, exist_ok=True)
        model = _model_file(cache, base_url, 'onnx/model_quantized.onnx', MODEL_SIZE, MODEL_SHA256)
        vocab = _model_file(cache, base_url, 'vocab.txt', VOCAB_SIZE, VOCAB_SHA256)
        self.tokenizer = BertWordPieceTokenizer(str(vocab), lowercase=True, strip_accents=True)
        self.tokenizer.enable_truncation(max_length=52)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        options.log_severity_level = 3
        self.session = ort.InferenceSession(str(model), sess_options=options,
                                            providers=['CPUExecutionProvider'])
        self.inputs = {item.name for item in self.session.get_inputs()}
        self.options = ort.RunOptions()
        self.options.only_execute_path_to_fetches = True
        self.lock = Lock()
        self.empty_pixels = np.zeros((1, 3, 224, 224), dtype=np.float32)
        self.empty_text = self.tokenizer.encode('图片')

    def _encode(self, name, text, pixels):
        inputs = {
            'input_ids': np.array([text.ids], dtype=np.int64),
            'attention_mask': np.array([text.attention_mask], dtype=np.int64),
            'token_type_ids': np.array([text.type_ids], dtype=np.int64),
            'pixel_values': pixels,
        }
        with self.lock:
            vector, = self.session.run([name], {key: inputs[key] for key in self.inputs}, self.options)
        vector = vector.reshape(-1).astype(np.float32)
        norm = np.linalg.norm(vector)
        if vector.size != VECTOR_DIMENSIONS or not np.isfinite(norm) or norm == 0:
            raise ValueError('Invalid Chinese-CLIP embedding')
        return vector / norm

    def image(self, image):
        image = image.convert('RGB').resize((224, 224), Image.Resampling.BICUBIC)
        pixels = np.asarray(image, dtype=np.float32).transpose(2, 0, 1) / 255
        return self._encode('image_embeds', self.empty_text, ((pixels - MEAN) / STD)[None])

    def text(self, text):
        return self._encode('text_embeds', self.tokenizer.encode(text), self.empty_pixels)


class SemanticSearch:
    def __init__(self, library, *, enabled=False, cache=None, base_url=ORIGIN):
        self.library = library
        self.cache = Path(cache) if cache else library.db_path.parent / 'models' / REVISION
        self.base_url = base_url
        self.enabled = enabled
        self.state = 'loading' if enabled else 'disabled'
        self.model = None
        self.indexed = 0
        self.revision = 0
        self.cached_revision = None
        self.assets = []
        self.vectors = None
        self.cache_lock = Lock()

    def start(self):
        if self.enabled:
            Thread(target=self._worker, daemon=True, name='semantic-index').start()

    def info(self):
        result = dict(enabled=self.enabled, state=self.state, indexed=self.indexed)
        if self.state in ('loading', 'error'):
            partial = self.cache / 'model_quantized.part'
            try:
                result['downloaded_mb'] = partial.stat().st_size // 1_000_000
            except FileNotFoundError:
                pass
        return result

    def _worker(self):
        while self.model is None:
            try:
                self.state = 'loading'
                self.model = ChineseClip(self.cache, self.base_url)
            except Exception:
                self.state = 'error'
                LOG.exception('Could not load Chinese-CLIP')
                sleep(120)
        while True:
            try:
                if not self._batch():
                    sleep(15)
            except Exception:
                self.state = 'error'
                LOG.exception('Could not update the semantic index')
                sleep(30)

    def _batch(self):
        with closing(self.library.connect()) as db:
            pending = db.execute('''SELECT assets.id, assets.path FROM assets
                                    LEFT JOIN embeddings USING (id)
                                    WHERE assets.error IS NULL AND embeddings.id IS NULL
                                    LIMIT 12''').fetchall()
            if not pending:
                self.indexed = db.execute('SELECT COUNT(*) FROM embeddings WHERE length(vector) > 0').fetchone()[0]
                self.state = 'ready'
                return False
            self.state = 'indexing'
            rows = []
            for identity, path in pending:
                try:
                    relative = str(Path(self.library.folder) / path)
                    with self.library._open_file(relative) as stream:
                        _, image = search_images(stream, path)
                    vector = self.model.image(image).astype('<f2').tobytes()
                except (OSError, ValueError, RuntimeError):
                    LOG.debug('Semantic indexing failed for %r', path, exc_info=True)
                    vector = b''
                rows.append((vector, identity))
            with db:
                db.executemany('''INSERT OR IGNORE INTO embeddings(id, vector)
                                  SELECT id, ? FROM assets WHERE id=? AND error IS NULL''', rows)
            self.revision += 1
            self.indexed = db.execute('SELECT COUNT(*) FROM embeddings WHERE length(vector) > 0').fetchone()[0]
        return True

    def search(self, text, limit=60):
        with self.cache_lock:
            revision = (self.revision, self.library.search_revision)
            if revision != self.cached_revision:
                with closing(self.library.connect()) as db:
                    rows = db.execute('''SELECT path, id, format, vector FROM assets
                                         JOIN embeddings USING (id) WHERE length(vector)>0
                                         ORDER BY path''')
                    assets, vectors = [], []
                    for path, identity, format_name, vector in rows:
                        assets.append((path, identity, format_name))
                        vectors.append(vector)
                self.assets = assets
                self.vectors = np.frombuffer(b''.join(vectors), dtype='<f2').reshape(
                    -1, VECTOR_DIMENSIONS).astype(np.float32)
                self.cached_revision = revision
            assets, vectors = self.assets, self.vectors
        if not assets:
            return []
        scores = vectors @ self.model.text(text)
        limit = min(limit, len(assets))
        indexes = np.argpartition(scores, len(scores) - limit)[-limit:]
        ordered = indexes[np.argsort(scores[indexes])[::-1]]
        return [dict(_asset(*assets[i]), score=round(float(scores[i]) * 100, 1)) for i in ordered]
