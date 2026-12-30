"""On-demand task previews and an isolated, local phone export."""
from pathlib import Path
import sys
import pymupdf as fitz
from PySide6.QtCore import Qt,QTimer,QUrl,QProcess,QPoint,QEvent
from PySide6.QtGui import QPixmap,QImage,QDesktopServices,QCursor
from PySide6.QtWidgets import (QFrame,QVBoxLayout,QLabel,QScrollArea,QMessageBox,
                               QApplication,QSizePolicy)
from terms_ui import btn,tag,line
from engine import data


def readable(job):
    try:
        record=data(job/'final.json')
        version=int(record['version'])
        folder=job/'成品'/f'第{version}版'
        pdf=next(folder.glob(f'*-中文{version}.pdf'))
        if pdf.resolve().is_relative_to(job.resolve()):
            return pdf,f'中文 · 第 {version} 版'
    except (OSError,KeyError,TypeError,ValueError,StopIteration):
        pass
    return job/'source.pdf','原文'


def open_pdf(path):
    if not path.is_file() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
        QMessageBox.information(None,'PDF2ZH','无法打开 PDF，请检查文件或默认阅读器。')


class Preview(QFrame):
    def __init__(self,tree):
        super().__init__(tree.window())
        self.tree=tree
        self.setObjectName('card')
        self.hide()
        self.jobs=[]
        self.key=None
        self.view=tree.viewport()
        self.process=None
        self.delay=QTimer(self)
        self.delay.setSingleShot(True)
        self.delay.timeout.connect(self.reveal)
        self.dismiss=QTimer(self)
        self.dismiss.setSingleShot(True)
        self.dismiss.timeout.connect(self.check_leave)
        layout=QVBoxLayout(self)
        layout.setContentsMargins(14,12,14,12)
        layout.setSpacing(6)
        row=line(layout)
        self.title=tag('','sub')
        self.title.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        row.addWidget(self.title,1)
        row.addWidget(btn('关闭',self.reset,'quiet'))
        nav=line(layout)
        self.prev=btn('上篇',lambda:self.select(self.index-1),'link')
        self.next=btn('下篇',lambda:self.select(self.index+1),'link')
        self.info=tag('','small')
        nav.addWidget(self.prev)
        nav.addWidget(self.info,1)
        nav.addWidget(self.next)
        self.scroll=QScrollArea()
        self.scroll.setAlignment(Qt.AlignCenter)
        self.image=QLabel()
        self.image.setTextFormat(Qt.PlainText)
        self.scroll.setWidget(self.image)
        layout.addWidget(self.scroll,1)
        bar=line(layout)
        self.back=btn('‹',lambda:self.turn(-1),'quiet')
        self.forward=btn('›',lambda:self.turn(1),'quiet')
        self.counter=tag('','small')
        self.zoom=btn('放大',self.magnify,'link')
        for widget in (self.back,self.counter,self.forward,self.zoom):
            bar.addWidget(widget)
        bar.addStretch()
        bar.addWidget(btn('打开 PDF',lambda:open_pdf(self.path),'link'))
        self.phone=btn('手机版',lambda:self.export(self.job,self.path),'primary')
        self.phone.setToolTip('将当前 PDF 导出到任务的“手机阅读”目录')
        bar.addWidget(self.phone)
        tree.viewport().installEventFilter(self)
        tree.verticalScrollBar().valueChanged.connect(self.reset)
        tree.window().installEventFilter(self)
        tree.itemPressed.connect(self.reset)
        tree.itemExpanded.connect(self.reset)
        tree.itemCollapsed.connect(self.reset)

    def eventFilter(self,obj,event):
        kind=event.type()
        if obj is self.view:
            if kind==QEvent.MouseMove:
                if self.isVisible() and event.pos().x()>=self.view.width()-6:
                    return False
                self.hover(self.tree.itemAt(event.pos()))
            elif kind==QEvent.Leave:
                self.delay.stop()
                self.dismiss.start(320)
        elif kind in (QEvent.WindowDeactivate,QEvent.Resize,QEvent.Hide):
            self.reset()
        return False

    def reset(self,*args):
        self.delay.stop()
        self.dismiss.stop()
        self.hide()
        self.key=None
        self.jobs=[]
        self.image.clear()

    def enterEvent(self,event):
        self.dismiss.stop()
        super().enterEvent(event)

    def leaveEvent(self,event):
        self.dismiss.start(250)
        super().leaveEvent(event)

    def check_leave(self):
        if not self.rect().contains(self.mapFromGlobal(QCursor.pos())):
            self.reset()

    def hover(self,item):
        key=tuple(item.data(0,Qt.UserRole)) if item else ()
        if not key or key[0] not in ('doc','state') or (key[0]=='state' and not item.childCount()):
            self.reset()
            return
        self.dismiss.stop()
        if self.key==key and (self.isVisible() or self.delay.isActive()):
            return
        self.reset()
        self.key=key
        nodes=[item] if key[0]=='doc' else [item.child(i) for i in range(item.childCount())]
        self.jobs=[self.tree.jobs/n.data(0,Qt.UserRole)[1] for n in nodes]
        self.delay.start(420)

    def reveal(self):
        if not self.jobs or not self.tree.isVisible() or not self.tree.isEnabled():
            return
        host=self.parentWidget()
        x=self.tree.mapTo(host,QPoint(self.tree.width(),0)).x()-2
        self.setGeometry(x,16,min(610,host.width()-x-14),host.height()-32)
        self.show()
        self.raise_()
        self.layout().activate()
        self.select(0)

    def select(self,index):
        self.index=index
        self.job=self.jobs[index]
        self.path,label=readable(self.job)
        if self.key[0]=='state' and self.key[2]=='未译':
            self.path,label=self.job/'source.pdf','原文'
        try:
            meta=data(self.job/'meta.json')
        except (OSError,ValueError):
            meta={}
        title=meta.get('title') or self.job.name
        self.title.setText(self.title.fontMetrics().elidedText(title,Qt.ElideMiddle,self.width()-128))
        self.title.setToolTip(title)
        self.prev.setVisible(len(self.jobs)>1)
        self.next.setVisible(len(self.jobs)>1)
        self.prev.setEnabled(index>0)
        self.next.setEnabled(index+1<len(self.jobs))
        if label=='原文' and (self.job/'draft.txt').exists():
            label+=' · 有草稿'
        if label.startswith('中文') and meta.get('state')!='已出稿':
            label+=' · 历史成品'
        self.info.setText(f'{index+1}/{len(self.jobs)} 篇    {label}')
        self.large=False
        self.number=0
        self.draw()

    def magnify(self):
        self.large=not self.large
        self.draw()

    def turn(self,delta):
        self.number+=delta
        self.draw()

    def draw(self):
        self.zoom.setText('适宽' if self.large else '放大')
        try:
            with fitz.open(self.path) as doc:
                page=doc[self.number]
                self.counter.setText(f'{self.number+1} / {len(doc)}')
                self.back.setEnabled(self.number>0)
                self.forward.setEnabled(self.number+1<len(doc))
                ratio=self.devicePixelRatioF()
                width=(self.scroll.width()-22)*(2 if self.large else 1)
                scale=min(width*ratio/page.rect.width, (12000000/page.rect.get_area())**.5)
                pixels=page.get_pixmap(matrix=fitz.Matrix(scale,scale),alpha=False,colorspace=fitz.csRGB)
                raw=QImage(pixels.samples,pixels.width,pixels.height,pixels.stride,QImage.Format_RGB888).copy()
                pix=QPixmap.fromImage(raw)
                pix.setDevicePixelRatio(ratio)
                self.image.setPixmap(pix)
                self.image.resize(pix.deviceIndependentSize().toSize())
                self.zoom.setEnabled(True)
        except (RuntimeError,ValueError,IndexError,OSError,ZeroDivisionError):
            self.counter.clear()
            self.image.setText('无法预览，请检查原文件或加密状态。')
            self.image.adjustSize()
            for button in (self.zoom,self.back,self.forward):
                button.setEnabled(False)
        self.scroll.verticalScrollBar().setValue(0)
        self.scroll.horizontalScrollBar().setValue(0)

    def export(self,job,path=None):
        if self.process:
            QMessageBox.information(self.window(),'手机阅读','正在生成上一份手机版。')
            return
        path=path or readable(job)[0]
        proc=QProcess(self)
        self.process=proc
        proc.setWorkingDirectory(str(job))
        self.phone.setEnabled(False)
        self.phone.setText('生成中')
        def complete(ok):
            if self.process is not proc:
                return
            self.process=None
            self.phone.setEnabled(True)
            self.phone.setText('手机版')
            output=bytes(proc.readAllStandardOutput()).decode('utf8','replace').strip()
            error=bytes(proc.readAllStandardError()).decode('utf8','replace').strip()
            proc.deleteLater()
            if ok and output and Path(output).is_file():
                open_pdf(Path(output))
            else:
                QMessageBox.warning(self.window(),'手机阅读','生成失败，请检查 PDF 和剩余空间。\n'+error[-240:])
        proc.finished.connect(lambda code,status:complete(code==0 and status==QProcess.NormalExit))
        proc.errorOccurred.connect(lambda error:complete(False) if error==QProcess.FailedToStart else None)
        proc.start(str(Path(sys.executable).with_name("python.exe")),[ '-B','-X','utf8',str(Path(__file__).with_name('mobile_pdf.py')),
                                   str(path),str(job/'手机阅读')])
