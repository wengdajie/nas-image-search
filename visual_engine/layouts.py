"""Local calibration for recurring studio backgrounds. No product IDs or target labels."""
from argparse import ArgumentParser
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
from PIL import Image


FILE = 'case-layouts.json'
BORDER = np.pad(np.zeros((14,14),bool),3,constant_values=True)
MAX_LAYOUTS = 128


def stamp(rgb):
    return np.asarray(rgb.resize((20,20)))[BORDER]


def validate(entry):
    quad = np.array(entry['quad'],dtype=float).reshape(4,2)
    edges = np.roll(quad,-1,axis=0)-quad
    following = np.roll(edges,-1,axis=0)
    cross = edges[:,0]*following[:,1]-edges[:,1]*following[:,0]
    if not (np.all((quad>=0)&(quad<=1)) and np.all(cross < -.01)):
        raise ValueError('Mark four corners in order: top left, bottom left, bottom right, top right')
    border = np.asarray(entry['border'],dtype=float)
    if (border.shape != (BORDER.sum(),3) or not np.all((border>=0)&(border<=255))
            or not .25 <= float(entry['aspect']) <= 4):
        raise ValueError('Invalid studio background')


def read(path):
    if not path.exists():
        return {}
    if path.stat().st_size > 1024*1024:
        raise ValueError('Layout file too large')
    entries = json.loads(path.read_bytes())
    if not isinstance(entries,dict) or len(entries)>MAX_LAYOUTS:
        raise ValueError('Invalid layout count')
    for entry in entries.values():
        validate(entry)
    return entries


def register(directory, name, source, points):
    """Coordinates refer to the EXIF-oriented image, in pixels."""
    path = directory/FILE
    entries = read(path)
    if not 1 <= len(name.strip()) <= 64 or (name not in entries and len(entries)>=MAX_LAYOUTS):
        raise ValueError('Use a short layout name and at most 128 layouts')
    from .encoder import _rgb
    rgb = _rgb(source)
    entry = dict(quad=(np.asarray(points).reshape(4,2)/rgb.size).tolist(),
                 aspect=rgb.width/rgb.height,border=stamp(rgb).tolist())
    validate(entry)
    entries[name] = entry
    with NamedTemporaryFile(dir=directory,mode='w',encoding='utf8',delete=False) as stream:
        json.dump(entries,stream,ensure_ascii=False,separators=(',',':'))
    os.replace(stream.name,path)


class Layouts:
    def __init__(self, directory):
        entries = list(read(directory/FILE).values())
        self.borders = np.array([e['border'] for e in entries],dtype='f')
        self.aspects = np.array([e['aspect'] for e in entries],dtype=float)
        self.quads = np.array([e['quad'] for e in entries],dtype=float)

    def match(self, rgb):
        if not len(self.aspects):
            return None
        # Ignore the design area. Uniform borders cannot distinguish two poses.
        border = stamp(rgb).astype('f')
        if border.std(axis=0).mean()<12:
            return None
        errors = abs(self.borders-border).mean(axis=(1,2))
        errors[abs((rgb.width/rgb.height)/self.aspects-1)>.03] = np.inf
        i = errors.argmin()
        if errors[i]>7:
            return None
        quad = tuple((self.quads[i]*rgb.size).ravel())
        return rgb.transform((48,96),Image.Transform.QUAD,quad,Image.Resampling.BICUBIC)


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('index',type=Path)
    parser.add_argument('name')
    parser.add_argument('image',type=Path)
    parser.add_argument('points',nargs=8,type=float,help='TL BL BR TR in pixel pairs')
    args = parser.parse_args()
    register(args.index,args.name,args.image,args.points)
