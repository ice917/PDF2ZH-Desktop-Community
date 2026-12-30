"""Offline regressions for 0.5. Keep the desktop and CLI 'engine' modules separate."""
from pathlib import Path
import importlib.util,sys,unittest
from unittest.mock import patch
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'core/tools'))
import domain_terms as dt,translation_memory as tm,geom_check as geo

def module(name):
    spec=importlib.util.spec_from_file_location(name,root/'app'/(name+'.py'))
    m=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m

class Regression(unittest.TestCase):
    def test_oversized_seam(self):
        src={1:'These findings along with those con-⋮cerning potential wells ' + 'and motion '*50}
        self.assertTrue(tm.seam_checks(src,{1:'扩写'*40+'⋮关于势阱的研究'})[0])
        self.assertFalse(tm.seam_checks(src,{1:'上述发现结合⋮关于势阱的研究'})[0])
    def test_glossary_leak(self):
        errors,_=tm.seam_checks({1:'Swimming.'},{1:'鱼游泳。foil 翼板，tuna 金枪鱼，thrust 推力，vortex 涡。'})
        self.assertTrue(errors)
    def test_candidates(self):
        with patch.dict(sys.modules,{'engine':module('engine')}):
            discover=module('candidates').discover
        src={1:'potential well',2:'potential wells',3:'potential well'}
        dst={1:'势阱',2:'势阱',3:'势阱'}
        self.assertEqual(discover(src,dst,{3},dt.WATER,[],[]),[('potential well','势阱',[1,2])])
        self.assertFalse(discover(src,dst,{2,3},dt.WATER,[],[]))
        self.assertFalse(discover(src,dst,set(),dt.WATER,[dt.make('potential well','原译')],[]))
        self.assertFalse(discover(src,dst,set(),dt.WATER,[],['potential well']))
        self.assertFalse(discover({1:'potential well⋮abc',2:src[2]},{1:'甲⋮势阱',2:'势阱'},set(),dt.WATER,[],[]))
    def test_caption_does_not_hide_missing_subscript(self):
        def char(c,font='Body',size=6.4):
            return {'font':font,'size':size,'origin':(1,3),'c':c}
        small=char('x','STIXMath',5)
        a=[char('a')]*60+[small]
        b=[char('中')]*22
        self.assertTrue(geo.small_prose_change(a,b+[small],8))
        self.assertFalse(geo.small_prose_change(a,b,8))
if __name__=='__main__':unittest.main()
