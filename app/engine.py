"""Standalone document pipeline. A job owns its files, review reports and layout keys."""
from pathlib import Path
import sys, os, json, shutil, subprocess, traceback, time, re, hashlib
ROOT=Path(__file__).resolve().parents[1]
def bind(base):
    if base.resolve().drive.upper()!='D:':
        raise RuntimeError('请将整个软件目录放在 D 盘')
    home=base/'home'
    for key,loc in {'HOME':home,'USERPROFILE':home,'TEMP':home/'temp','TMP':home/'temp','TMPDIR':home/'temp',
                    'APPDATA':home/'roaming','LOCALAPPDATA':home/'local','XDG_CACHE_HOME':home/'.cache',
                    'HF_HOME':home/'hf','MPLCONFIGDIR':home/'mpl','NUMBA_CACHE_DIR':home/'numba',
                    'P2Z_PROJ':base,'P2Z_INBOX':base/'inbox','P2Z_REVIEW':base/'server/translated/review'}.items():
        loc.mkdir(parents=True,exist_ok=True)
        os.environ[key]=str(loc)
    os.environ.update(PYTHONUTF8='1',PYTHONIOENCODING='utf-8',PYTHONNOUSERSITE='1',PYTHONDONTWRITEBYTECODE='1',
        P2Z_ENGINE='pdf2zh',P2Z_FONT=str(ROOT/'assets/LXGWNeoZhiSong.ttf'),P2Z_LAYOUT=str(ROOT/'assets/layout.onnx'),
        P2Z_SRV_CFG=str(base/'none.json'),P2Z_LLM_PROVIDER='openailiked',HF_HUB_OFFLINE='1',
        P2Z_LEDGER=str(base/'logs/anchors.jsonl'),PDF2ZH_LESSONS_TSV=str(base/'tools/lessons.tsv'))
    os.environ.pop('P2Z_DOC_PDF',None)
    os.chdir(base)
def read(p):return Path(p).read_text('utf-8-sig')
def data(p):return json.loads(read(p))
def save(p,s):
    p=Path(p)
    tmp=p.with_suffix(p.suffix+'.tmp')
    tmp.write_text(s if isinstance(s,str) else json.dumps(s,ensure_ascii=False,indent=1),encoding='utf8')
    tmp.replace(p)
KEY=re.compile(r'^\s*#?\**\s*S(\d+)\s*\**\s*$',re.M)
def blocks(s):
    a=KEY.split(s)
    ids=[int(v) for v in a[1::2]]
    if len(ids)!=len(set(ids)):raise ValueError('译稿有重复的 #S 编号')
    return dict(zip(ids,[t.strip() for t in a[2::2]]))
def pack(b):return '\n'.join('#S%d\n%s'%(k,v.strip()) for k,v in b.items())+'\n'
def md_state(job):
    p=job/'译稿.md'
    if not p.exists():return 'missing'
    stamp=tm.read(job/'md-sync.json',{})
    return 'synced' if stamp.get('markdown')==hashlib.sha256(p.read_bytes()).hexdigest() else 'external'

def export_md(job,force=False):
    draft=job/'draft.txt'
    if not draft.exists():return
    if md_state(job)=='external' and not force:return
    title=data(job/'meta.json')['title']
    source=read(job/'source.sha').strip()
    body=blocks(read(draft))
    doc=f'# {title}\n\n<!-- PDF2ZH {source}  保留段落标题、公式及 ⋮ 分页符。文献区按原文保留。 -->\n\n'
    doc+='\n\n'.join(f'## S{k}\n\n{v}' for k,v in sorted(body.items()))+'\n'
    dest=job/'译稿.md'
    if dest.exists() and read(dest)!=doc and force:
        shutil.copyfile(dest,job/('Markdown备份-'+str(time.time_ns())+'.md'))
    save(dest,doc)
    save(job/'md-sync.json',{'markdown':hashlib.sha256(dest.read_bytes()).hexdigest(),
                              'draft':hashlib.sha256(draft.read_bytes()).hexdigest()})

