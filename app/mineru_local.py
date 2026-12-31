"""Local MinerU adapter. The original intermediate document stays read-only."""
import json
import os
from pathlib import Path
import re
import subprocess
import unicodedata

import pymupdf as fitz

LOCAL = Path(__file__).resolve().parents[1] / 'MinerU'
HOME = LOCAL if (LOCAL/'py/python.exe').is_file() or (LOCAL/'env457/Scripts/python.exe').is_file() else Path('D:/MinerU')
WORKER = Path(__file__).resolve().with_name('mineru_worker.py')
MIDDLE = Path('mineru/middle_json.json')
TYPES = {'text', 'doc_title', 'paragraph_title', 'page_footnote'}
MARK = re.compile(r'\[\[M[0-9]+\]\]')


def has_scan(doc):
    for page in doc:
        if len(re.findall(r'[A-Za-z]', page.get_text())) >= 32:
            continue
        if any(fitz.Rect(im['bbox']).get_area() > page.rect.get_area() * .6
               for im in page.get_image_info()):
            return True
    return False


def run(action):
    python = HOME / 'py/python.exe'
    if not python.exists():python = HOME / 'env457/Scripts/python.exe'
    if not python.exists():
        raise RuntimeError(f'本机缺少 {HOME / "env457"}，请安装 MinerU 4.5.7 或为文字版重新选择 PDF2ZH。')
    # Only forward Windows runtime paths and job-specific directories.
    env = {k: os.environ[k] for k in (
        'SYSTEMROOT','WINDIR','COMSPEC','TEMP','TMP','USERPROFILE','HOME','APPDATA',
        'LOCALAPPDATA','HF_HOME','XDG_CACHE_HOME','MPLCONFIGDIR','NUMBER_OF_PROCESSORS'
    ) if k in os.environ}
    cfg = Path('mineru/cpu.yaml').resolve()
    cfg.parent.mkdir(exist_ok=True)
    cfg.write_text('model:\n  onnx_device: cpu\n  base_dir: ' + json.dumps((HOME / 'models').as_posix(), ensure_ascii=False) + '\n', 'utf8')
    env.update(MINERU_CONFIG=str(cfg), MINERU_HOME=str(HOME), MINERU_MODEL_SOURCE='local',
               HF_HUB_OFFLINE='1', PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1',
               PATH=str(Path(env['SYSTEMROOT'])/'System32')+';'+env['SYSTEMROOT'])
    log = Path('logs/mineru-'+action+'.log')
    with log.open('wb') as stream:
        ret = subprocess.run([python,'-B','-u',WORKER,action],env=env,stdin=subprocess.DEVNULL,
                             stdout=stream, stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW)
    if ret.returncode:
        raise RuntimeError('MinerU 失败，详见 '+str(log)+'\n'+log.read_text('utf8',errors='replace')[-320:])


def candidates(nodes):
    for block in nodes:
        kind = block['type']
        content = block.get('content')
        if kind in ('image','table','chart','code','list','index'):
            if isinstance(content,list):
                yield from candidates(content)
        elif kind in TYPES or kind.endswith(('_caption','_footnote')):
            yield block


def segment(block):
    pieces, keep = [], {}
    for span in block['content']:
        if span['type']=='text' and not {'superscript','subscript'}.intersection(span.get('styles',[])):
            pieces.append(span['content'])
        else:
            marker = '[[M%d]]' % (len(keep)+1)
            keep[marker] = span
            pieces.append(marker)
    raw = ''.join(pieces).strip()
    if MARK.findall(raw)!=list(keep):
        raise ValueError('原文与 MinerU 保留标记冲突')
    return raw, keep


def rows(document):
    for n,page in enumerate(document['pages'],1):
        if page['page_idx']!=n-1:
            raise ValueError('MinerU 页码不连续')
        segs = []
        for block in candidates(page['blocks']):
            raw,keep = segment(block)
            if not re.search('[A-Za-z]',MARK.sub('',raw)):
                continue
            segs.append((block,raw,keep))
        yield n,segs


