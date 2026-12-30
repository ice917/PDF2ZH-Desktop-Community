"""Offline tests, run with runtime/python.exe -B tests/test_routes.py."""
from pathlib import Path
import sys, os, tempfile, unittest, importlib.util
from unittest.mock import patch
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'core/tools'))
os.environ.update(P2Z_PROJ=str(root),P2Z_ENGINE='pdf2zh')
import desktop_routes as R
spec=importlib.util.spec_from_file_location('desk_engine',root/'app/engine.py')
E=importlib.util.module_from_spec(spec)
spec.loader.exec_module(E)

class Flow(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(temp.cleanup)
        self.job=job=Path(temp.name)
        (job/'inbox').mkdir()
        (job/'out').mkdir()
        E.save(job/'source.sha','example')
        E.save(job/'meta.json',{'title':'示例'})
        src={1:'Introduction',2:'A robotic fish swims.',3:'References'}
        E.save(job/'inbox/paper.txt',E.pack(src))
        plan=E.dt.plan([E.dt.make('robotic fish','仿生机器鱼',strict=True)],E.dt.ALL,src,{3})
        E.save(job/'terminology.json',plan)
        E.save(job/'draft.txt',E.pack({1:'引言',2:'仿生机器鱼游动。',3:'References'}))
    def test_markdown(self):
        E.export_md(self.job)
        target=self.job/'译稿.md'
        doc=E.read(target)
        self.assertEqual(E.md_blocks(doc,self.job),E.blocks(E.read(self.job/'draft.txt')))
        for bad in [doc.replace('## S2','## S1'),doc.replace('example','other'),doc.replace('## S1','')]:
            with self.assertRaises(ValueError):E.md_blocks(bad,self.job)
        E.save(target,doc.replace('引言','前言'))
        self.assertEqual(E.md_state(self.job),'external')
        E.export_md(self.job)
        self.assertIn('前言',E.read(target))
        E.export_md(self.job,True)
        self.assertIn('前言',E.read(next(self.job.glob('Markdown备份-*.md'))))
    def test_fallback(self):
        calls=[]
        def fake(name,part):
            calls.append(name)
            if name=='Bilibili':raise ConnectionError('HTTP 429')
            return '引言' if 'Introduction' in part else '[[F_001]]游动。'
        with patch.object(R,'request',fake),patch.object(R.time,'sleep'):
            R.free(self.job)
        self.assertEqual(calls,['Bilibili','Bing','Bing'])
        self.assertEqual(E.read(self.job/'out/paper.free.txt'),E.read(self.job/'draft.txt'))
    def test_resume(self):
        def partial(name,part):
            if 'Introduction' in part:return '引言'
            raise ValueError('empty')
        with patch.object(R,'request',partial),patch.object(R.time,'sleep'):
            with self.assertRaises(ValueError):R.free(self.job)
        with patch.object(R,'request',return_value='[[F_001]]游动。') as req:
            R.free(self.job)
        self.assertEqual(req.call_count,1)
        self.assertIn('仿生机器鱼',E.read(self.job/'out/paper.free.txt'))
    def test_marker_repair(self):
        src='A [[PG]] fish [[F_001]].'
        with patch.object(R,'request',return_value='一条［［ pg ］］鱼[[f _ ００１]]。') as req:
            self.assertEqual(R.translate_part(src,req),'一条[[PG]]鱼[[F_001]]。')
            self.assertEqual(req.call_count,1)
        replies=iter(['鱼。','一条QZX0000XZQ鱼QZX0001XZQ。'])
        self.assertEqual(R.translate_part(src,lambda _:next(replies)),'一条[[PG]]鱼[[F_001]]。')
        for bad in ['鱼','QZX0001XZQ鱼QZX0000XZQ','QZX0000XZQ鱼QZX0000XZQ']:
            with self.assertRaises(R.MarkerError):R.translate_part(src,lambda _:bad)
    def test_skip_and_resume(self):
        def fake(name,part):
            return 'Introduction' if 'Introduction' in part else '[[F_001]]游动。'
        with patch.object(R,'request',fake),patch.object(R.time,'sleep'):
            with self.assertRaises(ValueError):R.free(self.job)
        state=E.data(self.job/'out/free-progress.json')
        self.assertEqual(state['texts'],{'2':'仿生机器鱼游动。'})
        self.assertEqual(state['failed'][0]['segment'],1)
        self.assertFalse((self.job/'out/paper.free.txt').exists())
        with patch.object(R,'request',return_value='引言') as req:R.free(self.job)
        self.assertEqual(req.call_count,1)
        self.assertEqual(E.read(self.job/'out/paper.free.txt'),E.read(self.job/'draft.txt'))
    def test_live_batch(self):
        import contextlib,io,shutil
        tools=self.job/'tools'
        shutil.copytree(root/'core/tools',tools)
        E.save(tools/'translate_batch.py',"print('模型 offline | 7 段 / 2 批 | 术语表 0 条');print('  批 1/2 完成 (4 段)')")
        E.save(tools/'runner.py',E.read(tools/'runner.py').split('if __name__')[0]+"\nrun_step('③分段翻译',[T_TR],[])")
        output=io.StringIO()
        with contextlib.chdir(self.job),contextlib.redirect_stdout(output),patch.dict(os.environ,PYTHONUTF8='1'):
            self.assertEqual(E.tool('runner'),0)
        self.assertIn('>> 正文翻译 · 7 段，共 2 批',output.getvalue())
        self.assertIn('>> 正文翻译 · 已处理 1 / 2 批',output.getvalue())
    def test_reject(self):
        with patch.object(R,'request',side_effect=R.Refusal) as req:
            with self.assertRaises(R.Refusal):R.free(self.job)
        self.assertEqual(req.call_count,1)
    def test_bridge_checks(self):
        src,plan=R.load(self.job)
        failures=R.validate(src,{2:'我们测试了12只鱼。'},plan)
        self.assertTrue({'V3','V5'} <= {item[1] for item in failures})
        self.assertFalse(R.validate(src,{2:'仿生机器鱼游动。'},plan))

    def test_review_follows_draft_and_keeps_real_failure(self):
        log={'segments':{str(k):{'repairs':1,'note':'未译'} for k in (1,2,3)},
             'unresolved':[1,2,3]}
        initial={1:'',2:'for j=1:n',3:''}
        draft=dict(initial)
        draft[1]='已完成翻译'
        current=E.current_review_log(log,initial,draft,{2:initial[2]})
        self.assertEqual(current['unresolved'],[3])
        self.assertEqual(list(current['segments']),['3'])
        self.assertEqual(log['unresolved'],[1,2,3])
        self.assertTrue(R.V.v4_completeness({3:'Translate this.'},{3:''})[0])

    def test_successful_retry_is_not_a_current_warning(self):
        self.assertFalse(E.current_review_log({'segments':{'1':{'repairs':1}}},
                         {1:'完成'},{1:'完成'},{})['segments'])

    def test_recheck_keeps_published_state_only_for_matching_draft(self):
        E.save(self.job/'draft.txt',E.pack({1:'正文'}))
        E.export_md(self.job)
        (self.job/'edition').mkdir()
        sha=E.data(self.job/'md-sync.json')['draft']
        E.save(self.job/'final.json',{'folder':'edition','sha':sha})
        self.assertTrue(E.published_draft(self.job))
        E.save(self.job/'draft.txt',E.pack({1:'修改后的正文'}))
        self.assertFalse(E.published_draft(self.job))

if __name__=='__main__':unittest.main()
