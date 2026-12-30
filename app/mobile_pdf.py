"""Create a separate phone copy. Detect gutters at low resolution; keep PDF vectors."""
from pathlib import Path
import sys
import os
import tempfile
import pymupdf as fitz


def runs(mask):
    import numpy as np
    edges = np.flatnonzero(np.diff(np.r_[False,mask,False]))
    return list(zip(edges[::2],edges[1::2]))


def regions(page):
    import numpy as np
    rect = page.rect
    if page.rotation or rect.width > rect.height or rect.width < 250:
        return [rect]
    scale = min(2,1250/rect.width,4000/rect.height)
    pix = page.get_pixmap(matrix=fitz.Matrix(scale,scale),colorspace=fitz.csGRAY)
    ink = np.frombuffer(pix.samples,dtype=np.uint8).reshape(pix.height,pix.width)<246
    h,w = ink.shape
    # Require repeated text lines on both sides. Avoid splitting single-column
    # pictures, title pages or scans without a usable text layer.
    lines = [fitz.Rect(line['bbox']) for block in page.get_text('dict',flags=0)['blocks']
             for line in block.get('lines',[]) if line['bbox'][2]-line['bbox'][0]>rect.width*.19]
    mid=rect.width/2
    if min(sum(l.x1<mid+3 for l in lines),sum(l.x0>mid-3 for l in lines))<5:
        return [rect]
    pad=max(3,int(w*.004))
    # Horizontal whitespace separates full-width material from two-column bands.
    gaps=runs(~ink.any(axis=1))
    cuts=[0]+[int((a+b)//2) for a,b in gaps if b-a>=max(4,scale*2) and a>0 and b<h]+[h]
    bands=[]
    for top,bottom in zip(cuts,cuts[1:]):
        band=ink[top:bottom]
        # A gap between words in a centered title can mimic the gutter.
        across=band[:,w//2-pad:w//2+pad].any() or any(
            l.x0 < mid-4 and l.x1 > mid+4 and top <= (l.y0+l.y1)*scale/2 < bottom
            for l in lines)
        if bands and bands[-1][2]==across:
            bands[-1][1]=bottom
        else:
            bands.append([top,bottom,across])
    # Avoid a separate page containing only a centered folio. Render this
    # in the right column's bottom margin instead of bisecting the number.
    footer = None
    if len(bands)>1 and bands[-1][2] and not bands[-2][2]:
        top=bands[-1][0]
        tail=fitz.Rect(0,top/scale,rect.width,rect.height)
        if (top>h*.84 and page.get_text(clip=tail).strip().isdigit()
                and not ink[top:,:int(.46*w)].any() and not ink[top:,int(.54*w):].any()):
            footer=tail
            bands.pop()
    parts=[]
    for a,b,wide in bands:
        split=not wide and b-a>h*.075
        if split:
            split=all(ink[a:b,x:y].any() for x,y in ((0,w//2),(w//2,w)))
        if split:
            split=all(any(a < l.y0*scale and l.y1*scale < b and
                          abs(l.x0-side)<rect.width*.18 for l in lines)
                      for side in (0,mid))
        if parts and not split and not parts[-1][2]:
            parts[-1][1]=b
        else:
            parts.append([a,b,split])
    if not any(split for _,_,split in parts) or len(parts)>7:
        return [rect]
    result=[]
    for top,bottom,split in parts:
        for left,right in ([(0,w//2),(w//2,w)] if split else [(0,w)]):
            # Trim only outer blank margins. Include the whole original band.
            cols=np.flatnonzero(ink[top:bottom,left:right].any(axis=0))
            if not len(cols):
                continue
            x0=max(left,left+int(cols[0])-int(9*scale))
            x1=min(right,left+int(cols[-1])+int(9*scale)+1)
            if x1-x0 < (right-left)*.65:
                x0,x1=left,right
            result.append(fitz.Rect(x0/scale,top/scale,x1/scale,bottom/scale)&rect)
    if footer and result:
        if parts[-1][2]:
            result.append(footer)
        else:
            result[-1].y1=rect.height
    return result or [rect]


def export(source,folder):
    folder.mkdir(parents=True,exist_ok=True)
    with fitz.open(source) as src,fitz.open() as dst:
        if src.needs_pass or not src.page_count:
            raise ValueError('无法读取加密或空白 PDF')
        for page in src:
            clips=regions(page)
            footer=None
            if len(clips)>1 and clips[-1].width==page.rect.width and clips[-1].y0>page.rect.height*.84 and page.get_text(clip=clips[-1]).strip().isdigit():
                footer=clips.pop()
            for index,area in enumerate(clips):
                if footer and index==len(clips)-1:
                    tile=dst.new_page(width=area.width,height=area.height+footer.height)
                    tile.show_pdf_page(fitz.Rect(0,0,area.width,area.height),src,page.number,clip=area)
                    mid=page.rect.width/2
                    small=fitz.Rect(mid-35,footer.y0,mid+35,page.rect.height)
                    tile.show_pdf_page(fitz.Rect(area.width/2-35,area.height,area.width/2+35,tile.rect.height),
                                       src,page.number,clip=small)
                    continue
                dst.insert_pdf(src,from_page=page.number,to_page=page.number,final=0)
                if area!=page.rect:
                    origin=page.cropbox_position
                    dst[-1].set_cropbox(area+(origin.x,origin.y,origin.x,origin.y))
        fd,name=tempfile.mkstemp(dir=folder,suffix='.tmp')
        os.close(fd)
        temp=Path(name)
        try:
            dst.save(temp,garbage=3,deflate=True)
            with fitz.open(temp) as check:
                if len(check)!=len(dst) or len(check)<len(src):
                    raise ValueError('手机版页数校验失败')
            for n in range(1,10000):
                path=folder/(source.stem+'-手机阅读'+str(n)+'.pdf')
                if not path.exists():
                    temp.rename(path)
                    return path
            raise ValueError('手机阅读版本过多')
        finally:
            temp.unlink(missing_ok=True)


if __name__=='__main__':
    print(export(Path(sys.argv[1]),Path(sys.argv[2])))
