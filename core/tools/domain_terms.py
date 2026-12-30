"""Domain-specific terminology for both API and manual translation."""
import re, csv, io, json, os, unicodedata
from functools import lru_cache
from pathlib import Path

ALL='通用'
WATER='水动力与仿生推进'
FIELDS=['source','target','domain','context','strict','origin']
def clean(s):
    return ' '.join(unicodedata.normalize('NFKC',str(s or '')).split())
def norm(s):
    return re.sub(r'[\s‐‑‒–—−-]+',' ',clean(s)).strip().casefold()
def make(en,zh,domain=ALL,context='',strict=False,origin='用户维护'):
    en,zh,domain,origin=map(clean,(en,zh,domain,origin))
    context='|'.join(dict.fromkeys(clean(x) for x in context.split('|') if clean(x)))
    if not norm(en) or not zh or not domain:raise ValueError('原词、译名和领域不能为空')
    if max(len(en),len(zh),len(origin))>180 or len(context)>300 or len(domain)>40:raise ValueError('词条过长，请缩短原词、译名、领域或语境词。')
    if any('<<<' in x or '>>>' in x or '\0' in x for x in [en,zh,domain,context]):raise ValueError('词条含有不支持的分隔符')
    flag=str(strict).lower().strip()
    if flag not in ('0','1','','true','false','yes','no','strict','建议','严格','是','否'):raise ValueError('严格标记请填 1 或 0')
    return dict(zip(FIELDS,[en,zh,domain,context,flag in ('1','true','yes','strict','严格','是'),origin or '用户维护']))
def identity(r):
    return (r['domain'],norm(r['source']),r['target'],tuple(sorted(norm(x) for x in r['context'].split('|'))))
def merge(rows,incoming):
    items={identity(r):r for r in rows}
    for r in incoming:items[identity(r)]=r
    return list(items.values())
def parse(text,domain=ALL):
    raw=csv.reader(io.StringIO(text.lstrip('\ufeff')),strict=True)
    out=[]; header=None;first=True
    for a in raw:
        if not a or not ''.join(a).strip() or a[0].lstrip().startswith('#'):continue
        if first:
            first=False
            h=[v.strip().lower() for v in a]
            if 'source' in h and 'target' in h:
                if len(set(h))!=len(h):raise ValueError('CSV 表头重复')
                header=h;continue
        try:
            if header:
                if len(a)!=len(header):raise ValueError('列数与表头不符')
                row=dict(zip(header,a))
                if row.get('tgt_lng','').strip().lower().replace('-','_') not in ('','zh','zh_cn','zh_hans','zh_hans_cn'):continue
                out.append(make(row['source'],row['target'],row.get('domain') or domain,row.get('context',''),row.get('strict',''),row.get('origin','CSV 导入')))
            else:
                if len(a) not in (2,3):raise ValueError('无表头时应有两列或三列')
                out.append(make(*a[:2],domain,strict=a[2] if len(a)>2 else False,origin='CSV 导入'))
        except ValueError as e:raise ValueError(f'第 {raw.line_num} 行：{e}') from e
    return merge([],out)
def csvtext(rows):
    s=io.StringIO(newline=''); w=csv.DictWriter(s,fieldnames=FIELDS,lineterminator='\n')
    w.writeheader()
    for x in rows:w.writerow(dict(x,strict=int(x['strict'])))
    return '\ufeff'+s.getvalue()
def domains(rows):
    return [ALL]+sorted({r['domain'] for r in rows}-{ALL},key=lambda x:(x!=WATER,x))
@lru_cache(maxsize=8192)
def pattern(term):
    # Match separated words, with common English noun plurals. Avoid inner substrings.
    t=norm(term)
    word=r'(?:[\s‐‑‒–—−-]|\{v\d+\})+'
    stem=word.join(re.escape(part) for part in t.split(' '))
    if re.search('[a-z]{3,}$',t) and not t.endswith(('s','ing','ae','ed','ia','ova','silico')):
        if t.endswith(('ch','sh','x','z')):stem+='(?:es)?'
        elif re.search(r'[^aeiou]y$',t):stem=stem[:-1]+'(?:y|ies)'
        else:stem+='s?'
    return re.compile(r'(?<![A-Za-z0-9])'+stem+r'(?![A-Za-z0-9])',re.I)
