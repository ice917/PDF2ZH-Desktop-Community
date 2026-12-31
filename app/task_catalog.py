"""Keep a browsable Windows index without relocating jobs used by running workers."""
from hashlib import sha256
from pathlib import Path
import re
from PySide6.QtCore import QFile, QFileInfo
from engine import save, data

INVALID=re.compile(r'[<>:"/\\|?*\x00-\x1f]')
DEVICE=re.compile(r'(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?',re.I)

def filename(name,limit=96):
    text=INVALID.sub('_',name).strip(' .')[:limit].rstrip(' .') or '未命名'
    return '_'+text if DEVICE.fullmatch(text) else text

def category_name(value,names):
    name=value.strip()
    if not name or len(name)>40 or name!=filename(name):
        raise ValueError('请输入 1 至 40 个字符，避免 Windows 保留名称、路径符号和末尾句点。')
    if name.casefold() in {v.casefold() for v in names}:
        raise ValueError('已有同名分类，请换一个名称。')
    return name

class Catalog:
    def __init__(self,jobs,store):
        self.root=jobs.parent/'任务目录'
        self.config=store/'categories.json'
        self.index=store/'task-links.json'
        try:
            settings=data(self.config) if self.config.exists() else {}
            if not isinstance(settings,dict) or not isinstance(settings.get('custom',[]),list) or not isinstance(settings.get('assigned',{}),dict):
                raise ValueError('分类配置格式不正确')
            if not all(isinstance(n,str) and n for n in settings.get('custom',[])+list(settings.get('assigned',{}).values())):
                raise ValueError('分类名称格式不正确')
            self.config_error=''
        except (OSError,ValueError) as exc:
            self.config_error='请检查 categories.json，暂时按领域显示。'+str(exc)
            settings={}
        self.custom=settings.get('custom',[])
        self.assigned=settings.get('assigned',{})
        self.links={}
        self.folders={}
        self.error=''

    def update(self,custom,assigned):
        if self.config_error:raise ValueError(self.config_error)
        save(self.config,dict(custom=custom,assigned=assigned))
        self.custom,self.assigned=custom,assigned

    def assign(self,job,name):
        assigned=self.assigned.copy()
        if name:assigned[job.name]=name
        else:assigned.pop(job.name,None)
        self.update(self.custom,assigned)

    def change(self,old,new,job=None):
        names=[new if name==old else name for name in self.custom]
        if not old:names.append(new)
        assigned={k:(new if v==old else v) for k,v in self.assigned.items()}
        if job:assigned[job.name]=new
        self.update([n for n in names if n],{k:v for k,v in assigned.items() if v})

    def directory(self,path):
        # Never follow a redirected folder during index maintenance.
        for folder in (self.root,path.parent,path):
            if folder.is_symlink() or folder.is_junction():
                raise OSError('任务目录存在重定向，请检查 '+str(folder))
            folder.mkdir(exist_ok=True)

    def sync(self,groups):
        self.links={};self.folders={};self.error=''
        if self.config_error:
            self.error=self.config_error;return
        try:self._sync(groups)
        except (OSError,ValueError) as exc:self.error=str(exc)

    def _sync(self,groups):
        previous=data(self.index) if self.index.exists() else {}
        if not isinstance(previous,dict) or not isinstance(previous.get('links',{}),dict) or not isinstance(previous.get('dirs',[]),list):
            raise ValueError('请检查 task-links.json')
        hashes=previous.get('links',{})
        records={};dirs=set();used=set()
        for field,states in groups.items():
            label=filename(field,60)
            if label.casefold() in used:label+='-'+sha256(field.encode()).hexdigest()[:8]
            used.add(label.casefold())
            self.folders[field]=self.root/label
            for state,docs in states.items():
                folder=self.root/label/state
                for directory in (folder.parent,folder):
                    name=str(directory.relative_to(self.root))
                    if not directory.exists() or name in previous.get('dirs',[]):dirs.add(name)
                self.directory(folder)
                for job,meta,_ in sorted(docs,key=lambda d:d[0].name):
                    title=filename(meta.get('title') or job.name)
                    n=1
                    while True:
                        link=folder/(title+('' if n==1 else f' ({n})')+'.lnk')
                        if not link.exists() and not link.is_symlink():
                            if not QFile.link(str(job),str(link)):
                                raise OSError('无法创建任务快捷方式 '+str(link))
                            break
                        if (link.is_file() and not link.is_symlink() and
                                Path(QFileInfo(str(link)).symLinkTarget())==job):
                            # Never claim an existing user-created shortcut.
                            if str(link.relative_to(self.root)) not in hashes:
                                self.links[job]=link
                            break
                        n+=1
                    if job in self.links:continue
                    self.links[job]=link
                    records[str(link.relative_to(self.root))]=sha256(link.read_bytes()).hexdigest()
        # Remove only unchanged shortcuts we created and empty managed directories.
        for name in sorted(set(hashes)-set(records),reverse=True):
            rel=Path(name)
            if rel.anchor or len(rel.parts)!=3 or '..' in rel.parts or rel.suffix!='.lnk':continue
            path=self.root/rel
            if not path.is_file() or path.is_symlink() or any(':' in part for part in rel.parts):continue
            if path.parent.resolve()!=path.parent or self.root.resolve()!=self.root:continue
            if sha256(path.read_bytes()).hexdigest()==hashes[name]:path.unlink()
        for name in sorted(set(previous.get('dirs',[]))-dirs,key=len,reverse=True):
            rel=Path(name)
            if rel.anchor or not 1<=len(rel.parts)<=2 or '..' in rel.parts:continue
            path=self.root/rel
            if path.is_dir() and path.resolve()==path and not any(path.iterdir()):path.rmdir()
        current=dict(links=records,dirs=sorted(dirs))
        if current!=previous:save(self.index,current)