def md_blocks(doc,job):
    parts=re.split(r'(?m)^##[ \t]+S(\d+)[ \t]*\r?$',doc)
    if len(parts)==1:raise ValueError('请保留 Markdown 的 ## S编号 标题。')
    if '<!-- PDF2ZH '+read(job/'source.sha').strip()+' ' not in parts[0]:
        raise ValueError('原文标识不匹配，请用本篇的译稿.md，保留开头的标识行。')
    ids=list(map(int,parts[1::2]))
    src=blocks(read(job/'inbox/paper.txt'))
    if not re.fullmatch(r'# [^\n]+\n+<!-- PDF2ZH [^\n]+-->\s*',parts[0]):
        raise ValueError('请不要在第一段前添加正文，内容须放在 ## S编号 下方。')
    if ids!=sorted(src):raise ValueError('Markdown 的段号缺失、重复或顺序有误。')
    rows=dict(zip(ids,[v.strip() for v in parts[2::2]]))
    for k in data(job/'terminology.json')['locked']:rows[k]=src[k]
    if blocks(pack(rows))!=rows:raise ValueError('正文中出现独立段号，请检查 Markdown 格式。')
    return rows

def publish(base):
    name=data('meta.json')['title']
    parent=base/'成品'
    parent.mkdir(exist_ok=True)
    old=[p for p in parent.iterdir() if p.is_dir() and any(p.glob('*.pdf'))]
    nums=[int(m[1]) for p in old if (m:=re.fullmatch(r'第(\d+)版',p.name))]
    n=max([len(old),int(tm.read(base/'final.json',{}).get('version',0)),*nums])+1
    while (parent/f'第{n}版').exists():n+=1
    dest=parent/f'第{n}版'
    temp=base/'out'/('publish-'+str(time.time_ns()))
    temp.mkdir()
    for suffix,label in [('mono','中文'),('dual','双语')]:
        shutil.copyfile('out/paper-'+suffix+'.pdf',temp/(name+'-'+label+str(n)+'.pdf'))
    shutil.copyfile('译稿.md',temp/(name+'-译稿'+str(n)+'.md'))
    temp.rename(dest)
    save('final.json',{'folder':str(dest.relative_to(base)),'sha':read('checked.sha'),'version':n})
    step('第 %d 版已保存'%n)
def step(s): print('>> '+s,flush=True)
def tool(n,*args,permit=()):
    lines=[]
    with subprocess.Popen([sys.executable,'-B','-u','tools/'+n+'.py',*map(str,args)],stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT,encoding='utf8',errors='replace',creationflags=subprocess.CREATE_NO_WINDOW) as p:
        for line in p.stdout:
            if n=='runner' and line.startswith('P2Z_STAGE '):
                step(line[10:].strip())
            else:lines.append(line)
    text=''.join(lines)
    key=os.environ.get('OPENAILIKED_API_KEY')
    if key and len(key)>3:text=text.replace(key,'***')
    print(text[-2800:],flush=True)
    if p.returncode and p.returncode not in permit:
        raise RuntimeError(n+' 未通过\n'+text[-800:])
    return p.returncode

