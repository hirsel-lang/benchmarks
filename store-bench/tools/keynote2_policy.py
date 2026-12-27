#!/usr/bin/env python3
"""Shared qualification vs diagnostic memory policy, approved entry points, and cgroup v2 enforcement."""

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import socket
import sys


MIB = 1 << 20
GIB = 1 << 30

QUALIFICATION = "qualification"
DIAGNOSTIC = "diagnostic"
VALID_MODES = (QUALIFICATION, DIAGNOSTIC)

QUALIFICATION_PROCESS_MAX_BYTES = 2 * GIB
QUALIFICATION_PARENT_MAX_BYTES = 8 * GIB
QUALIFICATION_HARNESS_HEADROOM_BYTES = 512 * MIB
DIAGNOSTIC_PROCESS_MAX_BYTES = 4 * GIB
DIAGNOSTIC_PARENT_MAX_BYTES = 4 * GIB
MIN_NODE_DATA_LIMIT_BYTES = 1 * GIB

ENV_POLICY_MODE = "KEYNOTE2_POLICY_MODE"
ENV_PROCESS_MAX = "KEYNOTE2_POLICY_PROCESS_MAX_BYTES"
ENV_PARENT_MAX = "KEYNOTE2_POLICY_PARENT_MAX_BYTES"
ENV_SWAP_MAX = "KEYNOTE2_POLICY_SWAP_MAX_BYTES"
ENV_PARENT_SLICE = "KEYNOTE2_PARENT_SLICE"
ENV_PARENT_CGROUP = "KEYNOTE2_PARENT_CGROUP"
ENV_CELL_SCOPE_CGROUP = "KEYNOTE2_CELL_SCOPE_CGROUP"

POLICY_ENV_KEYS = (
    ENV_POLICY_MODE,
    ENV_PROCESS_MAX,
    ENV_PARENT_MAX,
    ENV_SWAP_MAX,
    ENV_PARENT_SLICE,
    ENV_PARENT_CGROUP,
    ENV_CELL_SCOPE_CGROUP,
)

CGROUP_ROOT = Path("/sys/fs/cgroup")
POLICY_SCRIPT = Path(__file__).resolve()
TOOLS_DIR = POLICY_SCRIPT.parent

_PYTHON_RE = re.compile(r"^python3(?:\.\d+)?$")

_SUFFIXES = (
    ("GIB", 1 << 30), ("GB", 1 << 30), ("GI", 1 << 30), ("G", 1 << 30),
    ("MIB", 1 << 20), ("MB", 1 << 20), ("MI", 1 << 20), ("M", 1 << 20),
    ("KIB", 1 << 10), ("KB", 1 << 10), ("KI", 1 << 10), ("K", 1 << 10),
    ("B", 1),
)

DIAGNOSTIC_CELL_FLAGS = frozenset({
    "--r4-diagnostic",
    "--prof",
    "--r4-transport-overlay",
    "--r4-overlay-identity",
    "--idle-baseline",
    "--rate",
    "--rate-pct",
    "--schedule",
})

NATIVE_ARMS = ("recovered", "send-once", "spacetimedb")


class PolicyViolation(RuntimeError):
    """Raised when an entry point, profile, memory limit, or cgroup check fails closed."""


@dataclass(frozen=True)
class ProfileSpec:
    name: str
    process_max_bytes: int
    parent_max_bytes: int
    swap_max_bytes: int = 0


PROFILES = {
    QUALIFICATION: ProfileSpec(
        name=QUALIFICATION,
        process_max_bytes=QUALIFICATION_PROCESS_MAX_BYTES,
        parent_max_bytes=QUALIFICATION_PARENT_MAX_BYTES,
        swap_max_bytes=0,
    ),
    DIAGNOSTIC: ProfileSpec(
        name=DIAGNOSTIC,
        process_max_bytes=DIAGNOSTIC_PROCESS_MAX_BYTES,
        parent_max_bytes=DIAGNOSTIC_PARENT_MAX_BYTES,
        swap_max_bytes=0,
    ),
}


@dataclass(frozen=True)
class EntryPoint:
    script: str
    allowed_profiles: tuple[str, ...]
    multi_process: bool = True
    require_suite: str | None = None
    dual_profile_requires_diag_marker: bool = False


def _build_approved_entrypoints():
    specs = (
        EntryPoint("keynote2_split.py", (QUALIFICATION, DIAGNOSTIC), True, None, True),
        EntryPoint("keynote2_native_run.py", (QUALIFICATION, DIAGNOSTIC), True, None, True),
        EntryPoint("keynote2_run.py", (QUALIFICATION, DIAGNOSTIC), True, None, True),
        EntryPoint("run.py", (QUALIFICATION, DIAGNOSTIC), True, "keynote2", True),
        EntryPoint("keynote2_diag.py", (DIAGNOSTIC,), True),
        EntryPoint("profile-matched.py", (DIAGNOSTIC,), True),
        EntryPoint("keynote2_counts_run.py", (DIAGNOSTIC,), True),
        EntryPoint("keynote2_layered.py", (DIAGNOSTIC,), True),
        EntryPoint("keynote2_native_smoke.py", (DIAGNOSTIC,), True),
    )
    return {(TOOLS_DIR / ep.script).resolve(): ep for ep in specs}


