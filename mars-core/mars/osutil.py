"""POSIX/Windows differences in one place: advisory file locks (fcntl.flock / msvcrt.locking) and process liveness."""

from __future__ import annotations

import errno
import os
import signal
import subprocess
import time
from contextlib import suppress
from pathlib import Path
from typing import IO, Any


WINDOWS = os.name == 'nt'


def retry_sharing(operation, *args, **kwargs):
    """A Windows reader, scanner or indexer may briefly hold a file without share-delete."""
    for delay in (0.04, 0.08, 0.16, 0.32, 0.64, None):
        try:
            return operation(*args, **kwargs)
        except OSError as error:
            code = getattr(error, 'winerror', None)
            # The Windows CRT used by open() can discard the native sharing code and return only EACCES.
            retryable = code in (32, 33) or (WINDOWS and code is None and error.errno == errno.EACCES)
            if delay is None or not retryable:
                raise
            time.sleep(delay)


def io_path(path: Path) -> Path:
    """Use the extended Win32 name only for long filesystem I/O, keeping stored paths portable."""
    if os.name != 'nt':
        return path
    name = os.path.abspath(path)
    prefix = '\\\\?\\'
    if len(name.encode('utf-16-le', errors='surrogatepass')) // 2 < 248 or name.startswith((prefix, '\\\\.\\')):
        return path
    return Path(prefix + ('UNC\\' + name[2:] if name.startswith('\\\\') else name))


def disk_full(error) -> bool:
    return (
        getattr(error, 'errno', None) == errno.ENOSPC
        or getattr(error, 'winerror', None) in (39, 112)
        or any(
            message in str(error).lower()
            for message in ('no space left on device', 'not enough space on the disk', '磁盘空间不足')
        )
    )


def terminate_tree(pid: int, force: bool = False, *, probe: bool = False) -> None:
    """Terminate a command's own POSIX session or Windows process tree."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=15)
    else:
        # macOS answers EPERM for a session leader that is still finishing its spawn; retry briefly.
        deadline = time.monotonic() + (0 if probe else 1.0)
        while True:
            try:
                with suppress(ProcessLookupError):
                    os.killpg(pid, 0 if probe else signal.SIGKILL if force else signal.SIGTERM)
                return
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.02)


if os.name == "nt":
    import msvcrt

    _FAR = 1 << 30  # lock one byte far past the pid text, so other processes can still read the file

    def lock(handle: IO[Any], blocking: bool = False, shared: bool = False) -> None:
        """Exclusive on Windows (no shared byte-range locks); raises BlockingIOError when held elsewhere."""
        while True:
            handle.seek(_FAR)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError as error:
                winerror = getattr(error, 'winerror', None)
                contention = winerror in (32, 33) if winerror is not None else error.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK)
                if not contention:
                    raise
                if not blocking:
                    raise BlockingIOError("locked by another process") from None
                time.sleep(1)
            finally:
                handle.seek(0)

    def unlock(handle: IO[Any]) -> None:
        handle.seek(_FAR)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        handle.seek(0)

    def alive(pid: int) -> bool:
        """Never os.kill(pid, 0) on Windows: signal 0 is CTRL_C_EVENT and would interrupt the process group."""
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED: it exists but belongs to someone else
        code = ctypes.c_ulong()
        try:
            return (
                bool(kernel32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))) and code.value == 259
            )  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
else:
    import fcntl

    def lock(handle: IO[Any], blocking: bool = False, shared: bool = False) -> None:
        fcntl.flock(handle, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | (0 if blocking else fcntl.LOCK_NB))

    def unlock(handle: IO[Any]) -> None:
        fcntl.flock(handle, fcntl.LOCK_UN)

    def alive(pid: int) -> bool:
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            return False
        except PermissionError:  # it exists but belongs to someone else
            return True
        return True
