import sys, os, json, time, traceback, re, shutil, uuid, subprocess, hashlib
from pathlib import Path
from urllib.parse import urlsplit
from engine import published_draft,export_md,md_state,md_blocks,tm,dt,library,setup_terms,ROOT,bind,read,save,data,blocks,pack
STORE=ROOT/'data'
bind(STORE)
JOBS=ROOT/'任务'
JOBS.mkdir(exist_ok=True)
sys.path.insert(0,str(ROOT/'ui'))
from PySide6.QtCore import Qt,QSize,QTimer,QProcess,QLockFile,QUrl,QRectF
from PySide6.QtGui import QIcon,QPixmap,QPainter,QColor,QPen,QDesktopServices,QFont
from PySide6.QtWidgets import *
from terms_ui import Library
from explorer import Explorer
from panels import picker,Providers,Services,Bridge,BUILTINS,DropMenu,findbox
def label(s,style='',wrap=False):
    l=QLabel(s);l.setTextFormat(Qt.PlainText); l.setObjectName(style);l.setWordWrap(wrap);return l
def button(s,slot,style=''):
    b=QPushButton(s);b.setCursor(Qt.PointingHandCursor);b.setObjectName(style);b.clicked.connect(lambda checked=False:slot());return b
def box(parent=None,style='',margin=0,gap=10,h=False):
    w=QFrame();w.setObjectName(style)
    lay=(QHBoxLayout if h else QVBoxLayout)(w)
    lay.setContentsMargins(margin,margin,margin,margin);lay.setSpacing(gap)
    if parent is not None:parent.addWidget(w)
    return w,lay
def row(parent=None,gap=10):
    h=QHBoxLayout();h.setSpacing(gap)
    if parent is not None:parent.addLayout(h)
    return h
def logo(n):
    l=QLabel();l.setPixmap(QIcon(str(ROOT/'assets/icon.ico')).pixmap(QSize(n,n),QApplication.primaryScreen().devicePixelRatio()));return l
def inform(s):QMessageBox.information(window,'PDF2ZH',str(s)[:1000])
def confirm(s):
    q=QMessageBox(QMessageBox.Question,'PDF2ZH',s,parent=window)
    y=q.addButton('确认',QMessageBox.AcceptRole);n=q.addButton('取消',QMessageBox.RejectRole)
    q.setDefaultButton(n);q.exec();return q.clickedButton()==y
def browse(path):
    if not path.exists():return inform('文件已移走或尚未生成。')
    if path.is_dir() and path.is_relative_to(JOBS):return window.hist.browser.open(path)
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
def dialog(title,pattern):
    return QFileDialog.getOpenFileName(window,title,'D:/',pattern,options=QFileDialog.DontUseNativeDialog)[0]
def stamp():return time.strftime('%m-%d  %H:%M')
def report_error(typ,exc,tb):
    msg=''.join(traceback.format_exception(typ,exc,tb))
    with (STORE/'desktop.log').open('a',encoding='utf8') as f:f.write(msg)
    if 'window' in globals():inform(str(exc))
    else:QMessageBox.critical(None,'PDF2ZH',str(exc))
sys.excepthook=report_error
class Art(QWidget):
    def __init__(self):
        super().__init__();self.setFixedSize(172,118);self.setAttribute(Qt.WA_TransparentForMouseEvents)
    def paintEvent(self,e):
        p=QPainter(self);p.setRenderHint(QPainter.Antialiasing)
        for x,y,a,c,k,ink in [(32,20,-12,'#fefefc','A','#325d53'),(76,9,9,'#107655','文','#ffffff')]:
            p.save();p.translate(x+33,y+43);p.rotate(a);p.translate(-33,-43)
            p.setPen(Qt.NoPen);p.setBrush(QColor('#cde3d3'));p.drawRoundedRect(1,4,66,84,8,8)
            p.setBrush(QColor(c));p.drawRoundedRect(0,0,66,84,8,8)
            p.setPen(QColor(ink));p.setFont(QFont('Microsoft YaHei UI',18,QFont.Bold));p.drawText(11,34,k)
            p.setPen(Qt.NoPen);p.setBrush(QColor('#acd6c3'))
            for j,v in enumerate([42,36,27]):p.drawRoundedRect(12,46+j*9,v,3,1.5,1.5)
            p.restore()
        p.setBrush(QColor('#f6c854'));p.setPen(Qt.NoPen);p.drawEllipse(13,29,8,8);p.drawEllipse(149,80,10,10);p.end()