APPROVED_ENTRYPOINTS = _build_approved_entrypoints()

_QUIC_PAIR = EntryPoint("/var/tmp/hirsel-9870p/r9870p-inner.sh", (DIAGNOSTIC,))
_QUIC_COMMAND = ("/usr/bin/bash", _QUIC_PAIR.script)
_QUIC_SHA256 = "d229344f6d4154cbb3400f7698911349ab9f8fbc06d5dd294b88a63ecb252622"


def _verify_quic_pair():
    if socket.gethostname().split(".")[0] != "bazelbox-03":
        raise PolicyViolation("operator QUIC pair requires bazelbox-03")
    script = Path(_QUIC_PAIR.script)
    try:
        if script.resolve() != script:
            raise PolicyViolation(f"unexpected operator QUIC script path: {script}")
        digest = hashlib.sha256(script.read_bytes()).hexdigest()
    except OSError as err:
        raise PolicyViolation(f"cannot read {script}: {err}") from err
    if digest != _QUIC_SHA256:
        raise PolicyViolation(f"SHA-256 mismatch for {script}")


def parse_memory_bytes(spec):
    if isinstance(spec, bool):
        raise ValueError(f"invalid memory spec: {spec!r}")
    if isinstance(spec, int):
        if spec <= 0:
            raise ValueError(f"memory spec must be positive: {spec}")
        return spec
    text = str(spec).strip()
    if not text:
        raise ValueError("empty memory spec")
    upper = text.upper()
    if upper in ("MAX", "INFINITY", "UNLIMITED", "NONE"):
        raise ValueError(f"unbounded memory spec refused: {spec!r}")
    for suffix, mult in _SUFFIXES:
        if upper.endswith(suffix):
            num = upper[:-len(suffix)]
            if not num.isdigit():
                raise ValueError(f"invalid memory spec: {spec!r}")
            val = int(num) * mult
            if val <= 0:
                raise ValueError(f"memory spec must be positive: {spec!r}")
            return val
    if not text.isdigit():
        raise ValueError(f"invalid memory spec: {spec!r}")
    val = int(text)
    if val <= 0:
        raise ValueError(f"memory spec must be positive: {spec!r}")
    return val


def profile_spec(mode):
    spec = PROFILES.get(mode)
    if spec is None:
        raise PolicyViolation(f"unknown policy profile {mode!r}; expected one of {VALID_MODES}")
    return spec


def mode_ceilings(mode, *, multi_process=False):
    spec = profile_spec(mode)
    if mode == QUALIFICATION and not multi_process:
        return spec.process_max_bytes, spec.process_max_bytes
    return spec.process_max_bytes, spec.parent_max_bytes


@dataclass(frozen=True)
class MemoryPolicy:
    mode: str
    process_max_bytes: int
    parent_max_bytes: int
    swap_max_bytes: int = 0
    parent_slice: str | None = None
    parent_cgroup: Path | None = None
    multi_process: bool = False

    def validate_process_memory(self, spec, *, role="process", strict_limits=False):
        try:
            requested = parse_memory_bytes(spec)
        except ValueError as err:
            raise PolicyViolation(f"{role}: invalid memory limit {spec!r}: {err}") from err
        ceiling = self.process_max_bytes
        if strict_limits:
            ceiling = min(ceiling, QUALIFICATION_PROCESS_MAX_BYTES)
        if requested > ceiling:
            raise PolicyViolation(
                f"{role}: requested memory {spec!r} ({requested} B) exceeds "
                f"{self.mode} cap {ceiling} B"
            )
        if requested > self.parent_max_bytes:
            raise PolicyViolation(
                f"{role}: requested memory {spec!r} ({requested} B) exceeds "
                f"parent scope cap {self.parent_max_bytes} B"
            )
        return requested

    def validate_client_split(self, total_spec, processes, *, strict_limits=False):
        if processes <= 0:
            raise PolicyViolation(f"processes must be positive: {processes}")
        total = self.validate_process_memory(total_spec, role="client-total", strict_limits=strict_limits)
        if total % processes != 0:
            raise PolicyViolation(
                f"client memory budget {total} B does not divide evenly across {processes} processes"
            )
        per_proc = total // processes
        data_limit = max(per_proc, MIN_NODE_DATA_LIMIT_BYTES)
        max_data = max(self.process_max_bytes, MIN_NODE_DATA_LIMIT_BYTES)
        if strict_limits:
            max_data = min(max_data, QUALIFICATION_PROCESS_MAX_BYTES)
        if data_limit > max_data:
            raise PolicyViolation(f"client RLIMIT_DATA {data_limit} B exceeds cap {max_data} B")
        return per_proc, data_limit, total

    def validate_child_slice(self, slice_name=None):
        if self.parent_slice:
            if slice_name is not None and slice_name != self.parent_slice:
                raise PolicyViolation(
                    f"escaping scope refused: child slice {slice_name!r} != parent slice {self.parent_slice!r}"
                )
            return self.parent_slice
        if self.parent_cgroup is not None:
            raise PolicyViolation(
                f"escaping scope refused: parent cgroup {self.parent_cgroup} has no parent slice "
                "for nested systemd scopes"
            )
        return slice_name

    def with_parent(self, *, parent_slice=None, parent_cgroup=None):
        return MemoryPolicy(
            mode=self.mode,
            process_max_bytes=self.process_max_bytes,
            parent_max_bytes=self.parent_max_bytes,
            swap_max_bytes=self.swap_max_bytes,
            parent_slice=parent_slice if parent_slice is not None else self.parent_slice,
            parent_cgroup=Path(parent_cgroup) if parent_cgroup is not None else self.parent_cgroup,
            multi_process=self.multi_process,
        )

    def to_env(self):
        env = {
            ENV_POLICY_MODE: self.mode,
            ENV_PROCESS_MAX: str(self.process_max_bytes),
            ENV_PARENT_MAX: str(self.parent_max_bytes),
            ENV_SWAP_MAX: str(self.swap_max_bytes),
        }
        if self.parent_slice:
            env[ENV_PARENT_SLICE] = self.parent_slice
        if self.parent_cgroup is not None:
            env[ENV_PARENT_CGROUP] = str(self.parent_cgroup)
        return env

    def to_dict(self):
        return {
            "mode": self.mode,
            "process_max_bytes": self.process_max_bytes,
            "parent_max_bytes": self.parent_max_bytes,
            "swap_max_bytes": self.swap_max_bytes,
            "parent_slice": self.parent_slice,
            "parent_cgroup": str(self.parent_cgroup) if self.parent_cgroup else None,
        }


