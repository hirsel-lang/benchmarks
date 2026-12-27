"""Tier 1c in-process drivers and separate client/server reference panels."""

import collections
import datetime
import json
import math
import os
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

import iostat
import oltp_references
import run as base
import ycsb_run
from bm25_run import timed
from vector_run import memory_bytes

sys.path.insert(0, str(base.SUITE / "oracle"))
from oltp_oracle import BIAS, RECEIPT, TATP, read_tatp, replay_financial, replay_tatp
from oltp_oracle import BALANCES, OP, ROW, SMALLBANK, TRANSFER

FINANCIAL = {"transfer": TRANSFER, "smallbank": SMALLBANK}

ENGINES = ("hirsel", "sqlite-wal", "redb", "lmdb", "rocksdb", "postgres")
WORKLOADS = ("transfer", "smallbank", "tatp")
ACCOUNTS = {"transfer": 100_000, "smallbank": 1_000_000, "tatp": 1_000_000}
TATP_BIN = base.SUITE / "build/turso-target/release"
RATES = dict.fromkeys(WORKLOADS, 1000.)
ROOT = base.DATA / "oltp"
BIN = base.BUILD / "bin"
PEER = base.BUILD / "cargo-target/ycsb/release/store-bench-oltp"
CLOSED = 1_000_000
OPEN = 100_000


def add_arguments(parser):
    parser.add_argument("--workload", choices=WORKLOADS)
    parser.add_argument("--clients", help="OLTP client counts, comma separated (default 1,8,64 or TATP 1,4,16)")
    parser.add_argument("--zipf", choices=(0., 1.5), type=float, help="transfer exponent (default both)")
    parser.add_argument("--oltp-rate", type=float, help="override the total open-loop rate per configuration")
    parser.add_argument("--oltp-timeout", type=float, default=3600)
    parser.add_argument("--accounts", type=int, help="override OLTP dataset size")
    parser.add_argument("--no-oltp-references", action="store_true",
                        help="skip TigerBeetle and the upstream TATP duration panel")


def financial_inputs(work, workload, accounts, count, seed, skew):
    data = subprocess.check_output([base.SUITE.parent / "target/financial", workload,
                                    str(accounts), str(count), str(seed), "zipf" if skew else "uniform"])
    stride = ROW.size + BALANCES.size
    offset = accounts * stride
    if len(data) != offset + OP.size * count:
        raise ValueError("financial trace length differs from plan")
    view = memoryview(data)
    initial = {}
    for pos in range(0, offset, stride):
        key, = ROW.unpack_from(view, pos)
        checking, savings = BALANCES.unpack_from(view, pos + ROW.size)
        initial[key] = checking - BIAS, savings - BIAS
    (work / "load.bin").write_bytes(view[:offset])
    (work / "ops.bin").write_bytes(view[offset:])
    return initial, list(OP.iter_unpack(view[offset:]))


