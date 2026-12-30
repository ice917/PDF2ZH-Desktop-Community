from PySide6.QtWidgets import *
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from pathlib import Path
import csv,time,shutil
from engine import ROOT,dt,library,save,read

def choice(s,values):
    from panels import picker
    return picker(values,s,'通用' in values)
def btn(title,slot,kind=''):
    b=QPushButton(title);b.setObjectName(kind);b.clicked.connect(lambda checked=False:slot());b.setCursor(Qt.PointingHandCursor);b.setAutoDefault(False);return b
def tag(s,kind='muted'):
    l=QLabel(s);l.setTextFormat(Qt.PlainText);l.setObjectName(kind);return l
def line(v):
    h=QHBoxLayout();h.setSpacing(8);v.addLayout(h);return h
def ask(win,s):
    return QMessageBox.question(win,'领域术语表',s,QMessageBox.Yes|QMessageBox.No,QMessageBox.No)==QMessageBox.Yes
class Edit(QDialog):
    def __init__(self,parent,values,current,item):
        super().__init__(parent);self.setWindowTitle('编辑词义' if item else '添加词义');self.setMinimumWidth(490)
        v=QVBoxLayout(self);v.setSpacing(11);v.setContentsMargins(24,22,24,22)
        it=item or {}
        self.dom=choice(current,values);self.dom.setEditable(True)
        self.src=QLineEdit(it.get('source',''));self.dst=QLineEdit(it.get('target',''))
        self.cue=QLineEdit(it.get('context',''));self.cue.setPlaceholderText('例如 gear | tooth | teeth')
        for title,w in [('领域（可输入新名称）',self.dom),('英文原词或短语',self.src),('中文译名',self.dst),('同句语境词（可选，多个词以 | 分开）',self.cue)]:
            v.addWidget(tag(title,'sub'));v.addWidget(w)
        self.strict=QCheckBox('严格检查，明确匹配后缺少译名将阻止出稿');self.strict.setChecked(it.get('strict',False));v.addWidget(self.strict)
        tip=tag('同一个词可添加多个词义。线索不足或相互冲突时只提示复核。');tip.setWordWrap(True);v.addWidget(tip)
        r=line(v);r.addStretch();r.addWidget(btn('取消',self.reject));r.addWidget(btn('确定',self.submit,'primary'))
    def submit(self):
        try:
            self.entry=dt.make(self.src.text(),self.dst.text(),self.dom.currentText(),self.cue.text(),self.strict.isChecked())
        except ValueError as e:return QMessageBox.warning(self,'无法保存',str(e))
        self.accept()

