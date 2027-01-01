@echo off
setlocal
set "PDF2ZH_RUNTIME=D:\PDF2ZH-Desktop"
set "PYTHONPATH=%PDF2ZH_RUNTIME%\ui"
set "PYTHONUTF8=1"
set "PDF2ZH_FIGURE_FONT=%PDF2ZH_RUNTIME%\assets\LXGWNeoZhiSong.ttf"
if not defined PDF2ZH_FIGURE_MINERU if exist "D:\PDF2ZH-build\v069\verify\MinerU\py\python.exe" set "PDF2ZH_FIGURE_MINERU=D:\PDF2ZH-build\v069\verify\MinerU"
"%PDF2ZH_RUNTIME%\runtime\python.exe" -B "%~dp0app\figure_dialog.py" %*
if errorlevel 1 pause
