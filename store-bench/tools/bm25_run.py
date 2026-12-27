"""Tier 3a BM25 runs, oracle checks, and reports."""

import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import shlex
import shutil
import signal
import statistics
import struct
import subprocess
import sys
import time
import tomllib

import numpy as np

import run as shared

sys.path.insert(0, str(shared.SUITE / "oracle"))
import bm25_exact as oracle

ENGINES = ("hirsel", "tantivy", "sqlite-fts5")
MODES = ("identical", "native")
THREADS = (1, 8)
SHARD_ROWS = 128
TIER_MEMORY = "24G"
DATA = shared.DATA / "bm25"
SCOPE = """
import json, os, sys
from pathlib import Path
group = Path("/sys/fs/cgroup" + Path("/proc/self/cgroup").read_text().strip().split("::", 1)[1])
settings = {k: (group / k).read_text().strip() for k in ("memory.max", "memory.peak")}
settings["cpus"] = ",".join(map(str, sorted(os.sched_getaffinity(0))))
settings["path"] = str(group)
Path(sys.argv[1]).write_text(json.dumps(settings))
os.execv(sys.argv[2], sys.argv[2:])
"""


def add_arguments(parser):
    corpus = json.loads(shared.MANIFEST.read_text())["datasets"]
    bm25 = parser.add_argument_group("BM25")
    bm25.add_argument("--corpus", choices=corpus, default="scifact")
    bm25.add_argument("--bm25-mode", choices=(*MODES, "both"), default="both")
    bm25.add_argument("--smoke", action="store_true", help="short query passes and tail depths through 100")
    bm25.add_argument("--closed-ops", type=int)
    bm25.add_argument("--open-ops", type=int)
    bm25.add_argument("--open-rate", type=float, default=100)
    bm25.add_argument("--tail-rate", type=float, default=25)
    bm25.add_argument("--tail-ops", type=int)
    bm25.add_argument("--max-tail", type=int, choices=(0, 100, 1000, 10000))
    bm25.add_argument("--bm25-timeout", type=float, default=1800)


def write_string(stream, text):
    raw = text.encode("utf-8")
    stream.write(struct.pack("<Q", len(raw)))
    stream.write(raw)


def write_strings(path, texts):
    with path.open("wb") as stream:
        for text in texts:
            write_string(stream, text)


CORPUS = [shared.SUITE.parent / "target/judge", "corpus"]


def source_rows(files, corpus, documents, prefix=None, digest=None):
    if corpus == "msmarco-1m":
        member = "collection.tsv" if documents else "queries.dev.tsv"
        mode = ["marco-docs", str(prefix), digest] if documents else ["marco-queries"]
        with subprocess.Popen(["tar", "-xzOf", files[0], member], stdout=subprocess.PIPE) as archive:
            with subprocess.Popen([*CORPUS, *mode], stdin=archive.stdout, stdout=subprocess.PIPE) as rows:
                archive.stdout.close()
                for line in rows.stdout:
                    yield json.loads(line)
                if rows.wait():
                    raise ValueError(f"{member}: invalid input or prefix digest")
            # The verified prefix ends before the full collection.
            if archive.wait() not in ((0, -signal.SIGPIPE) if documents else (0,)):
                raise ValueError(f"cannot extract {member}")
        return
    import pyarrow.parquet as pq
    columns = ["_id", "title", "text"] if documents else ["_id", "text"]
    mode = "beir-docs" if documents else "beir-queries"
    for path in files:
        for batch in pq.ParquetFile(path).iter_batches(batch_size=4096, columns=columns):
            data = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in batch.to_pylist())
            rows = subprocess.check_output([*CORPUS, mode], input=data.encode())
            yield from map(json.loads, rows.splitlines())


