"""Find elongated phone faces by paired edges. No per-template coordinates."""
import numpy as np
from PIL import Image


def _edge_maps(pixels):
    rgb = pixels.astype('int16')
    dx = np.max(abs(rgb[:,2:]-rgb[:,:-2]),axis=2)
    dy = np.max(abs(rgb[2:]-rgb[:-2]),axis=2)
    # Reward consistent boundaries across a long edge over strong short strokes.
    return (np.clip((dx-10)/52,0,1).astype('f'),np.clip((dy-10)/52,0,1).astype('f'))


def _segments(integral, length):
    return (integral[length:]-integral[:-length])/length


def locate(rgb):
    if not .72 <= rgb.width/rgb.height <= 1.6:
        return []
    small = rgb.resize((round(112*rgb.width/rgb.height),112),Image.Resampling.BILINEAR)
    w,h = small.size
    candidates = []
    for angle in range(-42,43,3):
        frame = small.rotate(angle,Image.Resampling.BILINEAR)
        dx,dy = _edge_maps(np.asarray(frame))
        # Tolerate a slight taper and rounded corners.
        dx = np.maximum(dx, .83*np.maximum(np.roll(dx,1,axis=1),np.roll(dx,-1,axis=1)))
        dy = np.maximum(dy, .83*np.maximum(np.roll(dy,1,axis=0),np.roll(dy,-1,axis=0)))
        v = np.cumsum(dx,axis=0,dtype='f')
        u = np.cumsum(dy.T,axis=0,dtype='f')
        for width in range(30,min(55,w-5),3):
            height = round(width*2.04)
            if height >= h-4:
                continue
            side = _segments(v,height)
            a, b = side[1:-1,:-width],side[1:-1,width:]
            top = _segments(u,width).T
            c, d = top[:-height,1:-1],top[height:,1:-1]
            score = (a+b)*.25 + np.minimum(a,b)*.20 + (c+d)*.15
            y,x = np.unravel_index(score.argmax(),score.shape)
            quality = float(score[y,x]) * min(1., (height/90)**.35)
            candidates.append((quality,angle,int(x)+1,int(y)+1,width,height))
            # A second case is often visible alongside a case with a stand or cord.
            if quality > .62 and abs(angle) <= 12:
                score[:,max(0,x-width+3):x+width-2] = 0
                y2,x2 = np.unravel_index(score.argmax(),score.shape)
                if abs(y-y2) < .15*height:
                    second = float(score[y2,x2]) * min(1., (height/90)**.35)
                    candidates.append((second,angle,int(x2)+1,int(y2)+1,width,height))
    if not candidates:
        return []
    candidates.sort(reverse=True)
    best = candidates[0]
    if best[0] < .60:
        return []
    _,angle,x,y,w,h = best
    for other in candidates[1:]:
        if (other[0] >= .65 and abs(angle) <= 12 and abs(other[1]-angle)<=3 and
                abs(x-other[2]) >= w*.87 and abs(y-other[3]) < .15*h and abs(w-other[4])<=3):
            return [best,other]
    return [best]


def faces(rgb):
    for score,angle,x,y,width,height in locate(rgb):
        scale = rgb.height/112
        frame = rgb.rotate(angle,Image.Resampling.BICUBIC)
        bounds = (x,y,x+width,y+height)
        yield frame.crop(tuple(round(v*scale) for v in bounds))
