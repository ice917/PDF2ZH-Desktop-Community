Unicode true
RequestExecutionLevel user
Name "PDF2ZH Desktop Community 0.6.8"
OutFile "${OUT}\PDF2ZH-Desktop-Community-0.6.8-Windows-x64.exe"
InstallDir "D:\PDF2ZH-Community-0.6.8"
Icon "..\assets\icon.ico"
SetCompressor zlib

CRCCheck force
VIProductVersion "0.6.8.0"
VIAddVersionKey "ProductName" "PDF2ZH Desktop Community"
VIAddVersionKey "FileDescription" "PDF2ZH Desktop Community Windows x64"
VIAddVersionKey "FileVersion" "0.6.8"
VIAddVersionKey "LegalCopyright" "PDF2ZH Desktop contributors"
!include "MUI2.nsh"
!define MUI_FINISHPAGE_RUN "$INSTDIR\PDF2ZH.exe"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_LANGUAGE "SimpChinese"
Section
  StrCpy $0 "$INSTDIR" 3
  StrCmp $0 "D:\" +3
  MessageBox MB_OK "请使用 D 盘。" /SD IDOK
  Abort
  IfFileExists "$INSTDIR\.complete-068" done
  IfFileExists "$INSTDIR\*.*" occupied
  SetOutPath "$INSTDIR"
  File /r "${OUT}\stage\*.*"
  FileOpen $1 "$INSTDIR\.complete-068" w
  FileWrite $1 "0.6.8"
  FileClose $1
  Goto done
  occupied:
  MessageBox MB_OK "目标目录已存在，请先备份并更名，避免覆盖原文件。" /SD IDOK
  Abort
  done:
SectionEnd