def policy_for_mode(
    mode,
    *,
    memory_max=None,
    parent_memory_max=None,
    multi_process=False,
    parent_slice=None,
    parent_cgroup=None,
):
    proc_ceiling, parent_ceiling = mode_ceilings(mode, multi_process=multi_process)
    if memory_max is None:
        proc_bytes = proc_ceiling
    else:
        try:
            proc_bytes = parse_memory_bytes(memory_max)
        except ValueError as err:
            raise PolicyViolation(f"invalid --memory-max {memory_max!r}: {err}") from err
        if proc_bytes > proc_ceiling:
            raise PolicyViolation(
                f"{mode} profile refuses memory_max={memory_max!r} ({proc_bytes} B > {proc_ceiling} B)"
            )

    if parent_memory_max is None:
        if mode == QUALIFICATION and multi_process:
            parent_bytes = min(parent_ceiling, 2 * proc_bytes + QUALIFICATION_HARNESS_HEADROOM_BYTES)
        elif mode == DIAGNOSTIC and multi_process:
            parent_bytes = min(parent_ceiling, max(proc_bytes, 2 * proc_bytes))
        else:
            parent_bytes = proc_bytes
    else:
        try:
            parent_bytes = parse_memory_bytes(parent_memory_max)
        except ValueError as err:
            raise PolicyViolation(f"invalid --parent-memory-max {parent_memory_max!r}: {err}") from err
        if parent_bytes > parent_ceiling:
            raise PolicyViolation(
                f"{mode} profile refuses parent_memory_max={parent_memory_max!r} "
                f"({parent_bytes} B > {parent_ceiling} B)"
            )
        if parent_bytes < proc_bytes:
            raise PolicyViolation(
                f"parent_memory_max ({parent_bytes} B) cannot be smaller than memory_max ({proc_bytes} B)"
            )

    return MemoryPolicy(
        mode=mode,
        process_max_bytes=proc_bytes,
        parent_max_bytes=parent_bytes,
        swap_max_bytes=0,
        parent_slice=parent_slice,
        parent_cgroup=Path(parent_cgroup) if parent_cgroup else None,
        multi_process=multi_process,
    )


def active_policy_from_env(env=None):
    src = os.environ if env is None else env
    if not any(src.get(k) for k in POLICY_ENV_KEYS):
        return None
    mode = src.get(ENV_POLICY_MODE, "").strip()
    profile_spec(mode)
    raw_proc = src.get(ENV_PROCESS_MAX, "").strip()
    raw_parent = src.get(ENV_PARENT_MAX, "").strip()
    raw_swap = src.get(ENV_SWAP_MAX, "0").strip()
    if not raw_proc or not raw_parent:
        raise PolicyViolation(f"incomplete policy environment: missing {ENV_PROCESS_MAX} or {ENV_PARENT_MAX}")
    try:
        proc_bytes = parse_memory_bytes(raw_proc)
        parent_bytes = parse_memory_bytes(raw_parent)
        swap_bytes = int(raw_swap)
    except ValueError as err:
        raise PolicyViolation(f"malformed policy environment limits: {err}") from err
    if swap_bytes != 0:
        raise PolicyViolation(f"swap must remain disabled (got {ENV_SWAP_MAX}={swap_bytes})")

    proc_ceiling, parent_ceiling = mode_ceilings(mode, multi_process=True)
    if proc_bytes > proc_ceiling:
        raise PolicyViolation(f"{ENV_PROCESS_MAX}={proc_bytes} exceeds {mode} ceiling {proc_ceiling}")
    if parent_bytes > parent_ceiling:
        raise PolicyViolation(f"{ENV_PARENT_MAX}={parent_bytes} exceeds {mode} parent ceiling {parent_ceiling}")
    if parent_bytes < proc_bytes:
        raise PolicyViolation(f"{ENV_PARENT_MAX}={parent_bytes} < {ENV_PROCESS_MAX}={proc_bytes}")

    parent_slice = src.get(ENV_PARENT_SLICE) or None
    parent_cg = Path(src[ENV_PARENT_CGROUP]) if src.get(ENV_PARENT_CGROUP) else None
    return MemoryPolicy(
        mode=mode,
        process_max_bytes=proc_bytes,
        parent_max_bytes=parent_bytes,
        swap_max_bytes=swap_bytes,
        parent_slice=parent_slice,
        parent_cgroup=parent_cg,
        multi_process=(parent_bytes > proc_bytes),
    )


