"""Separate panels for maintainers' duration-based TATP and ledger workloads."""

import csv
from collections import defaultdict
import os
import re
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

import run as base
import ycsb_run
from bm25_run import timed
from vector_run import memory_bytes

HERE = Path(__file__).resolve().parent
TIGER = base.SUITE / "build/tigerbeetle"
TATP = base.SUITE / "build/turso-target/release/tatp"


def capture(command, args, work, out, unit):
    logs = out / "logs" / unit
    logs.mkdir(parents=True)
    row = timed(command, args, work, logs, unit, timeout=args.oltp_timeout)
    if row["status"] == "ok":
        scope = row["scope"]
        if (base.cpu_set(scope["cpus"]) != base.cpu_set(args.cpus)
                or scope["memory.max"] != memory_bytes(args.memory_max)):
            row.update(status="failed", reason="reference cgroup envelope differs")
    return row, logs


def ledger(args, work, out, workload, rnd, batch, pin):
    skew = "zipfian" if workload["alpha"] else "uniform"
    accounts = workload["accounts"]
    count = workload["closed_ops"]
    tag = f"oltp-{work.parent.name}-ledger-{skew}-b{batch}-r{rnd}"
    row = dict(panel="tigerbeetle", case=f"{accounts} / {skew} / batch {batch}",
               engine="tigerbeetle", round=rnd, batch=batch, distribution=skew,
               release=pin["release"], binary_sha256=pin["sha256"])
    binary = TIGER / pin["release"] / "tigerbeetle"
    if not binary.is_file():
        return dict(row, status="unavailable", reason="pinned binary missing. Run make tigerbeetle")
    if ycsb_run.sha256(binary) != pin["sha256"]:
        return dict(row, status="failed", reason="pinned TigerBeetle executable hash differs")
    cap = memory_bytes(args.memory_max)
    if cap != "max" and int(cap) <= 2 << 30:
        return dict(row, status="unavailable", reason="its fixed memory passes a 2 GiB cap (--cache-grid=128MiB too)")
    work.mkdir()
    command = [binary, "benchmark", f"--account-count={accounts}", f"--transfer-count={count}",
               f"--transfer-batch-size={batch}", f"--account-distribution={skew}", f"--seed={args.seed}",
               "--id-order=sequential", "--validate", "--query-count=4", f"--file={work / 'ledger.db'}"]
    measured, logs = capture(command, args, work, out, tag)
    row.update(measured)
    stdout = (logs / "stdout.jsonl").read_text(errors="replace")
    stderr = (logs / "stderr.txt").read_text(errors="replace")
    if row["status"] == "ok":
        fields = {"tps": r"load accepted = (\d+) tx/s", "p50_ms": r"batch latency p50\s*= (\d+) ms",
                  "p99_ms": r"batch latency p99\s*= (\d+) ms",
                  "reported_batch": r"transfer batch size = (\d+) txs"}
        for key, pattern in fields.items():
            match = re.search(pattern, stdout + stderr)
            if match is None:
                row.update(status="failed", reason=f"ledger output missing {key}")
                break
            row[key] = int(match[1])
        verified = f"validated {accounts} accounts" in stdout + stderr and f"validated {count} transfers" in stdout + stderr
        row["validated"] = verified
        if not verified:
            row.update(status="failed", reason="ledger tool did not validate both counts")
        if row.get("reported_batch") != batch:
            row.update(status="failed", reason="ledger tool did not run the requested batch size")
    if not args.keep:
        shutil.rmtree(work)
    return row


def tatp(args, work, out, case, rnd, engine, root, driver):
    accounts, clients = case["accounts"], case["clients"]
    tag = f"oltp-{work.parent.name}-tatp-{accounts}-c{clients}-{engine}-r{rnd}"
    work.mkdir()
    duration, warmup = (1, 0) if args.scale > 1 else (60, 10)
    command = [sys.executable, HERE / "oltp_references.py", TATP, engine, work, accounts, clients,
               args.seed, rnd, duration, warmup, root, driver, args.resident_limit]
    measured, logs = capture(command, args, work, out, tag)
    row = dict(panel="tatp-upstream", case=f"{accounts} subscribers / {clients} clients",
               engine=engine, round=rnd, duration=duration, warmup=warmup, **measured)
    if row["status"] == "ok":
        stem = f"{engine}-s{accounts}-c{clients}-r{rnd}"
        with (work / f"{stem}-result.csv").open() as summary:
            row["reference"] = next(csv.DictReader(summary))
        with (work / f"{stem}-transactions.csv").open() as kinds:
            row["transactions"] = list(csv.DictReader(kinds))
        if int(row["reference"]["transactions"]) == 0:
            row.update(status="failed", reason="TATP reference completed zero transactions")
    else:
        row["stderr_tail"] = (logs / "stderr.txt").read_text(errors="replace")[-1000:]
    if not args.keep:
        shutil.rmtree(work)
    return row


def run_tatp():
    binary, engine, directory, count, clients, seed, rnd, duration, warmup, root, driver, resident = sys.argv[1:]
    env = dict(os.environ, HIRSEL_TATP_ROOT=root, HIRSEL_TATP_DRIVER=driver, HIRSEL_TATP_RESIDENT=resident)
    db = Path(directory) / "tatp.db"
    common = ["--engine", engine, "--db", db, "--subscribers", count, "--seed", seed]
    subprocess.run([binary, "populate", *common], check=True, env=env)
    subprocess.run([binary, "run", *common, "--connections", clients, "--run", rnd,
                    "--duration", duration, "--warmup", warmup, "--no-group-commit",
                    "--out-dir", directory], check=True, env=env)


