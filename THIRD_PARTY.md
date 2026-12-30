# 来源与使用条件

社区版 0.6.7（2026-12-30）基于以下项目修改，独立维护。修改包括 Windows 桌面界面、按领域管理术语、分段交付、离线回填、公式和旋转文字处理。项目代码按 GNU AGPL v3 发布，详见 [LICENSE](LICENSE)。

## 仓库包含的资源

- [Zotero-PDF2ZH](https://github.com/guaguastandup/zotero-pdf2zh) 的相关适配代码和插件图标沿用 [AGPL v3](core/LICENSE)。assets/official.svg 对应[上游图标](https://github.com/guaguastandup/zotero-pdf2zh/blob/35af40f5d206c1843e10bae000d9aaabf89096df/plugin/addon/content/icons/favicon.svg)，PNG 和 ICO 是其转换版本。本项目与上游无官方隶属关系。
- engine/pdf2zh 源自 [PDFMathTranslate](https://github.com/PDFMathTranslate/PDFMathTranslate) 1.9.11，保留[许可文本](engine/pdf2zh/LICENSE)。引擎改为使用本地模型、字体和分段译文。
- 在线试译参考[上游适配代码](https://github.com/guaguastandup/zotero-pdf2zh/blob/c8c3611/server/utils/free_routes.py)。其中固定请求头不是用户的 API 密钥。服务可用性、访问权限与使用条件由对应服务方决定。

## 需要另行准备的资源

请先阅读各自许可。运行 fetch_assets.py 会访问 GitHub 和 Hugging Face，下载以下文件并核对 SHA-256。也可手动放入 assets 后再运行脚本校验。文件不匹配时脚本会停止，不覆盖现有文件。

- [霞鹜新致宋 v1.066](https://github.com/lxgw/LxgwNeoZhiSong/releases/tag/v1.066) 的 LXGWNeoZhiSong.ttf，适用 [IPA Font License](https://opensource.org/licenses/IPA/)。
- [DocLayout-YOLO ONNX](https://huggingface.co/wybxc/DocLayout-YOLO-DocStructBench-onnx/blob/main/doclayout_yolo_docstructbench_imgsz1024.onnx) 的 doclayout_yolo_docstructbench_imgsz1024.onnx，保存为 layout.onnx。[模型卡](https://huggingface.co/wybxc/DocLayout-YOLO-DocStructBench-onnx) 标注 Apache-2.0。
- [MinerU](https://github.com/opendatalab/MinerU) 及其模型可选，需单独安装。Python、Qt 和 [Python 依赖](requirements.txt) 也需单独安装。分发运行环境时请另外核对各组件的许可与声明要求。
