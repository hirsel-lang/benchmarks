#!/usr/bin/env python3
"""Capture one matched keynote2 CPU profile and archive its inputs and full tables."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

from run import sha256
import keynote2_policy as policy_mod
import keynote2_run as bench


PMU_OPTIONS = ["-N", "-e", "cycles", "-F", "99", "--clockid", "mono", "--call-graph", "dwarf,4096"]
V8_OPTIONS = ["--cpu-prof", "--cpu-prof-interval=1000"]
SAMPLE = re.compile(r"^\s*(\d+\.\d{9}):\s+(\d+)\s+cycles:\s*(.*)$")
FRAME = re.compile(r"^\s*[0-9a-f]+\s+(.*) \((.*)\)\s*$")
LOST = re.compile(r"PERF_RECORD_LOST(?:_SAMPLES)?.*?\blost\s*[:=]?\s*(\d+)")
UNKNOWN = ("[unknown]", "[unknown]")


def save_json(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n")


def named(frame):
    return bool(frame[1]) and frame[1] not in ("[unknown]", "(root)")


def write_tables(out, samples, unit):
    leaves, inclusive = Counter(), Counter()
    counts = Counter(dict.fromkeys(("samples", "all_leaf_weight", "unresolved_leaves",
                                    "unresolved_leaf_weight", "named_caller_samples", "named_caller_weight",
                                    "no_caller_frames", "empty_stacks"), 0))
    for weight, stack in samples:
        counts["samples"] += 1
        counts["all_leaf_weight"] += weight
        leaf = stack[0] if stack else UNKNOWN
        leaves[leaf] += weight
        for frame in set(stack or [UNKNOWN]):
            inclusive[frame] += weight
        if not named(leaf):
            counts["unresolved_leaves"] += 1
            counts["unresolved_leaf_weight"] += weight
        if any(map(named, stack[1:])):
            counts["named_caller_samples"] += 1
            counts["named_caller_weight"] += weight
        if len(stack) < 2:
            counts["no_caller_frames"] += 1
        if not stack:
            counts["empty_stacks"] += 1

    total = counts["all_leaf_weight"]
    if not total:
        raise RuntimeError("profile has no weighted samples")
    for table, weights in (("self", leaves), ("inclusive", inclusive)):
        with (out / f"{table}.tsv").open("w") as f:
            writer = csv.writer(f, delimiter="\t")
            writer.writerow(["image", "symbol", unit, "percent_of_all_leaf_weight"])
            for (image, symbol), weight in sorted(weights.items(), key=lambda item: (-item[1], item[0])):
                writer.writerow([image, symbol, weight, f"{100 * weight / total:.6f}"])
    return {"weight_unit": unit, **counts,
            "named_caller_percent": 100 * counts["named_caller_weight"] / total}


def perf_frame(line):
    match = FRAME.fullmatch(line)
    if not match:
        raise ValueError(f"unrecognized perf frame: {line!r}")
    symbol, image = match.groups()
    return image, symbol


def perf_samples(lines):
    sample = None
    for line in lines:
        line = line.rstrip()
        if match := SAMPLE.fullmatch(line):
            if sample:
                yield sample
            sample = (int(match[1].replace(".", "")), int(match[2]),
                      [perf_frame(match[3])] if match[3] else [])
        elif line.strip():
            if sample is None:
                raise ValueError(f"unrecognized perf script record: {line!r}")
            sample[2].append(perf_frame(line))
    if sample:
        yield sample


def perf_loss(lines):
    lost = 0
    for line in lines:
        if "PERF_RECORD_LOST" in line:
            match = LOST.search(line)
            if not match:
                raise ValueError(f"unrecognized PMU loss record: {line.rstrip()!r}")
            lost += int(match[1])
    return lost


def reduce_perf(out):
    raw = out / "perf.data"
    with (out / "mmap-build-ids.txt").open("w") as f:
        subprocess.run(["perf", "buildid-list", "-i", raw], stdout=f, check=True)
    cmd = ["perf", "script", "--ns", "-F", "time,period,event,ip,sym,dso", "-i", raw]
    for name, flags in (("stacks", []), ("leaves", ["--hide-call-graph"])):
        with (out / f"perf-{name}.txt").open("w") as f:
            subprocess.run(cmd + flags, stdout=f, check=True)

    times = []
    missing = 0
    with (out / "perf-stacks.txt").open() as chains, (out / "perf-leaves.txt").open() as leaves:
        def stacks():
            nonlocal missing
            for sample, leaf in zip(perf_samples(chains), perf_samples(leaves), strict=True):
                timestamp, weight, chain = sample
                if leaf[:2] != sample[:2] or len(leaf[2]) != 1:
                    raise ValueError("perf leaf and callchain records are out of sync")
                times.append(timestamp)
                missing += not chain
                # perf may omit the entire callchain despite having sampled a leaf IP.
                yield weight, [*leaf[2], *chain[1:]]
        quality = write_tables(out, stacks(), "cycles")

    with subprocess.Popen(["perf", "report", "-D", "-i", raw], stdout=subprocess.PIPE, text=True) as dump:
        lost = perf_loss(dump.stdout)
        if dump.wait():
            raise RuntimeError("could not read perf record loss")
    quality.update(records_lost=lost, first_sample_monotonic_ns=min(times),
                   last_sample_monotonic_ns=max(times), missing_callchains=missing,
                   unwind_failures=None, truncated_stacks=None)
    save_json(out / "quality.json", quality)
    return quality


def reduce_v8(raw):
    profile = json.loads(raw.read_text())
    nodes = {node["id"]: node for node in profile["nodes"]}
    parents = {child: node["id"] for node in nodes.values() for child in node.get("children", [])}

    def stacks():
        for sample, delta in zip(profile["samples"], profile["timeDeltas"], strict=True):
            stack = []
            while sample is not None:
                frame = nodes[sample]["callFrame"]
                name, line, column = frame["functionName"], frame["lineNumber"], frame["columnNumber"]
                label = name or "(anonymous)"
                if line >= 0:
                    label += f":{line + 1}:{column + 1}"
                stack.append((frame["url"], label))
                sample = parents.get(sample)
            yield delta, stack

    out = raw.with_suffix("")
    out.mkdir()
    quality = write_tables(out, stacks(), "sampled_microseconds")
    quality.update(records_lost=None, unwind_failures=None, truncated_stacks=None,
                   profile_start_us=profile["startTime"], profile_end_us=profile["endTime"])
    save_json(out / "quality.json", quality)


def snapshot(pid, out):
    proc = Path(f"/proc/{pid}")
    executable = (proc / "exe").resolve(strict=True)
    (out / "maps.txt").write_text((proc / "maps").read_text())
    cmdline = (proc / "cmdline").read_bytes().rstrip(b"\0").split(b"\0")
    save_json(out / "process.json", {"pid": pid, "argv": [os.fsdecode(arg) for arg in cmdline],
                                     "monotonic_ns": time.monotonic_ns()})
    return executable


def elf_build_id(image):
    notes = subprocess.check_output(["readelf", "-n", image], text=True, env=dict(os.environ, LC_ALL="C"))
    match = re.search(r"Build ID: ([0-9a-f]+)", notes)
    return match[1] if match else None


def elf_identity(image):
    return json.loads(subprocess.check_output(
        ["make", "--no-print-directory", "image"], cwd=bench.base.SUITE,
        env=dict(os.environ, IMAGE=str(image.resolve(strict=True)))))


def archive_mapping_ids(out):
    paths = set()
    for line in (out / "maps.txt").read_text().splitlines():
        fields = line.split(maxsplit=5)
        if len(fields) == 6 and "x" in fields[1] and fields[5].startswith("/"):
            paths.add(fields[5])
    identities = {}
    for path in sorted(paths):
        image = Path(path)
        if not image.is_file():
            identities[path] = None
            continue
        with image.open("rb") as f:
            is_elf = f.read(4) == b"\x7fELF"
        identities[path] = elf_build_id(image) if is_elf else None
    save_json(out / "mapped-build-ids.json", identities)


def archive_image(executable, out, *, require_debug=False):
    identity = elf_identity(executable)
    target = out / executable.name
    shutil.copy2(executable, target)
    if sha256(target) != identity["sha256"]:
        raise RuntimeError(f"{executable} changed while being archived")
    identity["archived_executable"] = target.name
    debug = identity["debug"]
    if debug:
        build_id = identity["build_id"]
        rel = (Path(".build-id") / build_id[:2] / f"{build_id[2:]}.debug" if build_id
               else Path(".hirsel-debug") / Path(debug["path"]).name)
        target = out / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(debug["path"], target)
        if sha256(target) != debug["sha256"]:
            raise RuntimeError(f"{debug['path']} changed while being archived")
        debug["archived_path"] = str(rel)
    save_json(out / "image.json", identity)
    if require_debug and not debug:
        raise RuntimeError(f"{executable}: no matching detached debug file")


def window_markers(log):
    if not log.is_file():
        return []
    return [json.loads(line.removeprefix("profile-window ")) for line in log.read_text().splitlines(keepends=True)
            if line.startswith("profile-window ") and line.endswith("\n")]


def node_pid(logs, executable):
    scope = logs / "client-profile.scope.json"
    if not scope.is_file():
        return None
    cgroup = Path(json.loads(scope.read_text())["path"])
    for pid in (cgroup / "cgroup.procs").read_text().split():
        if Path(f"/proc/{pid}/exe").resolve() == executable:
            return int(pid)
    return None


def capture(args, row, host, out, receipt):
    work = out / "work"
    work.mkdir()
    logs = out / "logs"
    logs.mkdir()
    place = out / "place"
    node = out / "node"
    place.mkdir()
    node.mkdir()
    node_executable = Path(shutil.which("node")).resolve()
    args.cpus, args.k2_client_cpus = host["cpus"], host["k2_client_cpus"]
    args.memory_max = host["memory_max"]
    engine = bench.Engine(bench.MATCHED, args, work, logs)
    env = bench.window_env(args.seconds, 5, row["alpha"], row["clients"], row["inflight"])
    env["SB_PROFILE_WINDOW"] = "1"
    raw = out / "perf.data"
    command = None
    try:
        engine.start()
        place_pid = engine.durable.proc.pid
        bench.seed(engine, args)
        place_executable = snapshot(place_pid, place)
        archive_image(place_executable, place, require_debug=True)
        if args.target == "node":
            env["NODE_OPTIONS"] = " ".join([*V8_OPTIONS, f"--cpu-prof-dir={json.dumps(str(node))}"])
        else:
            env["NODE_OPTIONS"] = ""
            pin = ["taskset", "--cpu-list", args.perf_cpu] if args.perf_cpu else []
            command = ["sudo", "-n", *pin, "perf", "record", *PMU_OPTIONS, "-p", str(place_pid),
                       "-o", str(raw), "--", "sleep", str(args.pmu_seconds)]
        receipt.update(node_options=env["NODE_OPTIONS"], pmu_argv=command,
                       perf_version=subprocess.check_output(["perf", "version"], text=True).strip() if command else None)
        save_json(out / "profile.json", receipt)

        client_log = logs / "client-profile.log"
        with ThreadPoolExecutor(max_workers=1) as worker:
            load = worker.submit(bench.client, engine, "run", env, out / "client.json",
                                 args, args.k2_cell_timeout, "profile")
            while not load.done():
                if window_markers(client_log):
                    break
                time.sleep(0.1)
            markers = window_markers(client_log)
            if load.done() or not markers or markers[0]["event"] != "start":
                load.result()
                raise RuntimeError("client did not expose the start of its measured window")
            pid = node_pid(logs, node_executable)
            if pid is None:
                raise RuntimeError("cannot find the Node process in the profile client cgroup")
            node_executable = snapshot(pid, node)
            if snapshot(place_pid, place) != place_executable:
                raise RuntimeError("Place executable changed before profiling")
            if command:
                receipt["perf_invoked_monotonic_ns"] = time.monotonic_ns()
                try:
                    with (out / "perf-record.log").open("w") as f:
                        subprocess.run(command, stdout=f, stderr=subprocess.STDOUT, check=True,
                                       timeout=args.pmu_seconds + 20)
                finally:
                    receipt["perf_returned_monotonic_ns"] = time.monotonic_ns()
                    if raw.exists() and raw.stat().st_uid != os.getuid():
                        subprocess.run(["sudo", "-n", "chown", f"{os.getuid()}:{os.getgid()}", raw], check=True)
            load.result()
        archive_image(node_executable, node)
        archive_mapping_ids(place)
        archive_mapping_ids(node)
        markers = window_markers(client_log)
        if [mark["event"] for mark in markers] != ["start", "drained"]:
            raise RuntimeError("missing measured-window markers")
        if command:
            quality = reduce_perf(out)
            start = int(markers[0]["observed_monotonic_ns"])
            end = start + round(args.seconds * 1e9)
            if not start <= quality["first_sample_monotonic_ns"] <= quality["last_sample_monotonic_ns"] <= end:
                raise RuntimeError("PMU samples extend outside the measured window")
        else:
            profiles = sorted(node.glob("*.cpuprofile"))
            if not profiles:
                raise RuntimeError("Node produced no V8 CPU profiles")
            for profile in profiles:
                reduce_v8(profile)
    finally:
        engine.stop()
        if engine.parts:
            shutil.rmtree(bench.HIRSEL_STORE)
        save_json(out / "window.json", window_markers(logs / "client-profile.log"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("diagnostic", type=Path, help="verified matched run with host.json and raw.jsonl")
    parser.add_argument("out", type=Path, help="new profile archive directory")
    parser.add_argument("--target", required=True, choices=("place", "node"))
    parser.add_argument("--seconds", type=float, default=35)
    parser.add_argument("--pmu-seconds", type=float, default=15)
    parser.add_argument("--perf-cpu", help="CPU on which to run the perf recorder")
    parser.add_argument("--k2-cell-timeout", type=float, default=120)
    args = parser.parse_args()
    if args.seconds <= 0 or (args.target == "place" and not 0 < args.pmu_seconds < args.seconds):
        parser.error("the measured window must be positive and exceed the PMU sample window")
    if bench.HIRSEL_STORE.exists() and any(bench.HIRSEL_STORE.iterdir()):
        parser.error(f"{bench.HIRSEL_STORE} must be an unused Store prepared for profiling")
    host = json.loads((args.diagnostic / "host.json").read_text())
    try:
        args.policy = policy_mod.resolve_cell_policy(
            mode=policy_mod.DIAGNOSTIC,
            memory_max=host["memory_max"],
            multi_process=True,
        )
        policy_mod.validate_current_process_policy(args.policy)
    except policy_mod.PolicyViolation as err:
        parser.error(f"policy refused: {err}")
    rows = [r for r in bench.load_rows(args.diagnostic, host["stamp"])
            if r["engine"] == bench.MATCHED and r.get("verify_ok") and r.get("result")]
    if not rows:
        parser.error("no verified matched Hirsel cells")
    def usage(r):
        if args.target == "place":
            return sum(r["server_cpu_s"]) / r["wall_s"]
        return r["result"]["client_cpu_percent"] / 100
    row = max(rows, key=usage)
    out = args.out.resolve()
    out.mkdir()
    receipt = {"target": args.target, "source_session": host["stamp"], "source_cell": row["cell"],
               "source_round": row["round"], "source_cores": usage(row), "status": "incomplete"}
    try:
        capture(args, row, host, out, receipt)
    except BaseException as error:
        receipt["problem"] = str(error)
        raise
    else:
        receipt["status"] = "complete"
    finally:
        save_json(out / "profile.json", receipt)


if __name__ == "__main__":
    main()
