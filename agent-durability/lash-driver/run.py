"""Measure one native Lash process. The child pauses only at procfs sample points."""
import argparse
import ctypes
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent.parent / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
import sync_trace  # noqa: E402

RESUME_MODES = ("resume", "resume-fresh", "resume-aged")
COHORTS = ("model", "tool", "summary", "warm", "approval", "kick", "other_effect")
FSYNCS = sync_trace.SYNC_CALLS


def process_time_ns(pid):
    clock = ctypes.c_int()
    error = ctypes.CDLL(None).clock_getcpuclockid(pid, ctypes.byref(clock))
    if error:
        raise OSError(error, os.strerror(error))
    return time.clock_gettime_ns(clock.value)


def usage(pid):
    io = {}
    for line in Path(f"/proc/{pid}/io").read_text().splitlines():
        key, value = line.split(":")
        io[key] = int(value)
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        key, _, value = line.partition(":")
        if key in ("VmRSS", "VmHWM"):
            io[key] = int(value.split()[0])
    return io


class Reopen:
    def __init__(self):
        self.times = {}
        self.samples = {}
        self.deadlines = {name: [] for name in COHORTS}
        self.closed_unix_ms = None
        self.open_unix_ms = None
        self.versions = None

    def io(self, point, acknowledgements):
        fields = self.samples[point]
        baseline = self.samples["before-open"]
        return dict(read_bytes=fields["read_bytes"] - baseline["read_bytes"],
                    write_bytes=fields["write_bytes"] - baseline["write_bytes"],
                    rchar=fields["rchar"] - baseline["rchar"] - acknowledgements)

    def report(self):
        times = self.times
        pause = times["bind_start"] - times["open_return"]
        elapsed = times["first_request"] - times["open_start"] - pause
        deadlines = {}
        for cohort, values in self.deadlines.items():
            deadlines[cohort] = dict(pending=len(values), due=sum(at <= self.open_unix_ms for at in values),
                                     earliest_unix_ms=min(values, default=None),
                                     latest_unix_ms=max(values, default=None))
        age = None if self.closed_unix_ms is None else self.open_unix_ms - self.closed_unix_ms
        if age is not None and age < 0:
            raise ValueError("wall clock moved backward between Store close and reopen")
        return dict(first_request_ms=elapsed / 1e6, image_age_ms=age,
                    image_closed_unix_ms=self.closed_unix_ms, open_unix_ms=self.open_unix_ms,
                    timestamps_mono_ns=times, sampler_pause_ns=pause,
                    io_at_open_return=self.io("open-return", 1),
                    io_at_first_request=self.io("model", 2),
                    commit_versions=self.versions, pending_deadlines=deadlines)