class Api(QDialog):
    def __init__(self,parent,cfg,key=None):
        super().__init__(parent);self.setWindowTitle('翻译服务');self.setMinimumWidth(510)
        v=QVBoxLayout(self);v.setContentsMargins(26,24,26,24);v.setSpacing(12)
        self.cfg=None;self.key=key;self.host=parent
        v.addWidget(label('编辑 API' if key else '添加 API','heading'))
        v.addWidget(label('使用兼容 OpenAI Chat Completions 的服务。','muted'))
        self.fields={}
        for key,title in [('name','厂商或服务名称'),('url','接口地址  ·  Base URL'),('model','模型名称'),('key','API 密钥  ·  仅本次启动有效')]:
            v.addWidget(label(title,'sub'));l=QLineEdit(cfg.get(key,''));self.fields[key]=l;v.addWidget(l)
        self.fields['key'].setEchoMode(QLineEdit.Password)
        self.fields['key'].setPlaceholderText('本地免密服务可填写 local')
        self.fields['url'].textEdited.connect(lambda _:self.fields['key'].clear())
        v.addWidget(label('软件会保存地址和模型。密钥只留在本次运行的内存中。修改地址后请重新输入密钥。','muted',True))
        r=row(v)
        if self.key:r.addWidget(button('移除此项',self.remove,'link'))
        r.addStretch();r.addWidget(button('取消',self.reject));r.addWidget(button('应用',self.apply,'primary'))
    def remove(self):
        if confirm('从本机移除此 API 配置？历史译稿会保留。'):self.cfg={};self.accept()
    def apply(self):
        cfg={k:w.text().strip() for k,w in self.fields.items()}
        cfg['url']=cfg['url'].rstrip('/')
        u=urlsplit(cfg['url'])
        if not u.hostname or u.username or u.password or u.query or u.fragment or not (u.scheme=='https' or u.scheme=='http' and u.hostname in ('localhost','127.0.0.1','::1')) or u.path.endswith('/chat/completions'):
            return inform('请填写 HTTPS 接口根地址，省略 /chat/completions。本机服务可使用 HTTP。')
        if not cfg['model']:return inform('请填写模型名称。')
        if not cfg['name'] or len(cfg['name'])>32:return inform('请填写不超过 32 字的服务名称。')
        if cfg['name'] in [v[0] for v in BUILTINS.values()] or any(v['name']==cfg['name'] and k!=self.key for k,v in self.host.providers.items.items()):
            return inform('名称已存在，为不同模型填写不同名称即可。')
        self.cfg=cfg;self.accept()
