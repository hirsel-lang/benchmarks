#!/usr/bin/env python3
"""Evict one engine's files from the page cache, per file, for cache-cold runs (METHOD.md §5).

  evict.py PATH [PATH ...] [--no-sync]

For every regular file under each PATH: fdatasync it (so its dirty pages become clean and can be
dropped), then posix_fadvise(0, 0, POSIX_FADV_DONTNEED). It never touches another process's
files and never writes /proc/sys/vm/drop_caches: the host is shared (MEASURE.md shared-host
rule), so a host-wide drop would perturb every other tenant and is refused by design.

Prints one JSON line: files, bytes, and the resident bytes before and after (mincore through
mmap), so a run can show that the eviction took.
"""
import argparse
import json
import mmap
import os
import sys
from pathlib import Path

PAGE = os.sysconf("SC_PAGE_SIZE")


def resident_bytes(path):
    """Bytes of `path` resident in the page cache, from mincore over a read-only mapping."""
    size = path.stat().st_size
    if size == 0:
        return 0
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    with open(path, "rb") as f:
        m = mmap.mmap(f.fileno(), size, prot=mmap.PROT_READ)
        try:
            pages = (size + PAGE - 1) // PAGE
            vec = (ctypes.c_ubyte * pages)()
            addr = ctypes.c_void_p.from_buffer(m)
            try:
                if libc.mincore(addr, ctypes.c_size_t(size), vec) != 0:
                    raise OSError(ctypes.get_errno(), "mincore")
            finally:
                del addr
            return sum(1 for b in vec if b & 1) * PAGE
        finally:
            m.close()


def files_under(root):
    root = Path(root)
    if root.is_file():
        yield root
        return
    for dirpath, _, names in os.walk(root):
        for name in names:
            p = Path(dirpath) / name
            if p.is_file() and not p.is_symlink():
                yield p


def evict(paths, sync=True):
    files = 0
    total = 0
    before = 0
    after = 0
    for root in paths:
        for p in files_under(root):
            try:
                before += resident_bytes(p)
                fd = os.open(p, os.O_RDONLY)
            except (PermissionError, FileNotFoundError):
                continue
            try:
                if sync:
                    os.fdatasync(fd)
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
            finally:
                os.close(fd)
            after += resident_bytes(p)
            files += 1
            total += p.stat().st_size
    return {"files": files, "bytes": total, "resident_before": before, "resident_after": after}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--no-sync", action="store_true",
                    help="skip the fdatasync before the advice (dirty pages then stay cached)")
    a = ap.parse_args()
    print(json.dumps(evict(a.paths, sync=not a.no_sync)))


if __name__ == "__main__":
    sys.exit(main())
