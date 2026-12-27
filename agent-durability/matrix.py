"""One drained window. An append-only journal and repeat-one stores span windows."""
import argparse
import contextlib
import json
import os
from pathlib import Path
import platform
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import time

from store_image import inventory

ROOT = Path(__file__).resolve().parent
PINS = dict(line.split("=", 1) for line in (ROOT / "pins.env").read_text().splitlines())
ARMS = {
    "nc-mem": ("nanocode", "memory", "memory", "none"),
    "nc-gatelog-sqlite-strict": ("nanocode", "sqlite", "gatelog", "strict"),
    "lash-mem": ("lash", "memory", "lash", "none"),
    "lash-store-strict": ("lash", "hirsel-store", "lash", "strict"),
}
NS = (1, 10, 100, 1000, 6400)
LASH_STRICT = "lash-store-strict"
RESUME_MODES = ("resume", "resume-fresh", "resume-aged")
AGED_MIN_MS = 70_000
COMPACT_EVERY = 200
SMOKE_COMPACT_EVERY = 5


def rotate(arms, r):
    i = (r - 1) % len(arms)
    return arms[i:] + arms[:i]


def cells(diagnostics=True):
    arms = list(ARMS)
    durable = [a for a in arms if ARMS[a][3] == "strict"]
    for workload in ("W", "compact"):
        for n in NS:
            for mode, allowed, repeats in (("run", arms, 3), ("resume", durable, 3), ("fsync", arms, 1)):
                for r in range(1, repeats + 1):
                    for arm in rotate(allowed, r):
                        yield workload, n, mode, r, arm
                        if diagnostics and arm == LASH_STRICT:
                            if mode == "run" and r == 1:
                                yield workload, n, "resume-fresh", r, arm
                            if mode == "resume" and r == repeats:
                                yield workload, n, "resume-aged", 1, arm
            if diagnostics:
                for r in range(1, 4):
                    yield workload, n, "completions", r, LASH_STRICT
        for mode, repeats in (("idle", 1), ("start", 3)):
            for r in range(1, repeats + 1):
                for arm in rotate(arms, r):
                    yield workload, 1, mode, r, arm


def smoke_cells():
    yield "compact", 10, "run", 1, "lash-mem"
    yield "compact", 10, "run", 1, LASH_STRICT
    for mode in ("resume-fresh", "resume", "resume-aged"):
        yield "compact", 10, mode, 1, LASH_STRICT


def key(row):
    return tuple(row[k] for k in ("workload", "turns", "mode", "repeat", "arm"))


def trace_args(path):
    stat = path.stat()
    return [str(stat.st_ino), str((os.major(stat.st_dev) << 20) | os.minor(stat.st_dev))]


@contextlib.contextmanager
def tracer(path, program):
    cmd = ["sudo", "-n", "bpftrace", "-B", "none", "-f", "json", str(program),
           *trace_args(path), *trace_args(Path(tempfile.gettempdir()))]
    counts = {}
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True) as proc:
        try:
            for line in proc.stdout:
                if "ready" in line and json.loads(line).get("type") == "printf":
                    break
            else:
                raise RuntimeError(f"bpftrace did not attach (exit {proc.wait()})")
            yield counts
        finally:
            if proc.poll() is None:
                name = subprocess.check_output(["ps", "-o", "comm=", "-p", str(proc.pid)], text=True).strip()
                if name not in ("sudo", "bpftrace"):
                    raise RuntimeError(f"unexpected tracer process {name}")
                proc.send_signal(signal.SIGINT)
            for line in proc.stdout:
                if not line.strip():
                    continue
                event = json.loads(line)
                if event.get("type") == "map":
                    counts.update(event["data"])
            if proc.wait() not in (0, 130, -signal.SIGINT):
                raise RuntimeError("bpftrace failed")


def evict_image(folder):
    for path in folder.iterdir():
        if path.is_file():
            with path.open("rb") as stream:
                os.fsync(stream.fileno())
                os.posix_fadvise(stream.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)


def drop_and_warm(driver, folder, local_smoke):
    if local_smoke:
        evict_image(folder)
    else:
        subprocess.run(["sync"], check=True)
        subprocess.run(["sudo", "-n", "tee", "/proc/sys/vm/drop_caches"], input=b"3\n",
                       stdout=subprocess.DEVNULL, check=True)
    warmed = []
    for pattern in (driver / "warm.txt").read_text().split():
        for path in driver.glob(pattern):
            if path.is_file():
                with path.open("rb") as stream:
                    while stream.read(1024 * 1024):
                        pass
                warmed.append(path.name)
    if not warmed:
        raise RuntimeError(f"no runtime executable matched {driver}/warm.txt")
    return warmed