def extract(count):
    run('extract')
    doc = json.loads(MIDDLE.read_text('utf8'))
    if len(doc['pages'])!=count:
        raise ValueError('MinerU 解析页数与原文不符')
    with Path('layout.jsonl').open('w',encoding='utf8') as stream:
        for n,segs in rows(doc):
            if not segs:
                print(f'>> 第 {n} 页未检出英文正文，请核对原页',flush=True)
            line = dict(page=n,pageid=n-1,vars={},segs=[
                dict(raw=raw,trans=raw,continues_prev=bool(block.get('continues_prev')))
                for block,raw,_ in segs])
            print(json.dumps(line,ensure_ascii=False),file=stream)
    return range(1,count+1)


def replace(block, raw, keep, text):
    if sorted(MARK.findall(text))!=sorted(keep):
        raise ValueError('请原样保留 [[M数字]] 公式、链接及上下标')
    if text==raw:
        return
    spans = []
    for part in re.split('('+MARK.pattern+')',text):
        if part:
            spans.append(keep.get(part,dict(type='text',content=part)))
    block['content'] = spans


def prepare_page(page):
    # Split shallow overlaps in vertically stacked text boxes (e.g. names and affiliations).
    boxes = sorted((b['bbox'] for b in page['blocks'] if b['type'] in TYPES and b.get('bbox')),
                   key=lambda b:b[1])
    for i,a in enumerate(boxes):
        for b in boxes[i+1:]:
            if b[1]>=a[3]:
                break
            overlap = min(a[2],b[2])-max(a[0],b[0])
            if (overlap > .75*min(a[2]-a[0],b[2]-b[0]) and a[1]<b[1]<a[3]<b[3]
                    and a[3]-b[1] < .7*min(a[3]-a[1],b[3]-b[1])):
                a[3] = b[1] = (b[1]+a[3])/2
    for block in candidates(page['blocks']):
        for idx,span in enumerate(block['content']):
            if span['type']=='text':
                # OCR may assign the opening bracket of a numeric interval to both spans.
                prev = block['content'][idx-1] if idx else {}
                if (prev.get('type')=='equation_inline' and prev['content'].rstrip().endswith(r'\in [')
                        and re.match(r'^\s*\[\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?\s*\]',span['content'])):
                    span['content'] = span['content'].lstrip()[1:]

                # Built-in PDF fonts lack supplementary mathematical italic Greek.
                span['content'] = re.sub(r'[\U0001D6A8-\U0001D7CB]',
                    lambda m:unicodedata.normalize('NFKC',m[0]),span['content'])


def reserve_asides(source, blocks):
    """Keep matched non-translatable rotated side notes out of horizontal reflow."""
    import geom_check
    if source.rotation or not any(b['type']=='aside_text' for b in blocks):
        return []
    rotated = geom_check._rotated_spans(source)
    reserved = []
    for block in list(blocks):
        if block['type']!='aside_text' or not block.get('bbox'):
            continue
        text = ''.join(s.get('content','') for s in block['content'] if s['type']=='text')
        box = fitz.Rect(block['bbox']) * fitz.Rect(0,0,1,1).torect(source.rect)
        for row in rotated:
            if (fitz.Rect(row['bbox']).intersects(box) and
                    ''.join(row['text'].split()) == ''.join(text.split())):
                blocks.remove(block)
                reserved.append(row)
                rotated.remove(row)
                break
    return reserved


def restore_aside(src, number, page, row):
    # Crop a scratch copy, removing surrounding content so it cannot leak
    # into searches / text extraction as a second invisible English page.
    with fitz.open() as scratch:
        scratch.insert_pdf(src,from_page=number,to_page=number,links=False,annots=False)
        sheet = scratch[0]
        bounds = sheet.rect
        r = (fitz.Rect(row['bbox']) + (-1,-1,1,1)) & bounds
        for outside in [(0,0,r.x0,bounds.height),(r.x1,0,bounds.width,bounds.height),
                        (r.x0,0,r.x1,r.y0),(r.x0,r.y1,r.x1,bounds.height)]:
            if not fitz.Rect(outside).is_empty:
                sheet.add_redact_annot(outside,fill=False)
        sheet.apply_redactions(images=fitz.PDF_REDACT_IMAGE_REMOVE,
                               graphics=fitz.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED)
        page.show_pdf_page(r,scratch,0,clip=r)


