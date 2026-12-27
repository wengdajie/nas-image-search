"""Image-only print features shared by the gallery and the visual worker."""
import numpy as np
from PIL import Image

SIDE = (12,24)


def tile(image):
    return np.asarray(image.resize(SIDE,Image.Resampling.BILINEAR))


def face_tiles(face):
    """Keep the actual case and add a white-backed view for translucent prints."""
    yield tile(face)
    pixels = np.asarray(face).astype('f')
    region = pixels[len(pixels)//3:,2:-2]
    base = np.median(region,axis=(0,1))
    if not 75 < base.mean() < 210 or np.ptp(base) >= 60:
        return
    distance = np.linalg.norm(pixels-base,axis=-1)
    if (distance<27).mean() > .25:
        opacity = np.clip((48-distance)/32,0,1)[...,None]
        neutral = np.clip(pixels+opacity*(255-base),0,255).astype('uint8')
        yield tile(Image.fromarray(neutral))


def texture(images):
    values = images.astype('f')
    # Neutralize smooth changes in illumination while retaining local hue and edges.
    color = values - values.mean(axis=3,keepdims=True)
    smooth = (np.roll(values,2,1)+np.roll(values,-2,1)+
              np.roll(values,2,2)+np.roll(values,-2,2))*.25
    return .8*color + values - smooth


def align_many(queries, candidates):
    """Keep both the whole print and two unoccluded bands in a common coordinate frame."""
    refs = texture(np.stack(queries))[:,8:22,2:10].copy()
    masks = np.ones((3,14),dtype='f')
    masks[1,:6] = .1
    masks[2,8:] = .1
    weights = masks.T.copy()
    ref_energy = np.einsum('bhwc,bhwc->bh',refs,refs) @ weights
    all_scores = np.full(len(candidates),-1,dtype='f')
    for start in range(0,len(candidates),192):
        part = texture(candidates[start:start+192])
        best = all_scores[start:start+len(part)]
        for x in range(-1,2):
            slab = part[:,:,2+x:10+x].copy()
            energy = np.einsum('bhwc,bhwc->bh',slab,slab)
            for y in range(-2,3):
                aligned = slab[:,8+y:22+y]
                cost = energy[:,8+y:22+y] @ weights
                for ref,norm in zip(refs,ref_energy):
                    dots = np.einsum('bhwc,hwc->bh',aligned,ref) @ weights
                    scores = dots/np.sqrt(cost*norm+1e-8)
                    scores[:,1:] -= .08
                    np.maximum(best,np.max(scores,axis=1),out=best)
    return all_scores