def resolve_cell_policy(*, mode, memory_max, strict_limits=False, multi_process=True, env=None):
    env_policy = active_policy_from_env(env)
    cell_policy = policy_for_mode(mode, memory_max=memory_max, multi_process=multi_process)
    cell_policy.validate_process_memory(memory_max, role="cell", strict_limits=strict_limits)

    if env_policy is None:
        return cell_policy

    if env_policy.mode != mode:
        raise PolicyViolation(
            f"policy mode mismatch: parent lease is {env_policy.mode!r}, cell requested {mode!r}"
        )
    env_policy.validate_process_memory(memory_max, role="cell", strict_limits=strict_limits)
    effective_proc = min(env_policy.process_max_bytes, cell_policy.process_max_bytes)
    return MemoryPolicy(
        mode=mode,
        process_max_bytes=effective_proc,
        parent_max_bytes=env_policy.parent_max_bytes,
        swap_max_bytes=0,
        parent_slice=env_policy.parent_slice,
        parent_cgroup=env_policy.parent_cgroup,
        multi_process=multi_process,
    )


def process_cgroup(pid="self", *, cgroup_root=CGROUP_ROOT):
    path = Path(f"/proc/{pid}/cgroup")
    try:
        lines = path.read_text().splitlines()
    except OSError as err:
        raise PolicyViolation(f"cannot read {path}: {err}") from err
    for line in lines:
        if line.startswith("0::"):
            rel = line.split("::", 1)[1].lstrip("/")
            return (Path(cgroup_root).resolve() / rel).resolve()
    raise PolicyViolation(f"{path} has no unified cgroup v2 entry")


def read_cgroup_limit_bytes(path):
    try:
        raw = Path(path).read_text().strip()
    except OSError as err:
        raise PolicyViolation(f"cannot read cgroup limit {path}: {err}") from err
    if raw == "max":
        return None
    if not raw.isdigit():
        raise PolicyViolation(f"malformed cgroup limit {raw!r} in {path}")
    return int(raw)


def effective_cgroup_limits(cgroup, *, cgroup_root=CGROUP_ROOT):
    root = Path(cgroup_root).resolve()
    cur = Path(cgroup).resolve()
    try:
        cur.relative_to(root)
    except ValueError as err:
        raise PolicyViolation(f"cgroup {cur} is outside cgroup root {root}") from err
    eff_mem = None
    eff_swap = None
    while True:
        mf = cur / "memory.max"
        if mf.exists():
            val = read_cgroup_limit_bytes(mf)
            if val is not None:
                eff_mem = val if eff_mem is None else min(eff_mem, val)
        sf = cur / "memory.swap.max"
        if sf.exists():
            val = read_cgroup_limit_bytes(sf)
            if val is not None:
                eff_swap = val if eff_swap is None else min(eff_swap, val)
        if cur == root or cur.parent == cur:
            break
        cur = cur.parent
    return eff_mem, eff_swap


def verify_cgroup_policy(
    cgroup,
    *,
    max_memory_bytes,
    max_swap_bytes=0,
    parent_cgroup=None,
    parent_slice=None,
    parent_max_bytes=None,
    require_strict_descendant=True,
    cgroup_root=CGROUP_ROOT,
):
    cg = Path(cgroup).resolve()
    resolved_parent = None
    if parent_cgroup is not None:
        resolved_parent = Path(parent_cgroup).resolve()
        try:
            cg.relative_to(resolved_parent)
        except ValueError as err:
            raise PolicyViolation(f"cgroup {cg} escaped parent cgroup {resolved_parent}") from err
        if require_strict_descendant and cg == resolved_parent:
            raise PolicyViolation(f"cgroup {cg} must run in a child scope under {resolved_parent}")
    if parent_slice is not None:
        matches = [p for p in cg.parents if p.name == parent_slice]
        if not matches:
            raise PolicyViolation(f"cgroup {cg} escaped parent slice {parent_slice}")
        if resolved_parent is None:
            resolved_parent = matches[0]
        elif resolved_parent.name != parent_slice:
            raise PolicyViolation(f"parent cgroup {resolved_parent} disagrees with parent slice {parent_slice}")

    eff_mem, eff_swap = effective_cgroup_limits(cg, cgroup_root=cgroup_root)
    if eff_mem is None or eff_mem > max_memory_bytes:
        raise PolicyViolation(
            f"effective memory.max {eff_mem} exceeds approved cap {max_memory_bytes} in {cg}"
        )
    if eff_swap is None or eff_swap > max_swap_bytes:
        raise PolicyViolation(
            f"effective memory.swap.max {eff_swap} exceeds approved cap {max_swap_bytes} in {cg}"
        )

    parent_eff_mem = None
    if resolved_parent is not None and parent_max_bytes is not None:
        parent_eff_mem, parent_eff_swap = effective_cgroup_limits(resolved_parent, cgroup_root=cgroup_root)
        if parent_eff_mem is None or parent_eff_mem > parent_max_bytes:
            raise PolicyViolation(
                f"parent memory.max {parent_eff_mem} exceeds cap {parent_max_bytes} in {resolved_parent}"
            )
        if parent_eff_swap is None or parent_eff_swap > max_swap_bytes:
            raise PolicyViolation(
                f"parent memory.swap.max {parent_eff_swap} exceeds cap {max_swap_bytes} in {resolved_parent}"
            )

    return {
        "cgroup": str(cg),
        "effective_memory_max": eff_mem,
        "effective_swap_max": eff_swap,
        "parent_cgroup": str(resolved_parent) if resolved_parent else None,
        "parent_effective_memory_max": parent_eff_mem,
    }


