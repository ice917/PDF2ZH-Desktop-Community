"""Shared offline checks and the two public providers in zotero-pdf2zh Hybrid Free.
Reference: guaguastandup/zotero-pdf2zh c8c3611, server/utils/{free_routes,bing_edge}.py
"""
import json, os, re, sys, time
from pathlib import Path
import paper_rules as PR
import domain_terms as DT
import translation_memory as TM
import translate_batch as T
import verify as V

def load(job):
    src=dict(T.load_payload(str(job/'inbox/paper.txt')))
    plan=TM.read(job/'terminology.json')
    if not src or not plan:raise ValueError('请先完成论文提取。')
    return src,plan

def validate(src,dst,plan):
    """Use the same validators at delivery time and before publication."""
    text={k:src[k] for k in dst}
    sub=dict(plan,segments={str(k):plan['segments'][str(k)] for k in dst if str(k) in plan['segments']})
    failures=V.v1_structure(text,dst)+V.v2_symbols(text,dst)+V.v3_numbers(text,dst)[0]
    failures+=V.v4_completeness(text,dst)[0]+DT.check(sub,dst)[0]+V.v6_untranslated(text,dst)
    failures+=TM.seam_checks(text,dst)[0]
    for k,value in dst.items():
        if not value.strip() or value.strip()==src[k].strip() and re.search(r'\b[A-Z]?[a-z]{3,}\b',value):
            failures.append((k,'V4','正文为空或照抄英文'))
        if re.search(r'(?im)^\s*(?:#?\**\s*S\d+\s*\**|' + '\x60'*3 + r'.*)\s*$',value):
            failures.append((k,'V1','请只交译文，去掉段号和代码围栏'))
    return failures

def pack(data):
    return ''.join('#S%d\n%s\n'%(k,v.strip()) for k,v in sorted(data.items()))

def commit_text(path,text):
    tmp=path.with_suffix('.part')
    tmp.write_text(text,'utf8')
    tmp.replace(path)

class Refusal(Exception):pass

def request(provider,text):
    import requests
    if provider=='Bilibili':
        r=requests.post('https://index-translate.bilibili.com/v1/chat/completions',
            headers={'User-Agent':'Index-Translate-Client/1.0','Authorization':'Bearer index'},
            json={'model':'Index-Translate-35B-A3B','temperature':0,'stream':False,'max_tokens':4096,
                  'chat_template_kwargs':{'enable_thinking':False},
                  'messages':[{'role':'user','content':'Translate this English text into Simplified Chinese. Only return the translation. Copy all [[...]] placeholders exactly and in order.\n\n'+text}]},
            timeout=(6,30),allow_redirects=False)
    else:
        r=requests.post('https://edge.microsoft.com/translate/translatetext',
            params={'from':'en','to':'zh-Hans','isEnterpriseClient':'false'},json=[text],
            timeout=(6,30),allow_redirects=False)
    if r.status_code in (401,403,451):raise Refusal(provider+' 拒绝访问，请改用其他翻译方式。')
    if r.status_code!=200:raise ConnectionError('HTTP '+str(r.status_code))
    if provider=='Bing':return r.json()[0]['translations'][0]['text']
    choice=r.json()['choices'][0]
    if choice.get('finish_reason')=='content_filter' or choice['message'].get('refusal'):raise Refusal('服务拒绝翻译，已停止。')
    if choice.get('finish_reason')=='length':raise ValueError('回包截断')
    return choice['message']['content']

def prepare(text,hits,identifiers=()):
    identifiers=list(identifiers)
    import unicodedata
    mapping={}
    # Offsets in the terminology plan refer to NFKC text. Never apply them
    # to a string whose indices or spelling changed during normalization.
    if unicodedata.normalize('NFKC',text)==text:
        for i,h in reversed(list(enumerate(hits))):
            if not h['known'] or '⋮' in text[h['start']:h['end']]:continue
            start,end=h['start'],h['end']
            if any(a<end and start<b for a,b,_ in identifiers):continue
            code='[%d]'%(91000000+i)
            if code in text:continue
            delta=len(code)-(end-start)
            identifiers=[(a+delta,b+delta,n) if a>=end else (a,b,n) for a,b,n in identifiers]
            mapping[code]=h['targets'][0]
            text=text[:h['start']]+code+text[h['end']:]
    mask,table=T.protect(text,T.is_table(text),identifiers)
    return mask,table,mapping