def prepare(args, manifest, paths, work):
    corpus = args.corpus
    inputs = {mode: work / mode for mode in MODES}
    for directory in inputs.values():
        directory.mkdir()
    all_queries = dict(source_rows(paths["queries"], corpus, False))
    mode = "marco-qrels" if corpus == "msmarco-1m" else "beir-qrels"
    with paths["qrels"][0].open("rb") as source:
        grades = json.loads(subprocess.check_output([*CORPUS, mode], stdin=source))
    judgments = {}
    for query, doc, grade in grades:
        judgments.setdefault(query, {})[doc] = grade
    judged_ids = {key for truth in judgments.values() for key in truth}
    key_by_id = {}
    seen = set()
    shard = []
    sample = []
    docs = 0
    shards = 0
    workload = manifest["workloads"]["bm25"]
    prefix = workload["msmarco_prefix_rows"]
    prefix_sha256 = workload["msmarco_prefix_sha256"]
    for source_id, text in source_rows(paths["corpus"], corpus, True, prefix, prefix_sha256):
        if source_id in seen:
            raise ValueError(f"duplicate document key {source_id}")
        seen.add(source_id)
        docs += 1
        if source_id in judged_ids:
            key_by_id[source_id] = docs
        if len(sample) < max(args.max_tail, 1):
            sample.append(text)
        shard.append(text)
        if len(shard) == SHARD_ROWS:
            write_shard(inputs, shards, shard)
            shards += 1
            shard.clear()
    if shard:
        write_shard(inputs, shards, shard)
        shards += 1
    if not docs or (corpus == "msmarco-1m" and docs != prefix):
        raise ValueError(f"unexpected {corpus} document count {docs}")
    excluded = sorted(judged_ids - key_by_id.keys())
    if corpus != "msmarco-1m" and excluded:
        raise ValueError(f"missing BEIR qrel documents: {excluded[:5]}")

    queries = []
    qrels = []
    query_ids = []
    prefix_misses = 0
    for query_id, truth in sorted(judgments.items()):
        matched = {key_by_id[doc]: grade for doc, grade in truth.items() if doc in key_by_id}
        if not any(grade > 0 for grade in matched.values()):
            prefix_misses += 1
            continue
        queries.append(all_queries[query_id])
        qrels.append(matched)
        query_ids.append(query_id)
    if not queries:
        raise ValueError("no queries with positive judgments in the corpus")
    seed = manifest["workloads"]["bm25"]["seed"]
    schedule = shared.schedule(args.open_ops, args.open_rate, seed)
    tail_schedule = shared.schedule(args.tail_ops, args.tail_rate, seed + 1)
    tail_queries = queries[:min(12, len(queries))]
    tail = [sample[i % len(sample)] for i in range(args.max_tail)]
    # Cover the intended window with a paced writer, then stop at the last due batch.
    batches = int(tail_schedule[-1]) // 10_000_000 + 1
    ingest = [sample[i % len(sample)] for i in range(batches * 10)] if args.max_tail else []
    inputs_metadata = {}
    for mode, directory in inputs.items():
        transform = oracle.encode_terms if mode == "identical" else str
        write_strings(directory / "queries.bin", map(transform, queries))
        schedule.tofile(directory / "open.sched")
        if args.max_tail:
            write_strings(directory / "tail.bin", map(transform, tail))
            write_strings(directory / "tail-queries.bin", map(transform, tail_queries))
            write_strings(directory / "ingest.bin", map(transform, ingest))
            tail_schedule.tofile(directory / "tail.sched")
        inputs_metadata[mode] = {
            "sha256": {name: shared.sha256(directory / name) for name in (
                "queries.bin", "open.sched", *(
                    ("tail.bin", "tail-queries.bin", "ingest.bin", "tail.sched") if args.max_tail else ()
                ),
            )},
            "document_shards_sha256": shard_digest(directory, shards),
        }

    exact = {}
    if args.bm25_mode != "native":
        model = oracle.ExactBM25(queries)
        for _, text in source_rows(paths["corpus"], corpus, True, prefix, prefix_sha256):
            model.append(text)
        exact["base"] = [model.rank(text) for text in queries]
        if args.max_tail:
            exact["tail-0"] = exact["base"][:len(tail_queries)]
            for depth in tail_depths(args)[1:]:
                previous = len(model.lengths) - 1 - docs
                for text in tail[previous:depth]:
                    model.append(text)
                exact[f"tail-{depth}"] = [model.rank(text) for text in tail_queries]

    return {
        "paths": inputs, "docs": docs, "shards": shards, "exact": exact, "qrels": qrels,
        "query_ids": query_ids, "tail_queries": len(tail_queries), "ingest_docs": len(ingest),
        "inputs": inputs_metadata, "prefix_queries_excluded": prefix_misses,
        "absent_qrel_documents": len(excluded),
    }


