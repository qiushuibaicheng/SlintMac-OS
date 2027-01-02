"""Bounded, deterministic sleeve art and contrast-safe listening colours.

Call from the artwork worker only. Each drawing uses RGB scanline spans, with
no per-pixel Python loop, image decoder, persistent image cache or file I/O.
"""
import colorsys
from dataclasses import dataclass, field
from hashlib import blake2s
from math import isqrt, sin

from music_art import SIZE


@dataclass(frozen=True)
class Theme:
    cover: bytes = field(repr=False)
    bg: str
    glow: str
    accent: str
    style: str
    wash: object = field(default=None,repr=False,compare=False)
    texture: object = field(default=None,repr=False,compare=False)


# Night, middle, highlight, secondary ink and light paper.
_PALETTES = tuple(tuple(bytes.fromhex(v) for v in row.split()) for row in (
    "171435 593c92 f95577 ffad77 fff2c5",
    "0a1e39 15599b 35c5ca 97f1df fffee3",
    "281433 80315f f06446 ffbd38 fff5d5",
    "141241 4a41ad a47af8 f598ba fff1ec",
    "0e2935 156266 48bb93 f9c56a fffee0",
    "111d3c 3647a3 528efb 5ce9e1 fff6d9",
    "290f2d 952754 f24371 f99e9e ffeaee",
    "142238 295971 e06650 f4be83 fef0ce",
))


