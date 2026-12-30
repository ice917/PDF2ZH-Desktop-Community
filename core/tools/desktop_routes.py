"""Shared offline checks and the two public providers in zotero-pdf2zh Hybrid Free.
Reference: guaguastandup/zotero-pdf2zh c8c3611, server/utils/{free_routes,bing_edge}.py
"""
import json, os, re, sys, time
from pathlib import Path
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
        if not value.strip() or value.strip()==src[k].strip() and re.search(r'\b[a-z]{4,}\b',value):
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

def prepare(text,hits):
    import unicodedata
    mapping={}
    # Offsets in the terminology plan refer to NFKC text. Never apply them
    # to a string whose indices or spelling changed during normalization.
    if unicodedata.normalize('NFKC',text)==text:
        for i,h in reversed(list(enumerate(hits))):
            if not h['known'] or '⋮' in text[h['start']:h['end']]:continue
            code='[%d]'%(91000000+i)
            if code in text:continue
            mapping[code]=h['targets'][0]
            text=text[:h['start']]+code+text[h['end']:]
    mask,table=T.protect(text,T.is_table(text))
    return mask,table,mapping

def chunks(text):
    parts=[]
    for part in re.split(r'(?<=[.!?])\s+(?=[A-Z])',text):
        if parts and (len(parts[-1])+len(part)<900 or re.search(r'\b(?:Dr|Mr|Fig|Eq|et al|[A-Z])\.$',parts[-1])):
            parts[-1]+=' '+part
        else:parts.append(part)
    return parts

def free(job):
    src,plan=load(job)
    work=[k for k in src if k not in plan['locked']]
    fp=TM.digest([src,plan,TM.module_id('desktop_routes','translate_batch','verify')])
    path=job/'out/free-progress.json'
    saved=TM.read(path,{})
    done={int(k):v for k,v in saved.get('texts',{}).items()} if saved.get('id')==fp else {}
    dt=0;paused={};counts={'Bilibili':0,'Bing':0}
    for index,k in enumerate(work,1):
        if k in done:continue
        print('>> 免费试译  %d / %d  ·  S%d'%(index,len(work),k),flush=True)
        masked,table,terms=prepare(src[k],plan['segments'].get(str(k),[]))
        errors=[]
        for provider in counts:
            if paused.get(provider,0)>time.monotonic():
                errors.append(provider+' 暂停请求');continue
            try:
                result=[]
                for part in chunks(masked):
                    if not re.search('[A-Za-z]',re.sub(r'\[\[.*?\]\]','',part)):
                        result.append(part);continue
                    time.sleep(max(0,dt-time.monotonic()))
                    dt=time.monotonic()+1
                    counts[provider]+=1
                    value=request(provider,part)
                    if not isinstance(value,str) or not value.strip():raise ValueError('无结果')
                    result.append(value.strip())
                reply=''.join(result)
                pat=r'\[\[(?:PG|[FT]_\d+)\]\]'
                if re.findall(pat,reply)!=re.findall(pat,masked):raise ValueError('公式、术语或分页符不符')
                reply=T.restore(reply,table)[0]
                for code,word in terms.items():reply=reply.replace(code,word)
                bad=validate(src,{k:reply},plan)
                if bad:raise ValueError(bad[0][2])
                done[k]=reply
                TM.write(path,dict(id=fp,texts=done))
                break
            except Refusal:raise
            except Exception as exc:
                if not isinstance(exc,(ValueError,KeyError,IndexError)):paused[provider]=time.monotonic()+60
                errors.append(provider+' '+(str(exc)[:90] if type(exc) in (ValueError,ConnectionError) else type(exc).__name__))
        if k not in done:
            raise ValueError('S%d 未通过，已保存 %d 段进度，可稍后续译。%s'%(k,len(done),' / '.join(errors)))
    done.update({k:src[k] for k in plan['locked']})
    commit_text(job/'out/paper.free.txt',pack(done))
    print('免费试译请求',counts)

if __name__=='__main__':
    free(Path(os.environ['P2Z_PROJ']))
