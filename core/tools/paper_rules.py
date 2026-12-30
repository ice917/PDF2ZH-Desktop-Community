"""Local structure plan. Never infer a missing glyph from a model response."""
import datetime
import difflib
import re
import translation_memory as TM

def compact(s):
    return ''.join(s.split())

def page_stream(page):
    # Keep numeric listing labels beside monospace runs. Only use measured gaps.
    chars=[]; gaps={}; mono=set()
    prev=None
    for block in page.get_text('dict',flags=0)['blocks']:
        for line in block.get('lines',[]):
            for span in line['spans']:
                text=span['text']
                code=bool(span['flags']&8 or re.search('Courier|Mono|Consolas|Typewriter',span['font'],re.I))
                if not code and not text.strip().isdigit():
                    prev=None
                    continue
                x,y,right,_=span['bbox']
                if prev:
                    if abs(y-prev[1])>span['size']*.55:gaps[len(chars)]='\n'
                    elif x-prev[0]>span['size']*.21:gaps[len(chars)]=' '
                else:gaps[len(chars)]='\n'
                for c in text:
                    if c.isspace():
                        gaps.setdefault(len(chars),' ')
                    else:
                        if code:mono.add(len(chars))
                        chars.append(c)
                prev=right,y
    return ''.join(chars),gaps,mono

def align(text,stream):
    flat=compact(text)
    raw,gaps,mono=stream
    if not flat or len(flat)>15000 or len(raw)>50000:return None
    start=raw.find(flat)
    if start>=0:
        if raw.find(flat,start+1)>=0 and len(flat)<12 and flat!='end':return None
        positions=list(range(start,start+len(flat)))
    else:
        if len(flat)<30:return None
        positions=[None]*len(flat)
        for a,b,n in difflib.SequenceMatcher(None,flat,raw,autojunk=False).get_matching_blocks():
            positions[a:a+n]=range(b,b+n)
        # PDF extraction can remove a discretionary hyphen, never invent a digit.
        if None in positions or positions[-1]-positions[0]+1>len(flat)+3:return None
        if any(raw[a+1:b].strip('-') for a,b in zip(positions,positions[1:])):return None
    if sum(p in mono for p in positions)<.78*len(flat):return None
    result=''.join(gaps.get(p,'')+c for p,c in zip(positions,flat)).strip()
    if re.search(r'(?m)^#?S\d+\s*$',result):return None
    return result

IDENT = re.compile(r'(?<![A-Za-z0-9_])[A-Za-z][A-Za-z0-9_]{0,39}(?![A-Za-z0-9_])')

def font_evidence(page):
    """Compact text and coordinates of actual identifier fonts, not a word list."""
    parts=[]
    marks=[]
    pos=0
    for block in page.get_text('dict',flags=0)['blocks']:
        for line in block.get('lines',[]):
            for span in line['spans']:
                text=span['text']
                if re.search('Courier|Mono|Consolas|Typewriter',span['font'],re.I):
                    # Headings, comments and code listings can also be monospace.
                    if IDENT.fullmatch(text.strip()) and any(
                            not re.search('Courier|Mono|Consolas|Typewriter',other['font'],re.I)
                            and re.search('[A-Za-z]{2,}',other['text']) for other in line['spans']):
                        m=IDENT.search(text)
                        marks.append((pos+len(compact(text[:m.start()])),m[0]))
                elif re.search('Math|MTMI|Symbol|Italic',span['font'],re.I):
                    for m in re.finditer('[α-ωΑ-Ω]',text):
                        marks.append((pos+len(compact(text[:m.start()])),m[0]))
                parts.append(compact(text))
                pos+=len(parts[-1])
    return ''.join(parts),marks

def identifier_ranges(text,evidence):
    raw,marks=evidence
    offsets=[i for i,c in enumerate(text) if not c.isspace()]
    flat=compact(text)
    matches=set()
    for pos,name in marks:
        end=pos+len(name)
        # Require a unique aligned neighbourhood, even for common words like low.
        for left,right in ((6,6),(10,0),(0,10),(4,4)):
            if pos<left or end+right>len(raw):continue
            context=raw[pos-left:end+right]
            start=flat.find(context)
            if start<0 or flat.find(context,start+1)>=0:continue
            i=offsets[start+left]
            j=i+len(name)
            if text[i:j]!=name:continue
            token=IDENT.match(text,i)
            if name.isascii() and (not token or token.end()!=j):continue
            matches.add((i,j,name))
            break
    return sorted(matches)

def identifiers(job,src):
    plan=TM.read(job/'out/structure.json',{})
    if plan.get('source')!=TM.digest(src):return {}
    return {int(k):v for k,v in plan.get('identifiers',{}).items()}

