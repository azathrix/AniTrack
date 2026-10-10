import os
import subprocess
import sys

import pytest


@pytest.mark.skipif(os.name != "nt", reason="Windows process ownership")
def test_abrupt_console_exit_kills_assigned_gpu_children():
    import ctypes
    from ctypes import wintypes
    code = (
        "import subprocess,sys,time; from upscaler.windows_job import own_child_processes,attach_child; "
        "own_child_processes(); child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'],"
        "creationflags=subprocess.CREATE_NO_WINDOW); attach_child(child); print(child.pid,flush=True); time.sleep(60)"
    )
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    child_handle = None
    parent = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        identity = parent.stdout.readline().strip()
        assert identity.isdecimal(), parent.stderr.read()
        child_handle = kernel.OpenProcess(0x100001, False, int(identity))
        assert child_handle
        parent.kill()
        parent.wait(5)
        assert kernel.WaitForSingleObject(child_handle, 5000) == 0
    finally:
        if parent.poll() is None:
            parent.kill()
        parent.wait()
        if child_handle:
            if kernel.WaitForSingleObject(child_handle, 0) != 0:
                kernel.TerminateProcess(child_handle, 1)
            kernel.CloseHandle(child_handle)
