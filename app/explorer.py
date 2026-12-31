"""A logical task tree. Physical job paths stay stable for glossary and layout reports."""
from pathlib import Path
from functools import lru_cache
from task_catalog import Catalog, category_name
from task_browser import TaskBrowser
from PySide6.QtCore import Qt,QSize,QTimer,QByteArray,Signal,QUrl
from PySide6.QtGui import QIcon,QPixmap,QPainter,QColor,QDesktopServices
from PySide6.QtWidgets import QTreeWidget,QTreeWidgetItem,QMenu,QAbstractItemView,QToolButton,QInputDialog,QMessageBox
from PySide6.QtSvg import QSvgRenderer
from engine import data,save,library,dt,blocks

# Original 24-unit line icons: waves, nodes, sprout, caliper gear, graph, signal, rain, pulse.
MARKS={
'通用':('#e0e8d2','M3 5Q7 3 12 6Q17 3 21 5V19Q17 17 12 20Q7 17 3 19ZM12 6V20'),
'水动力与仿生推进':('#74d6ec','M2 8Q5 4 10 7T21 5M2 13Q5 9 10 12T21 10M2 18Q5 14 10 17T21 15'),
'人工智能与机器人':('#c0b5ff','M12 3V6M10 3H14M6 7H18Q20 7 20 10V16Q20 19 17 19H7Q4 19 4 16V10Q4 7 6 7ZM8 12V14M16 12V14M2 12V15M22 12V15'),
'生物与繁殖':('#a2e796','M12 21V13Q5 14 3 6Q11 5 12 13M12 16Q12 4 21 3Q22 12 13 12'),
'机械与制造':('#f3bb80','M12 2L15 4L19 5L21 9L20 13L20 17L16 20L12 22L8 20L4 17L4 13L3 9L5 5L9 4ZM16 12A4 4 0 1 1 8 12A4 4 0 1 1 16 12'),
'数学与控制':('#f1da84','M4 3V20H21M7 15L11 10L14 13L21 5M17 5H21V9'),
'声学与信号':('#f8a3c0','M3 11V13M7 7V17M12 3V21M17 8V16M21 10V14'),
'气象与水文':('#90bbff','M5 14C0 14 1 7 6 7C8 0 17 1 18 8C23 8 23 14 19 14ZM8 17L7 20M13 17L12 20M18 17L17 20'),
'流行病学':('#fba59f','M2 12H7L10 4L14 20L17 12H22M4 5H6M5 4V6'),
'root':('#e3f7ec','M2 6Q2 4 4 4H10L13 7H20Q22 7 22 9V18Q22 20 20 20H4Q2 20 2 18ZM3 10H21'),
'未译':('#b6cfc8','M4 4H20V20H4ZM8 9H16M8 14H12'),
'已译':('#8ee6bc','M4 4H20V20H4ZM8 12L11 15L17 9'),
'paper':('#c9ddd5','M5 3H14L19 8V21H5ZM14 3V8H19M8 12H16M8 16H14'),
'done':('#81e1af','M5 3H14L19 8V21H5ZM14 3V8H19M8 14L11 17L16 11'),
'draft':('#ffcd86','M5 3H14L19 8V10M14 3V8H19M5 3V21H10M12 19L13 16L19 10L22 13L16 19Z'),
}
@lru_cache(maxsize=80)
def icon(name):
    color,path=MARKS.get(name,('#c6d7fc','M12 2L21 7V17L12 22L3 17V7ZM12 7L17 12L12 17L7 12Z'))
    svg=f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path d="{path}" stroke="{color}" stroke-width="1.85" stroke-linejoin="round" fill="none" stroke-linecap="round"/></svg>'
    pix=QPixmap(64,64);pix.fill(Qt.transparent);p=QPainter(pix)
    QSvgRenderer(QByteArray(svg.encode())).render(p);p.end()
    return QIcon(pix)

