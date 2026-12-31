using System;
using System.IO;
using System.Windows.Forms;
using System.Diagnostics;
using System.Reflection;
[assembly:AssemblyTitle("PDF2ZH Desktop")]
[assembly:AssemblyDescription("PDF2ZH 论文翻译工作台 • 独立桌面版")]
[assembly:AssemblyProduct("PDF2ZH Desktop")]
[assembly:AssemblyVersion("0.6.8.0")]
class Launcher {
    [STAThread] static int Main(string[] args) {
        string root=AppDomain.CurrentDomain.BaseDirectory;
        try {
            if(!root.StartsWith(@"D:\",StringComparison.OrdinalIgnoreCase)) throw new Exception("请将完整的 PDF2ZH-Desktop 文件夹放在 D 盘。");
            string rt=Path.Combine(root,"runtime"), home=Path.Combine(root,@"data\home");
            string source=Path.Combine(root,@"app\desktop.py");
            if(!File.Exists(source)||!File.Exists(Path.Combine(rt,"pythonw.exe")))throw new Exception("软件目录不完整。请保留 exe 同级的 app、assets、core、runtime 和 ui 文件夹。");
            string cmd="-B -s -X utf8 \""+source+"\"";
            if(args.Length==1 && args[0].EndsWith(".pdf",StringComparison.OrdinalIgnoreCase)&&File.Exists(args[0]))
                cmd+=" \""+Path.GetFullPath(args[0])+"\"";
            var s=new ProcessStartInfo(Path.Combine(rt,"pythonw.exe"),cmd);
            s.UseShellExecute=false; s.CreateNoWindow=true; s.WorkingDirectory=root;
            var env=s.EnvironmentVariables;
            foreach(string key in new string[]{"PYTHONHOME","PYTHONPATH","QT_PLUGIN_PATH","QT_QPA_PLATFORM_PLUGIN_PATH","QT_QPA_PLATFORM","QML_IMPORT_PATH","P2Z_NEXT_EXE","P2Z_ENGINE","P2Z_DOC_PDF","OPENAILIKED_API_KEY","OPENAILIKED_BASE_URL","OPENAILIKED_MODEL"})env.Remove(key);
            env["PATH"]=rt+";"+Path.Combine(rt,@"Library\bin")+";"+Environment.SystemDirectory+";"+Environment.GetEnvironmentVariable("SystemRoot");
            foreach(string key in new string[]{"USERPROFILE","HOME","TEMP","TMP","TMPDIR","APPDATA","LOCALAPPDATA"}) {
                string dir=(key=="HOME"||key=="USERPROFILE")?home:Path.Combine(home,key);
                Directory.CreateDirectory(dir); env[key]=dir;
            }
            env["PYTHONNOUSERSITE"]="1"; env["PYTHONDONTWRITEBYTECODE"]="1";env["PYTHONUTF8"]="1";
            using(var proc=Process.Start(s)) {
                proc.WaitForExit();
                if(proc.ExitCode!=0)throw new Exception("桌面程序未能正常运行。请查看 data 下的 desktop.log。");
            }
            return 0;
        }catch(Exception e){MessageBox.Show(e.Message,"PDF2ZH Desktop",MessageBoxButtons.OK,MessageBoxIcon.Error);return 1;}
    }
}