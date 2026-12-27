"""Count an engine's syncs and device writes, per phase, in a diagnostic run (METHOD.md §3).

One bpftrace process (through `sudo -n`) traces only the engine's cgroup, from before the
engine's first instruction to its exit, and prints one line per event with its
CLOCK_MONOTONIC time:

  S <ns> <syscall>    fdatasync, fsync, sync_file_range, msync, syncfs, sync entered
  D <ns>              one durable operation completed on ext4: an fsync, fdatasync or msync
                      that returned 0, or a write to an O_DSYNC/O_SYNC file (or with
                      RWF_DSYNC) that succeeded, whether by syscall or io_uring. A direct
                      synchronous write never enters ext4_sync_file, so counting entries
                      there misses it.
  U <ns> <opcode>     an io_uring SQE submitted (opcode 3 is IORING_OP_FSYNC)
  B <ns> <rwbs> <bytes>  a block request issued (rwbs: W write, S sync, F preflush, FUA)

`target/judge io-windows` cuts the events at the times run.py stamped on the engine's phase lines, so
every phase gets: file syncs (D), sync syscalls, io_uring fsyncs, io_uring submits, block write requests and
bytes, and block flush/FUA requests. Run it only in a diagnostic run, never a timed one
(BENCHMARKS-PLAN F3): tracing every block request costs time.

Limits, written in METHOD.md §3: the cgroup filter sees what the engine's own threads
(io_uring io-wq workers included) issue; writeback a kernel worker issues on the engine's
behalf is not attributed. On a drive whose volatile write cache is off (write through) the
kernel strips flush and FUA, so those columns read 0 for every engine and the sync syscall
and io_uring fsync columns are the comparable ones.

  target/judge io-windows EVENTS LINES   re-cut a saved trace (LINES: run.py's stamped stdout)
"""
import os
import signal
import subprocess
import time
from pathlib import Path

SYNC_CALLS = ["fdatasync", "fsync", "sync_file_range", "msync", "syncfs", "sync"]


# ki_flags 6 is IOCB_DSYNC | IOCB_SYNC, from the file's flags or the write's own. The sync a
# synchronous buffered write performs inside itself is not counted again: only an explicit
# call sets @explicit.
DURABLE = r"""
kfunc:io_write,kfunc:io_write_fixed /SCOPE/ { @ring[tid] = (uint64)args->req; }
kretfunc:io_write,kretfunc:io_write_fixed /@ring[tid]/ { delete(@ring[tid]); }
kfunc:ext4_file_write_iter /SCOPE && @ring[tid] && (args->iocb->ki_flags & 6)/ {
    @durable[@ring[tid]] = 1;
}
tracepoint:io_uring:io_uring_complete /@durable[(uint64)args->req]/ {
    if (args->res > 0) { printf("D %llu\n", nsecs); }
    delete(@durable[(uint64)args->req]);
}
kretfunc:ext4_file_write_iter /SCOPE && !@ring[tid] && (args->iocb->ki_flags & 6) && retval > 0/ {
    printf("D %llu\n", nsecs);
}
tracepoint:syscalls:sys_enter_fsync,tracepoint:syscalls:sys_enter_fdatasync,
tracepoint:syscalls:sys_enter_msync,kprobe:io_fsync /SCOPE/ { @explicit[tid] = 1; }
tracepoint:syscalls:sys_exit_fsync,tracepoint:syscalls:sys_exit_fdatasync,
tracepoint:syscalls:sys_exit_msync,kretprobe:io_fsync /@explicit[tid]/ { delete(@explicit[tid]); }
kretfunc:ext4_sync_file /@explicit[tid] && retval == 0/ { printf("D %llu\n", nsecs); }
END { clear(@ring); clear(@durable); clear(@explicit); }
"""


def script(cgroup):
    sel = f'/cgroup == cgroupid("{cgroup}")/'
    lines = ['BEGIN { printf("READY\\n"); }']
    for call in SYNC_CALLS:
        lines.append(f'tracepoint:syscalls:sys_enter_{call} {sel} '
                     f'{{ printf("S %llu {call}\\n", nsecs); }}')
    lines.append(DURABLE.replace("SCOPE", f'cgroup == cgroupid("{cgroup}")'))
    lines.append(f'tracepoint:io_uring:io_uring_submit_req {sel} '
                 '{ printf("U %llu %u\\n", nsecs, args->opcode); }')
    lines.append(f'tracepoint:block:block_rq_issue {sel} '
                 '{ printf("B %llu %s %u\\n", nsecs, args->rwbs, args->bytes); }')
    return "\n".join(lines) + "\n"


