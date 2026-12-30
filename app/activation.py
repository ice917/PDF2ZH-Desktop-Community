"""Restore the existing Windows desktop window for this installation."""
import ctypes
from ctypes import wintypes as wt
from pathlib import Path
import time


def focus_existing(lock_file, timeout=4):
    user=ctypes.WinDLL('user32',use_last_error=True)
    callback=ctypes.WINFUNCTYPE(wt.BOOL,wt.HWND,wt.LPARAM)
    def api(name,args,result=wt.BOOL):
        fn=getattr(user,name)
        fn.argtypes=args
        fn.restype=result
        return fn
    enum=api('EnumWindows',[callback,wt.LPARAM])
    owner=api('GetWindowThreadProcessId',[wt.HWND,ctypes.POINTER(wt.DWORD)],wt.DWORD)
    visible=api('IsWindowVisible',[wt.HWND])
    iconic=api('IsIconic',[wt.HWND])
    show=api('ShowWindowAsync',[wt.HWND,ctypes.c_int])
    foreground=api('SetForegroundWindow',[wt.HWND])
    popup=api('GetLastActivePopup',[wt.HWND],wt.HWND)
    title=api('GetWindowTextW',[wt.HWND,wt.LPWSTR,ctypes.c_int],ctypes.c_int)
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        try:
            with Path(lock_file).open('rb') as f:
                pid=int(f.readline(32))
        except (OSError,ValueError):
            time.sleep(.08)
            continue
        matches=[]
        @callback
        def visit(hwnd,_):
            process=wt.DWORD()
            owner(hwnd,ctypes.byref(process))
            if process.value==pid and visible(hwnd):
                buf=ctypes.create_unicode_buffer(128)
                title(hwnd,buf,len(buf))
                if buf.value.startswith('PDF2ZH') and '论文翻译工作台' in buf.value:
                    matches.append(hwnd)
                    return False
            return True
        enum(visit,0)
        if matches:
            main=matches[0]
            if iconic(main):
                show(main,9)  # SW_RESTORE; leave maximized windows alone.
                for _ in range(20):
                    if not iconic(main):break
                    time.sleep(.025)
            target=popup(main)
            if not target or not visible(target):target=main
            if iconic(target):show(target,9)
            foreground(target)
            return True
        time.sleep(.09)
    return False