def layout(render=False):
    import pymupdf as fitz
    if data('meta.json').get('parser')=='MinerU':
        import mineru_local
        if render:
            step('按 MinerU 识别的原页位置回填译文')
            mineru_local.render(data('out/paper.imported.json'))
        else:
            step('MinerU 本机解析与 OCR，首次启动可能需要几分钟')
            pages=mineru_local.extract(data('meta.json')['pages'])
            tool('seg_export','--pages',','.join(map(str,pages)),'--name','paper','--sidecar','layout.jsonl','--dnt-refs')
            if not blocks(read(payload)):raise ValueError('MinerU 未找到可翻译的英文段落')
            save('source.sha',hashlib.sha256(pdf.read_bytes()).hexdigest())
        return
    from pdf2zh import converter,translate_stream
    from pdf2zh.doclayout import OnnxModel
    step('正在加载本地版面模型')
    ref=[json.loads(s) for s in read('layout.jsonl').splitlines()] if render else []
    zh=data('out/paper.imported.json') if render else {}
    code_parts=set()
    if render and Path('out/structure.json').exists():
        codes=rules.current(Path.cwd(),blocks(read(payload)))
        draft=blocks(read('draft.txt'))
        for item in data(manifest)['items']:
            key=int(item['key'][1:])
            if key in codes and rules.compact(draft[key])==rules.compact(codes[key]):
                code_parts.update((part['page'],part['seg']) for part in item['parts'])
    seen=set()
    pos=0
    def replay(page,segs):
        nonlocal pos
        converter.desktop_code=set()
        if not render:return segs
        if pos>=len(ref) or ref[pos]['pageid']!=page or [s['raw'] for s in ref[pos]['segs']]!=segs:
            raise ValueError('页面或段落顺序变化，已停止排版。请重新提取原文。')
        k=ref[pos]['page']
        pos+=1
        lines=[]
        for i,s in enumerate(segs):
            index=f'{k}#{i}'
            if index in zh:seen.add(index)
            if (k,i) in code_parts:
                converter.desktop_code.add(i)
                lines.append(s)
            else:
                lines.append(re.sub(r'[\r\n\t]+',' ',zh.get(index,s)))
        return lines
    converter.desktop_replay=replay
    # A layout change is opt-in per extraction, so older jobs remain reproducible.
    legacy=Path('legacy-encoding.flag')
    if not render:
        with fitz.open(pdf) as doc:
            fonts={font[3] for page in doc for font in page.get_fonts()}
        if {'TWLRCM+Bright-Normal','QDYFIK+Galileo-Normal'} <= fonts:legacy.touch()
    converter.PDFConverterEx.desktop_legacy=legacy.exists()
    side=Path.home()/'.cache/pdf2zh/segflow/latest.jsonl'
    side.unlink(missing_ok=True)
    model=OnnxModel(os.environ['P2Z_LAYOUT'])
    def progress(p):step(('排版' if render else '提取')+f'第 {p.n} / {p.total} 页')
    result=translate_stream(pdf.read_bytes(),lang_in='en',lang_out='zh',service='desktop',model=model,
                            thread=1,callback=progress,skip_subset_fonts=not render,**data(ROOT/'assets/patterns.json'))
    if render:
        if seen!=set(zh) or pos!=len(ref):raise ValueError('段落未全部回填，已停止交付')
        for n,s in zip(['mono','dual'],result):
            dst=Path('out/paper-'+n+'.pdf')
            dst.write_bytes(s)
            with fitz.open(dst) as doc:
                if len(doc)!=data('meta.json')['pages']*(2 if n=='dual' else 1):raise ValueError('输出页数不符')
    else:
        if not side.exists():raise ValueError('没有找到可提取的文本。扫描版请先做 OCR。')
        shutil.copyfile(side,'layout.jsonl')
        pages=sorted(set(json.loads(row)['pageid']+1 for row in read(side).splitlines()))
        step('整理段落、公式和文献区')
        tool('seg_export','--pages',','.join(map(str,pages)),'--name','paper','--sidecar','layout.jsonl','--dnt-refs')
        if not blocks(read(payload)):raise ValueError('没有可翻译的英文段落')
        save('source.sha',hashlib.sha256(pdf.read_bytes()).hexdigest())

def current_review_log(log, original, draft, codes):
    """Keep provider diagnostics only for the exact output they describe."""
    def applies(key):
        if not str(key).isdigit():
            return False
        k=int(key)
        return (k in original and draft.get(k)==original[k]
                and not (k in codes and draft.get(k)==codes[k]))
    pending=[k for k in log.get('unresolved',[]) if applies(k)]
    # A successful retry is history. The verifier reports current violations
    # independently, including blank translations and modified code blocks.
    segments={k:meta for k,meta in log.get('segments',{}).items()
              if applies(k) and meta.get('note')}
    return {'segments':segments,'unresolved':pending}