def cpu_seconds():
    ru = resource.getrusage(resource.RUSAGE_CHILDREN)
    return ru.ru_utime + ru.ru_stime


@contextlib.contextmanager
def cell_trace(row, folder, trace):
    if row["mode"] == "run":
        with tracer(folder, trace) as counts:
            yield counts
    elif row["mode"] != "completions":
        yield None
    else:
        assert row["arm"] == LASH_STRICT
        with tempfile.TemporaryDirectory() as tmp:
            program = Path(tmp) / "logbytes.bt"
            program.write_text(trace.read_text() + "\n" + (ROOT / "completions.bt").read_text())
            with tracer(folder, program) as counts:
                yield counts


def add_completions(row, counts):
    for source in ("vfs", "ring"):
        for direction in ("read", "write"):
            metric = f"{source}_{direction}"
            row[f"{metric}_bytes"] = counts.get(f"@{metric}_bytes", 0)
            row[f"{metric}s"] = counts.get(f"@{metric}s", 0)
    row["completed_write_bytes"] = row["vfs_write_bytes"] + row["ring_write_bytes"]
    row["completed_read_bytes"] = row["vfs_read_bytes"] + row["ring_read_bytes"]
    row["rw_verify_write_excess_bytes"] = counts.get("@log", 0) - row["completed_write_bytes"]
    if not row.get("dnf") and row["completed_write_bytes"] <= 0:
        raise RuntimeError(f"zero durable write completions traced at {key(row)}")


