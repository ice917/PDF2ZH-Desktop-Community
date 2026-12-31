import subprocess,shutil,sys,os
from pathlib import Path
out=Path(sys.argv[1]).resolve()
stage=out/'stage'
for name in ('ui','MinerU','runtime','assets/layout.onnx','assets/LXGWNeoZhiSong.ttf'):
    assert (stage/name).exists(),name
for f in subprocess.check_output(['git','ls-files','-z','app','engine/pdf2zh','core','assets','README.md','使用说明.md','LICENSE','THIRD_PARTY.md','packaging/licenses']).decode().split('\0'):
    if not f:continue
    target=stage/('runtime/Lib/site-packages/'+f[7:] if f.startswith('engine/') else f)
    target.parent.mkdir(exist_ok=True,parents=True)
    shutil.copyfile(f,target)
for p in stage.rglob('*'):
    if p.is_file():
        assert p.suffix.lower() not in {'.pdf','.pyc','.lnk','.kdbx','.log','.sqlite'} and p.relative_to(stage).parts[0] not in {'data','任务','任务目录'},p
csc=Path(os.environ['SystemRoot'])/'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
subprocess.run([str(csc),'/nologo','/codepage:65001','/platform:x64','/target:winexe','/optimize+','/win32icon:'+str(Path('assets/icon.ico').resolve()),'/r:System.Windows.Forms.dll','/out:'+str(stage/'PDF2ZH.exe'),str(Path('app/Launcher.cs').resolve())],check=True)
subprocess.run([sys.argv[2],'/V2','/DOUT='+str(out),'packaging/setup.nsi'],check=True)