def scenarios(args, workloads, root):
    configs = []
    for workload in workloads:
        default = "1,4,16" if workload == "tatp" else "1,8,64"
        clients = [int(n) for n in (args.clients or default).split(",")]
        if min(clients) < 1 or max(clients) > 64 or len(set(clients)) != len(clients):
            raise ValueError("client counts must be distinct and in [1, 64]")
        alphas = [None] if workload != "transfer" else (
            [args.zipf] if args.zipf is not None else [0., 1.5])
        sizes = [args.accounts] if args.accounts is not None else (
            [10_000, 100_000, 1_000_000] if workload == "tatp" and args.scale == 1
            else [ACCOUNTS[workload] // args.scale])
        for count in sizes:
            if not 2 <= count <= 1_000_000:
                raise ValueError("account/subscriber count must be in [2, 1,000,000]")
            for alpha in alphas:
                stem = f"{workload}-{count}" + (f"-z{alpha:g}" if alpha is not None else "")
                inputs = root / stem
                inputs.mkdir()
                closed, opened = max(1, CLOSED // args.scale), max(1, OPEN // args.scale)
                if opened < max(clients):
                    raise ValueError("each OLTP client needs at least one scheduled operation")
                rate = args.oltp_rate or RATES[workload]
                due = base.schedule(opened, rate, args.seed + 100, "poisson")
                due.astype("<u8").tofile(inputs / "open.sched")
                tables = None
                if workload == "tatp":
                    subprocess.run([TATP_BIN / "tatp-export", inputs, str(count),
                                    str(closed + opened), str(args.seed)], check=True)
                    initial, ops, tables = read_tatp(inputs / "load.bin", inputs / "ops.bin",
                                                     count, closed + opened)
                else:
                    initial, ops = financial_inputs(inputs, workload, count, closed + opened, args.seed, alpha)
                names = TATP if workload == "tatp" else FINANCIAL[workload]
                mix = collections.Counter(names[op[0]] for op in ops)
                spec = dict(workload=workload, accounts=count, alpha=alpha, rate=rate, tables=tables,
                            trace_mix=dict(mix),
                            trace={p.name: ycsb_run.sha256(p) for p in inputs.iterdir()},
                            closed_ops=closed, open_ops=opened)
                for n in clients:
                    configs.append((f"{stem}-c{n}", dict(spec, clients=n), inputs, initial, ops, due))
    return configs


def sync_count(trace_path, markers, hirsel):
    # Hirsel emits in-trace begin/end markers. Peers report monotonic bounds on stdout.
    bounds = b"" if hirsel else json.dumps(
        {phase: {key: markers[phase][key] for key in ("start", "end")}
         for phase in ("load", "closed", "open")}).encode()
    report = subprocess.check_output(
        [base.SUITE.parent / "target/judge", "io-oltp", trace_path.name],
        cwd=trace_path.parent, input=bounds)
    return json.loads(report)


def collect(work, logs, row, case, initial, operations, due, diag, bins):
    markers = {}
    for line in (logs / "stdout.jsonl").read_text().splitlines():
        if line.startswith("{"):
            data = json.loads(line)
            markers[data["kind"]] = data
    row["config"] = markers["config"]
    state = markers["state"]
    row["state"] = state
    receipts = []
    by_pass = {}
    tatp = case["workload"] == "tatp"
    names = TATP if tatp else FINANCIAL[case["workload"]]
    for phase, start, count in [("closed", 0, case["closed_ops"]),
                                ("open", case["closed_ops"], case["open_ops"])]:
        if row["engine"] == "hirsel":
            all_samples = np.empty(count, dtype=base.LATENCY_RECORD)
            for worker in range(case["clients"]):
                part = list(RECEIPT.iter_unpack((work / f"{phase}-{worker}.receipt").read_bytes()))
                lat = base.samples(work / f"{phase}-{worker}.lat") if part else np.empty(0, dtype=base.LATENCY_RECORD)
                if [r[0] for r in part] != list(range(start + worker, start + count, case["clients"])):
                    raise ValueError(f"{phase} worker {worker}: receipt coverage")
                all_samples[worker::case["clients"]] = lat
                receipts.extend(part)
            current = receipts[-count:]
        else:
            current = list(RECEIPT.iter_unpack((work / f"{phase}.receipt").read_bytes()))
            receipts.extend(current)
            all_samples = base.samples(work / f"{phase}.lat")
        if len(all_samples) != count or len(current) != count:
            raise ValueError(f"{phase}: expected {count} samples and receipts")
        if phase == "open" and not np.array_equal(all_samples["intended"], due):
            raise ValueError("open-loop timestamps differ from the shared schedule")
        if not np.array_equal(all_samples["op"], [op[0] for op in operations[start:start + count]]):
            raise ValueError(f"{phase}: latency records do not match the operation types")
        if np.any(all_samples["start"] < all_samples["intended"]) or np.any(all_samples["end"] < all_samples["start"]):
            raise ValueError(f"{phase}: sample clock order")
        committed = sum(r[2] for r in current)
        ns = markers[phase]["ns"]
        by_pass[phase] = dict(ns=ns, tps=committed * 1e9 / ns, committed=committed,
                              rejected=count - committed, retries=sum(r[5] for r in current),
                              durable=sum(bool(r[4]) for r in current),
                              hdr=base.latency_report(all_samples, case["rate"] if phase == "open" else 0,
                                                names))
    if max(r[1] for r in receipts if r[0] < case["closed_ops"]) >= min(
            r[1] for r in receipts if r[0] >= case["closed_ops"]):
        raise ValueError("serialization order crosses the two windows")
    expected = (replay_tatp(initial, operations, receipts, case["accounts"]) if tatp
                else replay_financial(initial, operations, receipts, names))
    row["oracle"] = expected
    for key in (("count", "fp1") if tatp else ("count", "fp1", "balance")):
        if expected[key] != state[key]:
            raise ValueError(f"{key} differs from replay: {state[key]} != {expected[key]}")
    if case["workload"] == "transfer" and state.get("min", state.get("min_biased", 0) - BIAS) < 0:
        raise ValueError("negative ending transfer balance")
    row["windows"] = by_pass
    if row["engine"] == "hirsel":
        (store,) = work.glob("oltp-*")
        verify = base.store_cli(bins, "verify", store)
        row["scrub"] = {"exit": verify.returncode, "result": verify.stdout.strip()[-300:]}
        if verify.returncode or "0 faults" not in verify.stdout:
            raise ValueError("Hirsel Store scrub failed")
    if diag:
        trace_path = logs / "events.txt"
        trace_log = trace_path.with_suffix(".log").read_text(errors="replace")
        if "lost" in trace_log.lower():
            raise ValueError("bpftrace lost events")
        counts = sync_count(trace_path, markers, row["engine"] == "hirsel")
        row["syncs"] = counts
        row["file_syncs_per_commit"] = {}
        load_rows = sum(case["tables"].values()) if tatp else case["accounts"]
        commits = {"load": math.ceil(load_rows / 2000),
                   **{phase: window["durable"] for phase, window in by_pass.items()}}
        for phase, balance in commits.items():
            n = counts[phase]["file_syncs"]
            row["file_syncs_per_commit"][phase] = n / balance if balance else None
            if n < balance:
                raise ValueError(f"{phase}: {n} file syncs for {balance} durable commits")


def run_row(engine, name, args, bins, out, root, schedule, rnd, position, case_index):
    spec, inputs, initial, ops, due = schedule
    tag = f"{name}-r{rnd}-{engine}"
    work = root / f"r{rnd}-p{position}-s{case_index}"
    logs = out / "logs" / tag
    work.mkdir()
    logs.mkdir(parents=True)
    for path in inputs.iterdir():
        os.link(path, work / path.name)
    row = dict(engine=engine, case=name, round=rnd, position=position)
    pg = None
    tracer = None
    try:
        if engine == "hirsel":
            command = [BIN / "hirsel-oltp", work.relative_to(ROOT), args.resident_limit,
                       WORKLOADS.index(spec["workload"]), spec["clients"], spec["closed_ops"]]
        else:
            command = [PEER, engine, work, spec["workload"], spec["clients"], spec["closed_ops"],
                       args.cache_bytes]
        if engine == "postgres":
            pg = ycsb_run.pg_start(args, work)
            if pg[2] != bins["postgres_image"]:
                raise ValueError(f"unexpected PostgreSQL image {pg[2]}")
            command.append(pg[1])
            pid = ycsb_run.pg_pid(pg[0])
            group = iostat.cgroup_of(pid)
            actual_cpus = os.sched_getaffinity(pid)
            actual_memory = base.read(Path(group) / "memory.max")
            if actual_cpus != base.cpu_set(args.cpus) or actual_memory != memory_bytes(args.memory_max):
                raise ValueError("PostgreSQL server envelope differs from requested")
            row["server_scope"] = {"cpus": sorted(actual_cpus), "memory.max": actual_memory}
            if args.diag:
                tracer = iostat.Tracer(group, logs / "events.txt")
                before = ycsb_run.pg_wal_stats(pg[0])
        elif args.diag:
            command = [sys.executable, Path(__file__).resolve(), "--trace-exec", logs / "events.txt", *command]
        row.update(timed(command, args, work, logs, f"store-bench-oltp-{root.name}-{tag}",
                         timeout=args.oltp_timeout))
        if pg:
            row["server_memory_peak"] = int(base.read(Path(group) / "memory.peak", "0"))
            row["server_cpu_stat"] = base.read(Path(group) / "cpu.stat")
            if args.diag:
                row["pg_wal"] = {"before": before, "after": ycsb_run.pg_wal_stats(pg[0])}
        if tracer:
            tracer.stop()
            tracer = None
        if row["status"] == "ok":
            scope = row["scope"]
            if (base.cpu_set(scope["cpus"]) != base.cpu_set(args.cpus)
                    or scope["memory.max"] != memory_bytes(args.memory_max)):
                raise ValueError("effective cgroup envelope differs from requested")
            collect(work, logs, row, spec, initial, ops, due, args.diag, bins)
    except (OSError, ValueError, RuntimeError, KeyError, SystemExit) as error:
        row.update(status="failed", reason=str(error))
    finally:
        if tracer:
            tracer.stop()
        if pg:
            ycsb_run.pg_stop(pg[0])
    if row["status"] == "ok" and not args.keep:
        shutil.rmtree(work)
    print(f"{tag} {row['status']} {row.get('reason', '')}", file=sys.stderr)
    return row


def summary(out, host, rows, references):
    tagged = []
    if host["scale"] > 1 or host["overrides"]:
        tagged.append("SMOKE")
    if any(r.get("max_load", 0) >= base.NOISY_LOAD for r in [*rows, *references]):
        tagged.append("NOISY")
    if host["kind"] == "diag":
        tagged.append("DIAG")
    errors = [r for r in rows if r["status"] != "ok"]
    ok = [r for r in rows if r["status"] == "ok"]
    lines = ["# Tier 1c OLTP" + (" (" + ", ".join(tagged) + ")" if tagged else ""), "",
             f"Exact replay and FP1 passed for {len(ok)}/{len(rows)} rows"
             + (", including the diagnostic sync floor." if host["kind"] == "diag" else "."), "",
             f"{host['rounds']} rotated rounds with {host['idle_seconds']:g} s idle between runs. "
             f"Shared traces and effective resource envelopes are in host.json and raw.jsonl.", ""]
    if errors:
        lines += ["## Refusals", ""]
        lines += [f"- {r['case']} round {r['round']} {r['engine']}. {r['reason']}" for r in errors] + [""]
    if host["kind"] == "diag":
        lines += ["## File syncs per durable mutation", "",
                  "| Case | Round | Engine | Load | Closed | Open | Block flush/FUA (closed + open) |",
                  "|---|---:|---|---:|---:|---:|---:|"]
        for r in ok:
            s = r["file_syncs_per_commit"]
            block = sum(r["syncs"][p]["block_flush_fua"] for p in ("closed", "open"))
            ratios = " | ".join(f"{s[p]:.2f}" if s[p] is not None else "–"
                                for p in ("load", "closed", "open"))
            lines.append(f"| {r['case']} | {r['round']} | {r['engine']} | {ratios} | {block} |")
    else:
        for title, group in (("Embedded", [r for r in ok if r["engine"] != "postgres"]),
                             ("PostgreSQL client/server", [r for r in ok if r["engine"] == "postgres"])):
            if not group:
                continue
            lines += [f"## {title}", "",
                      "Closed-loop committed TPS. Open-loop HDR p50 / p95 / p99 includes time from intended send. "
                      "Abort totals below include business rejections and failed attempts per window.", "",
                      "| Case | Round | Engine | TPS | Closed reject / retry | Open reject / retry | Open p50 / p95 / p99 | CPU s | RSS MiB |",
                      "|---|---:|---|---:|---:|---:|---|---:|---:|"]
            for r in group:
                a, b = (r["windows"][w] for w in ("closed", "open"))
                pcts = b["hdr"]["ops_by_type"]["all"]["latency_ns"]
                p = " / ".join(base.fmt_ns(pcts[k]) for k in ("p50", "p95", "p99"))
                if b["hdr"]["saturated"]:
                    p += " SAT"
                cpu = r["process_user_s"] + r["process_system_s"]
                lines.append(f"| {r['case']} | {r['round']} | {r['engine']} | {a['tps']:,.0f} | "
                             f"{a['rejected']} / {a['retries']} | {b['rejected']} / {b['retries']} | "
                             f"{p} | {cpu:.2f} | {r['maxrss_kib'] / 1024:.1f} |")
            lines.append("")
        lines += ["## Losses (FR11)", "",
                  "Matched embedded rows. Compare the median of each engine's complete round set. "
                  "Saturated open-loop tails are excluded.", "",
                  "| Case | Metric | Hirsel | Best peer | Loss ratio |", "|---|---|---:|---|---:|"]
        by_case = collections.defaultdict(lambda: collections.defaultdict(list))
        for r in ok:
            if r["engine"] != "postgres":
                by_case[r["case"]][r["engine"]].append(r)
        for case, group in by_case.items():
            if len(group.get("hirsel", [])) != host["rounds"]:
                continue
            for metric in ("closed TPS", "open p99"):
                values = {}
                for engine, samples in group.items():
                    if len(samples) != host["rounds"]:
                        continue
                    if metric == "closed TPS":
                        values[engine] = statistics.median(r["windows"]["closed"]["tps"] for r in samples)
                    elif not any(r["windows"]["open"]["hdr"]["saturated"] for r in samples):
                        values[engine] = statistics.median(
                            r["windows"]["open"]["hdr"]["ops_by_type"]["all"]["latency_ns"]["p99"]
                            for r in samples)
                if len(values) < 2 or "hirsel" not in values:
                    continue
                best = (max if metric == "closed TPS" else min)(values, key=values.get)
                here = values["hirsel"]
                there = values[best]
                if here != there:
                    fmt = (lambda n: f"{n:,.0f}") if metric == "closed TPS" else base.fmt_ns
                    ratio = max(here, there) / min(here, there)
                    lines.append(f"| {case} | {metric} | {fmt(here)} | {best} {fmt(there)} | {ratio:.2f}× |")
    lines.extend(oltp_references.report(references))
    (out / "SUMMARY.md").write_text("\n".join(lines) + "\n")
    return bool(errors or any(r["status"] == "failed" for r in references))


def main(args):
    engines = args.engines.split(",") if args.engines else list(ENGINES)
    if len(set(engines)) != len(engines) or any(e not in ENGINES for e in engines):
        sys.exit("OLTP engine names must be unique and drawn from " + ", ".join(ENGINES))
    if args.oltp_rate is not None and (not math.isfinite(args.oltp_rate) or args.oltp_rate <= 0):
        sys.exit("--oltp-rate must be positive and finite")
    if args.scale == 1 and not args.diag and not args.allow_noisy and base.loadavg() >= base.LOAD_GATE:
        sys.exit("full-scale timed OLTP requires load below the host gate")
    manifest = json.loads(base.MANIFEST.read_text())
    bins = {"toolchain": Path(os.environ.get("HIRSEL", manifest["hirsel"]["toolchain"])),
            "postgres_image": manifest["peers"]["postgres"]["image_id"]}
    artifacts = [PEER, BIN / "hirsel-oltp"]
    workloads = (args.workload,) if args.workload else WORKLOADS
    if "tatp" in workloads:
        artifacts += [TATP_BIN / "tatp-export", TATP_BIN / "tatp"]
    for binary in artifacts:
        if not binary.is_file():
            sys.exit(f"missing {binary}. Run make oltp")
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    kind = "diag" if args.diag else "timed"
    out = Path(args.out).resolve() if args.out else (
        base.SUITE / "results/linux-x86_64/oltp" / f"{stamp}-{args.workload or 'all'}-s{args.scale}-{kind}")
    out.mkdir(parents=True, exist_ok=False)
    root = ROOT / stamp
    root.mkdir(parents=True)
    configs = scenarios(args, workloads, root)
    host = base.host_identity(args, manifest, bins["toolchain"])
    host.update(suite="oltp", stamp=stamp, kind=kind, scale=args.scale, rounds=args.rounds,
                idle_seconds=args.idle, engines=engines, seed=args.seed,
                overrides=bool(args.accounts is not None or args.clients or args.zipf is not None
                               or args.oltp_rate or args.rounds < 3 or args.idle < 30
                               or args.engines),
                oltp_crates=base.cargo_lock_versions(
                    base.SUITE / "engines/oltp/Cargo.lock",
                    {"redb", "heed", "rocksdb", "rusqlite", "postgres"}),
                cases={name: case for name, case, *_ in configs},
                artifacts={p.name: ycsb_run.sha256(p) for p in artifacts})
    host.pop("peer_crates", None)
    host.pop("model_crates", None)
    (out / "host.json").write_text(json.dumps(host, indent=2) + "\n")
    rows = []
    references = []
    with (out / "raw.jsonl").open("w") as raw:
        for rnd in range(1, args.rounds + 1):
            offset = (rnd - 1) % len(engines)
            order = engines[offset:] + engines[:offset]
            for case_index, (name, *case) in enumerate(configs):
                for position, engine in enumerate(order, 1):
                    if rows:
                        time.sleep(args.idle)
                    row = run_row(engine, name, args, bins, out, root, case, rnd, position, case_index)
                    rows.append(row)
                    raw.write(json.dumps(row) + "\n")
                    raw.flush()
        if not args.diag and not args.no_oltp_references:
            for row in oltp_references.rows(args, manifest, out, root, host["cases"].values(),
                                            BIN / "hirsel-oltp"):
                references.append(row)
                raw.write(json.dumps(row) + "\n")
                raw.flush()
    host["load_after"] = base.read("/proc/loadavg")
    (out / "host.json").write_text(json.dumps(host, indent=2) + "\n")
    failed = summary(out, host, rows, references)
    if not args.keep and not failed:
        shutil.rmtree(root)
    print(out)
    return failed


def phase_probes(group):
    return (f'tracepoint:raw_syscalls:sys_enter /cgroup == cgroupid("{group}") && args->id == 1 '
            '&& args->args[2] >= 15 && args->args[2] <= 19/ { '
            '$marker = str(uptr(args->args[1]), 20); '
            'if (strncmp($marker, "@oltp ", 6) == 0) { printf("M %llu %s\\n", nsecs, $marker); } }\n')


if __name__ == "__main__" and sys.argv[1:2] == ["--trace-exec"]:
    group = iostat.cgroup_of(os.getpid())
    trace = iostat.Tracer(group, sys.argv[2], phase_probes(group))
    try:
        code = subprocess.run(sys.argv[3:]).returncode
    finally:
        trace.stop()
    sys.exit(code)