class Window(QMainWindow):
    def __init__(self):
        super().__init__();self.setWindowTitle('PDF2ZH  ·  论文翻译工作台');self.resize(1160,775);self.setMinimumSize(976,660)
        self.setAcceptDrops(True);self.setWindowIcon(QIcon(str(ROOT/'assets/icon.ico')))
        self.proc=None;self.job=None;self.cur=None;self.dirty=False;self.source={};self.draft={}
        self.providers=Providers(STORE);self.cfg={}
        self.timer=QTimer(self);self.timer.setSingleShot(True);self.timer.timeout.connect(self.flush)
        base,h=box(style='base',h=True,gap=0);self.setCentralWidget(base)
        self.side,v=box(h,'side',16,8);self.side.setFixedWidth(225);v.setContentsMargins(13,22,13,15)
        top=row(v);top.addWidget(logo(42));top.addWidget(label('PDF2ZH','brand'));top.addStretch()
        v.addSpacing(14);v.addWidget(button('＋   新建翻译',self.choose,'new'))
        v.addWidget(button('工作台首页',self.home,'nav'));v.addSpacing(8)
        self.hist=Explorer(JOBS,STORE);self.hist.selected.connect(self.open_task)
        self.hist.newIn.connect(self.choose_in)
        v.addWidget(self.hist,1)
        from paper_preview import Preview
        self.preview=Preview(self.hist)
        v.addWidget(button('领域术语表',self.glossary,'nav'))
        v.addWidget(label('独立桌面版    /    0.6.9','sideLabel'))
        self.pages=QStackedWidget();h.addWidget(self.pages,1)
        self.terms={'segments':{}};self.make_home();self.make_work();self.make_busy();self.sync_provider();self.refresh();self.home()
    def make_home(self):
        page,v=box(margin=38,gap=14);self.pages.addWidget(page)
        heading=row(v);heading.addWidget(label('论文翻译工作台','hero'));heading.addStretch()
        self.home_services=button('可选翻译',self.settings);heading.addWidget(self.home_services)
        v.addWidget(label('英文 → 简体中文      /      按原页布局排版      /      中文单语与中英双语 PDF','muted'))
        r=row(v);r.addWidget(label('翻译领域','sub'))
        self.default_domain=picker(dt.domains(library()),dt.ALL,True);self.default_domain.setMinimumWidth(225)
        r.addWidget(self.default_domain);r.addWidget(button('管理术语',self.glossary,'link'));r.addStretch()
        r.addWidget(label('解析','sub'))
        self.parser=picker(['自动选择','PDF2ZH','MinerU'])
        self.parser.setMinimumWidth(135)
        self.parser.setToolTip('自动选择时，含扫描页的论文使用本机 MinerU，其余使用 PDF2ZH。')
        r.addWidget(self.parser)
        area,l=box(style='drop',margin=18,gap=10);v.addWidget(area,1)
        l.addStretch();l.addWidget(Art(),0,Qt.AlignHCenter)
        l.addWidget(label('把 PDF 拖到这里','heading'),0,Qt.AlignHCenter)
        l.addWidget(label('支持英文 PDF，扫描件可用 MinerU 本机识别。','muted'),0,Qt.AlignHCenter)
        l.addSpacing(5);b=button('选择 PDF 文件',self.choose,'primary');b.setMinimumWidth(176);l.addWidget(b,0,Qt.AlignHCenter);l.addStretch()
        bottom=row(v);bottom.addWidget(label('原文副本、草稿和成品均保存在 D 盘。','small'));bottom.addStretch()
        bottom.addWidget(button('使用说明',lambda:self.showtext('使用说明',read(ROOT/'使用说明.md')),'link'))
    def make_work(self):
        page,v=box(style='paper',margin=21,gap=12);self.pages.addWidget(page)
        r=row(v,12)
        self.title=label('','heading');self.title.setMinimumWidth(10);self.title.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred);r.addWidget(self.title,1)
        self.details=label('','muted');r.addWidget(self.details)
        self.result=button('查看成品',self.open_final,'quiet');r.addWidget(self.result)
        self.more=button('•••',self.more_menu,'quiet');self.more.setToolTip('更多操作');self.more.setAccessibleName('更多操作');r.addWidget(self.more)
        r=row(v,5)
        self.field=picker([],subjects=True);self.field.setFixedWidth(184);self.field.setToolTip('本篇领域');r.addWidget(self.field)
        self.field.activated.connect(self.switch_domain)
        self.matches=button('术语',self.terms_menu,'quiet');r.addWidget(self.matches)
        self.decide=button('辨义',self.resolve,'quiet');r.addWidget(self.decide)
        r.addStretch()
        self.service=button('可选翻译',self.settings,'quiet');r.addWidget(self.service)
        self.api_button=button('开始翻译',self.begin,'primary');r.addWidget(self.api_button)
        self.publish=button('生成 PDF',self.render,'primary');r.addWidget(self.publish)
        mid=row(v,0);v.setStretchFactor(mid,1)
        col,c=box(mid,'index',10,7);col.setFixedWidth(192)
        self.filter=picker([]);self.filter.addItems(['全部段落','审核清单','仅看问题','待翻译','参考文献','命中术语','待辨义']);self.filter.currentIndexChanged.connect(self.list_items);c.addWidget(self.filter)
        self.find=findbox('搜索段落');self.find.textChanged.connect(self.list_items);c.addWidget(self.find)
        self.keys=QListWidget();self.keys.setObjectName('segments');self.keys.setTextElideMode(Qt.ElideRight);self.keys.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.keys.currentRowChanged.connect(self.select);c.addWidget(self.keys,1)
        right,l=box(style='reader',margin=18,gap=7);mid.addWidget(right,1)
        self.loc=label('','section');l.addWidget(self.loc)
        self.original=QPlainTextEdit();self.original.setReadOnly(True);self.original.setObjectName('src');l.addWidget(self.original,1)
        rule=QFrame();rule.setObjectName('rule');rule.setFixedHeight(1);l.addWidget(rule)
        r=row(l);r.addWidget(label('中文译文','section'));r.addStretch();self.saved=label('','small');r.addWidget(self.saved)
        self.reason=label('','issue',True);self.reason.setMaximumHeight(60);l.addWidget(self.reason)
        self.editor=QPlainTextEdit();self.editor.setObjectName('dst');self.editor.setPlaceholderText('输入译文，保留数字、公式和 ⋮ 分页符');self.editor.textChanged.connect(self.edit);l.addWidget(self.editor,1)
        r=row(v,10);self.counter=label('','muted');r.addWidget(self.counter)
        self.status=label('','small',True);self.status.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred);r.addWidget(self.status,1)
        self.md_button=button('Markdown  ⌄',self.md_menu,'quiet');r.addWidget(self.md_button);r.addWidget(button('检查译文',lambda:self.start('check'),'quiet'))
    def terms_menu(self):
        m=DropMenu(self.matches)
        m.addAction('查看命中明细',self.term_report)
        m.addAction('确认新词（%d）'%len(self.suggestions),self.collect)
        m.addAction('辨义',self.resolve).setEnabled(any('choice_id' in h for hits in self.terms['segments'].values() for h in hits))
        m.addSeparator();m.addAction('管理术语库',self.glossary);m.addAction('同步最新词库',self.sync_terms)
        m.present()
    def collect(self):
        self.flush()
        from candidates import review
        if review(self):self.apply_domain(self.terms['domain'])
        else:self.discover()
    def discover(self):
        from candidates import suggest
        self.suggestions=suggest(self)
        self.matches.setText('术语'+(' · '+str(len(self.suggestions))+' 个新词' if self.suggestions else '')+'  ⌄')
        self.matches.setToolTip('命中 %d 段，%d 个候选词待确认'%(len(self.terms['segments']),len(self.suggestions)))
    def make_busy(self):
        page,l=box(margin=80);self.pages.addWidget(page);l.addStretch();l.addWidget(Art(),0,Qt.AlignCenter)
        self.phase=label('','heading',True);self.phase.setAlignment(Qt.AlignCenter);l.addWidget(self.phase)
        bar=QProgressBar();bar.setRange(0,0);l.addSpacing(12);l.addWidget(bar)
        self.hint=label('','muted',True);self.hint.setAlignment(Qt.AlignCenter);l.addWidget(self.hint)
        l.addSpacing(12);l.addWidget(button('停止本次操作',self.cancel),0,Qt.AlignCenter);l.addStretch()
    def refresh(self):
        self.hist.refresh(self.job)
    def open_task(self,j):
        if self.proc or not j.is_dir():return
        if self.job!=j:self.load(j)
    def choose_in(self,domain):
        if domain in self.hist.catalog.custom:
            f=dialog('选择英文论文','PDF (*.pdf)')
            if f:self.create(Path(f),domain)
            return
        if self.default_domain.findText(domain)<0:self.default_domain.addItem(domain)
        self.default_domain.setCurrentText(domain);self.choose()
    def state(self,s):
        meta=data(self.job/'meta.json');meta.update(time=stamp(),state=s);save(self.job/'meta.json',meta)
        self.refresh()
    def home(self):
        self.flush();self.cur=None;self.job=None;self.pages.setCurrentIndex(0);self.hist.refresh(None)
    def resolve(self):
        self.flush()
        from terms_ui import Decide
        dlg=Decide(self,self.terms,self.source)
        if not dlg.exec():return
        self.apply_domain(self.terms['domain'],self.terms['rows'],dlg.decisions())
    def term_report(self):
        p=self.terms
        lines=['领域   '+p['domain']+'    /    通用词与本领域词合计 '+str(len(p['rows']))+' 条',
               '短语优先。未确定的词义列入复核，严格条目仅在明确命中时阻止出稿。','']
        for k,hits in p['segments'].items():
            lines.append('S'+k+'    ·    第 '+str(self.parts[int(k)]['parts'][0]['true_page'])+' 页')
            lines.extend('    '+s for s in dict.fromkeys(dt.desc(h) for h in hits))
            lines.append('')
        self.showtext('本篇术语命中明细','\n'.join(lines) if p['segments'] else '本篇正文没有匹配该领域词表的词条。')
    def glossary(self):
        self.flush()
        current=self.field.currentText() if self.job else self.default_domain.currentText()
        dialog=Library(self,current)
        if not dialog.exec() or not dialog.dirty:return
        d=self.default_domain.currentText()
        self.default_domain.clear();self.default_domain.addItems(dt.domains(library()));self.default_domain.setCurrentText(d)
        self.refresh()
        if self.job:
            self.update_fields()
            if confirm('词库已保存。同步到当前任务？会更新审核依据，保留现有译文，无需重新调用 API。'):self.apply_domain(current)
    def update_fields(self):
        d=self.terms['domain'];fields=dt.domains(library())
        if d not in fields:fields.append(d)
        self.field.clear();self.field.addItems(fields);self.field.setCurrentText(d)
    def switch_domain(self,*a):
        d=self.field.currentText()
        if d==self.terms['domain']:return
        if any(v.strip() for k,v in self.draft.items() if k not in self.locked) and not confirm('切换领域后将保留原稿并更新检查依据，不自动重译。继续？'):
            self.field.setCurrentText(self.terms['domain']);return
        self.apply_domain(d)
    def sync_terms(self):
        if confirm('将最新的通用词和当前领域词用于本篇？译文会保留。'):self.apply_domain(self.field.currentText())
    def apply_domain(self,d,rows=None,choices=None):
        self.flush();j=self.job
        setup_terms(j,d,rows,choices)
        if (j/'digest').exists():(j/'digest').rename(j/('digest-'+str(time.time_ns())))
        self.state('词表已更新' if not (j/'draft.txt').exists() else '待重新检查')
        self.load(j);self.hist.refresh(j,force=True)
        self.status.setText('已更新术语 · 待检查')
    def settings(self):
        Services(self).exec()
    def sync_provider(self):
        p=self.providers
        self.cfg=p.items.get(p.selected,{})
        name=p.name()
        short=name if len(name)<=12 else name[:11]+'…'
        self.home_services.setText('可选翻译   ·   '+short+'   ⌄')
        self.service.setText('可选翻译  ⌄');self.service.setToolTip('当前使用 '+name);self.api_button.setText('开始翻译')
        if self.job and self.pages.currentIndex()==1:self.count()
        self.api_button.setToolTip(name+('  ·  按住 Shift 点击，强制重新翻译全部正文' if self.cfg else ''))
    def edit_api(self,cfg,key):
        d=Api(self,cfg,key)
        if d.exec():return d.cfg
    def begin(self):
        self.flush()
        if md_state(self.job)=='external':return inform('磁盘上的译稿.md 有修改。请先通过 Markdown 菜单载入或直接生成 PDF。')
        key=self.providers.selected
        if key=='free':
            if confirm('在线免费试译将发送正文片段至哔哩哔哩，失败时由微软 Bing 补译。请勿提交敏感论文。限流时会保留进度。已有草稿将备份并替换。继续？'):
                self.backup();self.start('free')
        elif key=='bridge':
            if getattr(self,'bridge_dialog',None) and self.bridge_dialog.isVisible():
                self.bridge_dialog.raise_();self.bridge_dialog.activateWindow();return
            self.bridge_dialog=Bridge(self)
            self.bridge_dialog.finished.connect(self.bridge_finished)
            self.bridge_dialog.setModal(False)
            self.bridge_dialog.show();self.bridge_dialog.raise_();self.bridge_dialog.activateWindow()
        else:self.api()
    def bridge_finished(self,code):
        dialog=self.bridge_dialog
        self.bridge_dialog=None
        if code!=QDialog.Accepted:return
        if md_state(self.job)=='external':
            return inform('等待期间 Markdown 已修改，交稿已保留在任务 out 文件夹中，请先核对。')
        (self.job/'out/cache-stats.json').unlink(missing_ok=True)
        self.backup();self.draft=dialog.rows
        for k in self.locked:self.draft[k]=self.source[k]
        self.cur=None;self.dirty=True;self.flush();self.start('check')
    def more_menu(self):
        m=DropMenu(self.more)
        from paper_preview import readable
        path,kind=readable(self.job)
        m.addAction('生成手机阅读版 · '+kind,lambda:self.preview.export(self.job,path))
        m.addAction('打开原文 PDF',lambda:browse(self.job/'source.pdf'))
        m.addAction('翻译图中文字（实验）', self.open_figure_translation)
        m.addAction('打开任务文件夹',lambda:self.hist.open_index(job=self.job))
        m.addAction('打开任务数据目录',lambda:browse(self.job))
        m.addAction('历次成品',lambda:browse(self.job/'成品'))
        m.addSeparator();m.addAction('重新翻译 · '+self.providers.name(),self.begin)
        m.addAction('复制原文包',self.payload);m.addAction('导入译稿',self.import_doc)
        m.addAction('本地修复并复查',self.local_repair)
        if (self.job/'out/local-repairs.json').exists():
            m.addAction('撤销上次本地修复',self.undo_local_repair)
        m.addSeparator();m.addAction('检查报告',self.reports);m.addAction('运行日志',self.log)
        m.present()
    def open_figure_translation(self):
        from figure_dialog import FigureDialog
        FigureDialog(self, self.job/'source.pdf').exec()

    def md_menu(self):
        self.flush();m=DropMenu(self.md_button)
        m.addAction('打开译稿.md',self.open_markdown)
        m.addAction('载入 Markdown 修改',self.reload_md)
        m.addAction('从 Markdown 生成 PDF',self.render_md)
        m.addSeparator();m.addAction('用当前草稿更新 Markdown',self.replace_md)
        m.present()
    def open_markdown(self):
        self.flush();export_md(self.job);browse(self.job/'译稿.md')
    def reload_md(self):
        self.flush();j=self.job
        try:b=md_blocks(read(j/'译稿.md'),j)
        except (ValueError,OSError) as exc:return inform(exc)
        if self.draft!=b and not confirm('载入 Markdown 的修改？当前草稿会先备份。'):return
        (j/'out/cache-stats.json').unlink(missing_ok=True)
        self.backup();self.draft=b;self.dirty=True;self.cur=None;self.flush()
        export_md(j,True);self.load(j);self.start('check')
    def replace_md(self):
        self.flush()
        if md_state(self.job)=='external' and not confirm('将先备份外部 Markdown，再用界面中的译文更新它。继续？'):return
        export_md(self.job,True);self.status.setText('译稿.md 已更新。')
    def render_md(self):
        self.flush()
        if confirm('以本篇译稿.md 为准更新草稿，检查后生成新一版 PDF？旧稿会保留。'):self.start('mdrender')
    def choose(self):
        f=dialog('选择英文论文','PDF (*.pdf)')
        if f:self.create(Path(f))
    def dragEnterEvent(self,e):
        if not self.proc and e.mimeData().hasUrls() and len(e.mimeData().urls())==1 and e.mimeData().urls()[0].toLocalFile().lower().endswith('.pdf'):e.acceptProposedAction()
    def dropEvent(self,e):
        if self.proc or len(e.mimeData().urls())!=1:return
        field=self.hist.domain_at(self.mapToGlobal(e.position().toPoint()))
        e.acceptProposedAction()
        self.create(Path(e.mimeData().urls()[0].toLocalFile()),field)
    def create(self,f,field=None):
        self.flush()
        if not f.is_file() or f.suffix.lower()!='.pdf':return inform('请拖入单份 PDF。')
        title=f.stem[:68].strip(' .') or 'paper'
        j=JOBS/(time.strftime('%Y%m%d-%H%M%S-')+uuid.uuid4().hex[:5]+'-'+title[:30])
        j.mkdir();shutil.copyfile(f,j/'source.pdf')
        if field in self.hist.catalog.custom:
            self.hist.catalog.assign(j,field)
            field=None
        save(j/'meta.json',dict(title=title,state='待提取',time=stamp(),parser_choice=self.parser.currentText(),domain=field or self.default_domain.currentText()))
        self.cur=None;self.job=j;self.start('extract')
    def showtext(self,title,text):
        win=QDialog(self);win.setWindowTitle(title);win.resize(800,550);v=QVBoxLayout(win);body=QPlainTextEdit();body.setReadOnly(True);body.setPlainText(text);v.addWidget(body)
        r=row(v);r.addStretch();r.addWidget(button('关闭',win.accept));win.exec()
    def log(self):
        f=self.job/'task.log';stats=tm.read(self.job/'out/cache-stats.json')
        head='最近一次 API 翻译   '+tm.describe(stats)+('   ·   复用文档画像' if stats['profile_reused'] else '')+'\n\n' if stats else ''
        self.showtext('运行日志',head+(read(f)[-42000:] if f.exists() else '暂无记录'))
    def reports(self):
        files=[self.job/'quality/report.md',self.job/'digest/review_digest.md']
        if tm.read(self.job/'quality/glyphs.json',{}):files.insert(0,self.job/'inbox/paper.rework.md')
        for pat in ['几何*.md','翻译后*.md']:
            files+=sorted((self.job/'server/translated/review').glob(pat),reverse=True)[:1]
        self.showtext('最近一次检查  ·  修改后需重新检查','\n\n'.join(read(p) for p in files if p.exists()) or '尚未运行检查。')
    def open_final(self):
        browse(self.job/data(self.job/'final.json')['folder'])
    def load(self,j):
        self.flush();self.job=j;self.cur=None
        if not (j/'source.sha').exists():
            if confirm('上次提取没有完成，重新提取这份 PDF？'):self.start('extract')
            else:self.home()
            return
        self.pages.setCurrentIndex(1);self.refresh()
        meta=data(j/'meta.json');self.title.setToolTip(meta['title']);self.short_title();self.saved.clear()
        self.source=blocks(read(j/'inbox/paper.txt'))
        self.draft=blocks(read(j/'draft.txt')) if (j/'draft.txt').exists() else {}
        self.terms=setup_terms(j);self.update_fields()
        if (j/'draft.txt').exists() and md_state(j)=='missing':export_md(j)
        undecided=[h for hits in self.terms['segments'].values() for h in hits if 'choice_id' in h]
        waiting=sum(not h['known'] for h in undecided)
        self.decide.setVisible(bool(waiting));self.decide.setText('辨义 '+str(waiting))
        self.parts={int(it['key'][1:]):it for it in data(j/'inbox/paper.manifest.json')['items']}
        self.locked={k for k,it in self.parts.items() if it.get('dnt')}
        for k in self.locked:self.draft[k]=self.source[k]
        self.details.setText(f"{meta['pages']} 页 · {meta.get('parser','PDF2ZH')}")
        self.details.setToolTip(f"共 {len(self.source)} 段，其中 {len(self.locked)} 段保留原文")
        self.discover()
        digest=j/'digest/review_digest_all.json'
        self.summary={int(it['seg']):it for it in data(digest)} if digest.exists() else {}
        for k,reasons in tm.read(j/'quality/glyphs.json',{}).items():
            self.summary[int(k)]=dict(severity='error',reason='；'.join(reasons))
        errors=sum(x['severity']=='error' for x in self.summary.values())
        version=tm.read(j/'final.json',{}).get('version')
        self.status.setText(f'{errors} 段有问题' if errors else f'第 {version} 版' if version and meta['state']=='已出稿' else meta.get('state','待审核'))
        stats=tm.read(j/'out/cache-stats.json')
        if stats and meta.get('state')=='待审核' and not errors:
            self.status.setText('待审核  ·  '+tm.describe(stats))
        if md_state(j)=='external':self.status.setText('译稿.md 在外部有修改。使用 Markdown 菜单载入，或直接生成 PDF。')
        self.result.setVisible((j/'final.json').exists())
        self.result.setText('查看成品' if meta['state']=='已出稿' else '历史成品')
        self.find.clear();self.filter.setCurrentIndex(2 if errors else 0);self.list_items();self.count()
    def short_title(self):
        self.title.setText(self.title.fontMetrics().elidedText(self.title.toolTip(),Qt.ElideMiddle,max(180,self.width()-514)))
    def resizeEvent(self,event):
        super().resizeEvent(event)
        if hasattr(self,'title'): self.short_title()
    def count(self):
        n=sum(bool(self.draft.get(k,'').strip()) for k in self.source if k not in self.locked)
        self.counter.setText(f'已译 {n} / {len(self.source)-len(self.locked)} 段')
        ready=n>0 and n==len(self.source)-len(self.locked)
        self.api_button.setVisible(not ready);self.publish.setVisible(ready)
        name=self.providers.name()
        self.service.setText('可选翻译 · '+(name if len(name)<9 else name[:7]+'…')+'  ⌄')
        self.api_button.setText('继续翻译' if n else '开始翻译')
        self.md_button.setEnabled(n>0 or (self.job/'译稿.md').exists());self.publish.setEnabled(n>0 and n==len(self.source)-len(self.locked))
    def list_items(self,*args):
        if not self.job:return
        previous=self.cur;self.cur=None;mode=self.filter.currentIndex();q=self.find.text().strip().lower()
        self.keys.clear();self.visible=[]
        for k,s in self.source.items():
            info=self.summary.get(k,{});err=info.get('severity')=='error'
            if not [True,k in self.summary,err,not self.draft.get(k,'').strip(),k in self.locked,str(k) in self.terms['segments'],any(not h['known'] for h in self.terms['segments'].get(str(k),[]))][mode]:continue
            if q and q not in ('#S%d '%k+s+' '+self.draft.get(k,'')).lower():continue
            self.visible.append(k)
            text='问题' if err else '文献' if k in self.locked else '抽检' if info.get('severity')=='sample' else '复核' if info else '已填' if self.draft.get(k,'') else '待译'
            preview=' '.join((self.draft.get(k) or s).split())
            pg=self.parts[k]['parts'][0]['true_page']
            badge='   '+text if text in ('待译','问题','复核') else ''
            it=QListWidgetItem(f'第 {pg} 页    S{k}{badge}\n{preview[:44]}');it.setToolTip(s[:220])
            if err:it.setForeground(QColor('#b04432'))
            self.keys.addItem(it)
        if self.visible:self.keys.setCurrentRow(self.visible.index(previous) if previous in self.visible else 0)
        else:self.select(-1)
    def select(self,i):
        if i<0 or i>=len(self.visible):
            self.cur=None;self.loc.setText('没有匹配的段落');self.reason.hide();self.reason.clear();self.original.clear();self.editor.clear();self.editor.setEnabled(False);return
        k=self.visible[i];self.cur=None
        pg=self.parts[k]['parts'][0]['true_page']
        self.loc.setText(f'英文原文      第 {pg} 页  ·  S{k}');self.original.setPlainText(self.source[k])
        marker_hint=['请原样保留 [[M数字]]，出稿时恢复公式、链接和上下标。'] if '[[M' in self.source[k] else []
        adjacent=tm.neighbors([(k,self.source[k])],self.source,self.locked) if k not in self.locked else []
        self.original.setToolTip('\n\n'.join([*marker_hint,*adjacent]))
        self.editor.setPlainText(self.draft.get(k,''))
        self.editor.setEnabled(k not in self.locked)
        info=self.summary.get(k,{})
        msg='参考文献保留原文' if k in self.locked else info.get('reason','') if info.get('severity') not in (None,'sample') else ''
        tips='；'.join(dict.fromkeys(dt.desc(h) for h in self.terms['segments'].get(str(k),[])))
        self.reason.setText(msg);self.reason.setToolTip(msg);self.reason.setVisible(bool(msg))
        self.loc.setToolTip(tips);self.editor.setToolTip(tips);self.cur=k
    def edit(self):
        if self.cur is None or self.cur in self.locked:return
        self.draft[self.cur]=self.editor.toPlainText()
        self.dirty=True;self.timer.start(400);self.saved.setText('保存中…');self.count()
        self.status.setText('已修改 · 待检查');self.result.setText('历史成品')
        it=self.keys.currentItem()
        if it:it.setText(f'S{self.cur}   已修改\n'+self.draft[self.cur][:35].replace('\n',' '))
    def flush(self):
        self.timer.stop()
        if self.dirty:
            save(self.job/'draft.txt',pack({k:self.draft.get(k,'') for k in self.source}))
            export_md(self.job);self.dirty=False;self.saved.setText('外部修改已保留' if md_state(self.job)=='external' else '已保存 · Markdown');self.state('编辑中');self.discover()
    def payload(self):
        QApplication.clipboard().setText(read(self.job/'inbox/paper.txt'))
        self.status.setText('原文包已复制。请保留 #S 编号和 ⋮ 分页符，完成后导入译稿。')
    def import_doc(self):
        self.flush()
        d=QDialog(self);d.setWindowTitle('导入带编号的译稿');d.resize(710,480);v=QVBoxLayout(d)
        v.addWidget(label('粘贴译文或打开 UTF-8 文本。每段开头单独一行写 #S1、#S2 等编号。','muted',True))
        edit=QPlainTextEdit();edit.setPlaceholderText('#S1\n第一段译文\n#S2\n第二段译文');v.addWidget(edit)
        def file():
            path=dialog('导入译稿','文本 (*.txt *.md)')
            if path:edit.setPlainText(read(path))
        def accept():
            try:b=md_blocks(edit.toPlainText(),self.job) if '<!-- PDF2ZH ' in edit.toPlainText() else blocks(edit.toPlainText())
            except ValueError as e:return inform(e)
            miss=set(self.source)-set(b)-self.locked
            if miss or set(b)-set(self.source) or not b:return inform(f'编号与本篇不符。缺少 {len(miss)} 段，多出 {len(set(b)-set(self.source))} 段。')
            (self.job/'out/cache-stats.json').unlink(missing_ok=True)
            self.backup();self.draft=b
            for k in self.locked:self.draft[k]=self.source[k]
            self.dirty=True;self.flush();d.accept();self.start('check')
        r=row(v);r.addWidget(button('打开文本文件',file));r.addStretch();r.addWidget(button('导入并检查',accept,'primary'));d.exec()
    def undo_local_repair(self):
        self.flush()
        record=self.job/'out/local-repairs.json'
        name=tm.read(record,{}).get('backup','')
        if not re.fullmatch(r'草稿备份-[0-9]+\.txt',name) or not (self.job/name).is_file():
            return inform('未找到本地修复前的备份。')
        if md_state(self.job)=='external':return inform('请先载入外部修改的 Markdown。')
        if not confirm('恢复上次本地修复前的整份草稿？之后的修改会单独备份。'):return
        rows=blocks(read(self.job/name))
        if set(rows)!=set(self.source):return inform('备份与本篇段号不一致。')
        self.backup()
        self.draft=rows;self.cur=None;self.dirty=True;self.flush()
        record.unlink(missing_ok=True)
        self.start('check')
    def local_repair(self):
        self.flush()
        if not (self.job/'draft.txt').exists():return inform('请先生成译稿。')
        if confirm('按原页恢复已识别的代码块（包括代码注释），修复参数和标点并复查。会备份现有草稿，不调用在线服务。'):
            self.start('localfix')
    def backup(self):
        p=self.job/'draft.txt'
        if p.exists():shutil.copyfile(p,self.job/('草稿备份-'+str(time.time_ns())+'.txt'))
    def api(self):
        self.flush()
        if not self.cfg.get('key'):
            key=self.providers.selected
            new=self.edit_api(self.cfg,key)
            if new is not None:
                if new:self.providers.items[key]=new;self.providers.store()
                else:del self.providers.items[key];self.providers.choose('bridge')
                self.sync_provider()
        if not self.cfg.get('key'):
            if new:inform('配置已保存。开始翻译还需填写密钥，本地免密接口可填 local。')
            return
        self.retry_all=bool(QApplication.keyboardModifiers() & Qt.ShiftModifier)
        if confirm(('本次强制重新翻译全部正文。' if self.retry_all else '优先复用本地已通过检查的段落。')+'本篇领域为「'+self.terms['domain']+'」，共 '+str(len(self.terms['segments']))+' 段匹配术语。\n将向 '+self.cfg['url']+' 发送提取的论文文本、术语和翻译提示，模型为 '+self.cfg['model']+'。服务商可能计费。本次将替换现有草稿，手改内容会先备份到任务文件夹。继续翻译？'):
            self.backup();self.start('api')
    def render(self):
        self.flush()
        if md_state(self.job)=='external':return self.render_md()
        if confirm('已审核译文并确认出稿？软件将再次检查译文并在本机排版，检查通过后保存两个 PDF。'):self.start('render')
    def start(self,mode):
        if self.proc:return
        self.flush();self.mode=mode;self.stopped=False;self.tail=''
        msg={'localfix':'正在本地修复与复查','mdrender':'正在从 Markdown 出稿','free':'正在免费试译','api':'正在翻译','check':'正在检查','extract':'正在提取','render':'正在出稿'}[mode]
        self.state(msg);self.side.setEnabled(False);self.pages.setCurrentIndex(2);self.phase.setText(msg)
        self.hint.setText('文本发送至 '+urlsplit(self.cfg['url']).hostname if mode=='api' else '在线试译  ·  哔哩哔哩 / Bing' if mode=='free' else '正在本机处理，原文件保持不变。')
        p=QProcess(self);self.proc=p;p.setWorkingDirectory(str(self.job));p.setProcessChannelMode(QProcess.MergedChannels)
        p.readyReadStandardOutput.connect(self.progress);p.finished.connect(self.end)
        p.errorOccurred.connect(lambda err:self.end(-1) if err==QProcess.FailedToStart else None)
        if mode=='free':(self.job/'out/cache-stats.json').unlink(missing_ok=True)
        p.start(str(ROOT/'runtime/python.exe'),['-B','-u',str(ROOT/'app/engine.py'),mode,str(self.job)])
        if mode=='api':p.write((json.dumps(dict(self.cfg,refresh=getattr(self,'retry_all',False)))+'\n').encode())
        p.closeWriteChannel()
    def progress(self):
        if not self.proc:return
        text=bytes(self.proc.readAllStandardOutput()).decode('utf8','replace')
        text=text.replace('\r\n','\n')
        self.tail=(self.tail+text)[-6000:]
        with (self.job/'task.log').open('a',encoding='utf8') as f:f.write(text)
        for s in re.findall(r'>> ([^\r\n]+)',text):self.phase.setText(s[:68])
    def end(self,code,*a):
        if self.proc is None:return
        self.progress();self.proc.deleteLater();self.proc=None;self.side.setEnabled(True)
        ok=not self.stopped and code==0
        s={'localfix':'待审核','mdrender':'已出稿','free':'待审核','extract':'待翻译','api':'待审核','check':'待审核','render':'已出稿'}[self.mode] if ok else '已停止' if self.stopped else '需处理'
        if ok and self.mode in ('check','localfix') and published_draft(self.job):
            s='已出稿'
        self.state(s);self.hist.refresh(self.job,force=True)
        if (self.job/'source.sha').exists():self.load(self.job)
        else:self.home()
        if not ok and not self.stopped:
            reason=self.tail.split('!! ')[-1].strip() if '!! ' in self.tail else self.tail[-450:]
            inform(reason[:380] or '处理未完成。请查看任务目录下的 task.log。')
    def cancel(self):
        if self.proc and confirm('停止当前操作？已经发出的 API 请求仍可能计费。') and self.proc:
            self.stopped=True
            subprocess.run(['taskkill.exe','/PID',str(self.proc.processId()),'/T','/F'],creationflags=subprocess.CREATE_NO_WINDOW,capture_output=True)
    def closeEvent(self,e):
        if self.preview.process:
            e.ignore();inform('正在生成手机阅读版，请稍后关闭。');return
        if self.proc:
            e.ignore();self.cancel();return
        self.flush();e.accept()
if __name__=='__main__':
    app=QApplication(sys.argv[:1]);app.setApplicationName('PDF2ZH Desktop');app.setStyle('Fusion')
    app.setStyleSheet(read(ROOT/'app/style.qss').replace('url(assets/', 'url('+(ROOT/'assets').as_posix()+'/'));app.setWindowIcon(QIcon(str(ROOT/'assets/icon.ico')))
    lock=QLockFile(str(STORE/'run.lock'))
    if not lock.tryLock(200):
        from activation import focus_existing
        if focus_existing(STORE/'run.lock'):
            sys.exit(0)
        if not lock.tryLock(200):
            QMessageBox.warning(None,'PDF2ZH','工作台仍在启动或暂时没有响应，请稍后重试。')
            sys.exit(0)
    app.aboutToQuit.connect(lock.unlock)
    window=Window();window.show()
    if len(sys.argv)==2 and sys.argv[1].lower().endswith('.pdf'):QTimer.singleShot(100,lambda:window.create(Path(sys.argv[1])))
    sys.exit(app.exec())
