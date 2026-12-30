import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'app'),str(ROOT/'core/tools')]
os.environ.update(P2Z_PROJ=str(ROOT),P2Z_ENGINE='pdf2zh')
import mineru_local as M
import desktop_routes as routes


class MinerUTest(unittest.TestCase):
    def test_cid_without_embedded_font(self):
        from unittest.mock import Mock
        page = Mock()
        page.get_fonts.return_value = [(4,'n/a','Type0','STSong-Light','F3','UniGB-UCS2-H')]
        self.assertFalse(M.han_embedded(page))
        page.get_fonts.return_value = [(15,'ttf','TrueType','AAAAAA+LXGWNeoZhiSong','F3+0','')]
        self.assertTrue(M.han_embedded(page))

    def test_rotated_aside(self):
        import geom_check
        with M.fitz.open() as src, M.fitz.open() as dst:
            p = src.new_page(width=300,height=400)
            p.insert_text((24,350),'Margin  note',fontsize=18,rotate=90)
            p.insert_text((80,120),'Do not copy the body')
            blocks = [dict(type='aside_text',bbox=[.01,.3,.13,.94],
                           content=[dict(type='text',content='Margin note')])]
            notes = M.reserve_asides(p,blocks)
            self.assertEqual(blocks,[])
            q = dst.new_page(width=300,height=400)
            M.restore_aside(src,0,q,notes[0])
            self.assertNotIn('body',q.get_text())
            self.assertTrue(geom_check._span_match(notes[0],geom_check._rotated_spans(q)[0]))

    def test_mixed(self):
        with M.fitz.open() as doc:
            page = doc.new_page()
            page.insert_text((40,50),'Ordinary text page with many English letters.')
            self.assertFalse(M.has_scan(doc))
            image = page.get_pixmap().tobytes()
            page = doc.new_page()
            page.insert_image(page.rect,stream=image)
            self.assertTrue(M.has_scan(doc))

    def test_formula(self):
        formula = dict(type='equation_inline',content=r'\rho \in [')
        b = dict(type='text',content=[dict(type='text',content='Density '),formula])
        raw,keep = M.segment(b)
        self.assertEqual(raw,'Density [[M1]]')
        with self.assertRaises(ValueError):
            M.replace(b,raw,keep,'密度')
        M.replace(b,raw,keep,'密度 [[M1]] [0, 1]，𝜌')
        M.prepare_page({'blocks':[b]})
        self.assertEqual(b['content'][1],formula)
        self.assertEqual(b['content'][2]['content'],'0, 1]，ρ')

    def test_markers(self):
        text = 'The speed [[M1]] is constant. ⋮ See [[M2]].'
        masked,table = routes.T.protect(text)
        self.assertNotIn('M1',masked)
        self.assertEqual(routes.T.restore(masked,table),(text,[]))
        self.assertTrue(routes.V.v1_structure({1:text},{1:'速度 [[M2]] 恒定。⋮ 见 [[M1]]。'}))
        self.assertFalse(routes.V.v1_structure({1:text},{1:'速度 [[M1]] 恒定。⋮ 见 [[M2]]。'}))

    def test_blocks(self):
        cap = dict(type='image_caption',content=[dict(type='text',content='Tail')])
        image = dict(type='image',content=[dict(type='image_body',content=''),cap])
        refs = dict(type='ref_text',content=[dict(type='text',content='Cite')])
        self.assertEqual(list(M.candidates([image,refs])),[cap])
        with self.assertRaises(ValueError):
            list(M.rows({'pages':[dict(page_idx=2,blocks=[])]}))