class Library(QDialog):
    def __init__(self,parent,current):
        super().__init__(parent);self.setWindowTitle('领域术语表  ·  PDF2ZH');self.resize(1010,665);self.setMinimumSize(850,550)
        self.entries=library();self.dirty=False;self.initial=current
        v=QVBoxLayout(self);v.setContentsMargins(24,22,24,20);v.setSpacing(13)
        r=line(v);r.addWidget(tag('领域术语表','heading'));r.addStretch()
        r.addWidget(btn('导入 CSV',self.import_csv));r.addWidget(btn('导出全部',self.export_csv));r.addWidget(btn('＋ 添加词义',lambda:self.change(False),'primary'))
        r=line(v);self.domain=choice('全部领域',['全部领域']+dt.domains(self.entries));self.domain.setMinimumWidth(188)
        self.query=QLineEdit();self.query.setClearButtonEnabled(True);self.query.setPlaceholderText('查英文、中文、领域或语境词，如 pitch')
        self.poly=QCheckBox('只看一词多义');r.addWidget(self.domain);r.addWidget(self.query,1);r.addWidget(self.poly)
        self.table=QTableWidget(0,6);t=self.table;t.setHorizontalHeaderLabels(['英文原词','中文译名','领域','同句语境词','检查','来源'])
        t.verticalHeader().hide();t.verticalHeader().setDefaultSectionSize(38);t.horizontalHeader().setDefaultAlignment(Qt.AlignLeft|Qt.AlignVCenter)
        t.setAlternatingRowColors(True);t.setShowGrid(False);t.setWordWrap(False)
        t.setSelectionBehavior(QAbstractItemView.SelectRows);t.setSelectionMode(QAbstractItemView.SingleSelection);t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.setStyleSheet('QTableWidget{background:white;alternate-background-color:#f3f8f5;border:1px solid #dae5df;border-radius:8px;selection-background-color:#d5efdf;selection-color:#144d35;} QHeaderView::section{background:#e6efe9;padding:8px;color:#355d50;border:none;font-weight:600;} QTableWidget::item{padding:5px;}')
        for i,w in enumerate([188,139,162,157,68,174]):t.setColumnWidth(i,w)
        t.horizontalHeader().setStretchLastSection(True);v.addWidget(t,1)
        self.info=tag('');r=line(v);r.addWidget(self.info);r.addStretch()
        r.addWidget(btn('编辑词义',lambda:self.change(True)));r.addWidget(btn('删除词义',self.remove))
        tip=tag('通用词对全部领域生效。同一原词优先使用本领域的词义，长短语优先。双击可编辑。');tip.setWordWrap(True);v.addWidget(tip)
        r=line(v);self.msg=tag('修改后请保存，历史任务保留本篇快照。','eyebrow');r.addWidget(self.msg,1)
        r.addWidget(btn('关闭',self.reject));r.addWidget(btn('保存词库',self.commit,'primary'))
        self.query.textChanged.connect(self.refresh);self.domain.currentTextChanged.connect(self.refresh);self.poly.toggled.connect(self.refresh)
        t.cellDoubleClicked.connect(lambda *_:self.change(True));self.refresh()
    def refresh(self,*args):
        d=self.domain.currentText();q=self.query.text().strip().casefold();multi={}
        for r in self.entries:multi.setdefault(dt.norm(r['source']),set()).add(r['target'])
        self.visible=[i for i,r in enumerate(self.entries) if (self.domain.currentIndex()==0 or d==r['domain']) and
            (not self.poly.isChecked() or len(multi[dt.norm(r['source'])])>1) and q in ' '.join(str(x) for x in r.values()).casefold()]
        self.visible.sort(key=lambda i:dt.norm(self.entries[i]['source']))
        self.table.setRowCount(len(self.visible))
        for i,idx in enumerate(self.visible):
            a=self.entries[idx]
            for j,val in enumerate([a['source'],a['target'],a['domain'],a['context'].replace('|',' · ') or '—','严格' if a['strict'] else '建议',a['origin']]):
                it=QTableWidgetItem(val);it.setToolTip(val)
                if j==4:it.setForeground(QColor('#965123' if a['strict'] else '#137355'))
                self.table.setItem(i,j,it)
        self.info.setText(f'显示 {len(self.visible)} / {len(self.entries)} 条     ·     {sum(len(v)>1 for v in multi.values())} 个多义词')
        if self.visible:self.table.selectRow(0)
    def update_view(self,field):
        self.dirty=True;self.msg.setText('有未保存的修改')
        self.domain.blockSignals(True);self.domain.clear();self.domain.addItems(['全部领域']+dt.domains(self.entries));self.domain.setCurrentText(field);self.domain.blockSignals(False)
        self.refresh()
    def change(self,existing):
        if existing and self.table.currentRow()<0:return
        i=self.visible[self.table.currentRow()] if existing else None
        old=self.entries[i] if existing else None
        field=old['domain'] if old else self.domain.currentText() if self.domain.currentIndex()>0 else self.initial
        dlg=Edit(self,dt.domains(self.entries),field,old)
        if not dlg.exec():return
        x=dlg.entry
        if any(dt.identity(r)==dt.identity(x) for j,r in enumerate(self.entries) if j!=i):
            return QMessageBox.warning(self,'重复词条','该领域已存在相同的词义和语境，请编辑原词条。')
        if existing:self.entries[i]=x
        else:self.entries.append(x)
        self.query.clear();self.poly.setChecked(False);self.update_view(x['domain'])
        self.table.selectRow(self.visible.index(self.entries.index(x)))
    def remove(self):
        if self.table.currentRow()<0:return
        i=self.visible[self.table.currentRow()];item=self.entries[i]
        if ask(self,'删除这条词义？\n'+item['source']+' → '+item['target']):
            self.entries.pop(i);self.update_view(self.domain.currentText())
    def import_csv(self):
        name=QFileDialog.getOpenFileName(self,'导入术语 CSV','D:/','CSV (*.csv)',options=QFileDialog.DontUseNativeDialog)[0]
        if not name:return
        field=self.domain.currentText() if self.domain.currentIndex()>0 else self.initial
        try:
            rows=dt.parse(read(name),field)
            if not rows:raise ValueError('没有可用的简体中文词条。')
        except (ValueError,UnicodeError,csv.Error,OSError) as e:return QMessageBox.warning(self,'导入失败',str(e))
        if ask(self,f'导入 {len(rows)} 条词义？\n无领域的词条归入「{field}」。相同词义及语境更新检查策略，其他词义保留。'):
            self.entries=dt.merge(self.entries,rows);self.query.clear();self.poly.setChecked(False);self.update_view('全部领域')
    def export_csv(self):
        out=ROOT/'词库导出';out.mkdir(exist_ok=True)
        dest=out/('领域术语-'+time.strftime('%Y%m%d-%H%M%S')+'-'+str(time.time_ns())[-4:]+'.csv')
        save(dest,dt.csvtext(self.entries));QMessageBox.information(self,'已导出',str(dest))
    def reject(self):
        if not self.dirty or ask(self,'放弃未保存的修改？'):super().reject()
    def commit(self):
        if not self.dirty:return self.accept()
        dest=ROOT/'data/术语库.csv'
        if dest.exists():shutil.copyfile(dest,dest.with_name('术语库备份-'+str(time.time_ns())+'.csv'))
        save(dest,dt.csvtext(self.entries))
        if library()!=self.entries:raise ValueError('保存后校验失败，请检查术语库。')
        self.accept()


