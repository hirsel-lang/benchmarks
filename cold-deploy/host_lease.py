#!/usr/bin/env python3
"""Host lease, CPU shielding, OS page-cache telemetry, and guaranteed restoration.

Implements the host measurement rules in the host measurement guide
and §5 Machine of the cold-deploy qualification brief:
- Reference host: Ryzen 9 5950X, shielded CPUs 16-17, HIRSEL_JOBS=2.
- Serializes timed runs via flock -x /tmp/hirsel-ccd0.lock (local-shield mode)
  or flock -x /tmp/benchmark-box.lock + kiln-executor.service stop/start (bazelbox-drain mode).
- Builds and fixture setup run strictly OUTSIDE the timed lock.
- Restores host state (shield / executor / lock) unconditionally on all exits,
  including SIGINT, SIGTERM, and SIGHUP.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import os
from pathlib import Path
import platform
import re
import signal
import socket
import subprocess
import time
from typing import Iterator


REFERENCE_CPU_SUBSTRING = "Ryzen 9 5950X"
REFERENCE_CPUSET = "16-17"
REFERENCE_JOBS = 2

LOCAL_TIMING_LOCK = Path("/tmp/hirsel-ccd0.lock")
BAZELBOX_LOCK = Path("/tmp/benchmark-box.lock")
KILN_EXECUTOR_UNIT = "kiln-executor.service"
BAZELBOX_MAX_DRAIN_SECONDS = 20 * 60

VALID_HOST_MODES = ("local-shield", "bazelbox-drain", "none")
SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


class HostLeaseError(RuntimeError):
    """Raised when host serialization, shielding, drain, or restoration fails."""


def read_cpu_model(proc_cpuinfo: Path = Path("/proc/cpuinfo")) -> str:
    try:
        for line in proc_cpuinfo.read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "unknown"


def is_reference_cpu(cpu_model: str) -> bool:
    return REFERENCE_CPU_SUBSTRING.lower() in cpu_model.lower()


def read_os_page_cache_conditions(
    *,
    proc_root: Path = Path("/proc"),
    drop_caches_attempted: bool = False,
) -> dict[str, object]:
    """Capture ordinary OS page-cache, loadavg, and PSI conditions for the receipt."""
    meminfo: dict[str, int] = {}
    wanted = (
        "MemTotal", "MemFree", "MemAvailable", "Buffers", "Cached",
        "Active(file)", "Inactive(file)", "Dirty", "Writeback", "SwapTotal", "SwapFree",
    )
    mem_path = proc_root / "meminfo"
    if mem_path.exists():
        for line in mem_path.read_text().splitlines():
            key, _, rest = line.partition(":")
            if key in wanted:
                toks = rest.split()
                if toks and toks[0].isdigit():
                    meminfo[key] = int(toks[0])

    loadavg: list[float] = []
    load_path = proc_root / "loadavg"
    if load_path.exists():
        toks = load_path.read_text().split()
        loadavg = [float(x) for x in toks[:3]]
    else:
        try:
            loadavg = [round(x, 3) for x in os.getloadavg()]
        except OSError:
            loadavg = []

    psi: dict[str, dict[str, str]] = {}
    for resource in ("cpu", "memory", "io"):
        psi_path = proc_root / "pressure" / resource
        if psi_path.exists():
            lines = psi_path.read_text(errors="replace").splitlines()
            parsed: dict[str, str] = {}
            for line in lines:
                kind, _, rest = line.partition(" ")
                if kind in ("some", "full"):
                    parsed[kind] = rest.strip()
            if parsed:
                psi[resource] = parsed

    return {
        "captured_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "drop_caches_attempted": bool(drop_caches_attempted),
        "state": "dropped" if drop_caches_attempted else "ordinary_os_page_cache",
        "meminfo_kib": meminfo,
        "loadavg": loadavg,
        "psi": psi,
    }


def collect_machine_info(
    *,
    cpuset: str = REFERENCE_CPUSET,
    jobs: int = REFERENCE_JOBS,
    host_lease_info: dict[str, object] | None = None,
) -> dict[str, object]:
    cpu_model = read_cpu_model()
    return {
        "hostname": socket.gethostname().split(".")[0],
        "cpu_model": cpu_model,
        "reference_cpu_model": REFERENCE_CPU_SUBSTRING,
        "is_reference_host": is_reference_cpu(cpu_model),
        "cpus_total": os.cpu_count() or 0,
        "cpuset": cpuset,
        "jobs": int(jobs),
        "kernel": platform.release(),
        "host_lease": host_lease_info or {
            "mode": "none",
            "lock_path": None,
            "lock_acquired": False,
            "restored": True,
        },
    }


def validate_cpuset_spec(cpuset: str, *, cpu_count: int | None = None) -> list[int]:
    """Parse and validate a Linux cpuset range string like '16-17'."""
    total = os.cpu_count() if cpu_count is None else cpu_count
    cpus: set[int] = set()
    for part in cpuset.split(","):
        part = part.strip()
        if not part:
            raise HostLeaseError(f"empty CPU range element in {cpuset!r}")
        if "-" in part:
            left, right = part.split("-", 1)
            if not (left.isdigit() and right.isdigit()):
                raise HostLeaseError(f"invalid CPU range {part!r}")
            first, last = int(left), int(right)
            if first > last:
                raise HostLeaseError(f"reversed CPU range {part!r}")
            cpus.update(range(first, last + 1))
        else:
            if not part.isdigit():
                raise HostLeaseError(f"invalid CPU id {part!r}")
            cpus.add(int(part))
    if not cpus:
        raise HostLeaseError(f"empty cpuset {cpuset!r}")
    if total is not None and any(c < 0 or c >= total for c in cpus):
        raise HostLeaseError(f"cpuset {cpuset!r} out of range for {total} CPUs")
    return sorted(cpus)


def _run_cmd(argv: list[str], *, timeout: int = 30, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, text=True, capture_output=True, timeout=timeout, check=check)


@dataclass
class HostLeaseResult:
    mode: str
    lock_path: str | None
    lock_acquired: bool
    lock_wait_s: float
    load1_before: float
    shield_script: str | None
    executor_stopped: bool
    restored: bool
    restore_active_state: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "mode": self.mode,
            "lock_path": self.lock_path,
            "lock_acquired": self.lock_acquired,
            "lock_wait_s": round(self.lock_wait_s, 4),
            "load1_before": round(self.load1_before, 3),
            "shield_script": self.shield_script,
            "executor_stopped": self.executor_stopped,
            "restored": self.restored,
            "restore_active_state": self.restore_active_state,
        }


@contextmanager
def acquire_host_lease(
    mode: str = "local-shield",
    *,
    lock_path: Path | None = None,
    timing_shield_script: Path | None = None,
    run_cmd=_run_cmd,
    max_load1: float | None = None,
) -> Iterator[HostLeaseResult]:
    """Acquire timed-run host serialization and guarantee restoration on all exits.

    Modes:
    - 'local-shield': flock -x /tmp/hirsel-ccd0.lock (per measuring.md on turbo/reference host).
      Does not mutate system slices directly unless invoked through timing_shield.py; records
      lock contention and verifies restoration on exit.
    - 'bazelbox-drain': flock -x /tmp/benchmark-box.lock, stops kiln-executor.service,
      checks load1 < 1 (when max_load1 set or default 1.0), and unconditionally restarts
      kiln-executor.service + verifies `systemctl is-active kiln-executor.service` on exit.
    - 'none': no lock or system service changes (unit/dry testing only).
    """
    if mode not in VALID_HOST_MODES:
        raise HostLeaseError(f"unsupported host lease mode {mode!r}; expected one of {VALID_HOST_MODES}")

    if mode == "none":
        l1 = os.getloadavg()[0] if hasattr(os, "getloadavg") else 0.0
        yield HostLeaseResult(
            mode="none",
            lock_path=None,
            lock_acquired=False,
            lock_wait_s=0.0,
            load1_before=l1,
            shield_script=None,
            executor_stopped=False,
            restored=True,
        )
        return

    chosen_lock = lock_path or (LOCAL_TIMING_LOCK if mode == "local-shield" else BAZELBOX_LOCK)
    chosen_lock.parent.mkdir(parents=True, exist_ok=True)

    prev_handlers: dict[int, object] = {}

    def _on_signal(signum: int, _frame: object) -> None:
        raise SystemExit(128 + signum)

    for sig in SIGNALS:
        prev_handlers[sig] = signal.signal(sig, _on_signal)

    lock_fd = None
    executor_stopped = False
    result = HostLeaseResult(
        mode=mode,
        lock_path=str(chosen_lock),
        lock_acquired=False,
        lock_wait_s=0.0,
        load1_before=0.0,
        shield_script=str(timing_shield_script) if timing_shield_script else None,
        executor_stopped=False,
        restored=False,
    )
    try:
        t0 = time.monotonic()
        lock_fd = chosen_lock.open("a+")
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX)
        result.lock_wait_s = time.monotonic() - t0
        result.lock_acquired = True

        if mode == "bazelbox-drain":
            run_cmd(["sudo", "-n", "systemctl", "stop", KILN_EXECUTOR_UNIT], timeout=60, check=True)
            executor_stopped = True
            result.executor_stopped = True
            l1 = os.getloadavg()[0]
            result.load1_before = l1
            threshold = 1.0 if max_load1 is None else max_load1
            if l1 >= threshold:
                raise HostLeaseError(f"host load1 {l1:.2f} >= {threshold:.2f} after executor drain")
        else:
            result.load1_before = os.getloadavg()[0] if hasattr(os, "getloadavg") else 0.0

        yield result
    finally:
        # Defer termination signals while restoring host state and releasing the lock.
        for sig in SIGNALS:
            signal.signal(sig, signal.SIG_IGN)
        restore_error: Exception | None = None
        try:
            if executor_stopped:
                try:
                    run_cmd(["sudo", "-n", "systemctl", "start", KILN_EXECUTOR_UNIT], timeout=60, check=True)
                    active = run_cmd(
                        ["systemctl", "is-active", KILN_EXECUTOR_UNIT], timeout=15, check=False
                    )
                    state = active.stdout.strip()
                    result.restore_active_state = state
                    result.restored = (active.returncode == 0 and state == "active")
                    if not result.restored:
                        restore_error = HostLeaseError(
                            f"{KILN_EXECUTOR_UNIT} did not return active after restore (state={state!r})"
                        )
                except Exception as err:  # noqa: BLE001
                    result.restored = False
                    restore_error = HostLeaseError(f"failed to restore {KILN_EXECUTOR_UNIT}: {err}")
            else:
                result.restored = True
        finally:
            if lock_fd is not None:
                try:
                    fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
                finally:
                    lock_fd.close()
            for sig, handler in prev_handlers.items():
                signal.signal(sig, handler)
        if restore_error is not None:
            raise restore_error


def wrap_with_timing_shield(
    cmd: list[str],
    *,
    timing_shield_script: Path | None,
    cpuset: str = REFERENCE_CPUSET,
    jobs: int = REFERENCE_JOBS,
) -> list[str]:
    """Wrap command with timing_shield.py run if provided, otherwise direct taskset."""
    validate_cpuset_spec(cpuset)
    inner = ["taskset", "-c", cpuset, *[str(c) for c in cmd]]
    if timing_shield_script is not None and Path(timing_shield_script).is_file():
        return ["python3", str(Path(timing_shield_script).resolve()), "run", "--", *inner]
    return inner


def build_reference_env(base_env: dict[str, str], *, jobs: int = REFERENCE_JOBS) -> dict[str, str]:
    """Return a clean environment enforcing HIRSEL_JOBS and stripping warm/remote cache overrides."""
    env = dict(base_env)
    env["HIRSEL_JOBS"] = str(jobs)
    for forbidden in (
        "HIRSEL_REMOTE_CACHE",
        "HIRSEL_PREWARM",
        "HIRSEL_SIDELOAD_MODULES",
        "HIRSEL_TRACE_REQUEST_PHASES",
        "HIRSEL_WAKE_PHASES",
    ):
        env.pop(forbidden, None)
    return env


def parse_gnu_time_seconds(text: str) -> float | None:
    """Parse elapsed wall-clock seconds from `/usr/bin/time -v` output."""
    m = re.search(r"Elapsed \(wall clock\) time.*?:\s*(?:(\d+):)?(\d+):(\d+(?:\.\d+)?)", text)
    if not m:
        return None
    hours = int(m.group(1) or 0)
    minutes = int(m.group(2))
    seconds = float(m.group(3))
    return hours * 3600.0 + minutes * 60.0 + seconds
