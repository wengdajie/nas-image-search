"""Pinned DINOv2 image encoder. Only the fetch command accesses the network."""
import hashlib
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

import numpy as np
from PIL import Image, ImageOps

REVISION = '8b1f705a3a7f6f062f6bdd21986c1583d3ef105d'
FILES = {
    'fp32': ('model.onnx', 'f22797eabf810a75e41de68d378541ebea372122b25c4ce3ef25ff618250c20a'),
    'int8': ('model_int8.onnx', 'dfce54a839b491f395c516350ebb4a78f947e9170a6beac0f2bc5638e0f09d61'),
}
DIM = 384
PIPELINE = 'dinov2-small-cls-pad224-v1'
MEAN = np.array([.485, .456, .406], dtype='f')
STD = np.array([.229, .224, .225], dtype='f')


def verified(path, digest):
    if not path.is_file():
        return False
    with path.open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest() == digest


def fetch(directory, precision):
    name, digest = FILES[precision]
    directory.mkdir(exist_ok=True, parents=True)
    if verified(directory / name, digest):
        return
    url = f'https://huggingface.co/onnx-community/dinov2-small/resolve/{REVISION}/onnx/{name}'
    with NamedTemporaryFile(dir=directory, delete=False) as temp:
        path = Path(temp.name)
    try:
        with urlopen(url, timeout=90) as response, path.open('wb') as stream:
            while chunk := response.read(1024*1024):
                stream.write(chunk)
                if stream.tell() > 90_000_000:
                    raise ValueError('Unexpected model size')
        if not verified(path,digest):
            raise ValueError('Invalid model checksum')
        path.replace(directory / name)
    finally:
        path.unlink(missing_ok=True)


def _rgb(source):
    with Image.open(source, formats=('PNG','JPEG','WEBP')) as image:
        if image.width * image.height > 16_000_000:
            raise ValueError('Image exceeds pixel budget')
        image = ImageOps.exif_transpose(image).convert('RGBA')
        rgb = Image.new('RGB',image.size,'white')
        rgb.paste(image,mask=image.getchannel('A'))
    return rgb


def _pad(rgb):
    return np.asarray(ImageOps.pad(rgb,(224,224),Image.Resampling.BICUBIC,color='white'))


def prepare(source, detail=False):
    return canvas(_rgb(source), detail)


def canvas(rgb, detail=False):
    if detail:
        # Central 70% retains the print when a query crops away the case edges.
        x, y = round(rgb.width*.15), round(rgb.height*.15)
        rgb = rgb.crop((x,y,rgb.width-x,rgb.height-y))
    return _pad(rgb)


def query_views(source, *, tiles=None, layouts=None, skip_solid=False):
    """Always keep the full frame. Add a cutout only for consistent borders."""
    rgb = _rgb(source)
    if skip_solid and all(low == high for low,high in rgb.getextrema()):
        return []
    full = _pad(rgb)
    views = [full, np.ascontiguousarray(full[:, ::-1])]
    rgb.thumbnail((512, 512))
    if tiles is not None and min(rgb.size)>=48:
        from .product import faces
        from .prints import face_tiles
        calibrated = layouts.match(rgb) if layouts is not None else None
        detected = [calibrated] if calibrated is not None else list(faces(rgb))
        for face in detected:
            candidates = face_tiles(face)
            tiles.append(next(candidates))
            if len(detected)==1:
                tiles.extend(candidates)
            w,h = face.size
            views.append(_pad(face.crop((.06*w,.32*h,.94*w,.95*h))))
        if tiles:
            return views
    if min(rgb.size) < 24:
        return views
    pixels = np.asarray(rgb, dtype=np.int16)
    edges = np.concatenate([pixels[0], pixels[-1], pixels[:, 0], pixels[:, -1]])
    background = np.median(edges, axis=0).astype(np.int16)
    if np.mean(np.max(abs(edges-background), axis=1) < 20) < .92:
        return views
    mask = np.max(abs(pixels-background), axis=2) > 28
    if not .06 < mask.mean() < .83:
        return views
    y, x = np.nonzero(mask)
    left, top = x.min(), y.min()
    right, bottom = x.max()+1, y.max()+1
    if (right-left)*(bottom-top) > .91*mask.size:
        return views
    pixels[~mask] = 255
    cutout = Image.fromarray(pixels[top:bottom, left:right].astype('uint8'))
    # Align an elongated product when the foreground has a clear principal axis.
    a, b, c = np.cov(x, y).flat[[0, 1, 3]]
    angle = np.degrees(.5*np.arctan2(2*b, a-c))
    tilt = (angle+45) % 90 - 45
    if 4 < abs(tilt) < 32 and np.hypot(a-c, 2*b) > .35*(a+c):
        rotated = cutout.rotate(tilt, Image.Resampling.BICUBIC, expand=True, fillcolor='white')
        bounds = ImageOps.invert(rotated.convert('L')).point(lambda p: 255 if p > 18 else 0).getbbox()
        if bounds:
            cutout = rotated.crop(bounds)
    focused = _pad(cutout)
    return views + [focused, np.ascontiguousarray(focused[:, ::-1])]


class Encoder:
    def __init__(self, directory, precision='fp32', device='cpu'):
        import onnxruntime as ort
        name, digest = FILES[precision]
        path = Path(directory) / name
        if not verified(path,digest):
            raise ValueError(f'Missing or invalid model: {name}')
        self.key = f'{PIPELINE}-{digest}'
        provider = {'cpu':'CPUExecutionProvider','dml':'DmlExecutionProvider',
                    'cuda':'CUDAExecutionProvider'}[device]
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = min(8,max(1,int(os.getenv('VISUAL_THREADS','2'))))
        opts.inter_op_num_threads = 1
        opts.enable_mem_pattern = device != 'dml'
        opts.log_severity_level = 3
        if provider not in ort.get_available_providers():
            raise RuntimeError(f'{provider} unavailable')
        self.session = ort.InferenceSession(str(path),opts,providers=[provider])
        if self.session.get_providers()[0] != provider:
            raise RuntimeError(f'Could not initialize {provider}')
        self.provider = provider

    def encode(self, images):
        tensor = ((np.stack(images).astype('f') / 255 - MEAN) / STD).transpose(0,3,1,2).copy()
        output = self.session.run(['last_hidden_state'], {'pixel_values':tensor})[0]
        features = output[:,0,:].copy()
        norm = np.linalg.norm(features,axis=1,keepdims=True)
        if features.shape != (len(images),DIM) or not np.isfinite(features).all() or (norm < 1e-8).any():
            raise ValueError('Invalid image embedding')
        return features / norm
