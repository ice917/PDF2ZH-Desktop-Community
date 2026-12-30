import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'core/tools'))
import geom_check


class InlineGeometry(unittest.TestCase):
    def test_rule_hits_han_only_in_old_position(self):
        chars = [dict(c='似',font='LXGW Neo ZhiSong',size=8,bbox=(45.6,453,53.6,462))]
        self.assertTrue(geom_check.inline_conflicts(chars,[dict(x0=46,x1=64,y=458.7)]))
        self.assertFalse(geom_check.inline_conflicts(chars,[dict(x0=55,x1=73,y=458.7)]))
        self.assertFalse(geom_check.inline_conflicts(chars,[dict(x0=46,x1=64,y=466)]))