def published_draft(job):
    record=tm.read(job/'final.json',{})
    path=job/'draft.txt'
    return bool(record.get('sha') and path.is_file() and md_state(job)=='synced'
                and hashlib.sha256(path.read_bytes()).hexdigest()==record['sha']
                and record.get('folder') and (job/record['folder']).is_dir())


def check():
    step('核对段落、数字、符号、术语和完整性')
    src=blocks(read(payload))
    dst=blocks(read('draft.txt'))
    if set(dst)!=set(src):raise ValueError('段落编号与原文不一致，请检查译稿。')
    for item in data(manifest)['items']:
        k=int(item['key'][1:])
        if item.get('dnt'):dst[k]=src[k]
    if not any(re.search(r'[一-鿿]',dst[k]) and dst[k]!=src[k] for k in src):
        raise ValueError('未检测到中文译文，请先翻译再出稿。')
    save('draft.txt',pack(dst))
    export_md(Path.cwd())
    Path('quality/glyphs.json').unlink(missing_ok=True)
    Path('checked.sha').unlink(missing_ok=True)
    v=tool('verify',payload,'--dst','draft.txt','--out','quality',permit=(1,))
    history=Path('server/translated/review/api_paper/translate_log.json')
    snapshot=Path('out/paper.api.txt')
    log=Path('quality/current-translation.json')
    current={}
    if history.is_file() and snapshot.is_file() and Path('out/cache-stats.json').exists():
        current=current_review_log(data(history),blocks(read(snapshot)),dst,rules.current(Path.cwd(),src))
    save(log,current)
    tool('review_digest','--payload',payload,'--dst','draft.txt','--verify-dir','quality','--translate-log',log,'--out','digest','--seed','42')
    if v:
        failures=data('quality/repair.json')
        raise ValueError(f'译文检查还有 {len(failures)} 段待处理。请在左侧查看问题，或打开检查报告。' if failures else '译文结构检查未通过，请查看检查报告。')
    step('核对公式和特殊字形的位置')
    rc=tool('seg_import','--manifest',manifest,'--text','draft.txt','--sidecar','layout.jsonl',permit=(1,))
    if rc:
        issues=tm.read(Path('quality/glyphs.json'),{})
        if issues:raise ValueError(f'译文检查通过，{len(issues)} 段原页字形未能定位。已在左侧标出，详见检查报告。')
        raise ValueError('PDF 回填检查未通过，请查看任务目录中的 inbox/paper.rework.md。')
    save('checked.sha',hashlib.sha256(Path('draft.txt').read_bytes()).hexdigest())

sys.path.append(str(ROOT/'core/tools'))
import domain_terms as dt
import translation_memory as tm
import paper_rules as rules
def library():
    custom=ROOT/'data/术语库.csv'
    return dt.parse(read(custom if custom.exists() else ROOT/'core/server/glossary/domains.csv'))
def setup_terms(job,domain=None,rows=None,choices=None):
    dest=job/'terminology.json'
    if domain is None and dest.exists():return data(dest)
    meta=data(job/'meta.json')
    domain=domain or meta.get('domain',dt.ALL)
    src=job/'inbox/paper.txt'
    raw=read(src)
    locked={int(it['key'][1:]) for it in data(job/'inbox/paper.manifest.json')['items'] if it.get('dnt')}
    sources=blocks(raw)
    if choices is None and dest.exists():
        old=data(dest)
        if old.get('domain')==domain:choices=old.get('choices')
    p=dt.plan(library() if rows is None else rows,domain,sources,locked,choices)
    start=raw.index('\n4. ')+1
    end=raw.index('\n5. 中文',start)
    hints=dt.notices(p,sources.keys())
    if meta.get('parser')=='MinerU':
        hints+=' \n[[M数字]] 表示公式、链接或上下标，须逐个原样保留在 ⋮ 对应侧。'
    # Keep segment identifiers solely in the body. Header hints never use standalone #S lines.
    raw=raw[:start]+'4. 术语按以下规则处理，未列词按语境翻译。同一含义保持一致。\n'+hints+raw[end:]
    if blocks(raw)!=sources:raise ValueError('术语中含段号，不能改动原文编号。')
    if dest.exists():
        save(job/('terms-'+str(time.time_ns())+'.json'),read(dest))
    save(src,raw);save(dest,p)
    save(job/'server/glossary/本篇术语.csv',dt.csvtext(p['rows']))
    meta['domain']=domain
    save(job/'meta.json',meta)
    return p

