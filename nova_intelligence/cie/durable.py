"""Small file operations that are safe to interrupt, on Windows and POSIX.

File contents are always flushed. For the folder entry (that a file exists, was
renamed or was removed) the platforms differ:

* POSIX: the folder itself is flushed after each change.
* Windows: a folder can't be flushed. Moves use MOVEFILE_WRITE_THROUGH. Creation
  and removal rely on NTFS journalling, which this code cannot verify. Callers
  must therefore stay safe if a removal is undone by a power cut.
"""
import os
import time

WINDOWS = os.name == "nt"
ATTEMPTS, DELAY = 10, 0.05


def sync_folder(path):
    if WINDOWS:
        return
    fd = os.open(os.path.dirname(os.path.abspath(path)), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def retry(operation, *args):
    """Retry sharing violations: on Windows a scanner or reader may briefly hold a file."""
    for attempt in range(ATTEMPTS):
        try:
            return operation(*args)
        except PermissionError:
            if attempt == ATTEMPTS - 1:
                raise
            time.sleep(DELAY)


def write_new(path, data):
    """Create and flush a file. Raises FileExistsError rather than overwrite anything."""
    with open(path, "xb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    sync_folder(path)


def flush_existing(path):
    with open(path, "r+b") as fh:  # Windows only flushes handles opened for writing
        os.fsync(fh.fileno())
    sync_folder(path)


def _move_windows(source, target, flags):
    import ctypes
    from ctypes import wintypes
    move = ctypes.WinDLL("kernel32", use_last_error=True).MoveFileExW
    move.argtypes, move.restype = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD), wintypes.BOOL
    if not move(os.path.abspath(source), os.path.abspath(target), flags):
        raise ctypes.WinError(ctypes.get_last_error())


MOVEFILE_REPLACE_EXISTING, MOVEFILE_WRITE_THROUGH = 0x1, 0x8


def replace(source, target):
    """Atomically move source over target."""
    if WINDOWS:
        retry(_move_windows, source, target, MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)
    else:
        os.replace(source, target)
        sync_folder(target)


def move_new(source, target):
    """Move source to a name that must not exist, else raise FileExistsError.

    On POSIX an interruption can leave both names, with identical content.
    """
    if WINDOWS:
        retry(_move_windows, source, target, MOVEFILE_WRITE_THROUGH)
    else:
        os.link(source, target)
        sync_folder(target)
        remove(source)


def remove(path):
    retry(os.remove, path)
    sync_folder(path)
