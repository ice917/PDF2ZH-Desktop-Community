"""Offline regressions for structural protection, ordered merge and rollbacks."""
import contextlib
import io
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'core/tools'))
import desktop_routes as R
import paper_rules as PR
import translate_batch as T
import translation_memory as TM
import verify as V


class Rules(unittest.TestCase):
    def test_titles(self):
        s={1:'PART 1: Initialization (lines 2–7)'}
        self.assertFalse(V.v3_numbers(s,{1:'第一部分：初始化（第2–7行）'})[0])
        self.assertTrue(V.v3_numbers(s,{1:'第二部分：初始化（第2–7行）'})[0])
        self.assertTrue(V.v3_numbers(s,{1:'第一部分：初始化（第2–8行）'})[0])
        self.assertEqual(PR.ordinal('PART 1.2: Title','第一部分'),'第一部分')

    def test_dates(self):
        src='Received: 14 June 2023/ Revised: 15 July 2023'
        dst='收稿日期：2023年6月14日，修改日期：2023年7月15日'
        self.assertFalse(V.v3_numbers({1:src},{1:dst})[0])
        self.assertTrue(V.v3_numbers({1:src},{1:dst.replace('7月','8月')})[0])

    def test_parameters(self):
        s='with nelx =200, nely =100, penal =3, betamax =128.'
        d='参数为nelx为=200，nely=100，penal = = 3、betamax= 为128。'
        fixed=PR.format_local(s,d)
        self.assertEqual(PR.parameters(s),PR.parameters(fixed))
        self.assertEqual(fixed,PR.format_local(s,fixed))
        self.assertTrue(V.v3_numbers({1:s},{1:fixed.replace('penal','speed')})[0])
        self.assertEqual(PR.format_local('if x == 1','if x == 1'),'if x == 1')
        m,t=T.protect(s)
        self.assertNotIn('nelx',m)
        self.assertEqual(T.restore(m,t),(s,[]))

    def test_annotations(self):
        s='We optimized the system using the method of moving asymptotes for the final solution under several different loading conditions.'
        d='本研究采用移动渐近线法（method of moving asymptotes, MMA）完成系统优化。'
        self.assertFalse(V.v6_untranslated({1:s},{1:d}))
        self.assertTrue(V.v6_untranslated({1:s},{1:s}))

    def test_gap_geometry(self):
        raw='[123-6-3]'
        stream=raw,{3:' ',4:' ',6:' '},set(range(len(raw)))
        self.assertEqual(PR.align(raw,stream),'[12 3 -6 -3]')
        self.assertIsNone(PR.align('[124-6-3]',stream))
        self.assertIsNone(PR.align(raw,(raw,{},set())))

    def test_group_boundary(self):
        src=[(1,'Heading'),(2,'A long statement that is interrupted at the end of a page and'),(3,'continues on the next page.')]
        self.assertEqual(list(PR.groups(src,2,400)),[src[:1],src[1:]])
        self.assertEqual(list(PR.groups([(1,'a'),(4,'b')],8,400)),[[(1,'a')],[(4,'b')]])
        self.assertEqual(PR.markers('［［ f ＿ 001 ］］ [[ pg ]]'),'[[F_001]] [[PG]]')

    def test_alias_context(self):
        src={k:'Same' for k in range(1,8)}
        plan={'segments':{}}
        aliases=PR.aliases(list(src.items()),src,plan,set())
        self.assertEqual(aliases[4],3)
        self.assertNotIn(1,aliases)
        self.assertNotIn(7,aliases)
        plan['segments']['4']=[{'sense':'other'}]
        self.assertNotIn(4,PR.aliases(list(src.items()),src,plan,set()))

    def test_concurrent_api_and_repair(self):
        with tempfile.TemporaryDirectory(dir=root) as tmp,contextlib.ExitStack() as stack:
            job=Path(tmp)
            stack.enter_context(patch.dict(os.environ,P2Z_PROJ=tmp,P2Z_INBOX=tmp,P2Z_REFRESH='1'))
            stack.enter_context(patch.object(T,'REVIEW_DIR',tmp))
            stack.enter_context(patch.object(T.LES,'glyph_block',return_value=''))
            stack.enter_context(patch.object(T.L,'config',return_value=dict(provider='test',base='offline',model='fake')))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            src={k:'Translate sentence %d.'%k for k in range(1,22)}
            src[9]='function y=f(x)'
            (job/'source.sha').write_text('test')
            (job/'paper.txt').write_text(R.pack(src),'utf8')
            TM.write(job/'paper.manifest.json',{'items':[]})
            TM.write(job/'terminology.json',{'domain':'test','rows':[],'segments':{},'locked':[]})
            TM.write(job/'out/structure.json',{'source':TM.digest(src),'codes':{9:src[9]}})
            args=SimpleNamespace(out=str(job/'out/test.txt'),from_k=0,to_k=0,limit=0,context=None,
                                 repair=None,resume=False,no_window=False,dry_run=False,workers=3)
            barrier=threading.Barrier(3,timeout=5)
            seen=[]
            def mock(prompt,**kw):
                self.assertNotIn('function y=f',prompt)
                ids=re.findall(r'<<<SEG (\d+)>>>',prompt.split('【输出格式】')[0])
                seen.extend(ids)
                barrier.wait()
                return '\n'.join('<<<SEG %s>>>\n已翻译第%s个句子。'%(i,i) for i in ids),{}
            with patch.object(T.L,'chat',mock):
                self.assertEqual(T.run(str(job/'paper.txt'),args),0)
            merged=T.load_existing(args.out)
            self.assertEqual(list(merged),list(src))
            self.assertEqual(merged[9],src[9])
            self.assertEqual(len(seen),20)
            args.repair=str(job/'repair.json')
            TM.write(Path(args.repair),{1:['test']})
            with patch.object(T.L,'chat',return_value='被错误替换为999。'):
                self.assertEqual(T.run(str(job/'paper.txt'),args),0)
            self.assertEqual(merged,T.load_existing(args.out))

if __name__=='__main__':unittest.main()
