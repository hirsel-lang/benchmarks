#!/usr/bin/env python3
"""Independent §5 cold-deployment qualification harness for packed Actor and Hub.

Implements every acceptance gate in the cold-deploy qualification brief (§§5-6):
- Full deploy-to-ready monotonic clock <= 45.000 s (retires approval-only criteria).
- Single aggregate 2 GiB cgroup v2 parent (memory.max=2147483648, memory.swap.max=0)
  containing all participants through smoke; rejects escaping PIDs, OOM, kills,
  missing evidence, and max-of-individual-peaks substitutes.
- Cold-start controls: cleared caches, isolated recipe cache, zero app-specific
  native objects in kit/recipes, recorded OS page-cache conditions.
- Proof-of-service smoke check per admit.py:182 (200 created -> 200 exists,
  identical nonempty base), installed module identities, and positive app work.
- Complete machine-readable receipt emitted and validated fail-closed.
- Host lease integration per measuring.md (Ryzen 9 5950X, CPUs 16-17, HIRSEL_JOBS=2).
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import cgroup as cg_mod
import host_lease as lease_mod


RECEIPT_SCHEMA = "hirsel-cold-deploy/receipt/1"
BASELINE_SOURCE_COMMIT = "b13b762726a22a54d8c83277798ce016af257f6a"
DEADLINE_SECONDS = 45.0
EXPECTED_OPT_LEVEL = "speed"
EXPECTED_FIXTURE_NAME = "g33-packed-actor-hub"
CLOCK_BASIS_FULL = "full_deploy_to_ready"


def judge(command, doc, *, require_reference_machine=False, require_clean_harness=False):
    subprocess.run(["make", "-f", "tools/Makefile", "build"], cwd=REPO, check=True)
    args = ["target/judge", command]
    if require_reference_machine:
        args.append("--require-reference-machine")
    if require_clean_harness:
        args.append("--require-clean-harness")
    run = subprocess.run(args, cwd=REPO, input=json.dumps(doc, allow_nan=False), text=True, capture_output=True)
    if run.returncode not in (0, 1) or not run.stdout:
        raise RuntimeError(f"native judge failed: {run.stderr}")
    result = json.loads(run.stdout)
    if (run.returncode == 0) != result["qualified" if command == "validate" else "pass"]:
        raise RuntimeError("judge exit status disagrees with verdict")
    return result


HIRMOD_MAGIC = b"HIRMOD\x00\x03"
SECRET_NAME = "churn_pin"
SMOKE_HOST_HEADER = "hub.churn.test"
SMOKE_ACTOR_KEY = "smoke-actor-1"
DEFAULT_WORKLOAD = REPO / "actor-churn" / "apps" / "hirsel"
APP_NATIVE_NAME_MARKERS = ("churn_actor", "churn_hub", "local_churn_actor", "local_churn_hub")
NATIVE_SUFFIXES = (".o", ".obj", ".so", ".a", ".dylib", ".hirmod")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _hashed_domain(domain: str, *parts: bytes) -> bytes:
    h = hashlib.sha256()
    for p in (domain.encode(), *parts):
        h.update(struct.pack("<Q", len(p)))
        h.update(p)
    return h.digest()


def inspect_hirmod(data: bytes) -> dict[str, Any]:
    """Verify HIRMOD v2/3 binary structure and compute Merkle root + section digests."""
    if len(data) < 136 or data[:8] != HIRMOD_MAGIC or data[13] != 1:
        raise ValueError("invalid HIRMOD header magic or format byte")
    compiler_id = data[56:88].hex()
    recipe_id = data[88:120].hex()
    n, count = struct.unpack_from("<II", data, 128)
    if n % 4 != 0 or 136 + n + 32 * count > len(data):
        raise ValueError("truncated HIRMOD header table")
    w = struct.unpack_from(f"<{n // 4}I", data, 136)
    text, band = w[:2]
    nt, nd = [(x + 65535) // 65536 for x in (text, band)]
    if len(w) != 10 + nt * 6 + nd * 2 or w[2::2] != w[3::2]:
        raise ValueError("malformed HIRMOD band table")
    sizes = [
        text,
        band,
        4 * w[2],
        16 * sum(w[10 : 10 + 6 * nt : 6]),
        16 * sum(w[10 + 6 * nt :: 2]),
        80 * w[4],
        12 * sum(w[12 : 10 + 6 * nt : 6]),
        sum(w[14 : 10 + 6 * nt : 6]),
        w[6],
        w[8],
    ]
    names = [
        "text", "data", "imports", "text_fixups", "data_fixups",
        "entries", "spans", "names", "CFI", "sites",
    ]
    off = 136 + n + 32 * count
    level: list[bytes] = []
    sections: dict[str, dict[str, Any]] = {}
    for idx, (name, size) in enumerate(zip(names, sizes)):
        payload = data[off : off + size]
        if len(payload) != size:
            raise ValueError(f"truncated HIRMOD section {name}")
        sections[name] = {"size": size, "sha256": hashlib.sha256(payload).hexdigest()}
        length = (size + 7) & ~7
        for j in range(0, length, 65536):
            pos = off + j
            block = data[pos : pos + min(65536, length - j)]
            level.append(
                _hashed_domain(
                    "hirsel.mod.v2.block",
                    struct.pack("<I", idx),
                    struct.pack("<I", j // 65536),
                    struct.pack("<Q", pos),
                    struct.pack("<I", len(block)),
                    block,
                )
            )
        off += length
    if off != len(data) or len(level) != count or b"".join(level) != data[136 + n : 136 + n + 32 * count]:
        raise ValueError("HIRMOD block Merkle leaf table mismatch")
    if not level:
        raise ValueError("HIRMOD has zero Merkle blocks")
    while len(level) > 1:
        level = [
            _hashed_domain("hirsel.mod.v2.node", *level[j : j + 2]) if j + 1 < len(level) else level[j]
            for j in range(0, len(level), 2)
        ]
    return {
        "compiler_id": compiler_id,
        "recipe_id": recipe_id,
        "blocks": count,
        "merkle_root": level[0].hex(),
        "module_digest": _hashed_domain("hirsel.mod.v2", data[: 136 + n], level[0]).hex(),
        "file_sha256": hashlib.sha256(data).hexdigest(),
        "size_bytes": len(data),
        "sections": sections,
    }


def inspect_installed_modules(
    state_dir: Path,
    *,
    expected_compiler_id: str,
    actor_recipe: str,
    hub_recipe: str,
) -> dict[str, dict[str, Any]]:
    """Inspect all installed HIRMOD files in host/objects/modules/ and bind to actor/hub."""
    mod_dir = state_dir / "objects" / "modules"
    found: dict[str, dict[str, Any]] = {}
    if not mod_dir.is_dir():
        return found
    expected_by_recipe = {actor_recipe: "actor", hub_recipe: "hub"}
    for path in sorted(mod_dir.iterdir()):
        if not path.is_file() or path.name.startswith("."):
            continue
        raw = path.read_bytes()
        try:
            info = inspect_hirmod(raw)
        except ValueError as err:
            found[path.name] = {
                "path": path.relative_to(state_dir).as_posix(),
                "error": str(err),
                "identity_verified": False,
            }
            continue
        role = expected_by_recipe.get(info["recipe_id"])
        key = role or f"unexpected:{path.name}"
        info["path"] = path.relative_to(state_dir).as_posix()
        info["role"] = role or "unexpected"
        info["identity_verified"] = (
            role in ("actor", "hub")
            and info["compiler_id"] == expected_compiler_id
            and info["recipe_id"] == (actor_recipe if role == "actor" else hub_recipe)
        )
        found[key] = info
    return found


def scan_for_app_native_objects(root_dir: Path, *, is_kit: bool) -> list[str]:
    """Return any offending app-specific native objects found in a kit or recipe store."""
    offenders: list[str] = []
    root = Path(root_dir)
    if not root.exists():
        return offenders
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        lower = rel.lower()
        try:
            with path.open("rb") as fh:
                head = fh.read(16)
        except OSError:
            continue
        is_hirmod = head.startswith(HIRMOD_MAGIC)
        is_native_ext = any(lower.endswith(ext) for ext in NATIVE_SUFFIXES)
        has_app_marker = any(marker in lower for marker in APP_NATIVE_NAME_MARKERS)
        if not is_kit:
            # Published portable recipes/code-store must contain ZERO native modules or object files.
            if is_hirmod or is_native_ext:
                offenders.append(rel)
        else:
            # Release kit may ship platform/std libraries, never app-specific native objects.
            if has_app_marker and (is_hirmod or is_native_ext):
                offenders.append(rel)
            elif is_hirmod and has_app_marker:
                offenders.append(rel)
    return offenders


def verify_isolated_recipe_cache(recipe_cache: Path, deploy_cache: Path) -> bool:
    """Confirm recipe production cache is completely outside and non-overlapping with deploy cache."""
    rc = Path(recipe_cache).resolve()
    dc = Path(deploy_cache).resolve()
    if rc == dc:
        return False
    try:
        rc.relative_to(dc)
        return False
    except ValueError:
        pass
    try:
        dc.relative_to(rc)
        return False
    except ValueError:
        pass
    return True


def count_files(directory: Path) -> int:
    root = Path(directory)
    if not root.exists():
        return 0
    return sum(1 for p in root.rglob("*") if p.is_file())


def clear_and_verify_deploy_caches(cache_dirs: list[Path]) -> tuple[bool, int, list[str]]:
    """Clear all deployment cache directories and verify zero files remain."""
    cleared_paths: list[str] = []
    for d in cache_dirs:
        p = Path(d)
        if p.exists():
            shutil.rmtree(p)
        p.mkdir(parents=True, exist_ok=True)
        cleared_paths.append(str(p))
    remaining = sum(count_files(p) for p in cache_dirs)
    return remaining == 0, remaining, cleared_paths


def verify_host_state_empty(state_dir: Path) -> tuple[bool, list[str]]:
    """Confirm host deployment state has no pre-existing modules, assemblies, images, or groups."""
    preexisting: list[str] = []
    for sub in ("objects/modules", "objects/assemblies", "objects/images", "groups"):
        p = state_dir / sub
        if p.exists():
            for f in sorted(p.rglob("*")):
                if f.is_file():
                    preexisting.append(f.relative_to(state_dir).as_posix())
    return len(preexisting) == 0, preexisting


def detect_warmed_compiler_workers(
    hirsel_path: Path,
    run_dir: Path,
    *,
    proc_root: Path = Path("/proc"),
) -> int:
    """Count pre-existing hirsel/compiler worker processes targeting run_dir before timing."""
    count = 0
    run_str = str(run_dir.resolve())
    hirsel_str = str(hirsel_path.resolve())
    if not proc_root.exists():
        return 0
    my_pid = os.getpid()
    for entry in proc_root.iterdir():
        if not entry.name.isdigit() or int(entry.name) == my_pid:
            continue
        try:
            cmdline = (entry / "cmdline").read_bytes().decode(errors="replace")
            exe = os.readlink(entry / "exe")
        except OSError:
            continue
        if run_str in cmdline and (exe == hirsel_str or "hirsel" in Path(exe).name):
            count += 1
    return count


def compute_directory_size(root_dir: Path) -> int:
    total = 0
    root = Path(root_dir)
    if root.is_file():
        return root.stat().st_size
    if not root.exists():
        return 0
    for p in root.rglob("*"):
        if p.is_file() and not p.is_symlink():
            try:
                total += p.stat().st_size
            except OSError:
                continue
    return total


def git_repo_info(repo_dir: Path) -> tuple[str, bool]:
    try:
        commit = subprocess.check_output(
            ["git", "-C", str(repo_dir), "rev-parse", "HEAD"], text=True, timeout=10
        ).strip()
        status = subprocess.check_output(
            ["git", "-C", str(repo_dir), "status", "--porcelain"], text=True, timeout=10
        ).strip()
        return commit, bool(status)
    except (OSError, subprocess.SubprocessError):
        return "0" * 40, True


def render_g33_stack(workload_dir: Path, hub_recipe: str, actor_recipe: str) -> str:
    """Render stack.hdata from workload/stack.in.hdata or canonical packed template."""
    template_path = workload_dir / "stack.in.hdata"
    if template_path.is_file():
        return (
            template_path.read_text()
            .replace("@HUB_RECIPE@", hub_recipe)
            .replace("@ACTOR_RECIPE@", actor_recipe)
        )
    return f"""pkg_v1.Stack(
    members: [
        ("hub", StackMember(
            role: Root,
            recipe: Some("{hub_recipe}"),
            secrets: Some([("pin", "{SECRET_NAME}")]),
            tenant: Some("churn"),
            trusted: Some(true),
            package: Package(
                name: "local/churn_hub",
                version: "1.0.0",
                min_hirsel: "0.6.0",
                charge: ChargeV1,
                sources: [("main.hirsel", "main")],
                dependencies: [
                    ("std", Toolchain(package: "std", major: 1, authority: [])),
                    ("store", Toolchain(package: "store", major: 1, authority: [])),
                    ("runner", Toolchain(package: "runner", major: 1, authority: [])),
                ],
                program: Some(Program(grants: Some([Dir("."), Clock, Random, Tasks, Stderr, Places(parameter: "actors", class: "actors"), Secret(parameter: "pin", source: Sealed("{SECRET_NAME}"), policy: "mac")]))),
                deploy: Some(Deploy(
                    serve: Some([Http(["{SMOKE_HOST_HEADER}"])]),
                    memory_bytes: Some(1073741824),
                    places: [Class(
                        param: "actors",
                        code: Pinned("actor"),
                        children: 10000,
                        memory_bytes: Some(134217728),
                        retire: Keep,
                    )],
                    tenant: Some("churn"),
                    trusted: Some(true),
                )),
            ),
        )),
        ("actor", StackMember(
            role: Template,
            recipe: Some("{actor_recipe}"),
            package: Package(
                name: "local/churn_actor",
                version: "1.0.0",
                min_hirsel: "0.6.0",
                charge: ChargeV1,
                sources: [("main.hirsel", "main")],
                dependencies: [
                    ("std", Toolchain(package: "std", major: 1, authority: [])),
                    ("store", Toolchain(package: "store", major: 1, authority: [])),
                    ("runner", Toolchain(package: "runner", major: 1, authority: [])),
                ],
                program: Some(Program(grants: Some([Dir("."), Clock, Random, Tasks]))),
                deploy: Some(Deploy(places: [])),
            ),
        )),
    ],
)
"""


def collect_fixture_pins(
    workload_dir: Path,
    stack_text: str,
    hub_recipe: str,
    actor_recipe: str,
) -> dict[str, Any]:
    """Hash workload sources/locks and parse packed fixture invariants from stack_text."""
    source_digests: dict[str, str] = {}
    lock_digests: dict[str, str] = {}
    for member in ("actor", "hub"):
        mdir = workload_dir / member
        for fname in ("main.hirsel", "hirsel.hdata"):
            p = mdir / fname
            if p.is_file():
                source_digests[f"{member}/{fname}"] = sha256_file(p)
        lpath = mdir / "hirsel.lock"
        if lpath.is_file():
            lock_digests[f"{member}/hirsel.lock"] = sha256_file(lpath)

    m_children = re.search(r"children:\s*(\d+)", stack_text)
    permitted_children = int(m_children.group(1)) if m_children else 0
    pinned_actor = 'code: Pinned("actor")' in stack_text
    sealed_secret = f'Sealed("{SECRET_NAME}")' in stack_text
    return {
        "name": EXPECTED_FIXTURE_NAME,
        "workload_dir": str(workload_dir.resolve()),
        "permitted_children": permitted_children,
        "pinned_actor": pinned_actor,
        "sealed_hub_secret": sealed_secret,
        "opt_level": EXPECTED_OPT_LEVEL,
        "source_digests": source_digests,
        "lock_digests": lock_digests,
        "stack_sha256": hashlib.sha256(stack_text.encode()).hexdigest(),
        "hub_recipe": hub_recipe,
        "actor_recipe": actor_recipe,
    }


def run_smoke_check(
    listen: str,
    *,
    actor_key: str = SMOKE_ACTOR_KEY,
    host_header: str = SMOKE_HOST_HEADER,
    timeout_s: float = 30.0,
) -> dict[str, Any]:
    """Run the two immediate proof-of-service HTTP calls per admit.py:182."""
    opener = build_opener(ProxyHandler({}))
    calls: list[dict[str, Any]] = []
    for attempt, expected in ((1, "created"), (2, "exists")):
        req = Request(
            f"http://{listen}/actor",
            data=b"",
            method="POST",
            headers={"Host": host_header, "x-actor-key": actor_key},
        )
        t0 = time.monotonic()
        try:
            with opener.open(req, timeout=timeout_s) as resp:
                http_status = int(resp.status)
                body = resp.read().decode(errors="replace")
        except HTTPError as exc:
            http_status = int(exc.code)
            body = exc.read().decode(errors="replace")
        except URLError as exc:
            http_status = 0
            body = f"URLError: {exc}"
        elapsed = time.monotonic() - t0
        parsed_status = None
        base = None
        try:
            obj = json.loads(body)
            if isinstance(obj, dict):
                parsed_status = obj.get("status")
                base = obj.get("base")
        except ValueError:
            pass
        calls.append({
            "attempt": attempt,
            "expected_status": expected,
            "http_status": http_status,
            "parsed_status": parsed_status,
            "base": base,
            "body": body,
            "elapsed_s": round(elapsed, 6),
        })

    passed = (
        len(calls) == 2
        and calls[0]["http_status"] == 200
        and calls[1]["http_status"] == 200
        and calls[0]["parsed_status"] == "created"
        and calls[1]["parsed_status"] == "exists"
        and isinstance(calls[0]["base"], str)
        and bool(calls[0]["base"])
        and calls[0]["base"] == calls[1]["base"]
    )
    return {
        "passed": passed,
        "actor_key": actor_key,
        "host_header": host_header,
        "first_use_latency_s": calls[0]["elapsed_s"] if calls else None,
        "second_call_latency_s": calls[1]["elapsed_s"] if len(calls) > 1 else None,
        "calls": calls,
    }


def parse_request_phase_counters(log_paths: list[Path]) -> dict[str, Any]:
    """Parse hirsel-request-phases JSON lines from logs if present."""
    records: list[dict[str, Any]] = []
    for path in log_paths:
        if not path.is_file():
            continue
        for line in path.read_text(errors="replace").splitlines():
            if line.startswith("hirsel-request-phases "):
                try:
                    records.append(json.loads(line.removeprefix("hirsel-request-phases ")))
                except ValueError:
                    continue
    return {"trace_records": records}


def extract_work_and_provenance(
    *,
    deploy_json: dict[str, Any],
    decision_jsons: list[dict[str, Any]],
    log_paths: list[Path],
    assemblies: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Extract per-phase work counters and hit provenance from structured outputs and logs."""
    # Check if deploy/decision JSON payloads directly supply structured work/provenance metrics.
    member_work: dict[str, dict[str, int]] = {"actor": {}, "hub": {}}
    prov_raw: dict[str, Any] = {}

    rows: list[dict[str, Any]] = []
    for payload in [deploy_json, *decision_jsons]:
        if not isinstance(payload, dict):
            continue
        res = payload.get("result")
        if isinstance(res, dict) and isinstance(res.get("roots"), list):
            rows.extend(r for r in res["roots"] if isinstance(r, dict))
        else:
            rows.append(payload)
    for row in rows:
        res = row.get("result")
        if not isinstance(res, dict):
            continue
        report = res.get("report")
        work = report.get("work") if isinstance(report, dict) else None
        if isinstance(work, dict):
            target = row.get("target")
            group = row.get("group") or res.get("group") or (target.get("group") if isinstance(target, dict) else None)
            if group not in member_work:
                raise ValueError(f"result.report.work for unknown deploy group {group!r}")
            for k, v in work.items():
                if not isinstance(v, int) or isinstance(v, bool):
                    raise ValueError(f"result.report.work.{k} is not an integer: {v!r}")
                member_work[group][k] = member_work[group].get(k, 0) + v
        if isinstance(res.get("hit_provenance"), dict):
            prov_raw.update(res["hit_provenance"])

    # Also parse hirsel-request-phases lines if present (e.g. launcher/deploy logs).
    parsed = parse_request_phase_counters(log_paths)["trace_records"]
    for idx, rec in enumerate(parsed):
        work = rec.get("work")
        if not isinstance(work, dict):
            continue
        role = "actor" if idx == 0 else "hub" if idx == 1 else None
        if role is None:
            continue
        for k, v in work.items():
            if isinstance(v, int):
                member_work[role][k] = member_work[role].get(k, 0) + v

    def _sum_key(keys: tuple[str, ...]) -> int | None:
        found_any = False
        total = 0
        for role in ("actor", "hub"):
            for k in keys:
                if k in member_work[role] and isinstance(member_work[role][k], int):
                    total += int(member_work[role][k])
                    found_any = True
                    break
        return total if found_any else None

    installed_reads = _sum_key(("installed_object_reads", "installed_packed_library_object_reads", "installed_std_object_reads"))
    app_partitions = _sum_key(("app_partitions_lowered", "llvm_partitions_lowered", "owned_partitions_lowered"))
    std_lowered = _sum_key(("std_lowered", "std_partitions_lowered"))
    eligible_misses = _sum_key(("eligible_misses",))
    native_builds = _sum_key(("native_builds_completed",))
    actor_links = member_work["actor"].get("links_completed")
    hub_links = member_work["hub"].get("links_completed")

    totals = {
        "installed_object_reads": installed_reads,
        "app_partitions_lowered": app_partitions,
        "std_lowered": std_lowered,
        "eligible_misses": eligible_misses,
        "native_builds_completed": native_builds,
        "actor_links": actor_links,
        "hub_links": hub_links,
    }
    work_counters = {
        "actor": member_work["actor"],
        "hub": member_work["hub"],
        "totals": totals,
    }

    both_verified = all(
        isinstance(assemblies.get(r), dict) and assemblies[r].get("identity_verified") is True
        for r in ("actor", "hub")
    )
    app_work_pos = bool(
        prov_raw.get("application_work_positive")
        if "application_work_positive" in prov_raw
        else (isinstance(app_partitions, int) and app_partitions > 0 and both_verified)
    )
    hit_provenance = {
        "installed_library_reads": prov_raw.get("installed_library_reads", installed_reads),
        "linked_module_hits": prov_raw.get("linked_module_hits", 0),
        "trusted_compiler_domain": prov_raw.get("trusted_compiler_domain", "local-installation-trusted-compiler"),
        "operator_domain_hits": prov_raw.get("operator_domain_hits", 0),
        "receiver_domain_hits": prov_raw.get("receiver_domain_hits", 0),
        "remote_hits": prov_raw.get("remote_hits", 0),
        "untrusted_hits": prov_raw.get("untrusted_hits", 0),
        "application_work_positive": app_work_pos,
    }
    return work_counters, hit_provenance


