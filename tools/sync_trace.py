"""Shared strace durability-sync tracer, parser, and sync-per-commit budget checker.

Handles explicit sync syscalls (fsync, fdatasync, sync_file_range, msync with MS_SYNC, syncfs),
sync-on-write file descriptors opened or updated via open/openat/openat2/fcntl/dup* with
O_DSYNC/O_SYNC (including O_DIRECT|O_DSYNC), per-write RWF_DSYNC/RWF_SYNC flags on pwritev2,
io_uring_enter submissions, and multi-threaded <unfinished ...>/<... resumed> lines.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import re
from typing import Iterable, Sequence

SYNC_CALLS = ("fsync", "fdatasync", "sync_file_range", "msync", "syncfs")
WRITE_CALLS = ("write", "pwrite64", "writev", "pwritev", "pwritev2")
FD_LIFECYCLE_CALLS = ("open", "openat", "openat2", "fcntl", "dup", "dup2", "dup3", "close", "close_range")
IO_URING_CALLS = ("io_uring_setup", "io_uring_enter")
TRACE_SYSCALLS = (*FD_LIFECYCLE_CALLS, *WRITE_CALLS, *SYNC_CALLS, *IO_URING_CALLS)

DEFAULT_MIN_SYNCS_PER_COMMIT = 1.0
DEFAULT_MAX_SYNCS_PER_COMMIT = 1.25

_PREFIX_RE = re.compile(r"^(?:(?:\[pid\s+)?(?P<pid>\d+)\]?\s+)?(?P<body>.*)$")
_UNFINISHED_RE = re.compile(r"^(?P<call>\w+)\((?P<args>.*)\s+<unfinished \.\.\.>$")
_RESUMED_RE = re.compile(r"^<\.\.\.\s+(?P<call>\w+)\s+resumed>(?P<rest>.*)$")
_COMPLETE_RE = re.compile(r"^(?P<call>\w+)\((?P<args>.*)\)\s+=\s+(?P<ret>-?\d+|0x[0-9a-fA-F]+)(?:\s+.*)?$")
_QUOTED_STR_RE = re.compile(r'"(?:\\.|[^"\\])*"')
_FIRST_FD_RE = re.compile(r"^\s*(\d+)\b")
_TWO_INT_RE = re.compile(r"^\s*(\d+)\s*,\s*(\d+)\b")
_FCNTL_RE = re.compile(r"^\s*(\d+)\s*,\s*([A-Z0-9_]+)(?:\s*,\s*(.*))?$")

_DSYNC_FLAG_RE = re.compile(r"\b(?:O_DSYNC|O_SYNC)\b")
_DIRECT_FLAG_RE = re.compile(r"\bO_DIRECT\b")
_RWF_SYNC_RE = re.compile(r"\b(?:RWF_DSYNC|RWF_SYNC)\b")
_MS_SYNC_RE = re.compile(r"\bMS_SYNC\b")
_CLOSE_RANGE_CLOEXEC_RE = re.compile(r"\bCLOSE_RANGE_CLOEXEC\b")


def strace_argv(
    trace_path: str | Path,
    command: Sequence[str | Path],
    *,
    seccomp_bpf: bool = False,
) -> list[str]:
    """Build a `strace -f` command tracing all durability-relevant syscalls."""
    argv = ["strace"]
    if seccomp_bpf:
        argv.append("--seccomp-bpf")
    argv.extend([
        "-f",
        "-qq",
        "-e",
        "trace=" + ",".join(TRACE_SYSCALLS),
        "-o",
        str(trace_path),
    ])
    argv.extend(str(part) for part in command)
    return argv


def _strip_quotes(text: str) -> str:
    return _QUOTED_STR_RE.sub('""', text)


def _parse_int(token: str) -> int:
    return int(token, 16) if token.startswith(("0x", "0X")) else int(token)


def parse_strace_lines(lines: Iterable[str]) -> dict:
    """Parse strace lines into structured durability sync counts."""
    dsync_fds: set[int] = set()
    direct_fds: set[int] = set()
    pending: dict[tuple[str, str], str] = {}

    sync_calls: Counter[str] = Counter()
    dsync_writes = 0
    direct_dsync_writes = 0
    rwf_sync_writes = 0
    io_uring_enters = 0
    io_uring_submitted = 0

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        pm = _PREFIX_RE.match(line)
        if not pm:
            continue
        pid = pm.group("pid") or ""
        body = pm.group("body").strip()

        um = _UNFINISHED_RE.match(body)
        if um:
            call = um.group("call")
            pending[(pid, call)] = f"{call}({um.group('args')}"
            continue

        rm = _RESUMED_RE.match(body)
        if rm:
            call = rm.group("call")
            prefix = pending.pop((pid, call), None)
            if prefix is None:
                continue
            body = prefix + rm.group("rest")

        cm = _COMPLETE_RE.match(body)
        if not cm:
            continue

        call = cm.group("call")
        args = cm.group("args")
        ret = _parse_int(cm.group("ret"))
        unquoted = _strip_quotes(args)

        if call in ("open", "openat", "openat2"):
            if ret >= 0:
                if _DSYNC_FLAG_RE.search(unquoted):
                    dsync_fds.add(ret)
                else:
                    dsync_fds.discard(ret)
                if _DIRECT_FLAG_RE.search(unquoted):
                    direct_fds.add(ret)
                else:
                    direct_fds.discard(ret)
        elif call == "fcntl":
            fm = _FCNTL_RE.match(unquoted)
            if fm and ret >= 0:
                fd = int(fm.group(1))
                cmd = fm.group(2)
                rest = fm.group(3) or ""
                if cmd == "F_SETFL" and ret == 0:
                    if _DSYNC_FLAG_RE.search(rest):
                        dsync_fds.add(fd)
                    if _DIRECT_FLAG_RE.search(rest):
                        direct_fds.add(fd)
                    else:
                        direct_fds.discard(fd)
                elif cmd in ("F_DUPFD", "F_DUPFD_CLOEXEC"):
                    if fd in dsync_fds:
                        dsync_fds.add(ret)
                    else:
                        dsync_fds.discard(ret)
                    if fd in direct_fds:
                        direct_fds.add(ret)
                    else:
                        direct_fds.discard(ret)
        elif call in ("dup", "dup2", "dup3"):
            if ret >= 0:
                mfd = _FIRST_FD_RE.match(unquoted)
                if mfd:
                    old_fd = int(mfd.group(1))
                    if old_fd in dsync_fds:
                        dsync_fds.add(ret)
                    else:
                        dsync_fds.discard(ret)
                    if old_fd in direct_fds:
                        direct_fds.add(ret)
                    else:
                        direct_fds.discard(ret)
        elif call == "close":
            if ret == 0:
                mfd = _FIRST_FD_RE.match(unquoted)
                if mfd:
                    fd = int(mfd.group(1))
                    dsync_fds.discard(fd)
                    direct_fds.discard(fd)
        elif call == "close_range":
            if ret == 0 and not _CLOSE_RANGE_CLOEXEC_RE.search(unquoted):
                mrange = _TWO_INT_RE.match(unquoted)
                if mrange:
                    first, last = int(mrange.group(1)), int(mrange.group(2))
                    dsync_fds = {fd for fd in dsync_fds if not (first <= fd <= last)}
                    direct_fds = {fd for fd in direct_fds if not (first <= fd <= last)}
        elif call in SYNC_CALLS:
            if ret != 0:
                continue
            if call == "msync" and not _MS_SYNC_RE.search(unquoted):
                continue
            sync_calls[call] += 1
        elif call in WRITE_CALLS:
            if ret <= 0:
                continue
            mfd = _FIRST_FD_RE.match(unquoted)
            fd = int(mfd.group(1)) if mfd else -1
            on_dsync_fd = fd in dsync_fds
            has_rwf_sync = call == "pwritev2" and bool(_RWF_SYNC_RE.search(unquoted))
            if on_dsync_fd or has_rwf_sync:
                dsync_writes += 1
                if fd in direct_fds:
                    direct_dsync_writes += 1
                if has_rwf_sync:
                    rwf_sync_writes += 1
        elif call == "io_uring_enter":
            # io_uring_enter(fd, to_submit, min_complete, flags, ...) = submitted
            # Wait-only calls (to_submit == 0) reap completions without submitting new ops.
            m2 = _TWO_INT_RE.match(unquoted)
            if m2 and ret > 0 and int(m2.group(2)) > 0:
                io_uring_enters += 1
                io_uring_submitted += ret

    total = sum(sync_calls.values()) + dsync_writes + io_uring_submitted
    return {
        "sync_calls": dict(sync_calls),
        "dsync_writes": dsync_writes,
        "direct_dsync_writes": direct_dsync_writes,
        "rwf_sync_writes": rwf_sync_writes,
        "io_uring_enters": io_uring_enters,
        "io_uring_submitted": io_uring_submitted,
        "total": total,
    }


def parse_strace(path: str | Path) -> dict:
    """Parse a strace output file on disk."""
    with Path(path).open("r", errors="replace") as fh:
        return parse_strace_lines(fh)


def check_sync_budget(
    total_syncs: int,
    commits: int,
    *,
    min_per_commit: float = DEFAULT_MIN_SYNCS_PER_COMMIT,
    max_per_commit: float | None = DEFAULT_MAX_SYNCS_PER_COMMIT,
    require_sync: bool = True,
) -> dict:
    """Validate both lower (durability) and upper (write-amplification) sync budgets."""
    if not require_sync:
        ratio = round(total_syncs / commits, 4) if commits > 0 else None
        return {
            "total_syncs": total_syncs,
            "commits": commits,
            "syncs_per_commit": ratio,
            "min_per_commit": None,
            "max_per_commit": None,
            "ok": True,
            "status": "unchecked",
            "reason": "",
        }
    if commits <= 0:
        return {
            "total_syncs": total_syncs,
            "commits": commits,
            "syncs_per_commit": None,
            "min_per_commit": min_per_commit,
            "max_per_commit": max_per_commit,
            "ok": False,
            "status": "invalid-commits",
            "reason": f"invalid durable commit count {commits}",
        }
    ratio = total_syncs / commits
    if ratio < min_per_commit:
        return {
            "total_syncs": total_syncs,
            "commits": commits,
            "syncs_per_commit": round(ratio, 4),
            "min_per_commit": min_per_commit,
            "max_per_commit": max_per_commit,
            "ok": False,
            "status": "under-sync",
            "reason": (
                f"under-sync: {total_syncs} syncs for {commits} durable commits "
                f"({ratio:.2f}/commit < {min_per_commit:.2f})"
            ),
        }
    if max_per_commit is not None and max_per_commit > 0 and ratio > max_per_commit:
        return {
            "total_syncs": total_syncs,
            "commits": commits,
            "syncs_per_commit": round(ratio, 4),
            "min_per_commit": min_per_commit,
            "max_per_commit": max_per_commit,
            "ok": False,
            "status": "over-sync",
            "reason": (
                f"over-sync: {total_syncs} syncs for {commits} durable commits "
                f"({ratio:.2f}/commit > {max_per_commit:.2f})"
            ),
        }
    return {
        "total_syncs": total_syncs,
        "commits": commits,
        "syncs_per_commit": round(ratio, 4),
        "min_per_commit": min_per_commit,
        "max_per_commit": max_per_commit,
        "ok": True,
        "status": "ok",
        "reason": "",
    }