def bucket(j,meta):
    if meta.get('state')=='已出稿' and (j/'final.json').exists():return '已译','done'
    if (j/'draft.txt').is_file():
        try:
            full=blocks((j/'draft.txt').read_text('utf-8-sig'))
            terms=data(j/'inbox/paper.manifest.json')['items']
            if terms and all(it.get('dnt') or full.get(int(it['key'][1:]),'').strip() for it in terms):
                return '已译','draft'
        except (ValueError,OSError,KeyError,TypeError):pass
    return '未译','paper'

class Explorer(QTreeWidget):
    selected=Signal(object)
    newIn=Signal(str)
    def __init__(self,jobs,store):
        super().__init__();self.jobs=jobs;self.prefs=store/'tree.json'
        self.catalog=Catalog(jobs,store)
        self.browser=TaskBrowser(self,self.catalog.root,jobs)
        self.fields=[]
        self.plus=QToolButton(self.viewport())
        self.plus.setText('＋');self.plus.setFixedSize(24,24)
        self.plus.setToolTip('新建分类');self.plus.setAccessibleName('新建分类')
        self.plus.setStyleSheet('QToolButton{color:#c6ebdd;border:0;background:#222e39;font-size:17px;border-radius:5px} QToolButton:hover{background:#405668;color:white}')
        self.plus.clicked.connect(lambda:self.edit_category())
        self.folderButton=QToolButton(self.viewport())
        self.folderButton.setFixedSize(24,24);self.folderButton.setIcon(icon('root'))
        self.folderButton.setIconSize(QSize(15,15))
        self.folderButton.setToolTip('打开任务目录');self.folderButton.setAccessibleName('打开任务目录')
        self.folderButton.setStyleSheet(self.plus.styleSheet())
        self.folderButton.clicked.connect(lambda:self.open_index())
        self.setObjectName('explorer');self.setHeaderHidden(True);self.setColumnCount(1)
        self.setIndentation(15);self.setIconSize(QSize(18,18))
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff);self.setTextElideMode(Qt.ElideMiddle)
        self.setUniformRowHeights(True);self.setExpandsOnDoubleClick(False);self.setAnimated(False)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setMouseTracking(True);self.setCursor(Qt.PointingHandCursor)
        self.setContextMenuPolicy(Qt.CustomContextMenu);self.customContextMenuRequested.connect(self.menu)
        try:self.expanded_keys={tuple(p) for p in data(self.prefs)} if self.prefs.exists() else {('root',)}
        except (ValueError,OSError,TypeError):self.expanded_keys={('root',)}
        self.busy=False;self.focused=None;self.rows={};self.stamp=None
        self.itemExpanded.connect(lambda i:self.remember(i,True));self.itemCollapsed.connect(lambda i:self.remember(i,False))
        self.itemClicked.connect(self.pick_node)
    def paintEvent(self,event):
        super().paintEvent(event)
        root=self.topLevelItem(0)
        if root:
            rect=self.visualItemRect(root)
            for tool,gap in ((self.plus,27),(self.folderButton,53)):
                tool.move(self.viewport().width()-gap,rect.center().y()-12)
                tool.setVisible(rect.bottom()>=0 and rect.height()>0)

    def edit_category(self,old='',job=None):
        value,ok=QInputDialog.getText(self,'重命名分类' if old else '新建分类','分类名称（不改变翻译领域）',text=old)
        if not ok or (old and value.strip()==old):return
        try:
            name=category_name(value,self.fields)
            self.catalog.change(old,name,job)
        except (OSError,ValueError) as exc:
            QMessageBox.warning(self,'分类',str(exc));return
        self.refresh(self.focused,force=True)
        self.reveal(name,job)

    def reveal(self,name,job=None):
        root=self.topLevelItem(0)
        root.setExpanded(True)
        if job and job in self.rows:
            item=self.rows[job]
            item.parent().parent().setExpanded(True);item.parent().setExpanded(True)
            self.scrollToItem(item);return
        for i in range(root.childCount()):
            item=root.child(i)
            if item.data(0,Qt.UserRole)[1]==name:
                item.setExpanded(True);self.scrollToItem(item);break

    def remove_category(self,name):
        if QMessageBox.question(self,'移除分类','移除「'+name+'」？其中的论文将回到各自的翻译领域，文件与成品都会保留。',QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:return
        self.catalog.change(name,'')
        self.refresh(self.focused,force=True)

    def classify(self,job,name):
        self.catalog.assign(job,name)
        self.refresh(self.focused,force=True)
        self.reveal(name,job)

    def open_index(self,job=None,field=None,state=None):
        self.refresh(self.focused)
        if self.catalog.error or not self.catalog.root.exists() or (job and not self.catalog.links.get(job,Path()).is_file()):
            self.refresh(self.focused,force=True)
        if self.catalog.error:
            QMessageBox.warning(self,'任务目录',self.catalog.error);return
        if job:
            link=self.catalog.links.get(job)
            if link:return self.browser.open(link.parent,link.name)
            path=job
        else:
            path=self.catalog.folders.get(field,self.catalog.root)
            if state:path=path/state
        self.browser.open(path)

    def remember(self,i,opened):
        if self.busy:return
        key=tuple(i.data(0,Qt.UserRole))
        if opened:self.expanded_keys.add(key)
        else:self.expanded_keys.discard(key)
        save(self.prefs,sorted(self.expanded_keys))
    def pick_node(self,i,col=0):
        key=i.data(0,Qt.UserRole)
        if key[0]=='doc':
            path=self.jobs/key[1]
            QTimer.singleShot(0,lambda:self.selected.emit(path))
        else:
            if key[0]=='root' and not i.isExpanded():
                self.refresh(self.focused);i=self.topLevelItem(0)
            i.setExpanded(not i.isExpanded())
    def domain_at(self,position):
        item=self.itemAt(self.viewport().mapFromGlobal(position))
        if item is None:return None
        key=item.data(0,Qt.UserRole)
        if key[0]=='doc':key=item.parent().data(0,Qt.UserRole)
        return key[1] if key[0] in ('field','state') else None
    def keyPressEvent(self,e):
        if self.currentItem() and e.key() in (Qt.Key_Return,Qt.Key_Enter,Qt.Key_Space):
            self.pick_node(self.currentItem());return
        super().keyPressEvent(e)
    def menu(self,pos):
        item=self.itemAt(pos)
        if not item:return
        key=item.data(0,Qt.UserRole);m=QMenu(self);m.setStyleSheet('QMenu{background:white;border:1px solid #d8e5dc;} QMenu::item{padding:7px 16px;color:#24483f;} QMenu::item:selected{background:#e0efe6;}')
        def open_path(p):QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))
        if key[0]=='doc':
            j=self.jobs/key[1]
            m.addAction('打开原文',lambda:open_path(j/'source.pdf'))
            if (j/'final.json').exists():m.addAction('查看成品',lambda:self.browser.open(j/'成品'))
            m.addAction('打开任务文件夹',lambda:self.open_index(job=j))
            m.addAction('打开任务数据目录',lambda:self.browser.open(j))
            move=m.addMenu('移至分类')
            move.addAction('＋ 新建分类并移入',lambda:self.edit_category(job=j))
            move.addAction('跟随翻译领域',lambda:self.classify(j,''))
            move.addSeparator()
            for field in self.fields:
                act=move.addAction(field.replace('&','&&'))
                act.setCheckable(True);act.setChecked(field==item.parent().parent().data(0,Qt.UserRole)[1])
                act.triggered.connect(lambda checked=False,f=field:self.classify(j,f))
        else:
            field=key[1] if len(key)>1 else None
            state=key[2] if len(key)>2 else None
            if field:m.addAction('在此分类新建翻译',lambda:self.newIn.emit(field))
            m.addAction('新建分类',lambda:self.edit_category())
            if field in self.catalog.custom:
                m.addAction('重命名分类',lambda:self.edit_category(field))
                m.addAction('移除分类',lambda:self.remove_category(field))
            m.addAction('全部折叠',self.collapseAll)
            m.addAction('刷新',lambda:self.refresh(self.focused,force=True))
            m.addAction('在资源管理器中打开',lambda:self.open_index(field=field,state=state))
        m.exec(self.viewport().mapToGlobal(pos))
    def node(self,parent,key,title,mark,count=None,tip=None):
        i=QTreeWidgetItem(parent);i.setData(0,Qt.UserRole,list(key));i.setIcon(0,icon(mark))
        i.setText(0,title+('   '+str(count) if count else ''));i.setToolTip(0,'' if key[0]=='doc' or (key[0]=='state' and count) else (tip or title))
        if key[0]!='doc':
            i.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
            if key[0]=='root':
                f=i.font(0);f.setBold(True);i.setFont(0,f)
            elif key[0]=='state':i.setForeground(0,QColor('#bed8ce'))
            if key in self.expanded_keys:i.setExpanded(True)
        return i
    def refresh(self,job=None,force=False):
        fields=list(dict.fromkeys(self.catalog.custom+dt.domains(library())))
        paths=[]
        for f in self.jobs.glob('*/meta.json'):
            try:
                if f.parent.is_symlink() or f.parent.is_junction():continue
                paths.append((f.stat().st_mtime_ns,f))
            except OSError:pass
        paths.sort(reverse=True)
        signature=(fields,paths,dict(self.catalog.assigned))
        previous=self.focused;self.focused=job
        if force or signature!=self.stamp:
            groups={field:{'未译':[],'已译':[]} for field in fields}
            for _,f in paths:
                try:
                    meta=data(f);field=self.catalog.assigned.get(f.parent.name) or meta.get('domain') or dt.ALL
                    state,mark=bucket(f.parent,meta)
                    groups.setdefault(field,{'未译':[],'已译':[]})[state].append((f.parent,meta,mark))
                except (OSError,ValueError,KeyError,TypeError,AttributeError):continue
            self.fields=list(groups)
            self.catalog.sync(groups)
            preview=getattr(self.window(),'preview',None)
            if preview:preview.reset()
            self.busy=True;scroll=self.verticalScrollBar().value()
            self.setUpdatesEnabled(False);self.clear();self.rows={}
            root=self.node(self,('root',),'任务目录','root',tip='单击展开或收起分类，右键打开磁盘目录')
            for field,states in groups.items():
                mark='root' if field in self.catalog.custom else field
                sub=self.node(root,('field',field),field,mark,sum(map(len,states.values())),field+' · 拖入 PDF 或右键新建翻译')
                for state,docs in states.items():
                    folder=self.node(sub,('state',field,state),state,state,len(docs),state+' · '+str(len(docs))+' 篇')
                    if not docs:folder.setChildIndicatorPolicy(QTreeWidgetItem.DontShowIndicatorWhenChildless)
                    for j,m,mark in docs:
                        title=m.get('title') or j.name
                        self.rows[j]=self.node(folder,('doc',j.name),title,mark,tip=title+'\n'+m.get('state','')+'   '+m.get('time','')+'\n'+str(j))
            self.busy=False;self.stamp=signature
            self.setUpdatesEnabled(True);self.verticalScrollBar().setValue(scroll)
        if job in self.rows:
            doc=self.rows[job]
            if previous!=job or force:
                for ancestor in (doc.parent().parent().parent(),doc.parent().parent(),doc.parent()):
                    ancestor.setExpanded(True)
                self.setCurrentItem(doc)
                self.scrollToItem(doc)
            elif all(node.isExpanded() for node in (doc.parent(),doc.parent().parent(),self.topLevelItem(0))):
                self.setCurrentItem(doc)
        else:self.clearSelection()