def validate_current_process_policy(policy, *, pid="self", cgroup_root=CGROUP_ROOT):
    if policy.parent_cgroup is None and policy.parent_slice is None:
        return None
    cg = process_cgroup(pid, cgroup_root=cgroup_root)
    return verify_cgroup_policy(
        cg,
        max_memory_bytes=policy.parent_max_bytes,
        max_swap_bytes=policy.swap_max_bytes,
        parent_cgroup=policy.parent_cgroup,
        parent_slice=policy.parent_slice,
        parent_max_bytes=policy.parent_max_bytes,
        require_strict_descendant=True,
        cgroup_root=cgroup_root,
    )


def build_scope_trampoline_cmd(
    target_cmd,
    *,
    max_memory_bytes,
    max_swap_bytes=0,
    parent_slice=None,
    parent_cgroup=None,
    parent_max_bytes=None,
    scope_file=None,
    export_parent_cgroup=False,
    export_cell_scope=False,
    require_strict_descendant=True,
    cgroup_root=CGROUP_ROOT,
):
    cfg = {
        "cgroup_root": str(cgroup_root),
        "max_memory_bytes": int(max_memory_bytes),
        "max_swap_bytes": int(max_swap_bytes),
        "parent_slice": parent_slice,
        "parent_cgroup": str(parent_cgroup) if parent_cgroup else None,
        "parent_max_bytes": int(parent_max_bytes) if parent_max_bytes is not None else None,
        "scope_file": str(scope_file) if scope_file else None,
        "export_parent_cgroup": bool(export_parent_cgroup),
        "export_cell_scope": bool(export_cell_scope),
        "require_strict_descendant": bool(require_strict_descendant),
    }
    return [sys.executable, str(POLICY_SCRIPT), "_exec", json.dumps(cfg), *[str(a) for a in target_cmd]]


def validate_docker_memory_args(run_args, policy, *, role="container"):
    tokens = [str(a) for a in run_args]
    mem_val = None
    swap_val = None
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("--memory", "-m"):
            if i + 1 >= len(tokens):
                raise PolicyViolation(f"{role}: missing value for {tok}")
            mem_val = tokens[i + 1]
            i += 2
            continue
        if tok.startswith("--memory="):
            mem_val = tok.split("=", 1)[1]
        elif tok == "--memory-swap":
            if i + 1 >= len(tokens):
                raise PolicyViolation(f"{role}: missing value for --memory-swap")
            swap_val = tokens[i + 1]
            i += 2
            continue
        elif tok.startswith("--memory-swap="):
            swap_val = tok.split("=", 1)[1]
        i += 1
    if mem_val is None:
        raise PolicyViolation(f"{role}: container must declare an explicit --memory limit")
    mem_bytes = policy.validate_process_memory(mem_val, role=role)
    if swap_val is None:
        raise PolicyViolation(f"{role}: container must disable swap with --memory-swap={mem_val}")
    if swap_val == "-1":
        raise PolicyViolation(f"{role}: unlimited container swap (--memory-swap=-1) refused")
    try:
        swap_bytes = parse_memory_bytes(swap_val)
    except ValueError as err:
        raise PolicyViolation(f"{role}: invalid --memory-swap {swap_val!r}: {err}") from err
    if swap_bytes > mem_bytes + policy.swap_max_bytes:
        raise PolicyViolation(
            f"{role}: container --memory-swap {swap_val!r} ({swap_bytes} B) exceeds memory {mem_bytes} B"
        )
    return mem_bytes


def validate_prof_argv(prof_argv):
    if not prof_argv:
        return
    tokens = [str(t) for t in prof_argv]
    exe = Path(tokens[0]).name
    if len(tokens) == 2 and exe == "hirsel" and tokens[1] == "prof":
        return
    if len(tokens) == 1 and exe == "hirsel-prof":
        return
    raise PolicyViolation(
        f"unapproved profiler command {tokens!r}; expected ['<path/to/>hirsel', 'prof']"
    )