def _sample(cover):
    """Vote on 24 hue sectors. Grey margins and black bars do not outvote colour."""
    bins = [[0.,0.,0.] for _ in range(24)]
    # Offset alternate lines to avoid aliasing stripes in a regularly spaced grid.
    step = SIZE//24
    for j in range(24):
        start = ((j*step + step//2)*SIZE + step//4 + (j%2)*(step//2))*3
        for offset in range(start,start+SIZE*3,step*3):
            r,g,b = cover[offset:offset+3]
            hi, lo = max(r,g,b), min(r,g,b)
            if hi-lo < 14 or hi < 38:
                continue
            h,s,_ = colorsys.rgb_to_hsv(r,g,b)
            weight = (hi-lo)**.6
            sector = round(h*24)
            group = bins[sector%24]
            group[0] += weight
            group[1] += weight*(h-sector/24)
            group[2] += weight*s
    i = max(range(24), key=lambda k: bins[k][0]+.45*(bins[k-1][0]+bins[(k+1)%24][0]))
    mass,shift,sat = bins[i]
    if mass < 60:
        return .62,.025,"银灰"
    hue = (i/24 + shift/mass)%1
    style = ("朱砂","琥珀","金黄","青柠","翠绿","薄荷",
             "碧海","晴空","深蓝","紫罗兰","兰紫","蔷薇")[round(hue*12)%12]
    return hue,sat/mass,style


def _hex(h,s,v):
    return "#%02X%02X%02X" % tuple(round(k*255) for k in colorsys.hsv_to_rgb(h%1,s,v))


def _mix(a,b,t):
    return bytes((int(a[0]+(b[0]-a[0])*t),
                  int(a[1]+(b[1]-a[1])*t),
                  int(a[2]+(b[2]-a[2])*t)))


def _draw(seed, design, palette):
    """All coordinates use the 768-pixel master sleeve design."""
    dark,mid,hot,warm,light = palette
    size = SIZE
    canvas = bytearray(size*size*3)
    pixels = memoryview(canvas)

    def span(y,x1,x2,ink):
        lo,hi = 0 if x1 < 0 else x1, size if x2 > size else x2
        if lo < hi and 0 <= y < size:
            pixels[(y*size+lo)*3:(y*size+hi)*3] = ink*(hi-lo)

    def wash(y0,y1,top,bottom):
        for y in range(y0,y1):
            span(y,0,size,_mix(top,bottom,(y-y0)/(y1-y0)))

    def circle(cx,cy,r,c,edge=0,end=None,bands=False):
        for y in range(max(0,cy-r),min(size,cy+r+1)):
            if bands and y>cy and (y-cy)%20 < (y-cy)//15:
                continue
            v = (y-cy)**2
            w = isqrt(r*r-v)
            ink = _mix(c,end,(y-cy+r)/(r*2)) if end else c
            if edge and v < (r-edge)**2:
                cut = isqrt((r-edge)**2-v)
                span(y,cx-w,cx-cut,ink)
                span(y,cx+cut+1,cx+w+1,ink)
            else:
                span(y,cx-w,cx+w+1,ink)

    def stars(n):
        for i in range(n):
            x = (seed[i%16]*11+211*i)%size
            y = (seed[(i+7)%16]*5+171*i)%size
            if i%13:
                span(y,x,x+2,light)
                span(y+1,x,x+2,light)
            else:
                for v in range(-12,13):
                    dx = 13//(abs(v)+1)
                    span(y+v,x-dx,x+dx+1,light)

    shift = seed[2]-128
    if design == 0:
        # Striped solar disk above a bay, with staggered reflected highlights.
        horizon,cx = 471+shift//3,384+shift
        wash(0,275,dark,mid)
        wash(275,horizon,mid,hot)
        wash(horizon,size,mid,dark)
        stars(43)
        cy = horizon-146
        circle(cx,cy,180,light,end=warm,bands=True)
        for i in range(63):
            x = cx + ((seed[i%16]*7+i*57)%151-75)*(i+22)//40
            w = 14+seed[(i+4)%16]//5
            ink = _mix(warm,mid,i/68)
            for dy in range(2+i%3):
                span(horizon+4+i*5+dy,x-w,x+w,ink)
        for side in (0,1):
            for i in range(3):
                h = horizon-17+side*15+i*69
                tip = (cx-72 if not side else size-cx-77)-48*i
                ink = _mix(mid,dark,.35+side*.11+i*.27)
                for y in range(h-127,h+12):
                    t = (y-h+127)/127
                    width = int(tip*(t**1.45 if t<1 else 1.-(t-1)*6)+15*sin(y/17+seed[6]))
                    span(y,0 if not side else size-width,width if not side else size,ink)
    elif design == 1:
        # A vinyl sleeve with a clipped colour field, grooves and a centre label.
        wash(0,size,warm,hot)
        cx,cy = 384+shift//2,390
        for y in range(size):
            span(y,0,y-150,mid)
            span(y,y+225,size,dark)
        circle(cx,cy,316,light)
        circle(cx,cy,309,b"\x0b\x0b\x18",end=dark)
        # The record lies entirely within the 768px sleeve. Calculate one
        # octant and reflect short strokes instead of clipping 8 arcs per row.
        stride = size*3
        center = (cy*size+cx)*3
        for radius in (143,153,168,178,188,204,214,224,234,250,260,277,287,297):
            ink = _mix(dark,mid,.29+(radius%5)/11)
            for v in range(isqrt(radius*radius//2)+1):
                h = isqrt(radius*radius-v*v)
                a,b,c,d = v*stride,h*3,h*stride,v*3
                for offset in (a+b,a-b,b-a,-a-b,c+d,c-d,d-c,-c-d):
                    pixels[center+offset:center+offset+3] = ink
        # Reflected light cuts across both sides of the record.
        for delta in range(-282,283):
            if abs(delta) < 102:
                continue
            w = isqrt(300**2-delta**2)
            x = round(delta*(.65+shift/520))
            width = abs(delta)//4
            for left,right,color in ((-width,0,mid),(3,9,warm)):
                span(cy+delta,cx+max(-w,x+left),cx+min(w,x+right),color)
        circle(cx,cy,127,warm,end=hot)
        circle(cx,cy,113,light,2)
        circle(cx,cy,43,dark,3)
        circle(cx,cy,13,light)
        for i in range(19):
            h = 3+seed[i%16]%15
            for y in range(cy-72-h,cy-72+h):
                span(y,cx-55+i*6,cx-52+i*6,dark)
    elif design == 2:
        # Interlaced spectrum bands twisting through an oversized disc.
        wash(0,size,mid,dark)
        circle(405+shift,394,259,light,end=warm)
        circle(405+shift,394,224,dark,end=mid)
        count = 9+seed[5]%4
        colors = [_mix(hot,light,i/(count-1)) for i in range(count)]
        for y in range(size):
            t = y/(112+seed[3]%38)+seed[4]/47
            x = 382+160*sin(t)+shift//3
            dx = 23+13*sin(t+1.8)
            for i,ink in enumerate(colors):
                left = int(x+dx*(i-count*.5))
                span(y,left,left+int(dx*.79),ink)
        stars(18)
    else:
        # Orbital poster. Elliptic light trails travel behind a crescent.
        wash(0,size,dark,mid)
        stars(97)
        cx,cy = 384+shift//2,350
        for r in (275,285,355,365,480):
            circle(cx,cy,r,_mix(mid,light,.45),1)
        for front in (False,True):
            if front:
                circle(cx,cy,213,light,end=hot)
                circle(cx+68,cy-52,195,dark,end=mid)
            for radius in (109,122,135):
                for dy in range(0,radius+1):
                    t = dy if front else -dy
                    x = cx+2*t
                    outer = 3*isqrt(radius**2-t*t)
                    inner = 3*isqrt(max(0,(radius-3)**2-t*t))
                    span(cy+t,x-outer,x-inner+1,warm)
                    span(cy+t,x+inner,x+outer+1,warm)
        circle(cx-202,cy-201,35,warm,end=hot)
        circle(cx+188,cy+297,51,light,end=hot)
    return bytes(canvas)


def theme(title: str, artist: str, cover: bytes=b"", genre: str="") -> Theme:
    if isinstance(cover,bytes) and len(cover)==SIZE*SIZE*3:
        hue,saturation,style = _sample(cover)
    else:
        title, artist, genre = (str(x or "")[:256].strip().casefold() for x in (title,artist,genre))
        seed = blake2s("\0".join((artist,title,genre)).encode("utf8","replace"),digest_size=16).digest()
        design = seed[0]%4
        for i,words in enumerate((
            ("日落","晚风","海","夏","sunset","piano","钢琴","bossa","民谣"),
            ("爵士","黑胶","jazz","lo-fi","lofi","soul","蓝调","blues"),
            ("节奏","舞曲","电音","摇滚","dance","rock","edm","arcade","funk"),
            ("月","星","梦","夜","ambient","dream","space","moon","night","galaxy"),
        )):
            if any(k in genre or k in title for k in words):
                design = i
                break
        palette = _PALETTES[seed[1]%len(_PALETTES)]
        cover = _draw(seed,design,palette)
        hue,saturation,_ = colorsys.rgb_to_hsv(*palette[2])
        style = ("落日海湾","黑胶时光","光谱变奏","月球轨道")[design]
    # Use a dark backdrop even for near-white art. Accent stays legible over
    # either gradient stop. Neutral artwork retains a nearly neutral palette.
    s = min(.77,saturation*.64+.16) if saturation>.05 else .07
    return Theme(cover,_hex(hue-.025,s,.208),_hex(hue,s,.338),_hex(hue,s*.33,1.),style)