def chunks(text):
    parts=[]
    for part in re.split(r'(?<=[.!?])\s+(?=[A-Z])',text):
        if parts and (len(parts[-1])+len(part)<900 or re.search(r'\b(?:Dr|Mr|Fig|Eq|et al|[A-Z])\.$',parts[-1])):
            parts[-1]+=' '+part
        else:parts.append(part)
    return parts

MARK = re.compile(r'\[\[(?:PG|[FT]_\d+)\]\]')
FLEX = re.compile(r'[［\[]\s*[［\[]\s*(PG|[FT]\s*[_＿]\s*[0-9０-９]+)\s*[\]］]\s*[\]］]',re.I)
ALIAS = re.compile(r'QZX[0-9]+XZQ',re.I)

class MarkerError(ValueError):pass

def checked_markers(part,value,table=(),identifiers=()):
    import unicodedata
    def canonical(m):
        tag=unicodedata.normalize('NFKC',m[1]).upper()
        return '[['+re.sub(r'\s+','',tag)+']]'
    fixed=FLEX.sub(canonical,value)
    changed=MARK.findall(fixed)!=MARK.findall(part)
    if changed and identifiers and not any('[[T_' in t for t in (part,fixed)):
        changed=bool(T.marker_issue(part,fixed,table,identifiers))
    if changed or re.search(r'\[\[|\]\]|［［|］］',MARK.sub('',fixed)):
        raise MarkerError('保护标记缺失、重复或顺序改变')
    return fixed

def retry_markers(part,send):
    # Unique aliases even for repeated page breaks. Never infer a lost position.
    if ALIAS.search(part):raise MarkerError('原文含备用标记')
    tags=MARK.findall(part)
    codes=['QZX%04dXZQ'%i for i in range(len(tags))]
    it=iter(codes)
    encoded=MARK.sub(lambda _:next(it),part)
    value=send(encoded)
    if [x.upper() for x in ALIAS.findall(value)]!=codes:
        raise MarkerError('备用标记仍不完整')
    lookup=dict(zip(codes,tags))
    return checked_markers(part,ALIAS.sub(lambda m:lookup[m[0].upper()],value))

def translate_part(part,send,table=(),identifiers=()):
    if not re.search('[A-Za-z]',MARK.sub('',part)):return part
    value=send(part)
    try:return checked_markers(part,value,table,identifiers)
    except MarkerError:
        if not MARK.search(part):raise
        print('>> 正在重译标记异常的句组',flush=True)
        return retry_markers(part,send)

