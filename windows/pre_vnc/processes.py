"""Owned engine processes are contained in a kill-on-close Windows Job Object."""

from __future__ import annotations

import ctypes
import os
import subprocess
from ctypes import wintypes


class OwnedJob:
    def __init__(self, *, allow_breakaway=False) -> None:
        self.handle = None
        if os.name != "nt":
            return
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]

        class Basic(ctypes.Structure):
            _fields_ = [
                ("ProcessTime", ctypes.c_int64),
                ("JobTime", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("Min", ctypes.c_size_t),
                ("Max", ctypes.c_size_t),
                ("Active", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("Priority", wintypes.DWORD),
                ("Scheduling", wintypes.DWORD),
            ]

        class Info(ctypes.Structure):
            _fields_ = [
                ("Basic", Basic),
                ("Io", ctypes.c_uint64 * 6),
                ("ProcessMemory", ctypes.c_size_t),
                ("JobMemory", ctypes.c_size_t),
                ("PeakProcess", ctypes.c_size_t),
                ("PeakJob", ctypes.c_size_t),
            ]

        self.kernel = kernel
        self.handle = kernel.CreateJobObjectW(None, None)
        info = Info()
        # Native media jobs never allow breakaway. The opt-in is used only by
        # the terminal-lifetime test to model Windows OpenSSH's parent job.
        info.Basic.LimitFlags = 0x2000 | (0x800 if allow_breakaway else 0)
        if not self.handle or not kernel.SetInformationJobObject(
            self.handle, 9, ctypes.byref(info), ctypes.sizeof(info)
        ):
            raise ctypes.WinError(ctypes.get_last_error())

    def add(self, process: subprocess.Popen) -> None:
        if self.handle and not self.kernel.AssignProcessToJobObject(
            self.handle, int(process._handle)
        ):
            process.kill()
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self) -> None:
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None
