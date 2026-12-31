"""Windows-only Qt integration tests in a separate process (isolated engine imports)."""
from pathlib import Path
import os,subprocess,sys,tempfile,unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]

class CatalogUI(unittest.TestCase):
    @unittest.skipUnless(sys.platform=='win32','Windows Explorer shortcuts')
    def test_category_workflow(self):
        subprocess.run([sys.executable,'-B',__file__],cwd=ROOT,check=True,timeout=30,
                       env=dict(os.environ,QT_QPA_PLATFORM='offscreen',PYTHONUTF8='1'))

if __name__=='__main__':
    sys.path[:0]=[str(ROOT/'app'),str(ROOT/'ui')]
    import explorer as E
    from task_catalog import category_name,Catalog
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import QFileInfo
    app=QApplication([])
    for name in ['..','COM1','A/../B','NUL.txt','a:b','Notes.','ART','']:
        try:category_name(name,['art'])
        except ValueError:pass
        else:raise AssertionError(name)
    with tempfile.TemporaryDirectory(dir=ROOT) as temp:
        base=Path(temp);jobs=base/'任务';store=base/'data';store.mkdir()
        a,b=jobs/'id1',jobs/'id2'
        for job in [a,b]:
            job.mkdir(parents=True)
            E.save(job/'meta.json',dict(title='同名',domain='通用',state='待提取'))
        tree=E.Explorer(jobs,store);tree.show();tree.refresh(a);app.processEvents()
        cat=tree.catalog
        assert not cat.error,cat.error
        assert cat.links[a]!=cat.links[b]
        assert cat.links[a].parent==cat.root/'通用'/'未译'
        with patch.object(E.QInputDialog,'getText',return_value=('课题 A',True)):
            tree.plus.click()
        assert '课题 A' in tree.fields
        old=cat.links[a]
        tree.classify(a,'课题 A')
        assert not old.exists() or Path(QFileInfo(str(old)).symLinkTarget())==b
        assert cat.links[a].parent==cat.root/'课题 A'/'未译'
        assert Catalog(jobs,store).assigned[a.name]=='课题 A'
        assert E.data(a/'meta.json')['domain']=='通用'
        note=cat.links[a].parent/'笔记.txt';note.write_text('keep')
        E.save(a/'final.json',dict(version=1))
        E.save(a/'meta.json',dict(title='同名',domain='通用',state='已出稿'))
        tree.refresh(a)
        assert cat.links[a].parent==cat.root/'课题 A'/'已译'
        with patch.object(E.QInputDialog,'getText',return_value=('课题 B',True)):
            tree.edit_category('课题 A')
        assert cat.links[a].parent==cat.root/'课题 B'/'已译'
        with patch.object(tree.browser,'open') as opening:
            tree.open_index(job=a)
            opening.assert_called_once_with(cat.links[a].parent,cat.links[a].name)
        with patch.object(E.QMessageBox,'question',return_value=E.QMessageBox.Yes):
            tree.remove_category('课题 B')
        assert cat.links[a].parent==cat.root/'通用'/'已译'
        assert note.read_text()=='keep' and not cat.custom
        tree.refresh(force=True)
        assert not cat.error and len(list(cat.root.rglob('*.lnk')))==2
        for job in (a,b):assert Path(QFileInfo(str(cat.links[job])).symLinkTarget())==job
        tree.close()
