"""Own a Windows peer process tree before permitting the peer to launch."""

import ctypes
from ctypes import wintypes
import sys


# The gate is consumed without buffering any of the peer's stdin.
_LAUNCH_PEER = """
import os
from pathlib import Path
import subprocess
import sys

if os.read(0, 1) != b"G":
    sys.exit(1)
try:
    peer = subprocess.Popen(sys.argv[2:])
except OSError as error:
    Path(sys.argv[1]).write_text(str(error), encoding="utf-8")
    sys.exit(1)
sys.exit(peer.wait())
"""

_PROCESS_TERMINATE = 0x0001
_PROCESS_SET_QUOTA = 0x0100


class WindowsPeerJob:
    def __init__(self):
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        kernel.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
        kernel.TerminateJobObject.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel.CloseHandle.restype = wintypes.BOOL
        self._kernel = kernel
        self._handle = kernel.CreateJobObjectW(None, None)
        if not self._handle:
            raise ctypes.WinError(ctypes.get_last_error())

    def launcher(self, argv, error_file):
        return [sys.executable, "-I", "-S", "-c", _LAUNCH_PEER, str(error_file), *argv]

    def attach(self, pid):
        process = self._kernel.OpenProcess(_PROCESS_TERMINATE | _PROCESS_SET_QUOTA, False, pid)
        if not process:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not self._kernel.AssignProcessToJobObject(self._handle, process):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            self._kernel.CloseHandle(process)

    def terminate(self):
        if not self._kernel.TerminateJobObject(self._handle, 1):
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self):
        self._kernel.CloseHandle(self._handle)
