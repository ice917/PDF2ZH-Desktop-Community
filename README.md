# PDF2ZH Desktop

Windows 上的英文论文翻译工作台。按学科整理文献，逐段对照原文和译文，修改 Markdown 后可以再次生成中文和双语 PDF。

社区源码版采用 [AGPL-3.0](LICENSE)。[下载 Windows x64 完整版](https://github.com/ice917/PDF2ZH-Desktop-Community/releases/latest)。

## 阅读和翻译

- 在任务目录悬停预览论文，切换原文或已出稿的文件，按需生成手机阅读版。
- 文字版 PDF 使用定制的 PDF2ZH 引擎。扫描件可选本机 MinerU，按识别出的文本框重排。
- 支持领域术语表、歧义词确认、译文检查、豆包连接器、兼容 OpenAI 的 API 及在线试译。
- 联网翻译会向所选服务发送论文内容。复杂公式、跨栏图表和 OCR 结果请对照原文核查。

## 译稿检查与本地修复

- 翻译前，程序结合原页字体和上下文识别代码与变量。整段代码按原页保留，正文中的变量参与拼写和数量核对。跨页翻译时请保留 `⋮` 标记。
- 在工作台菜单选择「本地修复并复查」，可恢复识别出的代码并修正常见参数格式。选择「撤销上次本地修复」会恢复修复前的整份草稿，并备份后续修改。
- 出稿前请查看检查报告，重点核对变量、分式和跨页段落。图文混排区域可能保留英文，自动检查不能替代人工审校。

## 运行

当前版本 **0.6.8**，适用 Windows x64。双击发行版 EXE，首次运行会展开到 D 盘独立目录并启动。请预留 4 GB 可用空间。后续双击同一文件即可启动。详见[使用说明](使用说明.md)。

这个仓库只收录项目源码、测试和基础资源。请先阅读[第三方资源说明](THIRD_PARTY.md)，确认接受字体和模型的使用条件后，再运行下方资源下载脚本。Python、Qt 二进制环境、MinerU 及其模型和个人论文均未随仓库提交。

### 从源码准备桌面环境

在 D 盘检出项目，准备一个独立的 64 位 CPython 3.12 完整安装目录作为项目根目录下的 runtime，确保其中有 python.exe、pythonw.exe 和 pip。不要直接用系统 Python 执行下面的安装命令。在项目根目录用 PowerShell 运行以下命令。

~~~powershell
$env:TEMP = $env:TMP = (New-Item -ItemType Directory -Force .\data\temp).FullName
.\runtime\python.exe -B fetch_assets.py
.\runtime\python.exe -m pip install --no-cache-dir -r requirements.txt
Copy-Item .\engine\pdf2zh .\runtime\Lib\site-packages\ -Recurse -Force
.\runtime\python.exe -B -m unittest discover -s tests
.\runtime\python.exe -B app\desktop.py
~~~

引擎修改在 engine/pdf2zh。开发时修改后重新复制到运行目录。app/prepare.py 是早期适配脚本，当前引擎已完成适配，无需重新执行。可选解析环境的路径见[使用说明](使用说明.md)。依赖列表依据开发环境整理，未在全新 Windows 机器验证安装。

如需构建图形启动器，使用 Windows .NET Framework 4.x 的 C# 编译器。

~~~powershell
& "$env:SystemRoot\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /codepage:65001 /target:winexe /platform:x64 /optimize+ /out:PDF2ZH.exe /win32icon:assets\icon.ico /reference:System.Windows.Forms.dll app\Launcher.cs
~~~

## 隐私与贡献

请勿提交论文、截图、任务、缓存、日志、配置或 API 密钥。反馈问题请使用虚构示例。在线翻译受服务方条款和访问限制约束，请先确认有权上传文档。

## 来源与许可

基于 [Zotero-PDF2ZH](https://github.com/guaguastandup/zotero-pdf2zh) 和 [PDFMathTranslate](https://github.com/PDFMathTranslate/PDFMathTranslate) 的本地定制项目，包含对原版式回填、公式、引用及旋转文字处理的修改。保留 [AGPL-3.0 许可文本](LICENSE) 与[引擎许可文本](engine/pdf2zh/LICENSE)。图标沿用上游插件资源。字体、模型及其他第三方组件受各自许可约束。可选的 [MinerU](https://github.com/opendatalab/MinerU) 独立运行。
