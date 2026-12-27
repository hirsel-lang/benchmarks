"""Deterministic unit tests for durability sync tracing and sync-per-commit budgets."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import sync_trace  # noqa: E402


class SyncTraceParserTests(unittest.TestCase):
    def test_explicit_sync_syscalls_and_failures_ignored(self):
        lines = [
            "1001 fsync(4) = 0",
            "1001 fdatasync(4) = 0",
            "1001 fdatasync(4) = -1 EIO (Input/output error)",
            "1001 sync_file_range(4, 0, 4096, SYNC_FILE_RANGE_WAIT_BEFORE|SYNC_FILE_RANGE_WRITE) = 0",
            "1001 msync(0x7f0000, 4096, MS_ASYNC) = 0",
            "1001 msync(0x7f0000, 4096, MS_SYNC) = 0",
            "1001 syncfs(4) = 0",
        ]
        got = sync_trace.parse_strace_lines(lines)
        self.assertEqual(
            got["sync_calls"],
            {"fsync": 1, "fdatasync": 1, "sync_file_range": 1, "msync": 1, "syncfs": 1},
        )
        self.assertEqual(got["dsync_writes"], 0)
        self.assertEqual(got["io_uring_submitted"], 0)
        self.assertEqual(got["total"], 5)

    def test_openat_odsync_and_odirect_odsync_pwrite64(self):
        lines = [
            '2001 openat(AT_FDCWD, "/tmp/store/j-1", O_RDWR|O_CREAT|O_DSYNC, 0600) = 7',
            '2002 pwrite64(7, "\\x01\\x02", 4096, 0) = 4096',
            '2001 openat(AT_FDCWD, "/tmp/store/j-2", O_RDWR|O_CREAT|O_DIRECT|O_DSYNC, 0600) = 8',
            '2003 pwrite64(8, "\\x03\\x04", 4096, 4096) = 4096',
            '2003 write(8, "\\x05\\x06", 4096) = 4096',
            '2003 writev(7, [{iov_base="a", iov_len=16}], 1) = 16',
            '2003 pwritev(8, [{iov_base="b", iov_len=16}], 1, 8192) = 16',
            # Failed write must not be counted.
            '2003 pwrite64(8, "\\x00", 4096, 12288) = -1 ENOSPC (No space left on device)',
        ]
        got = sync_trace.parse_strace_lines(lines)
        self.assertEqual(got["sync_calls"], {})
        self.assertEqual(got["dsync_writes"], 5)
        self.assertEqual(got["direct_dsync_writes"], 3)
        self.assertEqual(got["total"], 5)

    def test_open_openat2_fcntl_and_dup_flag_tracking(self):
        lines = [
            '3001 open("/tmp/store/log", O_WRONLY|O_SYNC) = 9',
            '3001 write(9, "abc", 3) = 3',
            '3001 dup2(9, 12) = 12',
            '3001 pwrite64(12, "def", 3, 3) = 3',
            '3001 openat2(AT_FDCWD, "/tmp/store/j3", {flags=O_RDWR|O_DIRECT|O_DSYNC, mode=0600}, 24) = 14',
            '3001 fcntl(14, F_DUPFD_CLOEXEC, 20) = 20',
            '3001 pwrite64(20, "ghi", 4096, 0) = 4096',
            # Regular file upgraded with F_SETFL to O_DSYNC|O_DIRECT
            '3001 openat(AT_FDCWD, "/tmp/store/plain", O_RDWR) = 15',
            '3001 pwrite64(15, "no-sync", 7, 0) = 7',
            '3001 fcntl(15, F_SETFL, O_RDWR|O_DSYNC|O_DIRECT) = 0',
            '3001 pwrite64(15, "synced", 4096, 0) = 4096',
        ]
        got = sync_trace.parse_strace_lines(lines)
        self.assertEqual(got["dsync_writes"], 4)
        self.assertEqual(got["direct_dsync_writes"], 2)
        self.assertEqual(got["total"], 4)

    def test_pwritev2_rwf_dsync_without_double_counting(self):
        lines = [
            # Non-O_DSYNC fd using per-op RWF_DSYNC / RWF_SYNC
            '4001 openat(AT_FDCWD, "/tmp/data", O_RDWR) = 5',
            '4001 pwritev2(5, [{iov_base="x", iov_len=4096}], 1, 0, RWF_DSYNC) = 4096',
            '4001 pwritev2(5, [{iov_base="y", iov_len=4096}], 1, 4096, RWF_SYNC) = 4096',
            '4001 pwritev2(5, [{iov_base="z", iov_len=4096}], 1, 8192, 0) = 4096',
            # O_DSYNC fd ALSO passing RWF_DSYNC must count ONCE, not twice.
            '4001 openat(AT_FDCWD, "/tmp/journal", O_RDWR|O_DSYNC) = 6',
            '4001 pwritev2(6, [{iov_base="w", iov_len=4096}], 1, 0, RWF_DSYNC) = 4096',
        ]
        got = sync_trace.parse_strace_lines(lines)
        self.assertEqual(got["dsync_writes"], 3)
        self.assertEqual(got["rwf_sync_writes"], 3)
        self.assertEqual(got["total"], 3)

    def test_io_uring_enter_submission_vs_wait_only(self):
        lines = [
            "5001 io_uring_setup(256, {flags=0}) = 5",
            # Wait-only completion reap (to_submit=0) must NOT count as a sync write.
            "5001 io_uring_enter(5, 0, 1, IORING_ENTER_GETEVENTS, NULL, 8) = 0",
            # Single SQE submission (e.g. O_DIRECT|O_DSYNC write or IORING_OP_FSYNC).
            "5001 io_uring_enter(5, 1, 1, IORING_ENTER_GETEVENTS, NULL, 8) = 1",
            # Batch of 2 SQEs submitted.
            "5001 io_uring_enter(5, 2, 1, IORING_ENTER_GETEVENTS, NULL, 8) = 2",
            # Interrupted / failed enter must NOT count.
            "5001 io_uring_enter(5, 1, 1, IORING_ENTER_GETEVENTS, NULL, 8) = -1 EINTR (Interrupted system call)",
        ]
        got = sync_trace.parse_strace_lines(lines)
        self.assertEqual(got["io_uring_enters"], 2)
        self.assertEqual(got["io_uring_submitted"], 3)
        self.assertEqual(got["total"], 3)

    def test_fd_close_and_reuse_and_quoted_path_safety(self):
        lines = [
            # Path name containing O_DSYNC must NOT trick flag detection!
            '6001 openat(AT_FDCWD, "/tmp/O_DSYNC_O_DIRECT_test/file", O_RDWR|O_CREAT, 0600) = 6',
            '6001 pwrite64(6, "plain", 5, 0) = 5',
            # Open O_DSYNC on fd 7, write once, close, reuse fd 7 for non-sync file, write again.
            '6001 openat(AT_FDCWD, "/tmp/journal", O_RDWR|O_DIRECT|O_DSYNC) = 7',
            '6001 pwrite64(7, "sync1", 4096, 0) = 4096',
            "6001 close(7) = 0",
            '6001 openat(AT_FDCWD, "/tmp/scratch", O_RDWR) = 7',
            '6001 pwrite64(7, "nosync", 4096, 0) = 4096',
            # Reuse via close_range.
            '6001 openat(AT_FDCWD, "/tmp/j2", O_RDWR|O_DSYNC) = 10',
            '6001 pwrite64(10, "sync2", 4096, 0) = 4096',
            "6001 close_range(10, 12, 0) = 0",
            '6001 openat(AT_FDCWD, "/tmp/tmp2", O_RDWR) = 10',
            '6001 pwrite64(10, "nosync2", 4096, 0) = 4096',
        ]
        got = sync_trace.parse_strace_lines(lines)
        self.assertEqual(got["dsync_writes"], 2)
        self.assertEqual(got["direct_dsync_writes"], 1)
        self.assertEqual(got["total"], 2)

    def test_multithreaded_unfinished_resumed_syscalls(self):
        lines = [
            '7001 openat(AT_FDCWD, "/tmp/j", O_RDWR|O_DIRECT|O_DSYNC <unfinished ...>',
            "7002 fdatasync(4 <unfinished ...>",
            "7001 <... openat resumed>) = 9",
            "7002 <... fdatasync resumed>) = 0",
            '7003 pwrite64(9, "\\x01", 4096, 0 <unfinished ...>',
            "7004 io_uring_enter(5, 1, 1, IORING_ENTER_GETEVENTS, NULL, 8 <unfinished ...>",
            "7003 <... pwrite64 resumed>) = 4096",
            "7004 <... io_uring_enter resumed>) = 1",
        ]
        got = sync_trace.parse_strace_lines(lines)
        self.assertEqual(got["sync_calls"], {"fdatasync": 1})
        self.assertEqual(got["dsync_writes"], 1)
        self.assertEqual(got["direct_dsync_writes"], 1)
        self.assertEqual(got["io_uring_submitted"], 1)
        self.assertEqual(got["total"], 3)

    def test_parse_strace_from_file_and_strace_argv(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "trace.log"
            log.write_text(
                '10 openat(AT_FDCWD, "/tmp/j", O_RDWR|O_DIRECT|O_DSYNC) = 5\n'
                '10 pwrite64(5, "x", 4096, 0) = 4096\n'
            )
            got = sync_trace.parse_strace(log)
            self.assertEqual(got["total"], 1)
            self.assertEqual(got["direct_dsync_writes"], 1)

        argv = sync_trace.strace_argv("/tmp/t.log", ["/bin/true"], seccomp_bpf=True)
        self.assertEqual(argv[0], "strace")
        self.assertIn("--seccomp-bpf", argv)
        trace_arg = next(a for a in argv if a.startswith("trace="))
        for required in ("openat", "open", "fcntl", "pwrite64", "pwritev2", "fsync", "fdatasync", "io_uring_enter"):
            self.assertIn(required, trace_arg)


class SyncBudgetTests(unittest.TestCase):
    def test_exact_one_sync_per_commit_passes(self):
        res = sync_trace.check_sync_budget(100, 100)
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["syncs_per_commit"], 1.0)

    def test_within_upper_bound_passes(self):
        res = sync_trace.check_sync_budget(125, 100, max_per_commit=1.25)
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "ok")

    def test_under_sync_zero_syncs_fails(self):
        res = sync_trace.check_sync_budget(0, 100)
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "under-sync")
        self.assertIn("under-sync", res["reason"])

    def test_under_sync_partial_fails(self):
        res = sync_trace.check_sync_budget(99, 100)
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "under-sync")

    def test_over_sync_two_per_commit_fails(self):
        # Catches the 2.00 vs 1.00 O_DSYNC write-amplification regression.
        res = sync_trace.check_sync_budget(200, 100)
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "over-sync")
        self.assertIn("2.00/commit > 1.25", res["reason"])

    def test_custom_upper_bound_budget(self):
        self.assertFalse(sync_trace.check_sync_budget(110, 100, max_per_commit=1.05)["ok"])
        self.assertTrue(sync_trace.check_sync_budget(110, 100, max_per_commit=1.15)["ok"])

    def test_unchecked_memory_arm_allows_zero_syncs(self):
        res = sync_trace.check_sync_budget(0, 100, require_sync=False)
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "unchecked")


if __name__ == "__main__":
    unittest.main()