def rows(args, manifest, out, root, cases, driver):
    reference = root / "references"
    reference.mkdir()
    transfer = {c["alpha"]: c for c in cases if c["workload"] == "transfer"}
    tatp_cases = [c for c in cases if c["workload"] == "tatp"]
    pin = manifest["peers"]["tigerbeetle"]
    ledger_cases = [(alpha, batch, case) for alpha, case in transfer.items()
                    for batch in pin["batch_sizes"]]
    for rnd in range(1, args.rounds + 1):
        work = reference / f"r{rnd}"
        work.mkdir()
        if ledger_cases:
            offset = (rnd - 1) % len(ledger_cases)
            for alpha, batch, case in ledger_cases[offset:] + ledger_cases[:offset]:
                time.sleep(args.idle)
                yield ledger(args, work / f"z{alpha}-b{batch}", out, case, rnd, batch, pin)
        peers = ["hirsel", "sqlite", "turso"]
        offset = (rnd - 1) % len(peers)
        for i, case in enumerate(tatp_cases):
            for engine in peers[offset:] + peers[:offset]:
                time.sleep(args.idle)
                yield tatp(args, work / f"s{i}-{engine}", out, case, rnd, engine, root.parent, driver)


def report(rows):
    result = []
    ledgers = [r for r in rows if r["panel"] == "tigerbeetle"]
    if ledgers:
        result += ["", "## TigerBeetle reference", "",
                   "Special-purpose ledger, client/server, own batching. The released Zipfian generator uses 0.99.",
                   "", "| Accounts / distribution / batch | Round | Release | Accepted TPS | Batch p50 / p99 | Status |",
                   "|---|---:|---|---:|---|---|"]
        for r in ledgers:
            row = f"| {r['case']} | {r['round']} | {r.get('release', '0.17.9')} |"
            if r["status"] == "ok":
                result.append(f"{row} {r['tps']:,} | {r['p50_ms']} / {r['p99_ms']} ms | validated |")
            else:
                result.append(f"{row} — | — | {r['reason']} |")
    tatp_rows = [r for r in rows if r["panel"] == "tatp-upstream"]
    if tatp_rows:
        result += ["", "## TATP upstream duration panel", "",
                   "The patched Turso harness reports closed-loop MQTh. The verified fixed-trace rows above have their own timing window.",
                   "", "| Case | Round | Engine | MQTh | Reject / restart | p50 / p99 |",
                   "|---|---:|---|---:|---:|---|"]
        per_kind = defaultdict(list)
        throughput = defaultdict(list)
        for r in tatp_rows:
            if r["status"] == "ok":
                m = r["reference"]
                throughput[int(m["connections"]), int(m["subscribers"]), r["engine"]].append(
                    float(m["mqth"]))
                result.append(f"| {r['case']} | {r['round']} | {r['engine']} | {float(m['mqth']):,.0f} | "
                              f"{m['rejected']} / {m['restarts']} | {m['p50_ms']} / {m['p99_ms']} ms |")
                for txn in r["transactions"]:
                    if int(txn["completed"]):
                        per_kind[r["case"], r["engine"], txn["transaction"]].append(
                            (float(txn["p50_ms"]), float(txn["p99_ms"])))
            else:
                result.append(f"| {r['case']} | {r['round']} | {r['engine']} | — | — | {r['reason']} |")
        result += ["", "### Mean qualified throughput across rounds", "",
                   "| Clients | Subscribers | Engine | Mean MQTh | Sample SD | Rounds |",
                   "|---:|---:|---|---:|---:|---:|"]
        charts = defaultdict(list)
        for (clients, subscribers, engine), samples in sorted(throughput.items()):
            average = statistics.mean(samples)
            stdev = f"{statistics.stdev(samples):,.0f}" if len(samples) > 1 else "—"
            result.append(f"| {clients} | {subscribers:,} | {engine} | {average:,.0f} | "
                          f"{stdev} | {len(samples)} |")
            charts[clients].append((f"{subscribers:,} {engine}", round(average)))
        for clients, series in charts.items():
            labels = ", ".join(f'"{label}"' for label, _ in series)
            bars = ", ".join(str(value) for _, value in series)
            top = int(1.1 * max(value for _, value in series)) + 1
            result += ["", "```mermaid", "xychart-beta", f'    title "TATP MQTh, {clients} clients"',
                       f"    x-axis [{labels}]", f'    y-axis "Qualified transactions/s" 0 --> {top}',
                       f"    bar [{bars}]", "```"]
        result += ["", "### Response time by transaction", "",
                   "| Case | Engine | Transaction | Rounds | Median p50 / p99 |",
                   "|---|---|---|---:|---|"]
        for (case, engine, txn), samples in sorted(per_kind.items()):
            p50, p99 = map(statistics.median, zip(*samples))
            result.append(f"| {case} | {engine} | {txn} | {len(samples)} | {p50:.4f} / {p99:.4f} ms |")
    return result


if __name__ == "__main__":
    run_tatp()