def identifier_errors(locks,dst):
    from collections import Counter
    errors=[]
    for k,rows in locks.items():
        if not dst.get(k):continue
        counts=Counter(IDENT.findall(dst[k]))
        needed=Counter(row[2] for row in rows)
        missing=[name for name,n in needed.items() if
                 (counts[name] if name.isascii() else dst[k].count(name))<n]
        if missing:errors.append((k,'V2','原页变量缺失或拼写变化 '+'、'.join(missing)))
    return errors

def build(job,src,manifest):
    import pymupdf as fitz
    srcfile=job/'source.pdf'
    key=TM.digest([TM.module_id('paper_rules'),TM.read(job/'meta.json',{}).get('parser'),
                   (job/'source.sha').read_text().strip(),manifest,src])
    path=job/'out/structure.json'
    old=TM.read(path,{})
    if old.get('id')==key:return current(job,src)
    codes={};mixed={};locks={};evidence={}
    with fitz.open(srcfile) as doc:
        streams={}
        for item in manifest['items']:
            k=int(item['key'][1:])
            if item.get('dnt') or k not in src:continue
            text=src[k]
            if re.match(r'(?i)^\s*(?:PART|SECTION|CHAPTER)\s+\d',text):continue
            if not re.search(r'=|^_+PART|^(?:end|else|while|if|function)\b|^\w+\s*\([^)]*,|[,;].*\)\s*;',text):continue
            if '[[M' in text:continue
            chunks=text.split('⋮')
            if len(chunks)!=len(item['parts']):continue
            restored=[]
            for part,chunk in zip(item['parts'],chunks):
                n=int(part.get('true_page') or part['page'])-1
                if not 0<=n<len(doc):break
                if n not in streams:streams[n]=page_stream(doc[n])
                value=align(chunk,streams[n])
                if not value:break
                restored.append(value)
            if len(restored)==len(chunks):
                codes[k]='⋮'.join(restored)
            elif len(chunks)==1 and 0<=n<len(doc):
                # A mixed paragraph may contain MATLAB vector assignments.
                for m in INLINE.finditer(text):
                    value=align(m[0],streams[n])
                    if value and compact(value)==compact(m[0]):
                        mixed.setdefault(k,[]).append([m[0],value.replace('\n',' ')])
        for item in manifest['items']:
            k=int(item['key'][1:])
            if k in codes or k not in src or item.get('dnt') or re.match(r'(?i)^\s*PART\s+\d',src[k]):continue
            chunks=src[k].split('⋮')
            if len(chunks)!=len(item['parts']):continue
            offset=0
            for part,chunk in zip(item['parts'],chunks):
                page=int(part.get('true_page') or part['page'])-1
                if 0<=page<len(doc) and len(re.findall(r'\b[a-z]{3,}\b',chunk))>=3:
                    if page not in evidence:evidence[page]=font_evidence(doc[page])
                    for i,j,name in identifier_ranges(chunk,evidence[page]):
                        locks.setdefault(k,[]).append([offset+i,offset+j,name])
                offset+=len(chunk)+1
    TM.write(path,dict(id=key,source=TM.digest(src),codes=codes,mixed=mixed,identifiers=locks))
    return codes

def current(job,src):
    plan=TM.read(job/'out/structure.json',{})
    if plan.get('source')!=TM.digest(src):return {}
    return {int(k):v for k,v in plan['codes'].items() if compact(src[int(k)])==compact(v)}