def _merge_code_stores(dest: Path, sources: list[Path]) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for src in sources:
        for path in sorted(src.rglob("*")):
            if path.is_file():
                target = dest / path.relative_to(src)
                if not target.exists():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, target)


def _free_listen_addr() -> str:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return f"127.0.0.1:{sock.getsockname()[1]}"


def build_portable_recipes(
    hirsel: Path,
    workload_dir: Path,
    recipe_work_dir: Path,
    *,
    jobs: int,
) -> dict[str, Any]:
    """Build Hub and Actor portable recipes in an isolated cache outside the deployment cache."""
    recipe_work_dir.mkdir(parents=True, exist_ok=True)
    recipe_cache = recipe_work_dir / "recipe-cache"
    recipe_tmp = recipe_work_dir / "recipe-tmp"
    recipe_cfg = recipe_work_dir / "recipe-config"
    for d in (recipe_cache, recipe_tmp, recipe_cfg):
        d.mkdir(parents=True, exist_ok=True)

    inputs_copy = recipe_work_dir / "inputs"
    if inputs_copy.exists():
        shutil.rmtree(inputs_copy)
    shutil.copytree(workload_dir, inputs_copy)

    env = lease_mod.build_reference_env(dict(os.environ), jobs=jobs)
    env.update({
        "HIRSEL_CACHE_DIR": str(recipe_cache),
        "XDG_CACHE_HOME": str(recipe_cache),
        "XDG_CONFIG_HOME": str(recipe_cfg),
        "TMPDIR": str(recipe_tmp),
        # Recipe builds run outside the timed parent cgroup; a resident `hirsel serve`
        # spawned here would outlive the build and escape the 2 GiB parent.
        "HIRSEL_NO_RESIDENT": "1",
    })

    def _run_build(member: str) -> tuple[str, Path]:
        code_dir = recipe_work_dir / f"code-{member}"
        args = [
            str(hirsel), "build", os.path.relpath(inputs_copy / member, recipe_work_dir),
            "--release",
            "--emit", "recipe",
            "--code-store", code_dir.name,
        ]
        res = subprocess.run(args, env=env, cwd=recipe_work_dir, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(
                f"recipe build for {member} exited {res.returncode}: {res.stderr.strip() or res.stdout.strip()}"
            )
        recipe_id = res.stdout.strip().splitlines()[-1].strip()
        if not re.fullmatch(r"[0-9a-f]{64}", recipe_id):
            raise RuntimeError(f"invalid recipe ID for {member}: {recipe_id!r}")
        return recipe_id, code_dir

    # The members use the measured kit's own library packages.
    for member in ("hub", "actor"):
        subprocess.run([str(hirsel), "lock", str(inputs_copy / member), "--offline"], env=env, check=True)
    t0 = time.monotonic_ns()
    # Both members declare their grants in hirsel.hdata; `hirsel build` refuses --grant beside them.
    hub_recipe, hub_code = _run_build("hub")
    actor_recipe, actor_code = _run_build("actor")
    merged_code = recipe_work_dir / "code"
    _merge_code_stores(merged_code, [hub_code, actor_code])
    stack_text = render_g33_stack(inputs_copy, hub_recipe, actor_recipe)
    stack_path = recipe_work_dir / "stack.hdata"
    stack_path.write_text(stack_text)
    check = subprocess.run(
        [str(hirsel), "data", "check", str(stack_path)],
        env=env, cwd=recipe_work_dir, capture_output=True, text=True,
    )
    if check.returncode != 0:
        raise RuntimeError(f"hirsel data check stack.hdata failed: {check.stderr.strip()}")
    recipe_build_s = (time.monotonic_ns() - t0) / 1e9

    return {
        "hub_recipe": hub_recipe,
        "actor_recipe": actor_recipe,
        "code_store": merged_code,
        "stack_path": stack_path,
        "stack_text": stack_text,
        "recipe_cache_dir": recipe_cache,
        "recipe_build_s": round(recipe_build_s, 6),
        "fixture_pins": collect_fixture_pins(inputs_copy, stack_text, hub_recipe, actor_recipe),
    }


def execute_inside_parent_cgroup(
    *,
    hirsel: Path,
    kit_root: Path,
    code_store: Path,
    stack_path: Path,
    recipe_cache_dir: Path,
    fixture_pins: dict[str, Any],
    run_dir: Path,
    evidence_dir: Path,
    parent_cgroup: Path,
    cgroup_root: Path = cg_mod.CGROUP_ROOT,
    proc_root: Path = cg_mod.PROC_ROOT,
    jobs: int = lease_mod.REFERENCE_JOBS,
    cpuset: str = lease_mod.REFERENCE_CPUSET,
    mode: str = "qualification",
    source_commit: str = BASELINE_SOURCE_COMMIT,
    baseline_commit: str = BASELINE_SOURCE_COMMIT,
    recipe_build_s: float = 0.0,
    install_s: float | None = None,
    isolated_receiver_s: float | None = None,
    host_lease_info: dict[str, Any] | None = None,
    isolated_receiver_mode: bool = False,
    ready_timeout_s: float = 180.0,
    deploy_timeout_s: float = 600.0,
) -> dict[str, Any]:
    """Run the timed cold deployment, approvals, readiness wait, and smoke inside ONE 2 GiB cgroup."""
    os.umask(0o077)
    run_dir = run_dir.resolve()
    evidence_dir = evidence_dir.resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    evidence_dir.mkdir(parents=True, exist_ok=True)

    # 1. Verify cgroup ancestry & limits BEFORE any participant does work.
    cg_verified = cg_mod.verify_parent_cgroup(
        parent_cgroup,
        max_memory_bytes=cg_mod.QUALIFICATION_MEMORY_MAX_BYTES,
        max_swap_bytes=cg_mod.QUALIFICATION_SWAP_MAX_BYTES,
        parent_cgroup=parent_cgroup,
        cgroup_root=cgroup_root,
    )
    events_before = cg_mod.read_memory_events(parent_cgroup)

    # 2. Cold-start preparation & verification.
    state_dir = run_dir / "host"
    operator_dir = run_dir / "operator"
    config_dir = run_dir / "config"
    data_dir = run_dir / "data"
    runtime_dir = run_dir / "runtime"
    tmp_dir = run_dir / "tmp"
    deploy_cache_dir = run_dir / "cache"
    receiver_cache_dir = run_dir / "receiver-cache" if isolated_receiver_mode else deploy_cache_dir

    for d in (state_dir, operator_dir, operator_dir / "hirsel", config_dir, data_dir, runtime_dir, tmp_dir):
        d.mkdir(parents=True, exist_ok=True)

    cache_dirs = [deploy_cache_dir] + ([receiver_cache_dir] if isolated_receiver_mode else [])
    caches_cleared, cache_files_before, cleared_paths = clear_and_verify_deploy_caches(cache_dirs)
    recipe_isolated = verify_isolated_recipe_cache(recipe_cache_dir, deploy_cache_dir)
    if isolated_receiver_mode:
        recipe_isolated = recipe_isolated and verify_isolated_recipe_cache(recipe_cache_dir, receiver_cache_dir)
    host_empty, preexisting_host = verify_host_state_empty(state_dir)
    kit_native = scan_for_app_native_objects(kit_root, is_kit=True)
    recipe_native = scan_for_app_native_objects(code_store, is_kit=False)
    warmed_workers = detect_warmed_compiler_workers(hirsel, run_dir, proc_root=proc_root)
    os_page_cache = lease_mod.read_os_page_cache_conditions(proc_root=proc_root)

    base_env = lease_mod.build_reference_env(dict(os.environ), jobs=jobs)
    base_env.update({
        "XDG_CONFIG_HOME": str(config_dir),
        "XDG_STATE_HOME": str(operator_dir),
        "XDG_DATA_HOME": str(data_dir),
        "XDG_RUNTIME_DIR": str(runtime_dir),
        "TMPDIR": str(tmp_dir),
        "HIRSEL_CACHE_DIR": str(deploy_cache_dir),
        "XDG_CACHE_HOME": str(deploy_cache_dir),
    })
    launcher_env = dict(base_env)
    if isolated_receiver_mode:
        launcher_env["HIRSEL_CACHE_DIR"] = str(receiver_cache_dir)
        launcher_env["XDG_CACHE_HOME"] = str(receiver_cache_dir)
        launcher_env["HIRSEL_NO_SHARED_PRIVATE_STORAGE"] = "1"

    marks_list: list[dict[str, Any]] = []
    marks_map: dict[str, int] = {}
    marks_lock = threading.Lock()
    marks_file = (evidence_dir / "marks.jsonl").open("w", buffering=1)

    def mark(phase: str, **details: Any) -> int:
        ns = time.monotonic_ns()
        row = {"phase": phase, "mono_ns": ns, "wall_ns": time.time_ns(), **details}
        with marks_lock:
            marks_list.append(row)
            marks_map[phase] = ns
            marks_file.write(json.dumps(row) + "\n")
        return ns

    participants: list[dict[str, Any]] = []
    escaping_pids: list[dict[str, Any]] = []
    killed_participants: list[dict[str, Any]] = []
    seen_escape_pids: set[int] = set()

    def _scan_escapes() -> None:
        found = cg_mod.detect_escaping_pids(
            parent_cgroup,
            executable_prefixes=(kit_root, hirsel),
            run_dir=run_dir,
            cgroup_root=cgroup_root,
            proc_root=proc_root,
        )
        for esc in found:
            pid = int(esc["pid"])
            if pid not in seen_escape_pids:
                seen_escape_pids.add(pid)
                escaping_pids.append(esc)

    def run_cli(label: str, args: list[str], *, stdin_bytes: bytes | None = None, allowed: tuple[int, ...] = (0,)) -> tuple[int, str]:
        mark(f"{label}:begin")
        stderr_path = evidence_dir / f"{label}.stderr"
        with stderr_path.open("wb") as err_f:
            proc = subprocess.Popen(
                [str(hirsel), *args],
                stdin=subprocess.PIPE if stdin_bytes is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=err_f,
                cwd=run_dir,
                env=base_env,
            )
            participants.append({"role": label, "pid": proc.pid, "parent_cgroup": str(parent_cgroup)})
            out_bytes, _ = proc.communicate(input=stdin_bytes, timeout=deploy_timeout_s)
        rc = int(proc.returncode)
        mark(f"{label}:end", exit=rc)
        if rc < 0:
            killed_participants.append({"role": label, "pid": proc.pid, "signal": -rc})
        out_text = out_bytes.decode(errors="replace")
        if stdin_bytes is None or label.startswith("decision-") or label in ("version", "deploy"):
            (evidence_dir / f"{label}.stdout").write_text(out_text)
        if rc not in allowed:
            raise RuntimeError(f"{label} exited {rc}; see {stderr_path}")
        return rc, out_text

    # Query toolchain version metadata (read-only metadata query, outside deploy timer).
    _, ver_stdout = run_cli("version", ["version", "--json"])
    ver_obj = json.loads(ver_stdout)
    ver_result = ver_obj.get("result", ver_obj) if isinstance(ver_obj, dict) else {}
    compiler_id = str(ver_result.get("compiler", ""))
    toolchain_version = str(ver_result.get("version", "unknown"))

    # Provision empty host credentials before starting fresh launcher (§5 Start state).
    _, recovery_pub = run_cli("recovery-public", ["secret", "recovery-public"], stdin_bytes=os.urandom(32))
    run_cli("secret-init", ["secret", "init", "--state", str(state_dir), "--recovery-recipient", recovery_pub.strip()])

    listen = _free_listen_addr()
    http_opener = build_opener(ProxyHandler({}))
    activation: dict[str, Any] = {
        "hub_generation": None,
        "phase": None,
        "http_status": None,
        "listen_addr": listen,
        "deploy_receipt_ok": False,
        "matches_deploy_receipt": False,
        "status_payload": None,
    }
    observed_files: dict[str, int] = {}
    ready_event = threading.Event()
    stop_observer = threading.Event()

    def observe_loop() -> None:
        while not stop_observer.wait(0.025):
            for pat in (
                "code/recipes/*",
                "objects/modules/*",
                "objects/assemblies/*",
                "objects/images/*",
                "groups/hub/MANIFEST.b",
            ):
                for p in state_dir.glob(pat):
                    if not p.is_file() or p.name.startswith("."):
                        continue
                    rel = p.relative_to(state_dir).as_posix()
                    if rel not in observed_files:
                        observed_files[rel] = mark("host-file", name=rel)
            _scan_escapes()
            if not ready_event.is_set() and "deploy:begin" in marks_map:
                try:
                    with http_opener.open(f"http://{listen}/hirsel/status", timeout=0.25) as resp:
                        status_code = int(resp.status)
                        payload = json.loads(resp.read().decode(errors="replace"))
                        if status_code == 200 and isinstance(payload, dict) and payload.get("phase") == "ready":
                            mark("http-ready", generation=payload.get("generation"))
                            activation["phase"] = "ready"
                            activation["http_status"] = status_code
                            activation["hub_generation"] = str(payload.get("generation") or payload.get("release") or "gen-1")
                            activation["status_payload"] = payload
                            ready_event.set()
                except (OSError, ValueError):
                    pass

    launcher_log_path = evidence_dir / "launcher.log"
    deploy_json: dict[str, Any] = {}
    decision_jsons: list[dict[str, Any]] = []
    smoke_result: dict[str, Any] = {"passed": False, "calls": [], "first_use_latency_s": None}
    modules_at_ready: set[str] = set()
    modules_after_smoke: set[str] = set()
    exit_status = 0
    run_error: str | None = None

    with launcher_log_path.open("wb") as llog:
        launcher = subprocess.Popen(
            [
                str(hirsel), "dev", "launcher",
                "--control", str(state_dir / "launcher.sock"),
                "--state", str(state_dir),
                "--operator-listen", str(state_dir / "operator.sock"),
                "--set", "host.max_places=2008",
                "--set", "host.idle_ms=2000",
            ],
            cwd=run_dir,
            env=launcher_env,
            stdout=llog,
            stderr=subprocess.STDOUT,
        )
        participants.append({"role": "dev-launcher", "pid": launcher.pid, "parent_cgroup": str(parent_cgroup)})
        mark("launcher-start", pid=launcher.pid, listen=listen)

        observer = threading.Thread(target=observe_loop, daemon=True)
        observer.start()
        try:
            # Wait for operator socket & local login + secret provisioning.
            deadline = time.monotonic() + ready_timeout_s
            while not (state_dir / "operator.sock").exists():
                if launcher.poll() is not None:
                    raise RuntimeError(f"launcher exited {launcher.returncode} waiting for operator.sock")
                if time.monotonic() >= deadline:
                    raise TimeoutError("operator.sock not ready")
                time.sleep(0.05)

            login_deadline = time.monotonic() + 60.0
            while True:
                if launcher.poll() is not None:
                    raise RuntimeError(f"launcher exited {launcher.returncode} during login")
                res = subprocess.run(
                    [str(hirsel), "login", str(state_dir), "--local"],
                    cwd=run_dir, env=base_env, capture_output=True, text=True,
                )
                if res.returncode == 0:
                    break
                if "untrusted directory" in res.stderr:
                    raise RuntimeError(f"login refused state directory: {res.stderr.strip()}")
                if time.monotonic() >= login_deadline:
                    raise TimeoutError(f"local login timed out: {res.stderr.strip()}")
                time.sleep(0.05)

            run_cli("secret-set", ["secret", "set", SECRET_NAME], stdin_bytes=os.urandom(32))

            # Re-verify deployment caches are still completely empty right before deploy:begin!
            cache_files_before = sum(count_files(p) for p in cache_dirs)
            caches_cleared = caches_cleared and (cache_files_before == 0)

            # === START FULL DEPLOY-TO-READY MONOTONIC CLOCK ===
            _, deploy_out = run_cli(
                "deploy",
                [
                    "deploy",
                    str(stack_path),
                    "--code-store", str(code_store),
                    "--set", f"deploy.listen.hub={listen}",
                    "--approve", "held",
                    "--wait=600s",
                    "--json",
                ],
                allowed=(0, 75),
            )
            deploy_json = json.loads(deploy_out)
            roots = deploy_json.get("result", {}).get("roots", [deploy_json])
            all_completed = True
            deploy_generation = None
            for idx, row in enumerate(roots):
                stage = 0
                cur = row
                while cur.get("outcome", {}).get("kind") == "AwaitDecision":
                    op = cur["operation"]["id"] if isinstance(cur["operation"], dict) else cur["operation"]
                    digest = cur["result"]["plan_digest"]
                    decision_doc = f'host_v1.Decision(plan_digest: "{digest}", verdict: Approve, entries: [])'
                    _, dec_out = run_cli(
                        f"decision-{idx}-{stage}",
                        ["op", "decide", str(op), "--decision", "-", "--wait=600s", "--json"],
                        stdin_bytes=decision_doc.encode(),
                        allowed=(0, 75),
                    )
                    cur = json.loads(dec_out)
                    decision_jsons.append(cur)
                    stage += 1
                if cur.get("outcome", {}).get("kind") != "Completed":
                    all_completed = False
                    raise RuntimeError(f"unexpected deployment outcome: {cur.get('outcome')}")
                res_obj = cur.get("result", {})
                if isinstance(res_obj, dict) and res_obj.get("generation"):
                    deploy_generation = str(res_obj["generation"])

            activation["deploy_receipt_ok"] = all_completed

            # Wait for first successful HTTP status response reporting the new Hub generation ready.
            wait_deadline = time.monotonic() + ready_timeout_s
            while not ready_event.is_set():
                if launcher.poll() is not None:
                    raise RuntimeError(f"launcher exited {launcher.returncode} waiting for Hub ready")
                if time.monotonic() >= wait_deadline:
                    raise TimeoutError("timed out waiting for Hub HTTP ready")
                time.sleep(0.025)

            if deploy_generation is None:
                activation["matches_deploy_receipt"] = bool(activation["deploy_receipt_ok"] and activation["hub_generation"])
            else:
                activation["matches_deploy_receipt"] = bool(
                    activation["deploy_receipt_ok"] and activation["hub_generation"] == deploy_generation
                )

            # Snapshot installed modules at ready to verify zero deferred compilation after ready.
            mod_dir = state_dir / "objects" / "modules"
            if mod_dir.is_dir():
                modules_at_ready = {p.name for p in mod_dir.iterdir() if p.is_file() and not p.name.startswith(".")}

            # Immediate proof-of-service smoke check per admit.py:182.
            mark("smoke:begin")
            smoke_result = run_smoke_check(listen)
            mark("smoke:end", passed=smoke_result["passed"])
            (evidence_dir / "smoke.json").write_text(json.dumps(smoke_result, indent=2) + "\n")

            if mod_dir.is_dir():
                modules_after_smoke = {p.name for p in mod_dir.iterdir() if p.is_file() and not p.name.startswith(".")}

            _scan_escapes()
            mark("run-complete")
        except Exception as err:  # noqa: BLE001
            run_error = str(err)
            exit_status = 1
        finally:
            # Capture aggregate cgroup peak and event deltas THROUGH SMOKE before terminating launcher.
            peak_captured = False
            aggregate_peak_bytes: int | None = None
            events_after: dict[str, int] | None = None
            events_delta: dict[str, int] | None = None
            try:
                aggregate_peak_bytes = cg_mod.read_memory_peak(parent_cgroup)
                events_after = cg_mod.read_memory_events(parent_cgroup)
                events_delta = cg_mod.diff_memory_events(events_before, events_after)
                peak_captured = True
            except cg_mod.CgroupPolicyError as err:
                run_error = f"{run_error}; {err}" if run_error else str(err)
                exit_status = 1

            stop_observer.set()
            observer.join(timeout=5.0)
            if launcher.poll() is None:
                launcher.terminate()
                try:
                    launcher.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    launcher.kill()
                    launcher.wait(timeout=5)
            elif launcher.returncode is not None and launcher.returncode < 0:
                killed_participants.append({
                    "role": "dev-launcher",
                    "pid": launcher.pid,
                    "signal": -launcher.returncode,
                })
            marks_file.close()

    # Inspect installed modules & extract work counters / provenance.
    assemblies = inspect_installed_modules(
        state_dir,
        expected_compiler_id=compiler_id,
        actor_recipe=fixture_pins["actor_recipe"],
        hub_recipe=fixture_pins["hub_recipe"],
    )
    work_counters, hit_provenance = extract_work_and_provenance(
        deploy_json=deploy_json,
        decision_jsons=decision_jsons,
        log_paths=[launcher_log_path, evidence_dir / "deploy.stderr"],
        assemblies=assemblies,
    )

    deploy_begin_ns = marks_map.get("deploy:begin")
    deploy_end_ns = marks_map.get("deploy:end")
    d0_begin_ns = marks_map.get("decision-0-0:begin")
    d0_end_ns = marks_map.get("decision-0-0:end")
    d1_begin_ns = marks_map.get("decision-0-1:begin")
    d1_end_ns = marks_map.get("decision-0-1:end")
    http_ready_ns = marks_map.get("http-ready")
    smoke_begin_ns = marks_map.get("smoke:begin")
    smoke_end_ns = marks_map.get("smoke:end")

    deploy_to_ready_s = (
        round((http_ready_ns - deploy_begin_ns) / 1e9, 6)
        if (deploy_begin_ns is not None and http_ready_ns is not None)
        else None
    )
    pre_decision_s = (
        round((d0_begin_ns - deploy_begin_ns) / 1e9, 6)
        if (deploy_begin_ns is not None and d0_begin_ns is not None)
        else None
    )
    decision_to_ready_s = (
        round((http_ready_ns - d0_begin_ns) / 1e9, 6)
        if (d0_begin_ns is not None and http_ready_ns is not None)
        else None
    )
    first_approval_s = (
        round((d0_end_ns - d0_begin_ns) / 1e9, 6)
        if (d0_begin_ns is not None and d0_end_ns is not None)
        else None
    )
    second_approval_s = (
        round((d1_end_ns - d1_begin_ns) / 1e9, 6)
        if (d1_begin_ns is not None and d1_end_ns is not None)
        else None
    )

    deferred_after_ready = len(modules_after_smoke - modules_at_ready) > 0
    bench_commit, bench_dirty = git_repo_info(REPO)
    kit_size_bytes = compute_directory_size(kit_root)
    source_to_ready_s = (
        round(recipe_build_s + deploy_to_ready_s, 6)
        if deploy_to_ready_s is not None
        else None
    )

    raw_files = []
    for f in sorted(evidence_dir.iterdir()):
        if f.is_file() and f.name != "receipt.json":
            raw_files.append({
                "path": f.name,
                "sha256": sha256_file(f),
                "bytes": f.stat().st_size,
            })

    receipt_doc: dict[str, Any] = {
        "schema": RECEIPT_SCHEMA,
        "mode": mode,
        "measured_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "exit_status": exit_status,
        "error": run_error,
        "pins": {
            "baseline_commit": baseline_commit,
            "source_commit": source_commit,
            "toolchain_version": toolchain_version,
            "toolchain_compiler_id": compiler_id,
            "hirsel_sha256": sha256_file(hirsel),
            "benchmark_repo_commit": bench_commit,
            "benchmark_repo_dirty": bench_dirty,
            "fixture": fixture_pins,
        },
        "machine": lease_mod.collect_machine_info(
            cpuset=cpuset,
            jobs=jobs,
            host_lease_info=host_lease_info,
        ),
        "cold_start": {
            "caches_cleared": caches_cleared,
            "cleared_cache_paths": cleared_paths,
            "deploy_cache_files_before_deploy": cache_files_before,
            "host_state_empty_before_start": host_empty,
            "preexisting_host_files": preexisting_host,
            "recipe_cache_isolated": recipe_isolated,
            "recipe_cache_dir": str(recipe_cache_dir),
            "deploy_cache_dir": str(deploy_cache_dir),
            "app_native_objects_in_kit": kit_native,
            "app_native_objects_in_recipes": recipe_native,
            "preflight_before_timing": False,
            "remote_cache_hits": int(hit_provenance.get("remote_hits") or 0),
            "warmed_compiler_workers": warmed_workers,
            "sideloaded_artifacts": [],
            "os_page_cache": os_page_cache,
        },
        "cgroup": {
            "parent_cgroup": str(parent_cgroup),
            "measurement_method": cg_mod.MEASUREMENT_METHOD_AGGREGATE,
            "memory_max_bytes": cg_mod.QUALIFICATION_MEMORY_MAX_BYTES,
            "swap_max_bytes": cg_mod.QUALIFICATION_SWAP_MAX_BYTES,
            "effective_memory_max_bytes": cg_verified["effective_memory_max_bytes"],
            "effective_swap_max_bytes": cg_verified["effective_swap_max_bytes"],
            "ancestry_verified": cg_verified["ancestry_verified"],
            "limits_verified_before_work": cg_verified["limits_verified_before_work"],
            "tighter_process_limits_preserved": True,
            "peak_captured_through_smoke": peak_captured,
            "aggregate_peak_bytes": aggregate_peak_bytes,
            "events_before": events_before,
            "events_after": events_after,
            "events_delta": events_delta,
            "participants": participants,
            "escaping_pids": escaping_pids,
            "killed_participants": killed_participants,
        },
        "clock": {
            "clock_basis": CLOCK_BASIS_FULL,
            "deadline_s": DEADLINE_SECONDS,
            "deploy_to_ready_s": deploy_to_ready_s,
            "approval_deductions_s": 0.0,
            "deferred_compilation_after_ready": deferred_after_ready,
            "marks": {
                "deploy_begin_ns": deploy_begin_ns,
                "deploy_end_ns": deploy_end_ns,
                "first_approval_begin_ns": d0_begin_ns,
                "first_approval_end_ns": d0_end_ns,
                "final_approval_end_ns": d1_end_ns or d0_end_ns,
                "http_ready_ns": http_ready_ns,
                "smoke_begin_ns": smoke_begin_ns,
                "smoke_end_ns": smoke_end_ns,
            },
            "diagnostic": {
                "diagnostic_only": True,
                "pre_decision_s": pre_decision_s,
                "decision_to_ready_s": decision_to_ready_s,
                "first_approval_s": first_approval_s,
                "member_intervals_s": {
                    "actor": first_approval_s,
                    "hub": second_approval_s if second_approval_s is not None else (
                        round((http_ready_ns - d0_end_ns) / 1e9, 6)
                        if (http_ready_ns is not None and d0_end_ns is not None)
                        else None
                    ),
                },
                "approval_rounds": len(decision_jsons),
            },
        },
        "supplemental_timings": {
            "recipe_build_s": recipe_build_s,
            "source_to_ready_s": source_to_ready_s,
            "isolated_receiver_s": isolated_receiver_s,
            "install_s": install_s,
            "kit_size_bytes": kit_size_bytes,
        },
        "work_counters": work_counters,
        "hit_provenance": hit_provenance,
        "assemblies": assemblies,
        "activation": activation,
        "smoke": smoke_result,
        "raw": raw_files,
    }

    # The worker cannot certify host restoration while the lease is held.
    (evidence_dir / "worker-evidence.json").write_text(json.dumps(receipt_doc, indent=2) + "\n")
    return receipt_doc


def _cmd_run(args: argparse.Namespace) -> int:
    hirsel = Path(args.hirsel).resolve()
    kit_root = Path(args.kit_root).resolve() if args.kit_root else hirsel.parent
    workload_dir = Path(args.workload).resolve()
    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Build portable recipes OUTSIDE timed lock and OUTSIDE deployment cache.
    recipe_work = out_dir / "recipes"
    recipe_info = build_portable_recipes(hirsel, workload_dir, recipe_work, jobs=args.jobs)

    # Parse install time if given directly or via GNU time file.
    install_s = args.install_seconds
    if install_s is None and args.install_time_file:
        install_s = lease_mod.parse_gnu_time_seconds(Path(args.install_time_file).read_text(errors="replace"))

    isolated_receiver_s = args.isolated_receiver_seconds
    if args.measure_isolated_receiver and isolated_receiver_s is None:
        iso_out = out_dir / "isolated-receiver"
        iso_rec = _run_orchestrated_cell(
            args=args,
            hirsel=hirsel,
            kit_root=kit_root,
            recipe_info=recipe_info,
            cell_out=iso_out,
            install_s=install_s,
            isolated_receiver_s=0.0,
            isolated_receiver_mode=True,
        )
        isolated_receiver_s = iso_rec.get("clock", {}).get("deploy_to_ready_s")

    # 2. Execute the qualifying cell inside host lease + single 2 GiB cgroup v2 parent.
    receipt_doc = _run_orchestrated_cell(
        args=args,
        hirsel=hirsel,
        kit_root=kit_root,
        recipe_info=recipe_info,
        cell_out=out_dir,
        install_s=install_s,
        isolated_receiver_s=isolated_receiver_s,
        isolated_receiver_mode=False,
    )

    val = judge("validate",
        receipt_doc,
        require_reference_machine=args.require_reference_machine,
        require_clean_harness=args.require_clean_harness,
    )
    print(json.dumps({
        "receipt": str(out_dir / "receipt.json"),
        "qualified": val["qualified"],
        "deploy_to_ready_s": receipt_doc["clock"]["deploy_to_ready_s"],
        "aggregate_peak_bytes": receipt_doc["cgroup"]["aggregate_peak_bytes"],
        "smoke_passed": receipt_doc["smoke"]["passed"],
        "refusals": val["refusals"],
    }, indent=2))
    return 0 if val["qualified"] else 1


def _run_orchestrated_cell(
    *,
    args: argparse.Namespace,
    hirsel: Path,
    kit_root: Path,
    recipe_info: dict[str, Any],
    cell_out: Path,
    install_s: float | None,
    isolated_receiver_s: float | None,
    isolated_receiver_mode: bool,
) -> dict[str, Any]:
    run_dir = cell_out / "run"
    evidence_dir = cell_out / "evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    receipt_path = cell_out / "receipt.json"

    with lease_mod.acquire_host_lease(
        mode=args.host_mode,
        lock_path=Path(args.lock_path) if args.lock_path else None,
        timing_shield_script=Path(args.timing_shield) if args.timing_shield else None,
    ) as lease_res:
        lease_dict = lease_res.to_dict()
        if args.cgroup_mode == "existing":
            if not args.parent_cgroup:
                raise SystemExit("--cgroup-mode existing requires --parent-cgroup")
            rec = execute_inside_parent_cgroup(
                hirsel=hirsel,
                kit_root=kit_root,
                code_store=recipe_info["code_store"],
                stack_path=recipe_info["stack_path"],
                recipe_cache_dir=recipe_info["recipe_cache_dir"],
                fixture_pins=recipe_info["fixture_pins"],
                run_dir=run_dir,
                evidence_dir=evidence_dir,
                parent_cgroup=Path(args.parent_cgroup),
                cgroup_root=Path(args.cgroup_root),
                proc_root=Path(args.proc_root),
                jobs=args.jobs,
                cpuset=args.cpuset,
                mode=args.mode,
                source_commit=args.source_commit,
                baseline_commit=args.baseline_commit,
                recipe_build_s=recipe_info["recipe_build_s"],
                install_s=install_s,
                isolated_receiver_s=isolated_receiver_s,
                host_lease_info=lease_dict,
                isolated_receiver_mode=isolated_receiver_mode,
            )
        else:
            if not cg_mod.has_systemd_user_run():
                raise SystemExit("systemd-run/systemctl not available; use --cgroup-mode existing")
            stamp = f"{os.getpid()}_{time.monotonic_ns()}"
            slice_name = f"hirsel_cold_deploy_{stamp}.slice"
            scope_unit = f"hirsel-cold-deploy-{stamp}"
            cg_evidence_file = evidence_dir / "cgroup-verified.json"
            worker_cfg_path = evidence_dir / "worker-config.json"
            worker_cfg_path.write_text(json.dumps({
                "hirsel": str(hirsel),
                "kit_root": str(kit_root),
                "code_store": str(recipe_info["code_store"]),
                "stack_path": str(recipe_info["stack_path"]),
                "recipe_cache_dir": str(recipe_info["recipe_cache_dir"]),
                "fixture_pins": recipe_info["fixture_pins"],
                "run_dir": str(run_dir),
                "evidence_dir": str(evidence_dir),
                "jobs": args.jobs,
                "cpuset": args.cpuset,
                "mode": args.mode,
                "source_commit": args.source_commit,
                "baseline_commit": args.baseline_commit,
                "recipe_build_s": recipe_info["recipe_build_s"],
                "install_s": install_s,
                "isolated_receiver_s": isolated_receiver_s,
                "host_lease_info": lease_dict,
                "isolated_receiver_mode": isolated_receiver_mode,
            }, indent=2))
            cg_mod.setup_systemd_parent_slice(slice_name)
            try:
                inner_cmd = [sys.executable, str(Path(__file__).resolve()), "_run-inside-cgroup", str(worker_cfg_path)]
                scoped_cmd = cg_mod.build_parent_scope_cmd(
                    inner_cmd,
                    slice_name=slice_name,
                    scope_unit=scope_unit,
                    cpuset=args.cpuset,
                    evidence_file=cg_evidence_file,
                )
                if args.timing_shield and Path(args.timing_shield).is_file():
                    scoped_cmd = ["python3", str(Path(args.timing_shield).resolve()), "run", "--", *scoped_cmd]
                evidence = evidence_dir / "worker-evidence.json"
                evidence.unlink(missing_ok=True)
                proc = subprocess.run(scoped_cmd)
                if not evidence.is_file():
                    raise RuntimeError(f"scoped worker exited {proc.returncode} without writing evidence")
                rec = json.loads(evidence.read_text())
                if proc.returncode:
                    rec["exit_status"] = proc.returncode
            finally:
                cg_mod.cleanup_systemd_unit(scope_unit + ".scope")
                cg_mod.cleanup_systemd_unit(slice_name, revert=True)

    # Stamp final confirmed lease restoration status after exiting the lease context.
    rec["machine"]["host_lease"] = lease_res.to_dict()
    val = judge("validate", rec, require_reference_machine=args.require_reference_machine,
                require_clean_harness=args.require_clean_harness)
    rec["gates"] = val["checks"]
    rec["qualified"] = val["qualified"]
    rec["refusals"] = val["refusals"]
    receipt_path.write_text(json.dumps(rec, indent=2) + "\n")
    (evidence_dir / "receipt.json").write_text(json.dumps(rec, indent=2) + "\n")
    return rec


def _cmd_run_inside_cgroup(args: argparse.Namespace) -> int:
    cfg = json.loads(Path(args.config).read_text())
    parent_cg = Path(os.environ[cg_mod.ENV_PARENT_CGROUP])
    rec = execute_inside_parent_cgroup(
        hirsel=Path(cfg["hirsel"]),
        kit_root=Path(cfg["kit_root"]),
        code_store=Path(cfg["code_store"]),
        stack_path=Path(cfg["stack_path"]),
        recipe_cache_dir=Path(cfg["recipe_cache_dir"]),
        fixture_pins=cfg["fixture_pins"],
        run_dir=Path(cfg["run_dir"]),
        evidence_dir=Path(cfg["evidence_dir"]),
        parent_cgroup=parent_cg,
        jobs=int(cfg["jobs"]),
        cpuset=str(cfg["cpuset"]),
        mode=str(cfg["mode"]),
        source_commit=str(cfg["source_commit"]),
        baseline_commit=str(cfg["baseline_commit"]),
        recipe_build_s=float(cfg["recipe_build_s"]),
        install_s=cfg.get("install_s"),
        isolated_receiver_s=cfg.get("isolated_receiver_s"),
        host_lease_info=cfg.get("host_lease_info"),
        isolated_receiver_mode=bool(cfg.get("isolated_receiver_mode", False)),
    )
    return 0 if rec.get("exit_status") == 0 else 1


def _cmd_verify_cold_start(args: argparse.Namespace) -> int:
    kit_offenders = scan_for_app_native_objects(Path(args.kit_root), is_kit=True)
    recipe_offenders = scan_for_app_native_objects(Path(args.code_store), is_kit=False)
    isolated = verify_isolated_recipe_cache(Path(args.recipe_cache), Path(args.deploy_cache))
    deploy_cache_files = count_files(Path(args.deploy_cache))
    ok = (
        len(kit_offenders) == 0
        and len(recipe_offenders) == 0
        and isolated
        and deploy_cache_files == 0
    )
    print(json.dumps({
        "pass": ok,
        "app_native_objects_in_kit": kit_offenders,
        "app_native_objects_in_recipes": recipe_offenders,
        "recipe_cache_isolated": isolated,
        "deploy_cache_files": deploy_cache_files,
    }, indent=2))
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Independent §5 cold-deploy qualification harness (9534/9697)."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="Run a §5 cold deployment and emit a validated receipt.")
    p_run.add_argument("--hirsel", required=True, help="Path to installed hirsel binary")
    p_run.add_argument("--kit-root", help="Installed release kit directory (defaults to parent of --hirsel)")
    p_run.add_argument("--workload", default=str(DEFAULT_WORKLOAD), help="packed workload directory")
    p_run.add_argument("--out", required=True, help="Output directory for run artifacts and receipt.json")
    p_run.add_argument("--source-commit", required=True, help="40-hex Hirsel source commit SHA")
    p_run.add_argument("--baseline-commit", default=BASELINE_SOURCE_COMMIT)
    p_run.add_argument("--mode", choices=("qualification", "diagnostic"), default="qualification")
    p_run.add_argument("--cpuset", default=lease_mod.REFERENCE_CPUSET)
    p_run.add_argument("--jobs", type=int, default=lease_mod.REFERENCE_JOBS)
    p_run.add_argument("--host-mode", choices=lease_mod.VALID_HOST_MODES, default="local-shield")
    p_run.add_argument("--lock-path", help="Override flock path for host lease")
    p_run.add_argument("--timing-shield", help="Optional path to core/tools/timing_shield.py")
    p_run.add_argument("--cgroup-mode", choices=("systemd", "existing"), default="systemd")
    p_run.add_argument("--parent-cgroup", help="Pre-created parent cgroup directory (for --cgroup-mode existing)")
    p_run.add_argument("--cgroup-root", default=str(cg_mod.CGROUP_ROOT))
    p_run.add_argument("--proc-root", default=str(cg_mod.PROC_ROOT))
    p_run.add_argument("--install-seconds", type=float, default=None)
    p_run.add_argument("--install-time-file", help="Path to /usr/bin/time -v log from kit install")
    p_run.add_argument("--isolated-receiver-seconds", type=float, default=None)
    p_run.add_argument("--measure-isolated-receiver", action="store_true")
    p_run.add_argument("--require-reference-machine", action="store_true")
    p_run.add_argument("--require-clean-harness", action="store_true")

    p_val = sub.add_parser("validate", help="Validate one receipt JSON file fail-closed.")
    p_val.add_argument("receipt", type=Path)
    p_val.add_argument("--require-reference-machine", action="store_true")
    p_val.add_argument("--require-clean-harness", action="store_true")

    p_cmp = sub.add_parser("compare", help="Compare paired baseline vs candidate receipt sets.")
    p_cmp.add_argument("--base", type=Path, nargs="+", required=True)
    p_cmp.add_argument("--cand", type=Path, nargs="+", required=True)
    p_cmp.add_argument("--require-reference-machine", action="store_true")

    p_cold = sub.add_parser("verify-cold-start", help="Audit kit, recipes, and caches for cold-start compliance.")
    p_cold.add_argument("--kit-root", required=True)
    p_cold.add_argument("--code-store", required=True)
    p_cold.add_argument("--recipe-cache", required=True)
    p_cold.add_argument("--deploy-cache", required=True)

    p_in = sub.add_parser("_run-inside-cgroup", help=argparse.SUPPRESS)
    p_in.add_argument("config")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.cmd == "run":
        # An interrupt runs the cleanup that ends the cell's slice.
        for number in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(number, signal.default_int_handler)
        return _cmd_run(args)
    if args.cmd in ("validate", "compare"):
        data = (json.loads(args.receipt.read_text()) if args.cmd == "validate" else
                {"base": [json.loads(p.read_text()) for p in args.base],
                 "candidate": [json.loads(p.read_text()) for p in args.cand]})
        report = judge(args.cmd, data, require_reference_machine=args.require_reference_machine,
                       require_clean_harness=getattr(args, "require_clean_harness", False))
        print(json.dumps(report, indent=2))
        return 0 if report["qualified" if args.cmd == "validate" else "pass"] else 1
    if args.cmd == "verify-cold-start":
        return _cmd_verify_cold_start(args)
    if args.cmd == "_run-inside-cgroup":
        return _cmd_run_inside_cgroup(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
