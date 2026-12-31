"""Keep task navigation inside one Explorer history. All paths are data."""
import ctypes
from ctypes import wintypes as wt
import os
from pathlib import Path
import subprocess
import threading

from PySide6.QtCore import QObject, Signal, QProcess, QUrl
from PySide6.QtGui import QDesktopServices

NAVIGATE = r"""
$ErrorActionPreference='Stop'
$shell=New-Object -ComObject Shell.Application
$root=$env:P2Z_INDEX
$jobs=$env:P2Z_JOBS
$target=$env:P2Z_DIR
function Find-TaskWindow {
    foreach ($view in $shell.Windows()) {
        try {
            if ($view.FullName -notlike '*\explorer.exe') {continue}
            $path=$view.Document.Folder.Self.Path
            if ($view.HWND -eq [long]$env:P2Z_WINDOW -and
                ($path -eq $root -or $path.StartsWith($root+'\',[StringComparison]::OrdinalIgnoreCase) -or
                 $path.StartsWith($jobs+'\',[StringComparison]::OrdinalIgnoreCase))) {return $view}
        } catch {continue}
    }
}
$window=Find-TaskWindow
if (!$window) {
    $shell.Explore($root)
    for ($i=0;$i -lt 50;$i++) {
        Start-Sleep -Milliseconds 60
        $window=$shell.Windows() | Where-Object {$_.Document.Folder.Self.Path -eq $root} | Select-Object -First 1
        if ($window) {break}
    }
}
if (!$window) {exit 2}
if ($window.Document.Folder.Self.Path -ne $target) {
    $window.Navigate2($target,0)
}
for ($i=0;$i -lt 40;$i++) {
    if (!$window.Busy -and $window.Document.Folder.Self.Path -eq $target) {
        if ($env:P2Z_LEAF) {
            $item=$window.Document.Folder.ParseName($env:P2Z_LEAF)
            if (!$item) {Start-Sleep -Milliseconds 50;continue}
            $window.Document.SelectItem($item,29)
        }
        Write-Output $window.HWND
        exit 0
    }
    Start-Sleep -Milliseconds 60
}
exit 3
"""

def navigate(root,jobs,folder,leaf,hwnd):
    ps=Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
    env=dict(os.environ,P2Z_INDEX=str(root),P2Z_JOBS=str(jobs),P2Z_DIR=str(folder),
             P2Z_LEAF=leaf,P2Z_WINDOW=str(hwnd))
    r=subprocess.run([str(ps),'-NoLogo','-NoProfile','-NonInteractive','-Command',NAVIGATE],
                     env=env,capture_output=True,timeout=8,creationflags=subprocess.CREATE_NO_WINDOW)
    return int(r.stdout.strip()) if not r.returncode else 0


class TaskBrowser(QObject):
    finished=Signal(object)

    def __init__(self,parent,root,jobs):
        super().__init__(parent)
        self.root,self.jobs=root,jobs
        self.current=self.pending=None
        self.hwnd=0
        self.finished.connect(self.complete)

    def open(self,folder,leaf=''):
        if not folder.is_dir():return False
        if self.current:
            self.pending=(folder,leaf)
            return True
        self.current=(folder,leaf)
        def run():
            try:handle=navigate(self.root,self.jobs,folder,leaf,self.hwnd)
            except (OSError,ValueError,subprocess.TimeoutExpired):handle=0
            try:self.finished.emit(handle)
            except RuntimeError:pass  # window closed during navigation
        threading.Thread(target=run,daemon=True).start()
        return True

    def complete(self,handle):
        folder,leaf=self.current
        self.current=None
        self.hwnd=handle
        if self.pending:
            request,self.pending=self.pending,None
            if request!=(folder,leaf):
                self.open(*request)
                return
        if handle:
            user=ctypes.windll.user32
            hwnd=wt.HWND(handle)
            if user.IsIconic(hwnd):user.ShowWindowAsync(hwnd,9)
            user.SetForegroundWindow(hwnd)
        elif not leaf or not QProcess.startDetached('explorer.exe',['/select,',str(folder/leaf)])[0]:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