class Decide(QDialog):
    def __init__(self,parent,plan,src):
        super().__init__(parent);self.setWindowTitle('按原文选词义');self.resize(920,555)
        v=QVBoxLayout(self);v.setContentsMargins(22,20,22,18);v.setSpacing(12)
        v.addWidget(tag('本篇词义  ·  '+plan['domain'],'heading'))
        v.addWidget(tag('选择的译名仅在本篇对应位置使用，检查时要求该段包含它。保留“按语境判断”将交给模型并提示人工复核。'))
        data=[(k,h) for k,hits in plan['segments'].items() for h in hits if 'choice_id' in h]
        t=QTableWidget(len(data),3);self.table=t;t.setHorizontalHeaderLabels(['段号 / 原词','原文片段','本次译名'])
        t.setEditTriggers(QAbstractItemView.NoEditTriggers);t.setSelectionMode(QAbstractItemView.NoSelection)
        t.verticalHeader().hide();t.verticalHeader().setDefaultSectionSize(84);t.setColumnWidth(0,132);t.setColumnWidth(2,181)
        t.horizontalHeader().setSectionResizeMode(1,QHeaderView.Stretch)
        t.setStyleSheet('QTableWidget{background:white;gridline-color:#deeae3;} QHeaderView::section{background:#e2efe7;border:0;padding:7px;}')
        self.pairs={}
        import unicodedata
        for i,(k,h) in enumerate(data):
            a,b=h['start'],h['end']
            txt=unicodedata.normalize('NFKC',src[int(k)])
            piece=txt[max(0,a-48):a]+'【'+txt[a:b]+'】'+txt[b:b+48]
            t.setItem(i,0,QTableWidgetItem(' S'+k+'   '+h['en']))
            q=QTableWidgetItem(piece);q.setToolTip(txt);t.setItem(i,1,q)
            key=h['choice_id']
            opt=choice(plan.get('choices',{}).get(key,''),['按语境判断']+h['options'])
            opt.setToolTip(h['hint']);self.pairs[key]=opt;t.setCellWidget(i,2,opt)
        v.addWidget(t,1);r=line(v);r.addStretch()
        r.addWidget(btn('取消',self.reject));r.addWidget(btn('应用到本篇',self.accept,'primary'))
    def decisions(self):
        return {k:w.currentText() for k,w in self.pairs.items() if w.currentIndex()>0}