def work(mode,base):
    global pdf,payload,manifest
    bind(base)
    pdf=Path('source.pdf')
    payload=Path('inbox/paper.txt')
    manifest=Path('inbox/paper.manifest.json')
    for n in ['logs','out']:Path(n).mkdir(exist_ok=True)
    if not Path('tools').exists():
        shutil.copytree(ROOT/'core/tools','tools')
        shutil.copytree(ROOT/'core/server/glossary','server/glossary')
    # Refresh built-in pipeline code for earlier jobs; preserve per-job data.
    for name in ['paper_rules','geom_check','seg_import','seg_export','desktop_routes','translation_memory','domain_terms','translate_batch','verify','review_digest','build_context_pack','runner','llm_api']:
        source=ROOT/'core/tools'/(name+'.py')
        target=Path('tools')/source.name
        if not target.exists() or target.read_bytes()!=source.read_bytes():shutil.copyfile(source,target)
    if mode=='extract':
        import pymupdf as fitz
        with fitz.open(pdf) as doc:
            if doc.needs_pass: raise ValueError('PDF 已加密，请先用密码解锁后再导入。')
            if not doc.is_pdf or not len(doc):raise ValueError('不是有效的 PDF')
            meta=data('meta.json')
            meta['pages']=len(doc)
            choice=meta.get('parser_choice','PDF2ZH')
            if choice=='自动选择':
                import mineru_local
                choice='MinerU' if mineru_local.has_scan(doc) else 'PDF2ZH'
            meta['parser']=choice
            step('本篇解析方式 · '+choice)
            save('meta.json',meta)
            page=doc[0]
            page.get_pixmap(matrix=fitz.Matrix(380/page.rect.width,380/page.rect.width)).save('cover.png')
        layout()
        setup_terms(base,meta.get('domain',dt.ALL))
        return
    setup_terms(base)
    if hashlib.sha256(pdf.read_bytes()).hexdigest()!=read('source.sha'):raise ValueError('原文已变化，请新建任务')
    source=blocks(read(payload))
    codes=rules.build(base,source,data(manifest))
    if codes:step(f'本机保护 {len(codes)} 段代码 · 按原页保留')
    if mode=='localfix':
        if md_state(base)=='external':raise ValueError('请先载入外部修改的 Markdown。')
        previous=read('draft.txt')
        draft,changes=rules.local_pass(source,blocks(previous),codes,rules.mixed_map(base,source),data('terminology.json')['locked'])
        if changes:
            if previous!=read('draft.txt') or md_state(base)=='external':raise ValueError('译稿已变化，请重新检查。')
            backup='草稿备份-'+str(time.time_ns())+'.txt'
            shutil.copyfile('draft.txt',backup)
            save('out/local-repairs.json',dict(backup=backup,changes=changes))
            save('draft.txt',pack(draft))
            export_md(base)
        step('本地修复 %d 段，正在复核'%len(changes))
        mode='check'
    if mode=='mdrender':
        doc=read('译稿.md')
        proposed=md_blocks(doc,base)
        if any(not v for k,v in proposed.items() if k not in data('terminology.json')['locked']):
            raise ValueError('Markdown 尚有正文空段，请填完后出稿。')
        if read('译稿.md')!=doc:raise ValueError('读取时 Markdown 有改动，请重试。')
        if Path('draft.txt').exists() and read('draft.txt')!=pack(proposed):
            shutil.copyfile('draft.txt','草稿备份-'+str(time.time_ns())+'.txt')
        save('draft.txt',pack(proposed))
        export_md(base,True)
        mode='render'
    if mode in ('api','free','render') and md_state(base)=='external':
        raise ValueError('译稿.md 有外部修改，请先从 Markdown 载入或生成 PDF，避免覆盖。')
    if mode=='free':
        step('免费试译，优先哔哩哔哩，失败由 Bing 补译')
        with subprocess.Popen([sys.executable,'-B','-u','tools/desktop_routes.py'],stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT,encoding='utf8',errors='replace',creationflags=subprocess.CREATE_NO_WINDOW) as worker:
            last=''
            for line in worker.stdout:
                print(line,end='',flush=True)
                if line.strip():last=line.strip()
            if worker.wait():raise RuntimeError(last[:360] or '免费试译失败，请稍后重试。')
        save('draft.txt',read('out/paper.free.txt'))
        export_md(base)
        Path('out/free-progress.json').unlink(missing_ok=True)
    if mode=='api':
        cfg=json.loads(sys.stdin.readline())
        os.environ.update(OPENAILIKED_API_KEY=cfg['key'],OPENAILIKED_BASE_URL=cfg['url'],OPENAILIKED_MODEL=cfg['model'])
        os.environ.update(P2Z_TM_DIR=str(ROOT/'data/translation-cache'),P2Z_USAGE=str(base/'out/usage.jsonl'),
                          P2Z_REFRESH='1' if cfg.get('refresh') else '0')
        for name in ['tm-run.json','usage.jsonl','context-reused','cache-stats.json']:
            (base/'out'/name).unlink(missing_ok=True)
        step('核对本地译文缓存并翻译，完成后自动检查')
        dest=Path('out/paper.api.txt')
        if dest.exists():dest.rename('out/old-'+str(time.time_ns())+'.txt')
        workers=max(1,min(4,int(os.environ.get('P2Z_WORKERS','3'))))
        ret=tool('runner',payload,'--pdf',pdf,'--workers',workers,permit=(1,2))
        stats=tm.summary()
        print(tm.describe(stats),flush=True)
        if not dest.exists() or not blocks(read(dest)):raise RuntimeError('翻译未完成，请检查服务设置和任务日志。')
        draft=blocks(read(dest)); src=blocks(read(payload))
        for item in data(manifest)['items']:
            k=int(item['key'][1:])
            if item.get('dnt'):draft[k]=src[k]
        excluded=set(codes)|set(data('terminology.json')['locked'])
        if not any(draft.get(k,'').strip() for k in src if k not in excluded):
            raise RuntimeError('未取得有效正文译文，已保留已有草稿。请检查接口地址、模型和密钥。')
        save('draft.txt',pack(draft))
        export_md(base)
        os.environ.pop('OPENAILIKED_API_KEY',None)
        if ret:step('自动翻译存在待处理项，正在生成复核清单')
    if mode not in ('check','render','api','free'):raise ValueError(mode)
    check()
    if mode=='api' and not ret:
        log=tm.read(base/'server/translated/review/api_paper/translate_log.json',{})
        if not log.get('unresolved'):tm.promote(blocks(read('draft.txt')))
    if mode=='render':
        layout(True)
        step('检查译文、参考文献及公式版面')
        mono=Path('out/paper-mono.pdf')
        if data('meta.json').get('parser')!='MinerU':
            a=tool('post_check',mono,'--original',pdf,'--manifest',manifest,permit=(1,3))
            b=tool('geom_check',mono,'--original',pdf,permit=(1,))
            if a or b:
                failed = '译后检查与版式检查' if a and b else '译后检查' if a else '版式检查'
                raise RuntimeError(f'PDF 已渲染，{failed}未通过。待查样稿已保存在任务的 out 目录，请查看检查报告。')
        if md_state(base)!='synced' or tm.read(base/'md-sync.json',{}).get('draft')!=read('checked.sha'):raise ValueError('排版期间 Markdown 发生变化，请核对后重新生成。')
        publish(base)
if __name__=='__main__':
    try:work(sys.argv[1],Path(sys.argv[2]).resolve())
    except Exception as e:
        traceback.print_exc()
        print('!! '+str(e).replace('\n',' ')[:420],flush=True)
        sys.exit(1)