def write_shard(inputs, shard, docs):
    name = f"docs-{shard}.bin"
    write_strings(inputs["native"] / name, docs)
    write_strings(inputs["identical"] / name, map(oracle.encode_terms, docs))


def shard_digest(directory, count):
    digest = hashlib.sha256()
    for shard in range(count):
        digest.update(bytes.fromhex(shared.sha256(directory / f"docs-{shard}.bin")))
    return digest.hexdigest()


def tail_depths(args):
    return [n for n in (0, 100, 1000, 10000) if n <= args.max_tail]


def artifact_identity(manifest, binaries):
    src = shared.BUILD / "hirsel"
    pinned = manifest["hirsel"]["commit"]
    if shared.sh(["git", "-C", str(src), "rev-parse", "HEAD"]).stdout.strip() != pinned:
        raise ValueError(f"{src}: missing pinned source {pinned} (see MANIFEST.json)")
    lock = shared.SUITE / "engines/bm25/Cargo.lock"
    packages = {p["name"]: p for p in tomllib.loads(lock.read_text())["package"]}
    pin = manifest["peers"]["bm25"]
    tantivy = packages["tantivy"]
    if tantivy["version"] != pin["tantivy"]["version"] or tantivy["checksum"] != pin["tantivy"]["sha256"]:
        raise ValueError("Tantivy lock mismatch")
    for name in ("rusqlite", "libsqlite3-sys"):
        if packages[name]["version"] != pin["sqlite_fts5"][name]:
            raise ValueError(f"{name} lock mismatch")
    return {
        "binaries_sha256": {name: shared.sha256(path) for name, path in binaries.items()},
        **shared.kit_identity(binaries["toolchain"]),
        "peer_crates": {n: packages[n]["version"] for n in ("tantivy", "rusqlite", "libsqlite3-sys")},
        "peer_cargo_lock_sha256": shared.sha256(lock),
    }