def matches(rows,domain,text):
    text=unicodedata.normalize('NFKC',text)
    spans={}
    for r in rows:
        if r['domain'] not in (ALL,domain):continue
        for m in pattern(r['source']).finditer(text):
            spans.setdefault(m.span(),[]).append(r)
    picked=[]
    for a,b in sorted(spans,key=lambda pair:(pair[0]-pair[1],pair[0])):
        if any(a<h['end'] and b>h['start'] for h in picked):continue
        opts=spans[a,b]
        local=[r for r in opts if r['domain']==domain]
        if local:opts=local
        left=re.split(r'[.!?;。！？；\n]',text[max(0,a-100):a])[-1]
        right=re.split(r'[.!?;。！？；\n]',text[b:b+100])[0]
        cues=left+' '+right
        specific=[r for r in opts if r['context'] and any(pattern(c).search(cues) for c in r['context'].split('|'))]
        defaults=[r for r in opts if not r['context']]
        chosen=specific or defaults
        choices=list(dict.fromkeys(r['target'] for r in chosen or opts))
        certain=bool(chosen) and len(choices)==1
        hint=' / '.join(dict.fromkeys(r['context'].replace('|','、')+' → '+r['target'] for r in (chosen or opts) if r['context']))
        picked.append(dict(start=a,end=b,en=opts[0]['source'],targets=choices,known=certain,
                           strict=certain and any(r['strict'] for r in chosen),hint=hint))
    return sorted(picked,key=lambda x:x['start'])
def plan(rows,domain,src,locked,choices=None):
    scoped=[r for r in rows if r['domain'] in (domain,ALL)]
    segments={}
    for k,text in src.items():
        if k in locked:continue
        hits=matches(scoped,domain,text)
        if hits:segments[str(k)]=hits
    chosen={}
    for k,hits in segments.items():
        for h in hits:
            if h['known']:continue
            ident=f"{k}:{h['start']}:{norm(h['en'])}"
            h['choice_id']=ident
            h['options']=h['targets'][:]
            target=(choices or {}).get(ident)
            if target in h['options']:
                h.update(targets=[target],known=True,strict=True,manual=True)
                chosen[ident]=target
    return dict(domain=domain,rows=scoped,segments=segments,locked=sorted(locked),choices=chosen)
def desc(h):
    t=' / '.join(h['targets'])
    if h.get('manual'):return h['en']+' → '+t+'（本篇指定，严格）'
    if not h['known']:return h['en']+' → '+t+'（待辨义'+('，'+h['hint'] if h['hint'] else '')+'）'
    return h['en']+' → '+t+('（严格）' if h['strict'] else '（建议）')
def notices(p,keys,mandatory=False):
    lines=['领域：'+p['domain']+'。按段号和出现顺序选词，同形词按语境分别译。严格条目必须采用；建议可按语境调整；待辨义项不可机械套用。']
    if mandatory:lines[0]='领域：'+p['domain']+'。按段号和出现顺序采用指定译名。待辨义项请结合原句选择。'
    for k in keys:
        hits=p['segments'].get(str(k),[])
        if hits:
            counts={};values=[]
            for h in hits:
                en=norm(h['en'])
                counts[en]=counts.get(en,0)+1
                many=len({desc(a) for a in hits if norm(a['en'])==en})>1
                values.append((f'第{counts[en]}次 ' if many else '')+desc(h))
            lines.append(f'S{k}：'+'；'.join(dict.fromkeys(values)))
    return '\n'.join(lines)
def check(p,dst):
    errors=[];notes=[]
    for num,hs in p['segments'].items():
        k=int(num)
        for h in hs:
            if not h['known']:msg='请结合原句确认：'+desc(h)
            elif h['targets'][0] not in dst.get(k,''):msg='未见术语译名：'+desc(h)
            else:continue
            if h['strict']:errors.append((k,'V5',msg))
            else:notes.append(f'术语复核 S{k}：{msg}')
        senses={}
        for h in hs:
            if h['known']:senses.setdefault(norm(h['en']),set()).add(h['targets'][0])
        for en,words in senses.items():
            if len(words)>1:notes.append(f'术语复核 S{k}：{en} 同段多义，请核对各次出现的译名顺序')
    return list(dict.fromkeys(errors)),list(dict.fromkeys(notes))
def saved_plan():
    return json.loads((Path(os.environ['P2Z_PROJ'])/'terminology.json').read_text('utf8'))
def api_hints(batch,pack,plan=None):
    p=plan if plan is not None else saved_plan()
    keys=[k for k,_ in batch]
    result=notices(p,keys)
    # Only accept automatic suggestions outside user-defined spans.
    scoped={norm(x['source']) for x in p['rows']}
    for k,text in batch:
        extra=[]
        for item in (pack or {}).get('terminology',[]):
            en=clean(item.get('en'));zh=clean(item.get('zh'))
            if not en or not zh or norm(en) in scoped or not pattern(en).search(text):continue
            if any(pattern(h['en']).search(en) or pattern(en).search(h['en']) for h in p['segments'].get(str(k),[])):continue
            extra.append(en+' → '+zh)
        if extra:result+='\nS'+str(k)+' 自动候选（仅供参考）：'+'；'.join(dict.fromkeys(extra))
    return result