def render(translations):
    doc = json.loads(MIDDLE.read_text('utf8'))
    seen, expected = set(), {}
    for n,segs in rows(doc):
        expected[n] = []
        for i,(block,raw,keep) in enumerate(segs):
            key = f'{n}#{i}'
            if key not in translations:
                raise ValueError(f'第 {n} 页缺少译段 {i+1}')
            text = translations[key]
            replace(block,raw,keep,text)
            expected[n].append(text)
            seen.add(key)
    if seen!=set(translations):
        raise ValueError('MinerU 译文与原文段数不一致')
    asides = {}
    with fitz.open('source.pdf') as src:
        for i,page in enumerate(doc['pages']):
            prepare_page(page)
            if expected[i+1]:
                notes = reserve_asides(src[i],page['blocks'])
                if notes:
                    asides[i] = notes
    Path('mineru/translated.json').write_text(json.dumps(doc,ensure_ascii=False),'utf8')
    run('render')
    if asides or not all(expected.values()):
        with fitz.open('source.pdf') as src, fitz.open('out/paper-mono.pdf') as dst, fitz.open() as merged:
            if len(dst)!=len(src):
                raise ValueError('MinerU 页数不符')
            for i in range(len(src)):
                merged.insert_pdf(dst if expected[i+1] else src,from_page=i,to_page=i)
                for note in asides.get(i,[]):
                    restore_aside(src,i,merged[i],note)
            merged.save('out/rebuilt.pdf',garbage=3,deflate=True)
        Path('out/rebuilt.pdf').replace('out/paper-mono.pdf')
    validate(expected,asides)


def chinese(text):
    return ''.join(re.findall('[一-鿿]',text))


def han_embedded(page):
    # Text extraction alone succeeds even if a viewer lacks the CID mapping.
    fonts = page.get_fonts()
    return (any(xref and kind == 'ttf' and name.split('+')[-1] == 'LXGWNeoZhiSong'
                for xref,kind,_,name,*rest in fonts)
            and not any(name == 'STSong-Light' and kind == 'n/a'
                        for _,kind,_,name,*rest in fonts))


def validate(expected,asides):
    import geom_check
    report = Path('server/translated/review/几何-MinerU.md')
    report.parent.mkdir(parents=True,exist_ok=True)
    lines = ['# MinerU 原页布局复核','检查页数、页面尺寸及中文回填。公式识别、图表和局部重叠请对照双语版。']
    errors = []
    with fitz.open('source.pdf') as src, fitz.open('out/paper-mono.pdf') as dst, fitz.open() as dual:
        if len(src)!=len(dst) or len(dst)!=len(expected):
            raise ValueError('重排页数有误')
        for i,page in enumerate(dst):
            n=i+1
            if max(abs(a-b) for a,b in zip(src[i].rect,page.rect))>1:
                errors.append(f'第 {n} 页尺寸变化')
            if not expected[n]:
                lines.append(f'第 {n} 页未提取英文正文，保留原页，请核对。')
            if i in asides:
                found = geom_check._rotated_spans(page)
                for note in asides[i]:
                    if not any(geom_check._span_match(note,row) for row in found):
                        errors.append(f'第 {n} 页侧注文字、角度、字号或位置变化')
                    else:
                        lines.append(f'第 {n} 页旋转侧注通过原字形几何检查')
            actual = chinese(page.get_text())
            if any(chinese(t) for t in expected[n]) and not han_embedded(page):
                errors.append(f'第 {n} 页中文字体未嵌入，部分阅读器将显示空白')
            missing = sum(chinese(t) not in actual for t in expected[n])
            if missing:
                errors.append(f'第 {n} 页有 {missing} 段中文未能完整核对')
            lines.append(f'第 {n} 页 · {len(expected[n])} 段 · {len(actual)} 个汉字')
            dual.insert_pdf(src,from_page=i,to_page=i)
            dual.insert_pdf(dst,from_page=i,to_page=i)
        dual.save('out/paper-dual.pdf',garbage=3,deflate=True)
    report.write_text('\n\n'.join(lines+errors),'utf8')
    if errors:
        raise ValueError('；'.join(errors[:3])+'，请查看待查样稿')