def free(job):
    src,plan=load(job)
    from concurrent.futures import ThreadPoolExecutor,wait,FIRST_COMPLETED
    from threading import Lock,Event
    locks=PR.identifiers(job,src)
    codes=PR.current(job,src)
    mixed=PR.mixed_map(job,src)
    work=[k for k in src if k not in plan['locked'] and k not in codes]
    versions=TM.module_id('desktop_routes','translate_batch','verify','paper_rules')
    fp=TM.digest([src,plan,versions])
    previous=['5d0ef4dcb5d0c4b2679d514b9f40e40c73a2377089d27c19bf680fb9d89557d9',
              'd6bbd91e8be149c48fea3d348b7f17e9bacdc556e4a12523ce85999417a6e8fe']
    allowed={fp}
    for version in ('f7df996a3c36d987d91d90587b06df57fc5098826a50cd5ee6fed15a9686fd3c',
                    'a5df211db45e94b81d0df1982ea081cc30d3a6c4afd710e790043f8b9124d787'):
        allowed.add(TM.digest([src,plan,[version,*previous]]))
    path=job/'out/free-progress.json'
    saved=TM.read(path,{})
    done={}
    normalized={k:PR.restore_inline(v,mixed.get(k,[])) for k,v in src.items()}
    if saved.get('id') in allowed:
        for k in work:
            v=saved.get('texts',{}).get(str(k))
            if isinstance(v,str) and v and not validate(normalized,{k:v},plan) and not PR.identifier_errors(locks,{k:v}):done[k]=v
    dt=0;paused={};counts={'Bilibili':0,'Bing':0}
    gate=Lock();stop=Event()
    def translate(k):
        nonlocal dt
        masked,table,terms=prepare(src[k],plan['segments'].get(str(k),[]),locks.get(k,()))
        errors=[]
        def send(part):
            nonlocal dt
            with gate:
                time.sleep(max(0,dt-time.monotonic()))
                if stop.is_set():raise Refusal('请求已停止')
                if paused.get(provider,0)>time.monotonic():raise ValueError('冷却中')
                dt=time.monotonic()+1
                counts[provider]+=1
            try:value=request(provider,part)
            except Refusal:
                stop.set()
                raise
            if not isinstance(value,str) or not value.strip():raise ValueError('无结果')
            return value.strip()
        for provider in counts:
            with gate:
                if paused.get(provider,0)>time.monotonic():
                    errors.append(provider+' 暂停请求');continue
            try:
                reply=''.join(translate_part(part,send,table,locks.get(k,())) for part in chunks(masked))
                reply,missing=T.restore(checked_markers(masked,reply,table,locks.get(k,())),table)
                if missing:raise MarkerError('无法还原保护标记')
                for code,word in terms.items():reply=reply.replace(code,word)
                reply=PR.format_local(src[k],PR.restore_inline(reply,mixed.get(k,[])))
                bad=validate(normalized,{k:reply},plan)+PR.identifier_errors(locks,{k:reply})
                if bad:raise ValueError(bad[0][2])
                return reply,[]
            except Refusal:raise
            except Exception as exc:
                if not isinstance(exc,(ValueError,KeyError,IndexError)):
                    with gate:paused[provider]=time.monotonic()+60
                errors.append(provider+' '+(str(exc)[:90] if type(exc) in (ValueError,ConnectionError) else type(exc).__name__))
        return None,errors
    failed=[]
    todo=[(k,src[k]) for k in work if k not in done]
    aliases=PR.aliases(todo,src,plan,set(codes)|set(plan['locked']))
    queue=iter(k for k,_ in todo if k not in aliases)
    workers=max(1,min(3,int(os.environ.get('P2Z_FREE_WORKERS','2'))))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending={}
        while True:
            # Probe once before opening the sliding window. Only the coordinator writes.
            capacity=workers if done or failed else 1
            while len(pending)<capacity and not stop.is_set():
                k=next(queue,None)
                if k is None:break
                pending[pool.submit(translate,k)]=k
            if not pending:break
            for task in wait(pending,return_when=FIRST_COMPLETED).done:
                k=pending.pop(task)
                reply,errors=task.result()
                for i in [k]+[a for a,b in aliases.items() if b==k]:
                    if reply is None:failed.append(dict(segment=i,errors=errors))
                    else:done[i]=reply
                TM.write(path,dict(id=fp,texts=done,failed=failed))
                print('>> 免费试译 · 已通过 %d / %d · 待修复 %d'%(len(done),len(work),len(failed)),flush=True)
            with gate:
                if not pending and all(paused.get(name,0)>time.monotonic() for name in counts):break
    if len(done)!=len(work) and not failed:raise ValueError('服务暂停，已保存进度')
    if failed:
        raise ValueError('S%d 等 %d 段未通过，已保存 %d/%d 段。再次试译只处理未通过或未完成的段落。%s'%(
            failed[0]['segment'],len(failed),len(done),len(work),' / '.join(failed[0]['errors'])))
    done.update(codes)
    done.update({k:src[k] for k in plan['locked']})
    commit_text(job/'out/paper.free.txt',pack(done))
    print('免费试译请求',counts)

if __name__=='__main__':
    free(Path(os.environ['P2Z_PROJ']))
