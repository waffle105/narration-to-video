#!/usr/bin/env python3
"""Native annotation layers. Requires Pillow; no image editing or video engine."""
import argparse
import bisect
import math
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont


def clamp(value):
    if not math.isfinite(value):
        raise ValueError('Animation values must be finite')
    return max(0., min(1., value))


def ease_out(value):
    return 1 - (1 - clamp(value)) ** 3


def smoothstep(value):
    t = clamp(value)
    return t * t * (3 - 2 * t)


def ellipse_path(box, progress=1., rotation=0., start=-.18):
    """box=(left,top,right,bottom). Return near-uniform arc-length points."""
    x0, y0, x1, y1 = box
    if x1 <= x0 or y1 <= y0:
        raise ValueError('Ellipse box must have positive width and height')
    p = clamp(progress)
    if p == 0:
        return []
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    rx, ry = (x1 - x0) / 2, (y1 - y0) / 2
    ca, sa = math.cos(rotation), math.sin(rotation)
    raw, cumulative = [], [0.]
    for i in range(2049):
        a = start + math.tau * i / 2048
        x, y = rx * math.cos(a), ry * math.sin(a)
        raw.append((cx + x * ca - y * sa, cy + x * sa + y * ca))
        if i:
            cumulative.append(cumulative[-1] + math.dist(raw[-2], raw[-1]))
    end = cumulative[-1] * p
    count = max(2, math.ceil(end / 1.5) + 1)
    result = []
    for j in range(count):
        distance = end * j / (count - 1)
        k = min(2048, max(1, bisect.bisect_left(cumulative, distance)))
        u = (distance - cumulative[k-1]) / max(1e-12, cumulative[k] - cumulative[k-1])
        a, b = raw[k-1], raw[k]
        result.append((a[0] + (b[0]-a[0])*u, a[1] + (b[1]-a[1])*u))
    return result


def _paint(size, bounds, painter, scale):
    if scale < 1:
        raise ValueError('Supersampling scale must be at least 1')
    result = Image.new('RGBA', size)
    x0, y0 = max(0, math.floor(bounds[0])), max(0, math.floor(bounds[1]))
    x1, y1 = min(size[0], math.ceil(bounds[2])), min(size[1], math.ceil(bounds[3]))
    if x1 <= x0 or y1 <= y0:
        return result
    high = Image.new('RGBA', ((x1-x0)*scale, (y1-y0)*scale))
    xy = lambda point: ((point[0]-x0)*scale, (point[1]-y0)*scale)
    painter(ImageDraw.Draw(high), xy, scale)
    result.alpha_composite(high.resize((x1-x0, y1-y0), Image.Resampling.LANCZOS), (x0, y0))
    return result


def ellipse_overlay(size, box, progress=1., *, color='#e6ae24', width=3.5, rotation=0., scale=3):
    """Smooth, round-capped ellipse. Apply over text; coordinates are output pixels."""
    points = ellipse_path(box, progress, rotation)
    if not points:
        return Image.new('RGBA', size)
    margin = width + 4
    bounds = (min(p[0] for p in points)-margin, min(p[1] for p in points)-margin,
              max(p[0] for p in points)+margin, max(p[1] for p in points)+margin)
    def paint(draw, xy, s):
        pp = [xy(p) for p in points];w = max(1, round(width*s))
        draw.line(pp, fill=color, width=w, joint='curve')
        r = w/2
        for x,y in [pp[0], pp[-1]]:
            draw.ellipse((x-r,y-r,x+r,y+r), fill=color)
    return _paint(size, bounds, paint, scale)


def marker_overlay(size, box, progress=1., *, color=(255,211,30,205), scale=3):
    """Broad-nib highlight. Composite BEFORE text. box=(left,top,right,bottom)."""
    x0,y0,x1,y1 = box
    if x1 <= x0 or y1 <= y0:
        raise ValueError('Marker box must have positive width and height')
    p = clamp(progress)
    if p == 0:
        return Image.new('RGBA', size)
    width, height = (x1-x0)*p, y1-y0
    wobble = min(1.3, height*.035)
    top, bottom = [], []
    for i in range(81):
        u=i/80;x=x0+width*u
        top.append((x+2*u, y0+wobble*math.sin(u*12)-1.2*u))
        bottom.append((x-2*u, y1+wobble*.7*math.sin(u*14+.3)-.7*u))
    points=top+bottom[::-1]
    def paint(draw,xy,s):draw.polygon([xy(point) for point in points],fill=color)
    return _paint(size,(x0-5,y0-5,x1+5,y1+5),paint,scale)


def fit_font(font_path, lines, max_width, max_height, *, largest=90, smallest=24, gap=16):
    """Fit already-wrapped lines; fail instead of silently overflowing."""
    lines = lines.split('\n') if isinstance(lines, str) else list(lines)
    if not lines:
        raise ValueError('Text must contain at least one line')
    probe=ImageDraw.Draw(Image.new('L',(1,1)))
    for size in range(largest,smallest-1,-1):
        f=ImageFont.truetype(str(font_path),size)
        boxes=[probe.textbbox((0,0),text,font=f,anchor='lt') for text in lines]
        width=max(max(box[2]-box[0],probe.textlength(text,font=f)) for box,text in zip(boxes,lines))
        height=sum(box[3]-box[1] for box in boxes)+gap*(len(lines)-1)
        if width<=max_width and height<=max_height:return f
    raise ValueError('Text cannot fit; shorten display copy, wrap or change layout')


def demo(path):
    """Inspect native geometry, not a proposed user video style."""
    canvas=Image.new('RGB',(1320,360),'#eeece6')
    title=ImageFont.load_default(size=28);body=ImageFont.load_default(size=43)
    for i,p in enumerate([.25,.65,1.]):
        tile=Image.new('RGBA',(440,360),'#eeece6')
        tile.alpha_composite(marker_overlay(tile.size,(47,112,368,155),p))
        d=ImageDraw.Draw(tile)
        d.text((48,42),f'Reveal {p:.0%}',font=title,fill='#626762',anchor='lt')
        d.text((48,108),'Key insight',font=body,fill='#191b1d',anchor='lt')
        d.text((95,244),'Smooth circle',font=title,fill='#191b1d',anchor='lt')
        tile.alpha_composite(ellipse_overlay(tile.size,(40,212,393,309),p,width=3.5,rotation=-.025))
        canvas.paste(tile.convert('RGB'),(i*440,0))
    target=Path(path);target.parent.mkdir(parents=True,exist_ok=True);canvas.save(target)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--demo',required=True,help='Write a native annotation contact sheet')
    args=parser.parse_args();demo(args.demo)
