"""Run only in the isolated local MinerU interpreter."""
from pathlib import Path
import sys

BASE = Path('mineru').resolve()


def asset(name):
    path = (BASE / name).resolve()
    if not path.is_relative_to(BASE):
        raise ValueError('MinerU 素材路径越界')
    return path


class Writer:
    def write(self, name, content):
        path = asset(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def write_string(self, name, content):
        self.write(name, content.encode('utf8'))


if __name__ == '__main__':
    if sys.argv[1] == 'extract':
        from mineru.parser import parse
        result = parse('source.pdf', tier='basic', ocr_mode='auto', image_analysis=False)
        result.save(Writer())
    elif sys.argv[1] == 'render':
        from mineru.parser.base import ParseResult
        from mineru.render import render_pdf, PdfLayout
        # Register the renderer's Han font alias before DocVortex selects its
        # non-embedded CID default. ReportLab subsets the actual TTF per PDF.
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        font = Path(__file__).resolve().parents[1] / 'assets/LXGWNeoZhiSong.ttf'
        alias = 'STSong-Light'
        pdfmetrics.registerFont(TTFont(alias, str(font)))
        pdfmetrics.registerFontFamily(alias, normal=alias, bold=alias, italic=alias, boldItalic=alias)
        result = ParseResult.from_json(asset('translated.json').read_text('utf8'))
        pdf = render_pdf(result.middle_json, layout=PdfLayout.ORIGINAL,
                         asset_resolver=lambda name: asset(name).read_bytes())
        Path('out/paper-mono.pdf').write_bytes(pdf)
    else:
        raise ValueError('未知的解析操作')