def invoke(row, driver, folder, trace, log):
    diagnostic = row["mode"] == "completions"
    driver_mode = "run" if diagnostic else row["mode"]
    command = [str(driver / "run.sh"), "--arm", row["arm"], "--turns", str(row["turns"]),
               "--mode", driver_mode, "--work", str(folder), "--workload", row["workload"]]
    if row["workload"] == "compact":
        command.extend(["--compact-every", str(row["compact_every"])])
    if row["mode"] in RESUME_MODES and row["arm"] == LASH_STRICT:
        command.extend(["--image-closed-unix-ms", str(row["image"]["closed_unix_ms"])])
    with cell_trace(row, folder, trace) as counts, log.open("w") as err:
        baseline = cpu_seconds()
        start = time.monotonic()
        result = subprocess.run(command, cwd=driver, stdin=subprocess.DEVNULL, capture_output=False,
                                stdout=subprocess.PIPE, stderr=err, text=True, env=dict(os.environ, BENCH_TRANSPORT="inproc"))
        cpu = cpu_seconds() - baseline
        wall = time.monotonic() - start
    if result.returncode:
        return dict(row, dnf=True, reason=f"driver exit {result.returncode}", stderr_tail=log.read_text()[-1500:])
    obj = json.loads(result.stdout)
    if obj.pop("mode") != driver_mode:
        raise ValueError(f"driver mode differs at {key(row)}")
    for k in ("backend", "arm", "harness", "version", "turns", "workload"):
        if obj[k] != row[k]:
            raise ValueError(f"{k} differs in {obj}")
    row.update(obj)
    if not diagnostic:
        row.update(cell_cpu_s=cpu, wall_s=wall)
    if row.get("dnf"):
        row["stderr_tail"] = log.read_text()[-1500:]
    if diagnostic:
        add_completions(row, counts)
    if driver_mode == "run":
        row.update(log_write_bytes=counts.get("@log", 0), log_writes=counts.get("@logw", 0),
                   tmp_write_bytes=counts.get("@tmp", 0), tmp_writes=counts.get("@tmpw", 0))
        if not row.get("dnf"):
            n = row["turns"]
            # The pinned NC driver omits compactions on W exactly when its count is zero.
            c = row.get("compactions", 0)
            if row["model_requests"] != 2 * n + c or row["semantic_payload_bytes"] != 1700*n + 600*c:
                raise ValueError(f"workload identity failed at {key(row)}")
            row.update(compactions=c, write_amp=row["log_write_bytes"] / row["raw_payload_bytes"])
            if row["guarantee"] == "strict" and row["log_write_bytes"] == 0:
                raise RuntimeError(f"zero durable bytes traced at {key(row)}")
    if row["arm"] == LASH_STRICT and not row.get("dnf"):
        if row["mode"] == "run":
            row["image"] = dict(inventory(folder), closed_unix_ms=row["image_closed_unix_ms"],
                                closed_commit_version=row["closed_commit_version"])
        elif row["mode"] in RESUME_MODES:
            cold = row["cold_reopen"]
            if cold["commit_versions"]["opened"] != row["image"]["closed_commit_version"]:
                raise ValueError(f"reopened version differs from the saved image at {key(row)}")
            if row["mode"] == "resume-aged" and cold["image_age_ms"] < AGED_MIN_MS:
                raise ValueError(f"aged image reopened too early at {key(row)}")
            if row["mode"] == "resume-fresh" and any(c["due"] for c in cold["pending_deadlines"].values()):
                row.update(dnf=True, reason="fresh image already had due deadlines at open")
    return row


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("state", type=Path)
    parser.add_argument("reference", type=Path)
    parser.add_argument("--until", type=float, required=True, help="Unix time to return the executor")
    parser.add_argument("--local-smoke", action="store_true",
                        help="run five N=10 Lash cells with private file eviction and no executor or load gate")
    args = parser.parse_args()
    state, ref = args.state.resolve(), args.reference.resolve()
    state.mkdir(exist_ok=True, parents=True)
    runs = state / "stores"
    runs.mkdir(exist_ok=True)
    receipt = state / "results.jsonl"
    receipt.touch()
    rows = {key(o): o for o in map(json.loads, receipt.read_text().splitlines())}
    host = dict(cpu=next(l.partition(":")[2].strip() for l in Path("/proc/cpuinfo").read_text().splitlines()
                         if l.startswith("model name")), box=platform.node(), kernel=platform.release(), vcpus=os.cpu_count(),
                governor=Path("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor").read_text().strip(),
                mem_gib=round(os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 2**30, 1))
    if any(r["mode"] == "run" and "completed_write_bytes" in r for r in rows.values()):
        raise RuntimeError("asymmetric tracer in old journal; start a new matrix")
    if any(row["host"] != host for row in rows.values()):
        raise RuntimeError("host changed")
    planned = list(smoke_cells() if args.local_smoke else cells())
    if list(rows) != planned[:len(rows)] or any(bool(row.get("local_smoke")) != args.local_smoke for row in rows.values()):
        raise RuntimeError("existing receipts are not a prefix of this matrix; use a new state directory")
    for cell in planned:
        if cell in rows:
            continue
        wl, n, mode, r, arm = cell
        harness, backend, layout, guarantee = ARMS[arm]
        directory = "nanocode-driver" if harness == "nanocode" else "lash-driver"
        driver = (ref if harness == "nanocode" else ROOT) / directory
        row = dict(host=host, harness=harness, arm=arm, backend=backend, layout=layout, guarantee=guarantee,
                   mode=mode, repeat=r, turns=n, workload=wl, driver=directory, transport="inproc",
                   bench_sha=PINS["BENCH_SHA"], version=PINS["NC_SHA" if harness == "nanocode" else "LASH_SHA"])
        if args.local_smoke:
            row["local_smoke"] = True
        if wl == "compact":
            row["compact_every"] = SMOKE_COMPACT_EVERY if args.local_smoke else COMPACT_EVERY
        name = f"{wl}-{n}-{arm}-{mode}-{r}"
        folder = runs / name
        saved = runs / f"{wl}-{n}-{arm}-run-1"
        source = rows[wl, n, "run", 1, arm] if mode in RESUME_MODES else None
        min_age = AGED_MIN_MS if mode == "resume-aged" else 0
        ready_at = 0
        if min_age and not source.get("dnf"):
            ready_at = (source["image"]["closed_unix_ms"] + min_age) / 1000
            row["minimum_image_age_ms"] = min_age
        # The window owner enforces a hard timeout around the entire child process group.
        while True:
            now = time.time()
            if max(now, ready_at) + 15 >= args.until:
                return 75
            if now < ready_at:
                time.sleep(min(3, ready_at - now))
            elif not args.local_smoke and os.getloadavg()[0] >= 1:
                time.sleep(3)
            else:
                break
        shutil.rmtree(folder, ignore_errors=True)
        if source and source.get("dnf"):
            row.update(dnf=True, reason="no store from run r1")
        else:
            if source:
                if arm == LASH_STRICT:
                    row["image"] = source["image"]
                shutil.copytree(saved, folder)
                row["warm_files_read"] = drop_and_warm(driver, folder, args.local_smoke)
                row["caches_dropped"] = not args.local_smoke
                if args.local_smoke:
                    row["store_cache_eviction"] = "posix_fadvise_dontneed"
            else:
                folder.mkdir()
            row = invoke(row, driver, folder, ref / "lib/logbytes.bt", state / (name + ".log"))
        with receipt.open("a") as out:
            out.write(json.dumps(row) + "\n")
            out.flush()
            os.fsync(out.fileno())
        rows[cell] = row
        print(name, row.get("reason", "ok"), flush=True)
        if folder != saved or row.get("dnf") or guarantee == "none":
            shutil.rmtree(folder, ignore_errors=True)
        if mode == "resume-aged" or (mode == "resume" and r == 3 and arm != LASH_STRICT):
            shutil.rmtree(saved, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
