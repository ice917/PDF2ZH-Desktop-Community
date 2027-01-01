"""Optional UI for reviewing figure text and exporting a translated image."""
import io
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from PIL import Image
import pymupdf as fitz
from PySide6.QtCore import Qt, QProcess, QProcessEnvironment, QRect
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QHBoxLayout, QHeaderView, QInputDialog,
    QLabel, QMessageBox, QPushButton, QRubberBand, QSplitter, QTableWidget,
    QTableWidgetItem, QVBoxLayout,
)

import figure_labels as labels

ROOT = Path(__file__).resolve().parents[1]


def d_path(path):
    path = Path(path).resolve()
    if path.drive.casefold() != 'd:':
        raise ValueError('请将文件保存在 D 盘')
    return path


def ocr_runtime():
    configured = os.getenv('PDF2ZH_FIGURE_MINERU')
    roots = [Path(configured)] if configured else [ROOT/'MinerU', Path('D:/MinerU')]
    for root in roots:
        models = root / 'models/MinerU-4.5_models_onnx/OCR/paddleocr'
        for path in (root/'py/python.exe', root/'env457/Scripts/python.exe'):
            if (path.is_file()
                    and (models/'ch_PP-OCRv6_tiny_det_infer.onnx').is_file()
                    and (models/'ch_PP-OCRv6_small_rec_infer.onnx').is_file()):
                return path, models
    raise ValueError('找不到含 PP-OCRv6 模型的 MinerU 4.5.7，请配置 PDF2ZH_FIGURE_MINERU。')


