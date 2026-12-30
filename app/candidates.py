"""Evidence from the current bilingual draft. Candidates never become rules implicitly."""
import re,time,shutil
from collections import defaultdict
from engine import dt,ROOT,library,tm,save

SEEDS={
    'topology optimization':'拓扑优化','bistable tail':'双稳态鱼尾','potential well':'势阱',
    'cantilever beam':'悬臂梁','strain energy':'应变能','Young’s modulus':'杨氏模量',
    'angular velocity':'角速度','finite element analysis':'有限元分析','soft robot':'软体机器人',
    'hydraulic pressure':'液压','design variable':'设计变量','objective function':'目标函数',
    'flapping foil':'拍动翼板','bluefin tuna':'蓝鳍金枪鱼','vorticity':'涡量','kinetic energy':'动能',
    'damping coefficient':'阻尼系数','gear pump':'齿轮泵','boundary condition':'边界条件',
    'phase portrait':'相图','lateral line':'侧线','hydrodynamic damping':'水动力阻尼',
}
def discover(src,dst,locked,domain,rows,ignored):
    known={dt.norm(r['source']) for r in rows if r['domain'] in (domain,dt.ALL)}
    evidence=defaultdict(set)
    def record(en,zh,k):
        key=dt.norm(en)
        if key not in known and key not in ignored:evidence[key,zh].add(k)
    for k,v in dst.items():
        if k not in src or k in locked or not v:continue
        for a,b in zip(src[k].split('⋮'),v.split('⋮')):
            if not re.search('[一-鿿]',b):continue
            for en,zh in SEEDS.items():
                if zh in b and dt.pattern(en).search(a):record(en,zh,k)
            # Explicit bilingual gloss, e.g. 逆向设计（inverse design）.
            for zh,en in re.findall(r'(?<![一-鿿])([一-鿿]{2,10})[（(]([A-Za-z][A-Za-z -]{2,60})[)）]',b):
                if dt.pattern(en).search(a):record(en,zh,k)
    return sorted([(en,zh,sorted(ids)) for (en,zh),ids in evidence.items() if len(ids)>=2],
                  key=lambda t:(-len(t[2]),t[0]))
def suggest(w):
    domain=w.terms['domain']
    ignore=tm.read(w.job/'ignored.json',{}).get(domain,[])
    return discover(w.source,w.draft,w.locked,domain,library(),ignore)
def review(w):
    from PySide6.QtWidgets import (QDialog,QVBoxLayout,QListWidget,QPlainTextEdit,
                                   QLineEdit,QMessageBox,QLabel)
    from terms_ui import btn,line,tag
    if not w.suggestions:
        QMessageBox.information(w,'候选术语','暂未发现新词。同一英中词对至少在两段中出现才列为候选。')
        return False
    domain=w.terms['domain']
    d=QDialog(w);d.setWindowTitle('候选术语  ·  '+domain);d.resize(710,510)
    v=QVBoxLayout(d);v.setContentsMargins(20,20,20,20);v.setSpacing(10)
    v.addWidget(tag('从本篇译文中发现的词对，请根据原句确认。已收录的词不会被覆盖。'))
    table=QListWidget();table.setObjectName('choices');v.addWidget(table,1)
    for en,zh,ids in w.suggestions:table.addItem(f'{en}     →     {zh}     ·     {len(ids)} 段')
    field=QLineEdit();r=line(v);r.addWidget(QLabel('译名'));r.addWidget(field)
    sample=QPlainTextEdit();sample.setReadOnly(True);v.addWidget(sample,1)
    def select(i):
        en,zh,ids=w.suggestions[i];field.setText(zh)
        sample.setPlainText('\n\n'.join(f'S{k}    {w.source[k]}\n{w.draft[k]}' for k in ids))
    def ignore():
        p=w.job/'ignored.json';ignored=tm.read(p,{})
        ignored.setdefault(domain,[]).append(w.suggestions[table.currentRow()][0]);save(p,ignored);d.reject()
    def add():
        en,zh,ids=w.suggestions[table.currentRow()]
        try:
            rows=library()
            if any(dt.norm(r['source'])==en and r['domain'] in [dt.ALL,domain] for r in rows):
                raise ValueError('词库已有同名词，请在领域术语表中编辑。')
            word=dt.make(en,field.text(),domain,origin='确认自 '+w.title.toolTip()[:88]+' S'+str(ids[0]))
            p=ROOT/'data/术语库.csv'
            if p.exists():shutil.copyfile(p,p.with_name('术语库备份-'+str(time.time_ns())+'.csv'))
            new=dt.csvtext(rows+[word])
            if dt.parse(new)!=rows+[word]:raise ValueError('词库校验失败')
            save(p,new);d.accept()
        except (ValueError,OSError) as e:QMessageBox.warning(d,'无法保存',str(e))
    table.currentRowChanged.connect(select);table.setCurrentRow(0)
    r=line(v);r.addWidget(btn('本篇忽略',ignore,'link'));r.addStretch()
    r.addWidget(btn('取消',d.reject));r.addWidget(btn('加入词库并同步本篇',add,'primary'))
    return d.exec()