def ordinal(source,target):
    # Only compare title labels, never turn arbitrary Chinese numbers into digits.
    m=re.match(r'^\s*(PART|CHAPTER|SECTION)\s+([1-9]\d?)\b(?!\.\d)',source,re.I)
    if not m:return target
    n=int(m[2]); digits='零一二三四五六七八九'
    label=digits[n] if n<10 else (digits[n//10] if n>=20 else '')+'十'+(digits[n%10] if n%10 else '')
    kind={'PART':'部分','CHAPTER':'章','SECTION':'节'}[m[1].upper()]
    return re.sub(r'^\s*第\s*'+label+r'\s*'+kind,'第'+str(n)+kind,target,count=1)

MONTHS='January February March April May June July August September October November December'.split()
EN_DATE=re.compile(r'\b(\d{1,2}) ('+'|'.join(MONTHS)+r') (\d{4})\b')
ZH_DATE=re.compile(r'(\d{4})年(\d{1,2})月(\d{1,2})日')

def compare_numbers(source,target):
    target=ordinal(source,target)
    # Match only complete calendar dates in publication metadata, in order.
    if not re.match(r'^(Received|Revised|Accepted|Published online)\s*:',source):return source,target
    en=EN_DATE.findall(source)
    zh=ZH_DATE.findall(target)
    if not en or not zh:return source,target
    try:
        a=[datetime.date(int(y),MONTHS.index(m)+1,int(d)) for d,m,y in en]
        b=[datetime.date(int(y),int(m),int(d)) for y,m,d in zh]
    except ValueError:return source,target
    if a!=b:return source,target
    return EN_DATE.sub(' ',source),ZH_DATE.sub(' ',target)

def annotations(source,target):
    def sub(m):
        term=m[1].strip()
        if re.search(r'(?<![A-Za-z])'+re.escape(term)+r'(?![A-Za-z])',source,re.I):return ''
        return m[0]
    return re.sub(r'(?<=[一-鿿])[（(]([A-Za-z][A-Za-z -]{2,70})(?:[,，]\s*[A-Z][A-Z0-9-]{1,10}(?=[）),，;；])|[）)])',sub,target)

PARAM=re.compile(r'(?<![A-Za-z0-9_])([a-zA-Z][a-zA-Z0-9_]*)\s*=\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)(?![0-9A-Za-z_]|\.\d)')
def parameters(s):
    return PARAM.findall(s)
def param_list(s):
    return len(parameters(s))>=4 and bool(re.match(r'(?i)^(?:with|where|given)\s+',s))

def format_local(source,text):
    if not text:return text
    if param_list(source):
        for name,value in set(parameters(source)):
            if source.count(name+'=='):continue
            pat=r'(?<![a-zA-Z0-9_])'+re.escape(name)+r'\s*(?:=\s*=|为\s*=、?|=\s*为)\s*'+re.escape(value)+r'(?![\deE]|\.\d)'
            text=re.sub(pat,lambda _:name+' = '+value,text)
    if not re.search(r'[\[\]{}=\\$]|https?://',text):
        text=re.sub(r'(?<=[一-鿿]) {2,}(?=[一-鿿])','',text)
        text=re.sub(r'(?<=[一-鿿]), *(?=[一-鿿])','，',text)
    return text

def markers(text):
    def norm(m):
        return '[['+re.sub(r'\s+','',m[1]).upper().replace('＿','_')+']]'
    return re.sub(r'[\[［]\s*[\[［]\s*(PG|F\s*[_＿]\s*\d+)\s*[\]］]\s*[\]］]',norm,text,flags=re.I)

def groups(segs,limit,chars):
    units=[]
    for k,v in segs:
        if units and units[-1][-1][0]+1==k and TM.split_sentence(units[-1][-1][1],v):
            units[-1].append((k,v))
        else:units.append([(k,v)])
    batch=[];size=tokens=0
    for unit in units:
        amount=sum(len(v) for _,v in unit)
        cost=sum(len(re.findall(r"[A-Za-z]{1,6}|\d{1,3}|[^\sA-Za-z0-9]",v)) for _,v in unit)
        if batch and (batch[-1][0]+1!=unit[0][0] or len(batch)+len(unit)>limit or size+amount>chars or tokens+cost>1300):
            yield batch
            batch=[];size=tokens=0
        if len(unit)>limit or amount>chars:
            for pair in unit:yield [pair]
            continue
        batch.extend(unit);size+=amount;tokens+=cost
    if batch:yield batch

INLINE=re.compile(r'\b[A-Za-z]\w*\s*=\s*\[[^\[\]⋮\n]{6,500}\]\s*;')
def mixed_map(job,src):
    plan=TM.read(job/'out/structure.json',{})
    if plan.get('source')!=TM.digest(src):return {}
    return {int(k):pairs for k,pairs in plan.get('mixed',{}).items()}

def restore_inline(text,pairs):
    for old,new in pairs:
        if compact(old)!=compact(new):continue
        text=text.replace(old,new)
    return text

def local_pass(src,dst,codes,mixed,locked):
    out=dict(dst);changes={}
    for k,text in dst.items():
        if k in locked or k not in src:continue
        after=codes[k] if k in codes else format_local(src[k],restore_inline(text,mixed.get(k,[])))
        if after!=text:
            out[k]=after
            changes[k]='保留原页代码' if k in codes else '修复格式或参数'
    return out,changes

def aliases(todo,src,plan,locked):
    # Only share work with identical source, neighbours and terminology.
    first={};dupes={}
    for k,text in todo:
        ctx=tuple(src.get(i) if i not in locked else None for i in (k-2,k-1,k+1))
        key=(text,ctx,TM.digest(plan['segments'].get(str(k),[])))
        if key in first:dupes[k]=first[key]
        else:first[key]=k
    return dupes