# The one finite `hirsel prof run --tasks` launch keynote2_diag.py --sampler prof-run may start: the
# M9 Flight Place from runtime 9856 handoff-verification.md. `_ABS` slots take an absolute path;
# every other token is literal. No recorder, rolling snapshot, memory, kernel or PMU sampling.
_ABS = object()
PROF_RUN_FLIGHT = (
    "run", _ABS, "--tasks",
    "--libraries", _ABS, "--source-core", "--source-std", "--release", "--backend", "llvm",
    "--runtime", _ABS, "--cc", _ABS,
    "--entry", "local/store_bench_keynote2@1/main/main", "--dir", _ABS,
    "--set", "build.root_limit=8589934592", "--set", "place.n_place=1048576",
    "--store", _ABS,
    "--grant", "Clock", "--grant", "Random", "--grant", "Telemetry", "--grant", "Tasks",
    "--grant", "Process", "--grant", "Stderr", "--grant", "Net=Listen 127.0.0.1/32 4110-4110",
    "-o", _ABS, "--out", _ABS,
    "--", "--hirsel-n-place=1048576", "--listen", "127.0.0.1:4110",
)


def validate_prof_run_argv(argv):
    """Admit only the M9 Flight `prof run --tasks` launch; return its named path slots."""
    tokens = [str(t) for t in argv]
    if len(tokens) < 2 or not Path(tokens[0]).is_absolute():
        raise PolicyViolation(f"prof run needs an absolute '<path/to/>hirsel prof', got {tokens[:2]!r}")
    if Path(tokens[0]).name != "hirsel":
        raise PolicyViolation(f"prof run needs the hirsel CLI, got {tokens[0]!r}")
    validate_prof_argv(tokens[:2])
    rest = tokens[2:]
    if len(rest) != len(PROF_RUN_FLIGHT):
        raise PolicyViolation(f"unapproved prof run argv {rest!r}; expected the M9 Flight launch")
    paths = []
    for i, (want, got) in enumerate(zip(PROF_RUN_FLIGHT, rest)):
        if want is _ABS:
            if not Path(got).is_absolute() or got.startswith("-"):
                raise PolicyViolation(f"prof run argument {i} must be an absolute path, got {got!r}")
            paths.append(Path(got))
        elif got != want:
            raise PolicyViolation(f"prof run argument {i} is {got!r}; the M9 Flight launch needs {want!r}")
    slots = dict(zip(("client", "libraries", "runtime", "cc", "dir", "store", "image", "out"), paths))
    if slots["client"] != slots["libraries"] / "programs" / "client":
        raise PolicyViolation("prof run client must be <libraries>/programs/client of the staged arm")
    if slots["cc"].parts[-6:] != ("tools", "buck2", "toolchains", "llvm-files", "bin", "hirsel-clang"):
        raise PolicyViolation(f"prof run --cc must be the checkout's hirsel-clang, got {slots['cc']}")
    if slots["out"].suffix != ".hprof":
        raise PolicyViolation(f"prof run --out must be a .hprof file, got {slots['out']}")
    return slots