class FigureView(QLabel):
    def __init__(self):
        super().__init__()
        self.setAlignment(Qt.AlignCenter)
        self.setMinimumSize(360, 360)
        self.setText('打开图片或 PDF，拖框框选图中文字所在区域')
        self.picture = None
        self.selection = None
        self.start = None
        self.band = QRubberBand(QRubberBand.Rectangle, self)

    def show_image(self, image):
        self.clear()
        buf = io.BytesIO()
        image.save(buf, format='PNG')
        self.picture = QPixmap()
        self.picture.loadFromData(buf.getvalue(), 'PNG')
        self.selection = None
        self.band.hide()
        self.fit()

    def fit(self):
        if self.picture is not None:
            self.setPixmap(self.picture.scaled(self.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()
        self.selection = None
        self.band.hide()

    def image_rect(self):
        pix = self.pixmap()
        return QRect((self.width()-pix.width())//2, (self.height()-pix.height())//2, pix.width(), pix.height())

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.picture is not None and self.image_rect().contains(event.pos()):
            self.start = event.pos()
            self.band.setGeometry(QRect(self.start, self.start))
            self.band.show()

    def mouseMoveEvent(self, event):
        if self.start is not None:
            self.band.setGeometry(QRect(self.start, event.pos()).normalized().intersected(self.image_rect()))

    def mouseReleaseEvent(self, event):
        if self.start is None:
            return
        bounds = self.image_rect()
        box = QRect(self.start, event.pos()).normalized().intersected(bounds)
        self.start = None
        if min(box.width(), box.height()) < 5:
            self.selection = None
            self.band.hide()
            return
        sx, sy = self.picture.width()/bounds.width(), self.picture.height()/bounds.height()
        self.selection = (round((box.left()-bounds.left())*sx), round((box.top()-bounds.top())*sy),
                          round((box.right()+1-bounds.left())*sx), round((box.bottom()+1-bounds.top())*sy))


class FigureDialog(QDialog):
    def __init__(self, parent=None, initial=None):
        super().__init__(parent)
        self.setWindowTitle('图中文字翻译 · 实验版')
        self.resize(1120, 730)
        self.view = FigureView()
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(['编号', '识别原文', '中文译文', '状态'])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.setMinimumWidth(475)
        splitter = QSplitter()
        splitter.addWidget(self.view)
        splitter.addWidget(self.table)
        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.controls = []
        for title, handler in (
            ('打开图或 PDF', self.choose), ('识别选区', self.recognize),
            ('复制翻译请求', self.copy_prompt), ('粘贴译文', self.paste),
            ('预览', self.preview), ('导出 PNG', self.export),
        ):
            button = QPushButton(title)
            button.clicked.connect(handler)
            bar.addWidget(button)
            self.controls.append(button)
        layout.addLayout(bar)
        layout.addWidget(splitter, 1)
        self.status = QLabel('PDF 先选页再框选图形。也可直接打开截图。')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.source = self.working = None
        self.source_path = None
        self.rows = []
        self.temporary = None
        self.worker = QProcess(self)
        self.worker.setProcessChannelMode(QProcess.MergedChannels)
        self.worker.finished.connect(self.ocr_finished)
        self.worker.errorOccurred.connect(self.process_error)
        if initial:
            self.load(Path(initial))

    def choose(self):
        name, _ = QFileDialog.getOpenFileName(self, '打开图或 PDF', str(self.source_path.parent) if self.source_path else 'D:/',
                                             '图或 PDF (*.png *.jpg *.jpeg *.bmp *.tif *.pdf)')
        if name:
            self.load(Path(name))

    def load(self, path):
        try:
            if path.suffix.casefold() == '.pdf':
                with fitz.open(path) as doc:
                    page, ok = QInputDialog.getInt(self, '选择 PDF 页', '第几页', 1, 1, len(doc))
                    if not ok:
                        return
                    p = doc[page-1].get_pixmap(matrix=fitz.Matrix(3, 3), alpha=False)
                    image = Image.frombytes('RGB', (p.width, p.height), p.samples)
            else:
                with Image.open(path) as original:
                    image = original.convert('RGB')
            self.source_path, self.source = path.resolve(), image
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, '打开失败', str(exc))
            return
        self.rows.clear()
        self.table.setRowCount(0)
        self.working = None
        self.view.show_image(image)
        self.status.setText('可以拖框选图，也可以直接识别整张图。PDF 页建议先框选。')

    def recognize(self):
        if self.source is None:
            return
        try:
            python, models = ocr_runtime()
            directory = ROOT/'data/figure-labels'
            directory.mkdir(parents=True, exist_ok=True)
            self.temporary = TemporaryDirectory(dir=d_path(directory))
            temp = Path(self.temporary.name)
            base_image = self.working if self.working is not None else self.source
            selected = self.view.selection
            self.input_image = base_image.crop(selected) if selected else base_image.copy()
            self.input_image.save(temp/'input.png')
            environment = QProcessEnvironment.systemEnvironment()
            for key in ('TEMP', 'TMP', 'APPDATA', 'LOCALAPPDATA', 'MINERU_HOME'):
                environment.insert(key, str(temp))
            environment.insert('HF_HUB_OFFLINE', '1')
            environment.insert('PYTHONUTF8', '1')
            self.worker.setProcessEnvironment(environment)
            self.worker.setWorkingDirectory(str(temp))
            for control in self.controls:
                control.setEnabled(False)
            self.status.setText('正在本机识别标签…')
            self.worker.start(str(python), ['-B', str(ROOT/'app/figure_ocr.py'), str(temp/'input.png'),
                                            str(temp/'labels.json'), str(models)])
        except (ValueError, OSError) as exc:
            if self.temporary is not None:
                self.temporary.cleanup()
                self.temporary = None
            self.status.setText(str(exc))

    def process_error(self, error):
        if error == QProcess.FailedToStart:
            self.ocr_finished(1, QProcess.NormalExit)

    def ocr_finished(self, code, _status):
        try:
            if code:
                logs = bytes(self.worker.readAll()).decode('utf8', 'replace').splitlines()
                raise ValueError('识别失败。' + (logs[-1] if logs else self.worker.errorString()))
            result = Path(self.temporary.name)/'labels.json'
            self.rows = labels.load_labels(result, *self.input_image.size)
            self.working = self.input_image
            self.view.show_image(self.working)
            self.table.setRowCount(len(self.rows))
            for index, label in enumerate(self.rows):
                for column, value in enumerate((str(label.key), label.source, '', label.status)):
                    item = QTableWidgetItem(value)
                    if column != 2 or label.status:
                        item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                    self.table.setItem(index, column, item)
            eligible = sum(not label.status for label in self.rows)
            self.status.setText(f'识别到 {len(self.rows)} 条，可翻译 {eligible} 条。可直接填译文，或复制请求后粘贴 JSON。')
        except (OSError, ValueError) as exc:
            self.status.setText(str(exc))
        finally:
            if self.temporary is not None:
                self.temporary.cleanup()
                self.temporary = None
            for control in self.controls:
                control.setEnabled(True)

    def copy_prompt(self):
        if self.rows:
            QApplication.clipboard().setText(labels.prompt(self.rows))
            self.status.setText('已复制识别到的可译标签和翻译要求。')

    def paste(self):
        if not self.rows:
            return
        try:
            accepted = labels.read_translations(QApplication.clipboard().text(), self.rows)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        for index, label in enumerate(self.rows):
            if label.key in accepted:
                self.table.item(index, 2).setText(accepted[label.key])
        self.preview()

    def preview(self):
        if self.working is None:
            return None
        font = Path(os.getenv('PDF2ZH_FIGURE_FONT', str(ROOT/'assets/LXGWNeoZhiSong.ttf')))
        if not font.is_file():
            self.status.setText('缺少中文字体，请配置 PDF2ZH_FIGURE_FONT。')
            return None
        for index, label in enumerate(self.rows):
            label.target = self.table.item(index, 2).text().strip()
        try:
            output, applied, skipped = labels.render_labels(self.working, self.rows, font)
        except OSError as exc:
            self.status.setText(str(exc))
            return None
        for index, label in enumerate(self.rows):
            self.table.item(index, 3).setText(label.status or skipped.get(label.key, '已替换' if label.key in applied else ''))
        self.view.show_image(output)
        self.status.setText(f'已替换 {len(applied)} 条，{len(skipped)} 条译文未应用。请检查预览。')
        return output if applied else None

    def export(self):
        output = self.preview()
        if output is None:
            return
        name, _ = QFileDialog.getSaveFileName(self, '导出译图', str(self.source_path.with_name(self.source_path.stem+'-图译.png')),
                                             'PNG (*.png)')
        if name:
            try:
                path = d_path(name)
                if path == self.source_path:
                    raise ValueError('请选择新文件，避免覆盖原图')
                output.save(path, format='PNG')
                self.status.setText('已导出 '+str(path))
            except (OSError, ValueError) as exc:
                self.status.setText(str(exc))

    def reject(self):
        if self.worker.state() == QProcess.NotRunning:
            super().reject()


if __name__ == '__main__':
    app = QApplication(sys.argv[:1])
    window = FigureDialog(initial=sys.argv[1] if len(sys.argv)>1 else None)
    sys.exit(window.exec())
