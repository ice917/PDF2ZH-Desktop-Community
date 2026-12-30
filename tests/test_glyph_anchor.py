"""Regression tests for PDF glyph placement, independent of any private paper."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'core/tools'))
import seg_import as glyph
import geom_check


class GlyphMatching(unittest.TestCase):
    def test_numeric_boundaries(self):
        self.assertEqual(glyph._candidates('16','160 16 161 216',[]),[(4,6)])
        self.assertEqual(glyph._candidates('2','2010 2D',[]),[(5,6)])
        self.assertTrue(glyph.reanchor('160','line {v1}',{'1':'16'})[1])

    def test_repeated_year(self):
        text='2010 2D 2010'
        out=glyph.reanchor(text,'{v1} {v2}D {v3}',{'1':'2010','2':'2','3':'2010'})
        self.assertEqual(out[0],'{v1} {v2}D {v3}')

    def test_inline_letters(self):
        self.assertFalse(glyph._candidates('e','epsf',[]))
        self.assertEqual(glyph._candidates('s','epsf Ks',[],'K'),[(6,7)])
        self.assertEqual(glyph._candidates('e','Keue',[],'K','u'),[(1,2)])

    def test_missing_formula_still_blocks(self):
        self.assertTrue(glyph.anchor_for_pdf('正文','{v1}',{'1':'x=5'})[1])
        self.assertTrue(glyph.anchor_for_pdf('正文','{v1} {v2}',{'1':'(a)'})[1])
        self.assertTrue(glyph.anchor_for_pdf('第160行','line {v1}',{'1':'16),'})[1])

    def test_counter_and_punctuation(self):
        out=glyph.anchor_for_pdf('（第16行）','(line {v1}',{'1':'16)'})
        self.assertEqual(out[:2],('（第16行）',[]))

    def test_fraction_must_have_denominator(self):
        raw='volume fraction{v1} represents'
        self.assertTrue(glyph.anchor_for_pdf('V∗，其中V∗表示',raw,{'1':',V∗nel.V∗'})[1])
        self.assertFalse(glyph.anchor_for_pdf('V∗/nel，其中V∗表示',raw,{'1':',V∗nel.V∗'})[1])

    def test_ordinal_requires_corresponding_translation(self):
        def chars(s):
            return [dict(font='Times',c=c,size=7 if c in 'th' else 10,
                         origin=(i,5 if c in 'th' else 8)) for i,c in enumerate(s)]
        check=geom_check.translated_ordinals
        self.assertTrue(check(chars('ithrow'),chars('第i行'),10))
        self.assertFalse(check(chars('ithrow'),chars('第j行'),10))
        self.assertFalse(check(chars('ithrowh'),chars('第i行'),10))
