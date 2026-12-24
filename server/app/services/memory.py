"""Linux/glibc 进程堆内存回收原语：大批量任务结束后主动将空闲堆页归还内核。"""

from __future__ import annotations

import ctypes
import gc
import sys

_libc = None
_libc_checked = False


def _load_libc():
    global _libc, _libc_checked
    if _libc_checked:
        return _libc
    _libc_checked = True
    if sys.platform != "linux":
        return None
    try:
        lib = ctypes.CDLL("libc.so.6")
        trim = getattr(lib, "malloc_trim", None)
        if trim is not None:
            trim.argtypes = [ctypes.c_size_t]
            trim.restype = ctypes.c_int
            _libc = lib
    except OSError:
        _libc = None
    return _libc


def trim_process_memory(*, collect_gc: bool = True) -> bool:
    """触发 Python GC 并在支持 glibc 的 Linux 上执行 malloc_trim(0)；非 Linux 平台安全静默返回 False。"""
    if collect_gc:
        gc.collect()
    lib = _load_libc()
    if lib is None:
        return False
    try:
        return bool(lib.malloc_trim(0))
    except OSError:
        return False
