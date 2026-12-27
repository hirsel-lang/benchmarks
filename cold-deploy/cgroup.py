#!/usr/bin/env python3
"""Single aggregate 2 GiB cgroup v2 parent enforcement for cold-deploy qualification.

Enforces §5 Memory of the cold-deploy qualification brief:
- All deployment participants (CLI, compiler services, host, launcher, children,
  inspector, serving processes) execute under ONE fresh cgroup v2 parent with
  memory.max=2147483648 (2 GiB) and memory.swap.max=0.
- Verifies ancestry and effective limits before any participant can do work.
- Captures aggregate memory.peak and memory.events deltas through smoke.
- Rejects escaping scopes/PIDs, OOMs, kills, missing evidence, and max-of-peaks.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Iterable


GIB = 1 << 30
QUALIFICATION_MEMORY_MAX_BYTES = 2 * GIB  # 2,147,483,648 bytes
QUALIFICATION_SWAP_MAX_BYTES = 0

CGROUP_ROOT = Path("/sys/fs/cgroup")
PROC_ROOT = Path("/proc")
SCRIPT_PATH = Path(__file__).resolve()

ENV_PARENT_CGROUP = "HIRSEL_COLD_DEPLOY_PARENT_CGROUP"
ENV_PARENT_SLICE = "HIRSEL_COLD_DEPLOY_PARENT_SLICE"
ENV_MEMORY_MAX = "HIRSEL_COLD_DEPLOY_MEMORY_MAX_BYTES"
ENV_SWAP_MAX = "HIRSEL_COLD_DEPLOY_SWAP_MAX_BYTES"

MEASUREMENT_METHOD_AGGREGATE = "cgroup_v2_parent_aggregate"
MEMORY_EVENT_KEYS = ("low", "high", "max", "oom", "oom_kill", "oom_group_kill")
FATAL_MEMORY_EVENTS = ("oom", "oom_kill", "oom_group_kill")


class CgroupPolicyError(RuntimeError):
    """Raised when cgroup v2 parent setup, ancestry, limit, or evidence fails closed."""


@dataclass(frozen=True)
class CgroupPolicy:
    memory_max_bytes: int = QUALIFICATION_MEMORY_MAX_BYTES
    swap_max_bytes: int = QUALIFICATION_SWAP_MAX_BYTES
    parent_slice: str | None = None
    parent_cgroup: Path | None = None

    def validate(self) -> None:
        if self.memory_max_bytes <= 0 or self.memory_max_bytes > QUALIFICATION_MEMORY_MAX_BYTES:
            raise CgroupPolicyError(
                f"parent memory.max {self.memory_max_bytes} outside (0, {QUALIFICATION_MEMORY_MAX_BYTES}]"
            )
        if self.swap_max_bytes != QUALIFICATION_SWAP_MAX_BYTES:
            raise CgroupPolicyError(
                f"parent memory.swap.max must be {QUALIFICATION_SWAP_MAX_BYTES}, got {self.swap_max_bytes}"
            )


def process_cgroup(
    pid: int | str = "self",
    *,
    cgroup_root: Path = CGROUP_ROOT,
    proc_root: Path = PROC_ROOT,
) -> Path:
    """Resolve the unified cgroup v2 path for a PID."""
    path = Path(proc_root) / str(pid) / "cgroup"
    try:
        lines = path.read_text().splitlines()
    except OSError as err:
        raise CgroupPolicyError(f"cannot read {path}: {err}") from err
    for line in lines:
        if line.startswith("0::"):
            rel = line.split("::", 1)[1].lstrip("/")
            return (Path(cgroup_root).resolve() / rel).resolve()
    raise CgroupPolicyError(f"{path} has no unified cgroup v2 entry")


def read_limit_bytes(path: Path) -> int | None:
    """Read a cgroup v2 integer limit file; returns None for 'max'."""
    try:
        raw = Path(path).read_text().strip()
    except OSError as err:
        raise CgroupPolicyError(f"cannot read cgroup limit {path}: {err}") from err
    if raw == "max":
        return None
    if not raw.isdigit():
        raise CgroupPolicyError(f"malformed cgroup limit {raw!r} in {path}")
    return int(raw)


def effective_cgroup_limits(
    cgroup: Path,
    *,
    cgroup_root: Path = CGROUP_ROOT,
) -> tuple[int | None, int | None]:
    """Walk from cgroup up to cgroup_root and return (effective_memory_max, effective_swap_max)."""
    root = Path(cgroup_root).resolve()
    cur = Path(cgroup).resolve()
    try:
        cur.relative_to(root)
    except ValueError as err:
        raise CgroupPolicyError(f"cgroup {cur} is outside cgroup root {root}") from err
    eff_mem: int | None = None
    eff_swap: int | None = None
    while True:
        mf = cur / "memory.max"
        if mf.exists():
            val = read_limit_bytes(mf)
            if val is not None:
                eff_mem = val if eff_mem is None else min(eff_mem, val)
        sf = cur / "memory.swap.max"
        if sf.exists():
            val = read_limit_bytes(sf)
            if val is not None:
                eff_swap = val if eff_swap is None else min(eff_swap, val)
        if cur == root or cur.parent == cur:
            break
        cur = cur.parent
    return eff_mem, eff_swap


def read_memory_peak(cgroup: Path) -> int:
    """Read aggregate memory.peak in bytes from a cgroup v2 parent."""
    peak_file = Path(cgroup) / "memory.peak"
    try:
        raw = peak_file.read_text().strip()
    except OSError as err:
        raise CgroupPolicyError(f"cannot read aggregate {peak_file}: {err}") from err
    if not raw.isdigit():
        raise CgroupPolicyError(f"malformed memory.peak {raw!r} in {peak_file}")
    return int(raw)


def read_memory_current(cgroup: Path) -> int | None:
    cur_file = Path(cgroup) / "memory.current"
    if not cur_file.exists():
        return None
    raw = cur_file.read_text().strip()
    return int(raw) if raw.isdigit() else None


def read_memory_events(cgroup: Path) -> dict[str, int]:
    """Read memory.events from a cgroup v2 directory."""
    events_file = Path(cgroup) / "memory.events"
    try:
        text = events_file.read_text()
    except OSError as err:
        raise CgroupPolicyError(f"cannot read {events_file}: {err}") from err
    parsed: dict[str, int] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].isdigit():
            parsed[parts[0]] = int(parts[1])
    missing = [k for k in ("max", "oom", "oom_kill") if k not in parsed]
    if missing:
        raise CgroupPolicyError(f"{events_file} missing required keys: {', '.join(missing)}")
    return {k: parsed.get(k, 0) for k in MEMORY_EVENT_KEYS}


def diff_memory_events(before: dict[str, int], after: dict[str, int]) -> dict[str, int]:
    """Compute non-negative deltas between pre-run and post-smoke memory.events."""
    deltas: dict[str, int] = {}
    for key in MEMORY_EVENT_KEYS:
        b = int(before.get(key, 0))
        a = int(after.get(key, 0))
        if a < b:
            raise CgroupPolicyError(
                f"memory.events counter {key!r} decreased ({b} -> {a}); cgroup was reset or replaced"
            )
        deltas[key] = a - b
    return deltas


def is_descendant(cgroup: Path, parent_cgroup: Path, *, allow_equal: bool = True) -> bool:
    cg = Path(cgroup).resolve()
    parent = Path(parent_cgroup).resolve()
    try:
        rel = cg.relative_to(parent)
    except ValueError:
        return False
    if not allow_equal and rel == Path("."):
        return False
    return True


def verify_parent_cgroup(
    cgroup: Path,
    *,
    max_memory_bytes: int = QUALIFICATION_MEMORY_MAX_BYTES,
    max_swap_bytes: int = QUALIFICATION_SWAP_MAX_BYTES,
    parent_cgroup: Path | None = None,
    parent_slice: str | None = None,
    require_strict_descendant: bool = False,
    cgroup_root: Path = CGROUP_ROOT,
) -> dict[str, object]:
    """Verify cgroup ancestry and effective limits fail-closed before work starts."""
    cg = Path(cgroup).resolve()
    root = Path(cgroup_root).resolve()
    if not cg.exists():
        raise CgroupPolicyError(f"cgroup directory does not exist: {cg}")

    resolved_parent: Path | None = None
    if parent_cgroup is not None:
        resolved_parent = Path(parent_cgroup).resolve()
        if not is_descendant(cg, resolved_parent, allow_equal=not require_strict_descendant):
            raise CgroupPolicyError(f"cgroup {cg} escaped parent cgroup {resolved_parent}")

    if parent_slice is not None:
        matches = [p for p in (cg, *cg.parents) if p.name == parent_slice]
        if not matches:
            raise CgroupPolicyError(f"cgroup {cg} escaped parent slice {parent_slice}")
        if resolved_parent is None:
            resolved_parent = matches[0]
        elif resolved_parent.name != parent_slice:
            raise CgroupPolicyError(
                f"parent cgroup {resolved_parent} disagrees with parent slice {parent_slice}"
            )

    eff_mem, eff_swap = effective_cgroup_limits(cg, cgroup_root=root)
    if eff_mem is None or eff_mem > max_memory_bytes:
        raise CgroupPolicyError(
            f"effective memory.max {eff_mem} exceeds approved cap {max_memory_bytes} in {cg}"
        )
    if eff_swap is None or eff_swap > max_swap_bytes:
        raise CgroupPolicyError(
            f"effective memory.swap.max {eff_swap} exceeds approved cap {max_swap_bytes} in {cg}"
        )

    parent_eff_mem = eff_mem
    parent_eff_swap = eff_swap
    if resolved_parent is not None and resolved_parent != cg:
        parent_eff_mem, parent_eff_swap = effective_cgroup_limits(resolved_parent, cgroup_root=root)
        if parent_eff_mem is None or parent_eff_mem > max_memory_bytes:
            raise CgroupPolicyError(
                f"parent memory.max {parent_eff_mem} exceeds cap {max_memory_bytes} in {resolved_parent}"
            )
        if parent_eff_swap is None or parent_eff_swap > max_swap_bytes:
            raise CgroupPolicyError(
                f"parent memory.swap.max {parent_eff_swap} exceeds cap {max_swap_bytes} in {resolved_parent}"
            )

    return {
        "cgroup": str(cg),
        "parent_cgroup": str(resolved_parent or cg),
        "effective_memory_max_bytes": eff_mem,
        "effective_swap_max_bytes": eff_swap,
        "parent_effective_memory_max_bytes": parent_eff_mem,
        "parent_effective_swap_max_bytes": parent_eff_swap,
        "ancestry_verified": True,
        "limits_verified_before_work": True,
    }


def list_cgroup_pids(parent_cgroup: Path) -> set[int]:
    """Return all live PIDs anywhere under parent_cgroup."""
    pids: set[int] = set()
    root = Path(parent_cgroup).resolve()
    if not root.exists():
        return pids
    try:
        for procs in root.rglob("cgroup.procs"):
            try:
                for tok in procs.read_text().split():
                    if tok.isdigit():
                        pids.add(int(tok))
            except OSError:
                continue
    except OSError:
        return pids
    return pids


def detect_escaping_pids(
    parent_cgroup: Path,
    *,
    executable_prefixes: Iterable[Path] = (),
    run_dir: Path | None = None,
    cgroup_root: Path = CGROUP_ROOT,
    proc_root: Path = PROC_ROOT,
) -> list[dict[str, object]]:
    """Scan /proc for any participant matching executable_prefixes or run_dir outside parent_cgroup."""
    parent = Path(parent_cgroup).resolve()
    prefixes = [str(Path(p).resolve()) for p in executable_prefixes]
    run_str = str(Path(run_dir).resolve()) if run_dir is not None else None
    escapes: list[dict[str, object]] = []
    proc_base = Path(proc_root)
    if not proc_base.exists():
        return escapes

    for entry in proc_base.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        matched_reason = None
        exe_str = ""
        try:
            exe_str = os.readlink(entry / "exe")
        except OSError:
            pass
        if exe_str and any(exe_str == pref or exe_str.startswith(pref + "/") for pref in prefixes):
            matched_reason = "executable_prefix"
        cmdline_str = ""
        if matched_reason is None and run_str is not None:
            try:
                cmdline_str = (entry / "cmdline").read_bytes().decode(errors="replace")
            except OSError:
                cmdline_str = ""
            if run_str in cmdline_str:
                matched_reason = "run_dir_cmdline"
        if matched_reason is None:
            continue
        try:
            cg = process_cgroup(pid, cgroup_root=cgroup_root, proc_root=proc_base)
        except CgroupPolicyError:
            continue
        if not is_descendant(cg, parent, allow_equal=True):
            escapes.append({
                "pid": pid,
                "exe": exe_str,
                "cgroup": str(cg),
                "expected_parent": str(parent),
                "reason": matched_reason,
            })
    return escapes


def setup_systemd_parent_slice(
    slice_name: str,
    *,
    memory_max_bytes: int = QUALIFICATION_MEMORY_MAX_BYTES,
    swap_max_bytes: int = QUALIFICATION_SWAP_MAX_BYTES,
) -> None:
    """Configure a fresh user systemd slice with MemoryMax and MemorySwapMax=0."""
    subprocess.run(
        [
            "systemctl", "--user", "set-property", "--runtime", slice_name,
            f"MemoryMax={memory_max_bytes}",
            f"MemorySwapMax={swap_max_bytes}",
            "MemoryAccounting=yes",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )


def cleanup_systemd_unit(unit_name: str, *, revert: bool = False) -> None:
    """Best-effort cleanup of a transient systemd user scope or slice."""
    for cmd in (
        ["systemctl", "--user", "stop", "--no-block", unit_name],
        ["systemctl", "--user", "kill", "-s", "SIGKILL", unit_name],
    ):
        subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    if revert:
        subprocess.run(
            ["systemctl", "--user", "revert", unit_name],
            capture_output=True,
            text=True,
            timeout=15,
        )


def resolve_systemd_unit_cgroup(unit_name: str, *, cgroup_root: Path = CGROUP_ROOT) -> Path:
    """Resolve the cgroup v2 directory for a systemd user unit."""
    out = subprocess.check_output(
        ["systemctl", "--user", "show", "-p", "ControlGroup", "--value", unit_name],
        text=True,
        timeout=15,
    ).strip()
    if not out or out == "/":
        raise CgroupPolicyError(f"systemd unit {unit_name!r} has no ControlGroup")
    return (Path(cgroup_root).resolve() / out.lstrip("/")).resolve()


def build_parent_scope_cmd(
    target_cmd: list[str],
    *,
    slice_name: str,
    scope_unit: str,
    memory_max_bytes: int = QUALIFICATION_MEMORY_MAX_BYTES,
    swap_max_bytes: int = QUALIFICATION_SWAP_MAX_BYTES,
    cpuset: str | None = None,
    evidence_file: Path | None = None,
    cgroup_root: Path = CGROUP_ROOT,
) -> list[str]:
    """Wrap target_cmd inside one fresh systemd-run user scope under slice_name via _exec trampoline."""
    cfg = {
        "cgroup_root": str(cgroup_root),
        "max_memory_bytes": int(memory_max_bytes),
        "max_swap_bytes": int(swap_max_bytes),
        "parent_slice": slice_name,
        "evidence_file": str(evidence_file) if evidence_file else None,
        "require_strict_descendant": True,
    }
    trampoline = [sys.executable, str(SCRIPT_PATH), "_exec", json.dumps(cfg), *[str(a) for a in target_cmd]]
    cmd = [
        "systemd-run", "--user", "--scope", "--quiet",
        f"--slice={slice_name}",
        f"--unit={scope_unit}",
        "-p", f"MemoryMax={memory_max_bytes}",
        "-p", f"MemorySwapMax={swap_max_bytes}",
        "-p", "MemoryAccounting=yes",
        "--",
    ]
    if cpuset:
        cmd.extend(["taskset", "-c", cpuset])
    cmd.extend(trampoline)
    return cmd


def verify_trampoline_and_record(cfg: dict[str, object], *, proc_root: Path = PROC_ROOT) -> dict[str, object]:
    """Verify current process cgroup ancestry & limits before exec; optionally write evidence JSON."""
    root = Path(str(cfg["cgroup_root"]))
    cg = process_cgroup("self", cgroup_root=root, proc_root=proc_root)
    verified = verify_parent_cgroup(
        cg,
        max_memory_bytes=int(cfg["max_memory_bytes"]),
        max_swap_bytes=int(cfg["max_swap_bytes"]),
        parent_cgroup=Path(str(cfg["parent_cgroup"])) if cfg.get("parent_cgroup") else None,
        parent_slice=str(cfg["parent_slice"]) if cfg.get("parent_slice") else None,
        require_strict_descendant=bool(cfg.get("require_strict_descendant", False)),
        cgroup_root=root,
    )
    parent = Path(str(verified["parent_cgroup"]))
    verified["events_before"] = read_memory_events(parent)
    verified["current_before_bytes"] = read_memory_current(parent)
    verified["verified_mono_ns"] = time.monotonic_ns()

    evidence_file = cfg.get("evidence_file")
    if evidence_file:
        Path(str(evidence_file)).write_text(json.dumps(verified, indent=2) + "\n")
    return verified


def _exec_main(argv: list[str]) -> int:
    if len(argv) < 2:
        sys.stderr.write("CgroupPolicyError: missing trampoline config or target command\n")
        return 78
    cfg = json.loads(argv[0])
    cmd = argv[1:]
    try:
        verified = verify_trampoline_and_record(cfg)
    except CgroupPolicyError as err:
        sys.stderr.write(f"CgroupPolicyError: {err}\n")
        return 78

    os.environ[ENV_PARENT_CGROUP] = str(verified["parent_cgroup"])
    if cfg.get("parent_slice"):
        os.environ[ENV_PARENT_SLICE] = str(cfg["parent_slice"])
    os.environ[ENV_MEMORY_MAX] = str(cfg["max_memory_bytes"])
    os.environ[ENV_SWAP_MAX] = str(cfg["max_swap_bytes"])
    os.execvp(cmd[0], cmd)
    return 127


def has_systemd_user_run() -> bool:
    return shutil.which("systemd-run") is not None and shutil.which("systemctl") is not None


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "_exec":
        raise SystemExit(_exec_main(sys.argv[2:]))
    raise SystemExit("cgroup.py is a library module (or invoked internally via '_exec')")