def timed(command, args, work, logs, unit, *, timeout=None):
    scope = work / "scope.json"
    timing = work / "process.time"
    command = shared.scoped(args, [
        sys.executable, "-c", SCOPE, str(scope), *shared.counted(args, [
            "/usr/bin/time", "-o", str(timing), "-f", "%M %U %S", *map(str, command),
        ], logs / "cycles.csv"),
    ], unit)
    env = dict(os.environ)
    if args.untied:
        env["HIRSEL_UNTIED"] = str(args.untied)
    else:
        env.pop("HIRSEL_UNTIED", None)
    before = shared.loadavg()
    peak = 0
    max_load = before
    members = set()
    timeout = args.bm25_timeout if timeout is None else timeout
    deadline = time.monotonic() + timeout
    status = "ok"
    reason = None
    with (logs / "stdout.jsonl").open("w") as out, (logs / "stderr.txt").open("w") as err:
        (logs / "command.txt").write_text(shlex.join(command) + "\n")
        with subprocess.Popen(command, stdout=out, stderr=err, env=env) as proc:
            while True:
                max_load = max(max_load, shared.loadavg())
                if scope.exists() and scope.stat().st_size:
                    group = Path(json.loads(scope.read_text())["path"])
                    peak = max(peak, int(shared.read(group / "memory.peak", "0")))
                    members.update(shared.read(group / "cgroup.procs").split())
                try:
                    rc = proc.wait(timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= deadline:
                        status = "timeout"
                        reason = f"engine exceeded {timeout:g} seconds"
                        # Stop only this run's named scope, including its time wrapper.
                        subprocess.run(["systemctl", "--user", "stop", f"{unit}.scope"], check=False)
                        rc = proc.wait()
                        break
    if rc and status == "ok":
        status = "failed"
        details = (logs / "stderr.txt").read_text().strip().splitlines()
        reason = f"exit {rc}" + (f": {details[-1]}" if details else "")
    after = shared.loadavg()
    result = {"status": status, "load_before": before, "load_after": after,
              "max_load": max(max_load, after), "cgroup_memory_peak_sampled": peak,
              "cgroup_pids_seen": sorted(members)}
    if scope.exists():
        result["scope"] = json.loads(scope.read_text())
    if timing.exists() and not rc:
        rss, user, system = timing.read_text().split()
        result.update({"maxrss_kib": int(rss), "process_user_s": float(user), "process_system_s": float(system),
                       "cycles": shared.cycles(logs / "cycles.csv")})
    if reason:
        result["reason"] = reason
    return result


def proof(mode, engine, work, data, args):
    count = len(data["qrels"])
    docs = data["docs"]
    base_path = work / "rankings.jsonl"
    ranks = oracle.read_rankings(base_path, count, docs)
    checked = {"rankings_sha256": shared.sha256(base_path), "queries": count}
    if mode == "native":
        checked.update(oracle.relevance(ranks, data["qrels"]))
    else:
        checked.update(oracle.agreement(data["exact"]["base"], ranks))
        if engine == "hirsel" and checked["exact"] != count:
            checked["failure"] = "published Hirsel top-10 differs from the exact oracle"

    if engine == "hirsel":
        replicas = [
            oracle.agreement(ranks, oracle.read_rankings(work / f"replica-{i}.jsonl", count, docs))
            for i in range(8)
        ]
        checked["replica_exact_queries"] = [p["exact"] for p in replicas]
        for replica in replicas:
            if replica["exact"] != count:
                checked["replica_first_mismatch"] = replica["first_mismatch"]
                checked["failure"] = "a Hirsel replica disagrees with its primary"
                break
        if args.max_tail:
            n = data["tail_queries"]
            checked["tail"] = {}
            steps = [(f"tail-{depth}", depth) for depth in tail_depths(args)]
            steps.append(("republished", args.max_tail))
            for phase, depth in steps:
                found = oracle.read_rankings(work / f"{phase}.jsonl", n, docs + depth)
                if mode == "identical":
                    expected = data["exact"][f"tail-{depth}"]
                elif depth == 0:
                    expected = ranks[:n]
                elif phase == "republished":
                    expected = oracle.read_rankings(work / f"tail-{depth}.jsonl", n, docs + depth)
                else:
                    continue
                result = oracle.agreement(expected, found)
                checked["tail"][phase] = result
                if result["exact"] != n:
                    checked["failure"] = f"Hirsel {phase} top-10 disagrees with its reference"
    return checked


def samples(work, schedule_file, kind, threads, marker, rate, expected_ops):
    records = []
    for worker in range(threads):
        records.append(shared.samples(work / f"{kind}-{threads}-{worker}.lat"))
    values = np.concatenate(records)
    if len(values) != expected_ops or marker["ops"] != expected_ops:
        raise ValueError(f"{kind}, {threads} readers: wrong sample count")
    if marker["ns"] != int(values["end"].max()) or not marker["ns"]:
        raise ValueError(f"{kind}, {threads} readers: invalid elapsed time")
    if rate is None:
        return {"ops": len(values), "qps": len(values) * 1e9 / marker["ns"],
                "service_ns": shared.latency_report(values, 0)["ops_by_type"]["all"]["service_ns"]}
    if not np.array_equal(np.sort(values["intended"]), np.fromfile(schedule_file, dtype="<u8")):
        raise ValueError(f"{kind}, {threads} readers: replayed schedule differs")
    return shared.latency_report(values, rate)


def collect(out, work, args, row, data):
    with (out / "stdout.jsonl").open() as stream:
        markers = [json.loads(line) for line in stream]
    build, = [m for m in markers if m["kind"] == "build"]
    if build["docs"] != data["docs"] or min(build["ns"], build["index_bytes"]) <= 0:
        raise ValueError("invalid build record")
    row["build"] = build
    row["settings_readback"] = next((m for m in markers if m["kind"] == "settings"), {})
    if row["engine"] == "hirsel" and not build.get("published"):
        raise ValueError("Hirsel build has no published generations")
    checks = proof(row["mode"], row["engine"], work, data, args)
    row["oracle"] = checks
    if checks.get("failure"):
        raise ValueError(checks["failure"])
    expected = {(k, t) for k in ("closed", "open") for t in THREADS}
    if args.max_tail and row["engine"] == "hirsel":
        expected.update((f"tail-{depth}", 1) for depth in tail_depths(args))
        expected.update((kind, 1) for kind in ("republished", "ingest-published", "ingest-tail"))
    passes = {}
    for m in markers:
        kind = m["kind"].rstrip("-")
        if kind in ("settings", "build"):
            continue
        threads = m["threads"]
        expected.remove((kind, threads))
        if kind == "closed":
            rate, ops = None, args.closed_ops
        elif kind == "open":
            rate, ops = args.open_rate, args.open_ops
        else:
            rate, ops = args.tail_rate, args.tail_ops
        schedule_file = data["paths"][row["mode"]] / ("open.sched" if kind == "open" else "tail.sched")
        report = samples(work, schedule_file, kind, threads, m, rate, ops)
        if kind.startswith("ingest-"):
            if (m["ingest_docs"] != data["ingest_docs"] or not m["ingest_ns"]
                    or not 0 < m["ingest_docs_by_last_query"] <= m["ingest_docs"]):
                raise ValueError(f"{kind}: incomplete writer window")
            report.update({"ingest_docs": m["ingest_docs"], "ingest_ns": m["ingest_ns"],
                           "ingest_docs_by_last_query": m["ingest_docs_by_last_query"],
                           "ingest_docs_per_s": m["ingest_docs"] * 1e9 / m["ingest_ns"]})
        passes.setdefault(kind, {})[str(threads)] = report
    if expected:
        raise ValueError(f"missing passes {sorted(expected)}")
    row["passes"] = passes


def engine_run(engine, mode, rnd, position, data, args, binaries, out, run_dir, stamp):
    name = f"r{rnd + 1}-{engine}-{mode}"
    work = run_dir / "engines" / name
    work.mkdir(parents=True)
    logs = out / "logs" / name
    logs.mkdir(parents=True)
    input_path = data["paths"][mode]
    if engine == "hirsel":
        command = [binaries["hirsel"], input_path.relative_to(DATA), work.relative_to(DATA),
                   data["shards"], args.closed_ops, args.resident_limit, args.max_tail]
    else:
        command = [binaries["peer"], engine, mode, input_path, work, data["shards"], args.closed_ops]
    row = {"engine": engine, "mode": mode, "round": rnd + 1, "position": position + 1}
    print(f"BM25 round {rnd + 1} slot {position + 1} {engine} {mode}", flush=True)
    row.update(timed(command, args, work, logs, f"store-bench-bm25-{stamp}-{name}-{os.getpid()}"))
    if row["status"] == "ok":
        try:
            if (shared.cpu_set(row["scope"]["cpus"]) != shared.cpu_set(args.cpus)
                    or row["scope"]["memory.max"] == "max"):
                raise ValueError("missing effective CPU or memory limits")
            collect(logs, work, args, row, data)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            row.update(status="refused", reason=str(exc))
    print(f"  {row['status'].upper()}" + (f" {row['reason']}" if "reason" in row else ""), flush=True)
    if row["status"] == "ok" and not args.keep:
        shutil.rmtree(work)
    return row


def fmt_percent(value):
    return f"{value * 100:.2f}%"


def write_summary(out, host, rows):
    lines = [f"# BM25 on {host['corpus']}", ""]
    if host["smoke"]:
        lines += ["**SMOKE.** Short fixed-count passes. These measurements are for validation.", ""]
    elif host["rounds"] < 3 or host["idle_seconds"] < 30 or host["max_tail"] < 10000:
        lines += ["**DIAGNOSTIC.** Reduced rounds, idle gaps or tail range.", ""]
    if any(row["max_load"] >= shared.NOISY_LOAD for row in rows):
        lines += ["**NOISY.** Sampled host load exceeded 2 during at least one run.", ""]
    lines += [
        f"{host['documents']:,} documents, {host['queries']:,} judged queries, "
        f"{host['rounds']} rotated round(s). Open-loop targets are {host['open_rate']:g} queries/s "
        f"for the search passes and {host['tail_rate']:g} queries/s for the tail passes.",
        "",
        "## Oracle and relevance",
        "",
        "| Round | Engine | Mode | Status | Exact order | Top-10 overlap | nDCG@10 | MRR@10 |",
        "|---:|---|---|---|---:|---:|---:|---:|",
    ]
    good = [row for row in rows if row["status"] == "ok"]
    for row in rows:
        check = row.get("oracle", {})
        exact = f"{check['exact']}/{check['queries']}" if "exact" in check else "·"
        overlap = fmt_percent(check["overlap"]) if "overlap" in check else "·"
        ndcg = f"{check['ndcg']:.4f}" if "ndcg" in check else "·"
        mrr = f"{check['mrr']:.4f}" if "mrr" in check else "·"
        status = "PASS" if row["status"] == "ok" else f"FAIL ({row['status']})"
        lines.append(f"| {row['round']} | {row['engine']} | {row['mode']} | {status} | {exact} | {overlap} | {ndcg} | {mrr} |")
    for row in rows:
        if row["status"] != "ok":
            reason = row.get("reason", "").replace("\n", " ").replace("|", "\\|")
            lines.append(f"\n- Round {row['round']}, {row['engine']} {row['mode']}: {reason}")
    lines += [
        "",
        "## Build and search",
        "",
        "Build bytes include retained engine files. QPS is closed loop. Latency starts at the intended "
        "open-loop send time. SAT marks achieved throughput below 95% of the offered rate.",
        "Hirsel's eight readers each open a private copy of the same checkpoint.",
        "",
        "| Round | Mode | Engine | Build | Disk MiB | Readers | QPS | Open p50 | p95 | p99 |",
        "|---:|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in good:
        build = row["build"]
        for threads in THREADS:
            key = str(threads)
            closed = row["passes"]["closed"][key]
            opened = row["passes"]["open"][key]
            qps = closed["qps"]
            lat = latency(opened)
            lines.append(f"| {row['round']} | {row['mode']} | {row['engine']} | "
                         f"{shared.fmt_ns(build['ns'])} | {build['index_bytes'] / 2**20:.2f} | "
                         f"{threads} | {qps:,.0f} | {lat} |")

    hirsel = [r for r in good if "tail-0" in r["passes"]]
    if hirsel:
        lines += [
            "", "## Hirsel projector tail", "",
            "Republished and both ingest passes use the same query-visible documents as the largest "
            "tail. The ingest passes hold those snapshots while durable inserts advance the live head.",
            "The writer column gives achieved throughput over its window and docs durable by the final query.",
            "",
            "| Round | Mode | State | Unprojected rows seen | Top-10 check | Writer docs/s | Docs by last query | Open p50 | p95 | p99 |",
            "|---:|---|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for row in hirsel:
            checks = row["oracle"]["tail"]
            depth = host["max_tail"]
            for kind, passes in row["passes"].items():
                if kind in ("open", "closed"):
                    continue
                tail = int(kind.removeprefix("tail-")) if kind.startswith("tail-") else (
                    depth if kind == "ingest-tail" else 0)
                reference = {"ingest-tail": f"tail-{depth}", "ingest-published": "republished"}.get(kind, kind)
                checked = checks.get(reference)
                exact = f"{checked['exact']}/{checked['queries']}" if checked else "·"
                report = passes["1"]
                writer = report.get("ingest_docs_per_s")
                overlap = report.get("ingest_docs_by_last_query")
                lines.append(f"| {row['round']} | {row['mode']} | {kind} | {tail:,} | {exact} | "
                             f"{f'{writer:,.0f}' if writer else '·'} | "
                             f"{f'{overlap:,}' if overlap else '·'} | {latency(report)} |")
    lines += ["", "## Losses", "", "| Round | Mode | Metric | Leader | Hirsel loss ratio |",
              "|---:|---|---|---|---:|"]
    losses = []
    for row in good:
        if row["engine"] != "hirsel":
            continue
        peers = [
            p for p in good if p["engine"] != "hirsel" and p["round"] == row["round"]
            and p["mode"] == row["mode"]
        ]
        metrics = [
            ("build time", lambda r: r["build"]["ns"], False),
            ("build bytes", lambda r: r["build"]["index_bytes"], False),
        ]
        for t in ("1", "8"):
            metrics.append((f"{t}r QPS", lambda r, t=t: r["passes"]["closed"][t]["qps"], True))
            metrics.extend(
                (f"{t}r open {p}", lambda r, t=t, p=p: r["passes"]["open"][t]["ops_by_type"]["all"]["latency_ns"][p], False)
                for p in ("p50", "p95", "p99")
            )
        if row["mode"] == "native":
            metrics.extend((m, lambda r, m=m: r["oracle"][m], True) for m in ("ndcg", "mrr"))
        for name, value, higher in metrics:
            winner = (max if higher else min)([row, *peers], key=value)
            if winner is row:
                continue
            a, b = value(row), value(winner)
            ratio = (b / a if a else math.inf) if higher else a / b
            losses.append(f"| {row['round']} | {row['mode']} | {name} | {winner['engine']} | {ratio:.2f}× |")
    lines.extend(losses or ["| · | · | No passing matched loss | · | · |"])
    lines += ["", "Full HDR distributions, run settings and evidence are in `raw.jsonl` and `host.json`.", ""]
    (out / "SUMMARY.md").write_text("\n".join(lines))


def latency(report):
    p = report["ops_by_type"]["all"]["latency_ns"]
    sat = " (SAT)" if report["saturated"] else ""
    return " | ".join(shared.fmt_ns(p[key]) for key in ("p50", "p95", "p99")) + sat


def main(args):
    if args.diag or args.scale != 1:
        sys.exit("BM25 uses --corpus and --smoke for query benchmarks")
    args.rounds = 3 if args.rounds is None else args.rounds
    args.memory_max = args.memory_max or TIER_MEMORY
    args.resident_limit = args.resident_limit or 1 << 30
    args.closed_ops = args.closed_ops if args.closed_ops is not None else (512 if args.smoke else 100_000)
    args.open_ops = args.open_ops if args.open_ops is not None else (128 if args.smoke else 30_000)
    args.tail_ops = args.tail_ops if args.tail_ops is not None else (24 if args.smoke else 256)
    args.max_tail = args.max_tail if args.max_tail is not None else (100 if args.smoke else 10000)
    if (min(args.closed_ops, args.open_ops, args.tail_ops) < 8 or args.rounds < 1
            or any(not math.isfinite(x) or x <= 0 for x in (args.open_rate, args.tail_rate, args.bm25_timeout))
            or not math.isfinite(args.idle) or args.idle < 0):
        sys.exit("BM25 needs at least 8 operations per pass, positive rates, rounds and timeout, and nonnegative idle")
    engines = tuple(args.engines.split(",")) if args.engines else ENGINES
    if set(engines) - set(ENGINES) or len(engines) != len(set(engines)):
        sys.exit(f"BM25 engines are {', '.join(ENGINES)}")
    modes = MODES if args.bm25_mode == "both" else (args.bm25_mode,)
    if not args.smoke and shared.loadavg() >= shared.LOAD_GATE and not args.allow_noisy:
        sys.exit(f"BM25 full runs wait for load < {shared.LOAD_GATE:g} or --allow-noisy")

    manifest = json.loads(shared.MANIFEST.read_text())
    binaries = {"toolchain": Path(os.environ.get("HIRSEL", manifest["hirsel"]["toolchain"])),
                "hirsel": shared.BUILD / "bin/hirsel-bm25",
                "peer": shared.BUILD / "bin/store-bench-bm25"}
    if any(not path.is_file() for path in binaries.values()):
        sys.exit("BM25 binaries are missing. Run make bm25.")
    identity = artifact_identity(manifest, binaries)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    name = f"{stamp}-{args.corpus}" + ("-smoke" if args.smoke else "")
    out = Path(args.out).resolve() if args.out else shared.SUITE / "results/linux-x86_64/bm25" / name
    run_dir = DATA / name
    run_dir.mkdir(parents=True)
    out.mkdir(parents=True)
    paths = shared.dataset_files(args.corpus, DATA / "downloads")
    data = prepare(args, manifest, paths, run_dir)
    host = shared.host_identity(args, manifest, binaries["toolchain"])
    for key in ("redb_commit_pinned", "redb_clone_head", "model_crates"):
        del host[key]
    host.update(identity)
    host.update({
        "suite": "bm25", "corpus": args.corpus, "stamp": stamp, "smoke": args.smoke,
        "documents": data["docs"], "document_shards": data["shards"], "queries": len(data["qrels"]),
        "prefix_queries_excluded": data["prefix_queries_excluded"],
        "absent_qrel_documents": data["absent_qrel_documents"],
        "rounds": args.rounds, "idle_seconds": args.idle, "engines": engines, "modes": modes,
        "open_rate": args.open_rate, "open_ops": args.open_ops, "closed_ops": args.closed_ops,
        "tail_rate": args.tail_rate, "tail_ops": args.tail_ops, "max_tail": args.max_tail,
        "tail_queries": data["tail_queries"], "resident_limit": args.resident_limit,
        "hirsel_untied": args.untied, "dataset_pins": manifest["datasets"][args.corpus],
        "workload": manifest["workloads"]["bm25"], "inputs": data["inputs"],
        "eight_reader_topology": {"hirsel": "private checkpoint per unit", "peers": "one shared index"},
    })
    if args.probe_iterations and (shared.BUILD / "bin/fdatasync-probe").is_file():
        host["host_probe"] = shared.host_probe(args, {"probe": shared.BUILD / "bin/fdatasync-probe"})
    (out / "host.json").write_text(json.dumps(host, indent=2) + "\n")
    rows = []
    with (out / "raw.jsonl").open("w") as raw:
        for rnd in range(args.rounds):
            order = engines[rnd % len(engines):] + engines[:rnd % len(engines)]
            for position, engine in enumerate(order):
                for mode in modes:
                    if rows and args.idle:
                        time.sleep(args.idle)
                    row = engine_run(engine, mode, rnd, position, data, args, binaries, out, run_dir, stamp)
                    rows.append(row)
                    raw.write(json.dumps(row) + "\n")
                    raw.flush()
                    write_summary(out, host, rows)
    host["load_after"] = shared.read("/proc/loadavg")
    (out / "host.json").write_text(json.dumps(host, indent=2) + "\n")
    print(out)
    return int(any(row["status"] != "ok" for row in rows))