def stdout_probe(cgroup):
    return (f'tracepoint:syscalls:sys_enter_write /cgroup == cgroupid("{cgroup}") && args->fd == 1/ '
            '{ printf("W %llu %llu\\n", nsecs, args->count); }\n')


def stamp_lines(events, lines):
    """Sets each stdout line's `mono_ns` to the engine's own write of it. The time run.py reads
    a line is later by however long it waited for a CPU, which moves syncs into the phase before."""
    writes = [tuple(map(int, l.split()[1:])) for l in Path(events).read_text(errors="replace").splitlines()
              if l.startswith("W ")]
    sizes = [len(l["line"].encode()) + 1 for l in lines]
    if sum(n for _, n in writes) != sum(sizes):
        raise RuntimeError(f"traced stdout writes {[n for _, n in writes]} do not add up to "
                           f"the engine's output {sizes}")
    end = written = at = 0
    pending = iter(writes)
    for line, size in zip(lines, sizes):
        end += size
        while written < end:
            at, n = next(pending)
            written += n
        line["mono_ns"] = at


def cgroup_of(pid):
    for line in Path(f"/proc/{pid}/cgroup").read_text().splitlines():
        if line.startswith("0::"):
            return "/sys/fs/cgroup" + line[3:]
    raise RuntimeError(f"pid {pid} has no cgroup v2 path")


class Tracer:
    """A running bpftrace on one cgroup. Start before releasing the engine; stop after it exits."""

    def __init__(self, cgroup, out_path, extra_script="", *, program=script):
        self.out_path = Path(out_path)
        self.script_path = self.out_path.with_suffix(".bt")
        # `stop` fires this probe and waits to read it back, which shows the trace is drained.
        end = (f"tracepoint:syscalls:sys_enter_sched_yield /pid == {os.getpid()}/ "
               '{ printf("E %llu\\n", nsecs); }\n')
        self.script_path.write_text(program(cgroup) + extra_script + end)
        self.log = open(self.out_path.with_suffix(".log"), "w")
        # bpftrace's -o file is flushed only at exit; its line-buffered stdout is not.
        self.out = open(self.out_path, "w")
        self.proc = subprocess.Popen(
            ["sudo", "-n", "bpftrace", "-q", "--no-warnings", "-B", "none", str(self.script_path)],
            stdout=self.out, stderr=self.log)
        deadline = time.monotonic() + 60
        while True:
            if self.out_path.exists() and "READY" in self.out_path.read_text(errors="replace")[:64]:
                return
            if self.proc.poll() is not None:
                raise RuntimeError(f"bpftrace exited: see {self.log.name}")
            if time.monotonic() > deadline:
                self.close()
                raise RuntimeError("bpftrace did not attach within 60 s")
            time.sleep(0.05)

    def drain(self):
        # bpftrace drops what it has not yet read when it is told to stop, so on a busy host the
        # last events of a run would be missing.
        os.sched_yield()
        deadline = time.monotonic() + 60
        with open(self.out_path, "rb") as f:
            tail = b""
            while b"\nE " not in tail:
                if self.proc.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError(f"the trace was not drained: see {self.log.name}")
                more = f.read()
                tail = tail[-2:] + more
                if not more:
                    time.sleep(0.005)
        if "lost" in Path(self.log.name).read_text(errors="replace").lower():
            raise RuntimeError(f"bpftrace lost events: see {self.log.name}")

    def stop(self):
        try:
            if self.proc.poll() is None:
                self.drain()
        finally:
            self.close()

    def close(self):
        # SIGINT to the sudo we started; sudo relays it to bpftrace, which flushes and exits.
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGINT)
            try:
                self.proc.wait(timeout=60)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
                self.proc.wait(timeout=30)
        self.log.close()
        self.out.close()
