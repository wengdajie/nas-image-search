"""Reproducible visual retrieval check. Run with python -m tests.search_quality."""

import io
import random

from PIL import Image, ImageDraw, ImageEnhance, ImageOps

from app.matching import SearchIndex, SignatureBlock, signatures


def thumbnail(image):
    return image.resize((100, round(100*image.height/image.width)), Image.Resampling.LANCZOS)


def artwork(seed):
    rng = random.Random(seed)
    image = Image.new('RGB', (420,300), tuple(rng.randint(35,235) for _ in range(3)))
    draw = ImageDraw.Draw(image)
    for _ in range(9):
        x,y = rng.randint(-70,380),rng.randint(-60,260)
        w,h = rng.randint(28,230),rng.randint(24,185)
        fill = tuple(rng.randint(10,250) for _ in range(3))
        shape = draw.ellipse if rng.random()<.5 else draw.rectangle
        shape((x,y,x+w,y+h),fill=fill)
    return image


def variants(i, image):
    yield 'exact',image
    buf = io.BytesIO()
    image.resize((210,150)).save(buf,'JPEG',quality=35)
    with Image.open(buf) as compressed:
        yield 'jpeg',compressed.copy()
    yield 'white border',ImageOps.expand(image,(38,25,30,38),'white')
    x,y = [(0,0),(58,45),(114,82),(20,75),(100,8)][i%5]
    crop = image.crop((x,y,x+300,y+215))
    yield 'crop',crop
    yield 'tinted crop',ImageEnhance.Brightness(crop).enhance(.82)
    yield 'flip',ImageOps.mirror(image)
    yield 'quarter turn',image.transpose(Image.Transpose.ROTATE_90)
    yield 'padded crop',ImageOps.expand(crop,(28,20,10,45),'white')
    yield 'mirror crop',ImageOps.mirror(crop)


def run():
    rows = [dict(path=str(i),id=f'{i:064x}',format='jpg',
                 search_features=signatures(thumbnail(artwork(i))).tobytes()) for i in range(500)]
    # Ten small blocks exercise the production shortlist without a large fixture.
    index = SearchIndex.__new__(SearchIndex)
    index.blocks = {n:SignatureBlock(rows[n*50:n*50+50]) for n in range(10)}
    results = {}
    for i in range(80):
        for kind,image in variants(i,artwork(i)):
            hits = index.search(thumbnail(image),30)
            rank = next((j for j,(a,_) in enumerate(hits,1) if a[0]==str(i)),999)
            results.setdefault(kind,[]).append(rank)
    for kind,ranks in results.items():
        print(kind,'top1', ranks.count(1),'top5',sum(i<=5 for i in ranks),'of',len(ranks))
    assert min(sum(i<=5 for i in ranks) for ranks in results.values()) >= 76


if __name__ == '__main__':
    run()
