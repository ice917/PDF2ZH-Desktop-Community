import sys
import unittest
import tempfile
from pathlib import Path
from collections import Counter
import pymupdf as fitz

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
from mobile_pdf import regions,export


class PhoneReading(unittest.TestCase):
    def test_columns_and_centered_footer(self):
        with tempfile.TemporaryDirectory() as folder, fitz.open() as src:
            p=src.new_page(width=600,height=800)
            p.insert_text((130,40),'A heading across both columns on this page',fontsize=17)
            for y in range(100,680,24):
                for x in (35,330):
                    p.insert_text((x,y),f'Column at {x}, line {y}, some text.')
            p.insert_text((298,780),'5')
            f=Path(folder)/'test.pdf'
            src.save(f)
            first=export(f,Path(folder))
            second=export(f,Path(folder))
            self.assertNotEqual(first,second)
            with fitz.open(first) as dst:
                self.assertEqual(len(dst),3)
                self.assertIn('heading',dst[0].get_text())
                self.assertIn('Column at 35,',dst[1].get_text())
                self.assertIn('Column at 330,',dst[2].get_text())
                self.assertEqual(Counter(''.join(x.get_text() for x in dst).split()),
                                 Counter(p.get_text().split()))

    def test_no_gutter(self):
        with fitz.open() as src:
            p=src.new_page()
            p.insert_text((30,70),'A single column')
            self.assertEqual(regions(p),[p.rect])
            p.set_rotation(90)
            self.assertEqual(regions(p),[p.rect])
