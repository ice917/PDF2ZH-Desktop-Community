"""One-time build step, applied only to a copied runtime."""
from pathlib import Path
import sys
root=Path(__file__).resolve().parents[1]
site=root/'runtime/Lib/site-packages/pdf2zh'
def edit(name, start, end, code):
    f=site/(name+'.py')
    s=f.read_text('utf8')
    a=s.index(start)
    b=s.index(end,a) if end else len(s)
    f.write_text(s[:a]+code+'\n'+s[b:],encoding='utf8')
if __name__=='__main__':
    edit('converter','from pdf2zh.translator import (','log = logging',"""# Desktop: local, document-bound translation provider.
from types import SimpleNamespace
desktop_replay = None
""")
    edit('converter','        self.translator: BaseTranslator','    def _maybe_summarize_document',"""        self.translator = SimpleNamespace(lang_out=lang_out)
""")
    edit('converter','        self._maybe_summarize_document(ltpage, sstk, var)','        # [自研补丁 2026-09-12 v24b 军师层·段序导出]',"""        # No network or shared translation cache in either layout pass.
        news = desktop_replay(ltpage.pageid, list(sstk)) if sstk else []
""")
    edit('high_level','from pdf2zh.config import','NOTO_NAME =','')
    edit('high_level','def download_remote_fonts(',None,"""def download_remote_fonts(lang):
    return os.environ['P2Z_FONT']
""")
    edit('doclayout','from babeldoc.assets.assets import','try:',"")
    edit('doclayout','from huggingface_hub import','class DocLayoutModel','')
    edit('doclayout','        pth = get_doclayout_onnx_model_path()', '        return OnnxModel(pth)',"        pth = os.environ['P2Z_LAYOUT']")
    sys.path.insert(0,str(root/'ui'))
    from PySide6.QtSvg import QSvgRenderer
    from PySide6.QtGui import QImage,QPainter,QGuiApplication
    from PIL import Image
    app=QGuiApplication([])
    svg=QSvgRenderer(str(root/'assets/official.svg'))
    assert svg.isValid()
    im=QImage(512,512,QImage.Format_ARGB32_Premultiplied)
    im.fill(0)
    painter=QPainter(im)
    svg.render(painter)
    painter.end()
    im.save(str(root/'assets/icon.png'))
    Image.open(root/'assets/icon.png').save(root/'assets/icon.ico',sizes=[(x,x) for x in (16,24,32,48,64,128,256)])