def cell(args):
    work = Path(args.work).resolve()
    work.mkdir(parents=True, exist_ok=True)
    mem = args.arm == "lash-mem"
    env = dict(line.split("=", 1) for line in (HERE.parent / "pins.env").read_text().splitlines())
    row = dict(harness="lash", arm=args.arm, version=env["LASH_SHA"], mode=args.mode,
               backend="memory" if mem else "hirsel-store", guarantee="none" if mem else "strict",
               layout="lash", transport="inproc", workload=args.workload, turns=args.turns)
    interval = 0 if args.workload == "W" else args.compact_every
    if interval:
        row["compact_every"] = interval
    native_mode = {"fsync": "run", "resume-fresh": "resume", "resume-aged": "resume"}.get(args.mode, args.mode)
    command = [str(HERE / "bin/lash-driver"), args.arm, native_mode, str(args.turns), str(interval)]
    durations = []
    scheduled_compactions = automatic_compactions = 0
    compact_ns = 0
    requests = reads = overflows = max_tokens = completed = 0
    samples = {}
    cold, warm = Reopen(), Reopen()
    cold.closed_unix_ms = args.image_closed_unix_ms
    reopen = cold
    with tempfile.TemporaryDirectory() as scratch:
        trace = Path(scratch) / "fsync-counts"
        if args.mode == "fsync":
            command = sync_trace.strace_argv(trace, command)
        before_exec = time.monotonic_ns()
        with subprocess.Popen(command, cwd=work, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
            try:
                for line in proc.stdout:
                    tag, *values = line.split()
                    nums = [int(x) for x in values]
                    if tag == "ready":
                        main, ready = nums
                        row["main_to_ready_ms"] = (ready - main) / 1e6
                        row["exec_to_ready_ms"] = (time.monotonic_ns() - before_exec) / 1e6
                        if native_mode == "resume":
                            reopen.times["ready"] = ready
                            continue
                    if tag == "before-warm":
                        reopen = warm
                        reopen.closed_unix_ms, = nums
                    if tag in ("ready", "closed", "empty", "held", "before-cold", "before-warm",
                               "end-loop", "model", "open-return"):
                        if args.mode != "fsync":
                            snap = usage(proc.pid)
                            if tag in ("ready", "end-loop"):
                                snap["cpu_ns"] = process_time_ns(proc.pid)
                            if tag == "end-loop":
                                row["loop_s"] = nums[0] / 1e9
                                row["loop_cpu_s"] = (snap["cpu_ns"] - samples["ready"]["cpu_ns"]) / 1e9
                                row["turn_cpu_ms"] = row["loop_cpu_s"] * 1000 / args.turns
                            if tag in ("before-cold", "before-warm"):
                                reopen.samples["before-open"] = snap
                            if tag == "open-return":
                                reopen.times["open_return"], = nums
                                reopen.samples[tag] = snap
                            if tag == "model":
                                reopen.samples.setdefault(tag, snap)
                            if tag == "closed" and native_mode == "run":
                                row["image_closed_unix_ms"], row["closed_commit_version"] = nums
                            samples[tag] = snap
                        proc.stdin.write("1")
                        proc.stdin.flush()
                    elif tag in ("bind-start", "bind-return", "warm-ready"):
                        name = {"bind-start": "bind_start", "bind-return": "bind_return", "warm-ready": "ready"}[tag]
                        reopen.times[name], = nums
                    elif tag == "versions":
                        opened, after = nums
                        reopen.versions = dict(opened=opened, after_turn=after)
                    elif tag == "deadline":
                        cohort, at = nums
                        reopen.deadlines[COHORTS[cohort]].append(at)
                    elif tag == "turn":
                        t, elapsed, calls, tools, tokens, overflow, summaries = nums
                        if t != len(durations):
                            raise ValueError(f"unexpected turn {t}")
                        durations.append(elapsed / 1e6)
                        completed += int((calls, tools, overflow) == (2 + summaries, 1, 0))
                        automatic_compactions += summaries
                        requests += calls
                        reads += tools
                        overflows += overflow
                        max_tokens = max(max_tokens, tokens)
                    elif tag == "compact":
                        _, elapsed, summaries, tokens, overflow = nums
                        compact_ns += elapsed
                        scheduled_compactions += summaries
                        requests += summaries
                        overflows += overflow
                        max_tokens = max(max_tokens, tokens)
                    elif tag in ("cold", "warm"):
                        start, at, calls, tools, summaries, overflow, reopen.open_unix_ms = nums
                        if (calls, tools, overflow) != (2 + summaries, 1, 0):
                            raise ValueError(f"{tag} resume did not run one tool round")
                        reopen.times.update(open_start=start, first_request=at)
                    else:
                        raise ValueError(f"unexpected native output: {line.rstrip()}")
            finally:
                proc.stdin.close()
            status = proc.wait()
        if native_mode == "run":
            compactions = scheduled_compactions + automatic_compactions
            row.update(compactions=compactions, scheduled_compactions=scheduled_compactions,
                       automatic_compactions=automatic_compactions, scheduled_compaction_ms_total=compact_ns / 1e6,
                       model_requests=requests, overflows=overflows, max_input_tokens=max_tokens,
                       tool_calls=reads, turns_observed=len(durations), turns_completed=completed)
            if not automatic_compactions:
                row["compaction_ms_total"] = compact_ns / 1e6
        if native_mode == "run" and (len(durations) != args.turns or overflows):
            row.pop("turn_cpu_ms", None)
        if args.mode == "fsync":
            counts = sync_trace.parse_strace(trace)
            row["fsyncs"] = counts["total"]
            row["sync_breakdown"] = counts
            row["fsync_source"] = "strace -f (" + ",".join(sync_trace.TRACE_SYSCALLS) + ")"
            commits = args.turns + (scheduled_compactions + automatic_compactions)
            row["sync_budget"] = sync_trace.check_sync_budget(
                counts["total"],
                commits,
                min_per_commit=getattr(args, "min_syncs_per_commit", sync_trace.DEFAULT_MIN_SYNCS_PER_COMMIT),
                max_per_commit=getattr(args, "max_syncs_per_commit", sync_trace.DEFAULT_MAX_SYNCS_PER_COMMIT),
                require_sync=not mem,
            )
        if "closed" in samples:
            end = samples["closed"]
            row.update(peak_rss_mb=end["VmHWM"] / 1024, write_bytes=end["write_bytes"])
        if status:
            return dict(row, dnf=True, reason=f"native exit {status}")
        if native_mode == "run":
            if (completed, reads, requests, overflows) != (args.turns, args.turns, 2 * args.turns + compactions, 0):
                return dict(row, dnf=True, reason="context overflow" if overflows else "incomplete turn or tool round")
            if interval and scheduled_compactions != (args.turns - 1) // interval:
                return dict(row, dnf=True, reason="missing scheduled compaction")
            if args.mode == "fsync" and not mem and not row["sync_budget"]["ok"]:
                return dict(row, dnf=True, reason=row["sync_budget"]["reason"])
            ordered = sorted(durations)
            row.update(turn_ms_mean=statistics.mean(durations), turn_ms_p50=ordered[math.ceil(.5 * len(ordered)) - 1],
                       turn_ms_p99=ordered[math.ceil(.99 * len(ordered)) - 1],
                       semantic_payload_bytes=1700 * args.turns + 600 * compactions,
                       raw_payload_bytes=4750 + 480 * args.turns + 350 * compactions,
                       disk_bytes_after_close=sum(p.stat().st_size for p in work.rglob("*") if p.is_file()))
        if args.mode == "run":
            row["ready_rss_mb"] = samples["ready"]["VmRSS"] / 1024
            if mem and (row["write_bytes"] or row["disk_bytes_after_close"]):
                return dict(row, dnf=True, reason="memory arm wrote persistent data")
        if args.mode == "idle":
            row["idle_kib_per_session"] = (samples["held"]["VmRSS"] - samples["empty"]["VmRSS"]) / 1000
            row["idle_sessions"] = 1000
        if native_mode == "resume":
            cold_report, warm_report = cold.report(), warm.report()
            row.update(resume_ms=cold_report["first_request_ms"], resume_warm_ms=warm_report["first_request_ms"],
                       resume_read_bytes=cold_report["io_at_first_request"]["read_bytes"],
                       resume_rchar=cold_report["io_at_first_request"]["rchar"],
                       resume_warm_read_bytes=warm_report["io_at_first_request"]["read_bytes"],
                       cold_reopen=cold_report, warm_reopen=warm_report)
            # Keep the original ready clocks comparable with runs before the open-return pause.
            for field in ("main_to_ready_ms", "exec_to_ready_ms"):
                row[field] -= cold_report["sampler_pause_ns"] / 1e6
        if args.mode == "run" and mem:
            row["rows_written"] = 0
    return row


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--arm", choices=("lash-mem", "lash-store-strict"), required=True)
    parser.add_argument("--mode", choices=("run", *RESUME_MODES, "idle", "fsync", "start"), required=True)
    parser.add_argument("--turns", type=int, required=True)
    parser.add_argument("--workload", choices=("W", "compact"), default="W")
    parser.add_argument("--compact-every", type=int, default=200)
    parser.add_argument("--work", required=True)
    parser.add_argument("--image-closed-unix-ms", type=int)
    parser.add_argument("--min-syncs-per-commit", type=float, default=sync_trace.DEFAULT_MIN_SYNCS_PER_COMMIT)
    parser.add_argument("--max-syncs-per-commit", type=float, default=sync_trace.DEFAULT_MAX_SYNCS_PER_COMMIT)
    print(json.dumps(cell(parser.parse_args())))