class _PolicyArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that raises PolicyViolation instead of exiting."""

    def error(self, message):
        raise PolicyViolation(f"invalid keynote2_native_run.py arguments: {message}")

    def exit(self, status=0, message=None):
        detail = (message or "").strip() or f"exit {status}"
        raise PolicyViolation(f"invalid keynote2_native_run.py arguments: {detail}")


def build_native_run_parser(*, parser_cls=argparse.ArgumentParser,
                            add_help=True, description=None):
    """Single shared CLI definition for keynote2_native_run.py with allow_abbrev=False."""
    ap = parser_cls(description=description, allow_abbrev=False, add_help=add_help)
    ap.add_argument("arm", choices=NATIVE_ARMS)
    ap.add_argument("--driver", type=lambda p: Path(p).resolve(), required=True)
    ap.add_argument("--place", type=lambda p: Path(p).resolve())
    ap.add_argument("--store", type=Path)
    ap.add_argument("--stdb-bin", type=lambda p: Path(p).resolve())
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--device", default="nvme0n1")
    ap.add_argument("--cpus", default="0-3,8-11")
    ap.add_argument("--k2-client-cpus", default="16-31")
    ap.add_argument("--memory-max", default="2G")
    ap.add_argument("--policy-mode", choices=VALID_MODES, default=None,
                    help="memory policy tier (qualification <= 2G, diagnostic <= 4G)")
    ap.add_argument("--seconds", type=int, default=60)
    ap.add_argument("--warmup", type=int, default=10)
    ap.add_argument("--alpha", type=float, default=0)
    ap.add_argument("--inflight", choices=("off", "40"), required=True)
    ap.add_argument("--clients", type=int, default=32)
    ap.add_argument("--io-threads", type=int, default=4)
    ap.add_argument("--strict-limits", action="store_true")
    ap.add_argument("--account-oracle", action="store_true")
    ap.add_argument("--pmu", action="store_true")
    ap.add_argument("--deadline-monotonic", type=float, default=None)
    return ap


def validate_native_run_args(args, *, policy_mode=None):
    """Validate all static keynote2_native_run.py requirements and admission rules.

    Shared across pre-lease planning (validate_cell_command) and standalone CLI execution
    (keynote2_native_run.main) before any lock, drain, mkdir, server start, or timing.
    Execution-time deadline injection stays in keynote2_native_run.main.
    """
    if policy_mode is not None and args.policy_mode is not None and args.policy_mode != policy_mode:
        raise PolicyViolation(
            f"policy profile mismatch: lease is {policy_mode!r}, cell passed --policy-mode {args.policy_mode!r}"
        )
    effective_mode = profile_spec(policy_mode or args.policy_mode or QUALIFICATION).name
    if args.alpha != 0:
        raise PolicyViolation("native Rust drivers implement alpha=0 uniform transfers only")
    if args.strict_limits and args.memory_max != "2G":
        raise PolicyViolation("strict limits require the 2G envelope")
    if args.seconds <= 0:
        raise PolicyViolation(f"--seconds must be positive: {args.seconds}")
    if args.warmup < 0:
        raise PolicyViolation(f"--warmup must be non-negative: {args.warmup}")
    if args.clients <= 0:
        raise PolicyViolation(f"--clients must be positive: {args.clients}")
    if args.io_threads <= 0:
        raise PolicyViolation(f"--io-threads must be positive: {args.io_threads}")
    if args.arm == "spacetimedb":
        if not args.stdb_bin:
            raise PolicyViolation("spacetimedb requires --stdb-bin")
    else:
        if not args.place or not args.store:
            raise PolicyViolation(f"{args.arm} requires --place and --store")
    return effective_mode


def parse_native_run_args(argv, *, policy_mode=None):
    """Parse and statically validate keynote2_native_run.py arguments using the shared parser."""
    parser = build_native_run_parser(
        parser_cls=_PolicyArgumentParser,
        add_help=False,
    )
    args = parser.parse_args(list(argv))
    validate_native_run_args(args, policy_mode=policy_mode)
    return args


def _extract_flag_values(argv, names):
    out = []
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--":
            break
        if tok in names:
            if i + 1 >= len(argv):
                raise PolicyViolation(f"missing value for {tok} in command")
            out.append((tok, argv[i + 1]))
            i += 2
            continue
        for name in names:
            prefix = name + "="
            if tok.startswith(prefix):
                out.append((name, tok[len(prefix):]))
                break
        i += 1
    return out


def _resolve_script_path(raw_path):
    candidate = Path(raw_path)
    if candidate.is_absolute() or candidate.exists():
        return candidate.resolve()
    # Allow bare approved script names relative to store-bench/tools when invoked from elsewhere.
    if len(candidate.parts) == 1:
        in_tools = TOOLS_DIR / candidate.name
        if in_tools.exists():
            return in_tools.resolve()
    return candidate.resolve()


def resolve_entrypoint(argv, *, entrypoints=None):
    if not argv:
        raise PolicyViolation("cell command must not be empty")
    registry = APPROVED_ENTRYPOINTS if entrypoints is None else entrypoints
    tokens = [str(a) for a in argv]
    if tuple(tokens) == _QUIC_COMMAND:
        return _QUIC_PAIR, Path(_QUIC_PAIR.script), []
    first = Path(tokens[0]).name
    if _PYTHON_RE.fullmatch(first):
        if len(tokens) < 2 or tokens[1].startswith("-"):
            raise PolicyViolation(
                f"unapproved lease entry point {tokens[:2]!r}; "
                "pass an approved store-bench/tools script path"
            )
        script_token = tokens[1]
        script_args = tokens[2:]
    else:
        script_token = tokens[0]
        script_args = tokens[1:]

    resolved = _resolve_script_path(script_token)
    ep = registry.get(resolved)
    if ep is None:
        raise PolicyViolation(
            f"unapproved lease entry point {script_token!r} (resolved {resolved})"
        )
    return ep, resolved, script_args


def validate_cell_command(argv, policy, *, entrypoints=None):
    ep, resolved, script_args = resolve_entrypoint(argv, entrypoints=entrypoints)
    if policy.mode not in ep.allowed_profiles:
        raise PolicyViolation(
            f"entry point {ep.script!r} is not approved for {policy.mode!r} profile "
            f"(allowed: {', '.join(ep.allowed_profiles)})"
        )
    if ep is _QUIC_PAIR:
        _verify_quic_pair()
    if ep.require_suite is not None:
        suites = [v for _, v in _extract_flag_values(script_args, ("--suite",))]
        if suites != [ep.require_suite]:
            raise PolicyViolation(
                f"{ep.script!r} requires --suite {ep.require_suite} under keynote2 lease"
            )

    native_args = None
    if ep.script == "keynote2_native_run.py":
        native_args = parse_native_run_args(script_args, policy_mode=policy.mode)

    strict_requested = native_args.strict_limits if native_args is not None else ("--strict-limits" in script_args)
    for flag, raw in _extract_flag_values(script_args, ("--memory-max",)):
        policy.validate_process_memory(raw, role=f"cell {flag}", strict_limits=strict_requested)
    if native_args is not None:
        policy.validate_process_memory(
            native_args.memory_max, role="cell --memory-max", strict_limits=strict_requested
        )

    for flag, mode_val in _extract_flag_values(script_args, ("--policy-mode", "--k2-policy-mode")):
        if mode_val != policy.mode:
            raise PolicyViolation(
                f"policy profile mismatch: lease is {policy.mode!r}, cell passed {flag} {mode_val!r}"
            )

    if "--prof" in script_args:
        pidx = script_args.index("--prof") + 1
        prof_tokens = []
        while pidx < len(script_args) and not script_args[pidx].startswith("-"):
            prof_tokens.append(script_args[pidx])
            pidx += 1
        validate_prof_argv(prof_tokens)
    for _, prof_cmd in _extract_flag_values(script_args, ("--prof-cmd",)):
        validate_prof_argv(shlex.split(prof_cmd))

    if native_args is not None:
        has_diag_flag = False
    else:
        has_diag_flag = any(
            tok in DIAGNOSTIC_CELL_FLAGS or any(tok.startswith(f + "=") for f in DIAGNOSTIC_CELL_FLAGS)
            for tok in script_args
        )
        for _, refill in _extract_flag_values(script_args, ("--refill-mode",)):
            if refill != "stock":
                has_diag_flag = True

    if ep.dual_profile_requires_diag_marker:
        if policy.mode == QUALIFICATION:
            if has_diag_flag:
                raise PolicyViolation(
                    f"qualification profile refuses diagnostic or profiling flags on {ep.script!r}"
                )
            for _, engines in _extract_flag_values(script_args, ("--engines",)):
                if "hirsel-memclient" in engines.split(","):
                    raise PolicyViolation("qualification profile refuses diagnostic engine 'hirsel-memclient'")
        elif policy.mode == DIAGNOSTIC:
            explicit_diag = any(
                v == DIAGNOSTIC for _, v in _extract_flag_values(script_args, ("--policy-mode", "--k2-policy-mode"))
            )
            memclient_only = any(
                v == "hirsel-memclient" for _, v in _extract_flag_values(script_args, ("--engines",))
            )
            if not (has_diag_flag or explicit_diag or memclient_only):
                raise PolicyViolation(
                    f"diagnostic profile refuses qualification invocation of {ep.script!r}; "
                    "pass a diagnostic flag or use --profile qualification"
                )

    requested_mem = None
    mem_flags = _extract_flag_values(script_args, ("--memory-max",))
    if mem_flags:
        requested_mem = parse_memory_bytes(mem_flags[-1][1])

    return {
        "entrypoint": ep.script,
        "resolved_path": str(resolved),
        "multi_process": ep.multi_process,
        "requested_memory_bytes": requested_mem,
        "strict_limits": strict_requested,
    }


def prepare_lease_policy(
    cells,
    *,
    mode=QUALIFICATION,
    memory_max=None,
    parent_memory_max=None,
    entrypoints=None,
):
    if not cells or not all(cells):
        raise PolicyViolation("use one or more complete commands separated by --")
    profile_spec(mode)
    resolved_eps = [resolve_entrypoint(cell, entrypoints=entrypoints)[0] for cell in cells]
    if len(cells) != 1 and _QUIC_PAIR in resolved_eps:
        raise PolicyViolation("operator QUIC pair must be the only lease cell")
    multi_process = any(ep.multi_process for ep in resolved_eps)
    policy = policy_for_mode(
        mode,
        memory_max=memory_max,
        parent_memory_max=parent_memory_max,
        multi_process=multi_process,
    )
    meta = [validate_cell_command(cell, policy, entrypoints=entrypoints) for cell in cells]
    return policy, meta


def _exec_main(argv):
    if len(argv) < 2:
        sys.stderr.write("PolicyViolation: missing trampoline config or target command\n")
        return 78
    cfg = json.loads(argv[0])
    cmd = argv[1:]
    root = Path(cfg["cgroup_root"])
    try:
        cg = process_cgroup("self", cgroup_root=root)
        verified = verify_cgroup_policy(
            cg,
            max_memory_bytes=int(cfg["max_memory_bytes"]),
            max_swap_bytes=int(cfg["max_swap_bytes"]),
            parent_cgroup=cfg.get("parent_cgroup"),
            parent_slice=cfg.get("parent_slice"),
            parent_max_bytes=cfg.get("parent_max_bytes"),
            require_strict_descendant=bool(cfg.get("require_strict_descendant", True)),
            cgroup_root=root,
        )
        if tuple(cmd) == _QUIC_COMMAND:
            # The drain can outlast the admission check. Recheck before Bash opens the file.
            _verify_quic_pair()
            os.environ.pop("BASH_ENV", None)
    except PolicyViolation as err:
        sys.stderr.write(f"PolicyViolation: {err}\n")
        return 78

    if cfg.get("export_parent_cgroup") and verified["parent_cgroup"]:
        os.environ[ENV_PARENT_CGROUP] = verified["parent_cgroup"]
    if cfg.get("export_cell_scope"):
        os.environ[ENV_CELL_SCOPE_CGROUP] = verified["cgroup"]
    scope_file = cfg.get("scope_file")
    if scope_file:
        Path(scope_file).write_text(json.dumps({
            "path": verified["cgroup"],
            "effective_memory_max": verified["effective_memory_max"],
            "effective_swap_max": verified["effective_swap_max"],
            "parent_cgroup": verified["parent_cgroup"],
        }))
    os.execvp(cmd[0], cmd)


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "_exec":
        raise SystemExit(_exec_main(sys.argv[2:]))
    raise SystemExit("usage: keynote2_policy.py _exec <config-json> <cmd> [args...]")
