"""Prepare, verify and run Tier 3b vector search."""

import datetime
import hashlib
from importlib.metadata import version
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import numpy as np

import run as shared
from bm25_run import timed

sys.path[:0] = [str(shared.SUITE / "datasets"), str(shared.SUITE / "oracle")]
import ann_ground_truth as oracle

ENGINES = ("hirsel-flat", "hirsel-ivf", "numpy-flat", "faiss-flat", "faiss-rabitq", "usearch", "lance-rq")
SHARD_ROWS = 2048
DATA = Path(os.environ.get("STORE_BENCH_DATA", shared.SUITE / "data")).resolve() / "vector"
DRIVER = shared.SUITE / "build/vector/bin/hirsel-vector"
# Reading every partition leaves these two nothing approximate but the rerank's shortlist, so a
# lower recall there is lost rows, not tuning. FAISS RaBitQ, Lance and HNSW keep no such floor.
EXACT_RERANK = ("hirsel-ivf", "faiss-flat")
FULL_SCAN_RECALL = 0.99
PEERS = shared.SUITE / "engines/vector/peers.py"


def add_arguments(parser):
    group = parser.add_argument_group("Vector search")
    group.add_argument("--dataset", choices=json.loads(shared.MANIFEST.read_text())["vector_datasets"],
                       default="siftsmall")
    group.add_argument("--vector-queries", type=int, help="number of source queries in a seeded sample")
    group.add_argument("--vector-closed-ops", type=int)
    group.add_argument("--vector-open-ops", type=int)
    group.add_argument("--vector-rate", type=float, help="open-loop target queries/s per window")
    group.add_argument("--vector-timeout", type=float, default=1800, help="seconds per engine run")


def write_inputs(path, base, queries, keys, codes):
    for name, data in (("base", base), ("queries", queries), ("mutation-ids", keys), ("mutation-codes", codes)):
        np.save(path / f"{name}.npy", data)
    queries.tofile(path / "queries.bin")
    for shard, start in enumerate(range(0, len(base), SHARD_ROWS)):
        base[start:start + SHARD_ROWS].tofile(path / f"base-{shard}.bin")
    records = np.empty(len(keys), dtype=[("id", "<u8"), ("code", np.int8, codes.shape[1])])
    records["id"], records["code"] = keys, codes
    for shard, start in enumerate(range(0, len(keys), SHARD_ROWS)):
        records[start:start + SHARD_ROWS].tofile(path / f"mutations-{shard}.bin")


def prepare(args, workload, path, archive):
    path.mkdir()
    data = oracle.load(archive, args.dataset)
    rows, dims = data.base.shape
    k = workload["k"]
    seed = workload["seed"]
    clusters = workload["clusters"][args.dataset]
    training_per_cluster = workload["training_rows_per_cluster"]
    training_rows = clusters * training_per_cluster
    if training_rows > rows:
        raise ValueError("IVF training prefix exceeds the dataset")
    selectivities = workload["filter_selectivity_percent"]
    thresholds = {percent: rows - rows * percent // 100 for percent in [100, *selectivities]}
    query_count = args.vector_queries or (100 if args.smoke else min(1000, len(data.queries)))
    if query_count > len(data.queries):
        raise ValueError(f"requested {query_count} queries but {args.dataset} has {len(data.queries)}")
    query_keys = np.random.default_rng(seed + 1).permutation(len(data.queries))[:query_count]
    base_keys = np.random.default_rng(seed).permutation(rows)
    inverse = np.empty_like(base_keys)
    inverse[base_keys] = np.arange(rows)
    base = data.base[base_keys]
    queries = data.queries[query_keys]
    mut_keys = np.random.default_rng(seed + 2).permutation(rows)[:rows * workload["mutation_percent"] // 100]
    replacement_keys = np.roll(mut_keys, 1)
    codes = base[replacement_keys]
    if np.any(np.all(codes == base[mut_keys], axis=1)):
        raise ValueError("at least one planned overwrite would leave its vector unchanged")
    write_inputs(path, base, queries, mut_keys, codes)
    np.save(path / "order.npy", base_keys)
    np.save(path / "query-ids.npy", query_keys)
    plan = {
        "rows": rows, "dims": dims, "seed": seed, "k": k, "clusters": clusters,
        "training_rows": training_rows, "training_per_cluster": training_per_cluster, "metric": data.metric,
        "mutations": len(mut_keys), "readers": workload["readers"], "queries": query_count,
        "closed_ops": args.vector_closed_ops or (max(128, query_count) if args.smoke else max(4000, query_count)),
        "open_ops": args.vector_open_ops or (max(100, query_count) if args.smoke else max(2000, query_count)),
    }
    if min(plan["closed_ops"], plan["open_ops"]) < max(query_count, max(plan["readers"])):
        raise ValueError("both timings must cover all selected queries and every reader")
    shared.schedule(plan["open_ops"], args.vector_rate, seed + 3).tofile(path / "open.sched")
    exact = oracle.exact(base, queries, data.metric, k, thresholds.values())
    mutated = base.copy()
    mutated[mut_keys] = codes
    changed = oracle.exact(mutated, queries, data.metric, k, [0])
    float_truth = float_changed = None
    reference = inverse[data.neighbors[query_keys, :k]]
    if data.metric == "l2":
        scores = oracle.hit_scores(base[reference], queries, data.metric)
        if np.any(scores < exact[0][1][:, None]):
            raise ValueError("SIFT source ground truth has a hit below the exact i8 top-k boundary")
        source_recall = 1.0
    else:
        float_base, float_queries = data.float_base[base_keys], data.float_queries[query_keys]
        float_truth = oracle.exact(float_base, float_queries, "dot", k, thresholds.values())
        float_base[mut_keys] = float_base[replacement_keys]
        float_changed = oracle.exact(float_base, float_queries, "dot", k, [0])
        source_recall = oracle.set_recall(reference, float_truth[0][0])
    digests = {name: shared.sha256(path / name) for name in
               ("base.npy", "queries.npy", "order.npy", "query-ids.npy", "mutation-ids.npy",
                "mutation-codes.npy", "open.sched")}
    digests["training_code_bytes_sha256"] = hashlib.sha256(base[:training_rows].tobytes()).hexdigest()
    metadata = {"plan": plan, "thresholds": thresholds, "input_sha256": digests,
                "source_archive_sha256": shared.sha256(archive),
                "source_ground_truth_recall": source_recall}
    if float_truth is not None:
        metadata["i8_quantization_recall_vs_float"] = {
            str(percent): oracle.set_recall(exact[t][0], float_truth[t][0])
            for percent, t in thresholds.items()
        }
        metadata["mutated_i8_quantization_recall_vs_float"] = oracle.set_recall(changed[0][0], float_changed[0][0])
        metadata["scales"] = data.scales.tolist()
    return metadata, (base, mutated, queries, exact, changed, float_truth, float_changed)


def cases_for(engine, plan, thresholds, workload):
    if engine == "usearch":
        widths = workload["hnsw_ef"]
        filter_width, update_width = workload["hnsw_filter_ef"], workload["hnsw_mutation_ef"]
    elif engine in ("numpy-flat", "hirsel-flat"):
        widths, filter_width, update_width = [0], 0, 0
    else:
        widths = [n for n in workload["ivf_probes"] if n <= plan["clusters"]]
        filter_width, update_width = workload["filter_probes"], workload["mutation_probes"]
    cases = []

    def add(kind, state, width, percent):
        cases.append(dict(id=len(cases), kind=kind, state=state, width=width, percent=percent,
                          threshold=thresholds[percent]))

    for width in widths:
        add("sweep", "base", width, 100)
    if engine != "hirsel-flat":
        for percent in workload["filter_selectivity_percent"]:
            add("filter", "base", filter_width, percent)
        states = ("unstepped", "stepped") if engine in ("hirsel-ivf", "lance-rq") else ("updated",)
        for state in states:
            add("mutable", state, update_width, 100)
    return cases


def collect_window(work, case, readers, phase, dues, count, k):
    records = np.empty(count, dtype=shared.LATENCY_RECORD)
    hits = np.empty((count, k, 2), dtype="<i8")
    for worker in range(readers):
        name = work / f"{phase}-{case['id']}-{readers}-{worker}"
        block = shared.samples(name.with_suffix(".lat"))
        rank = np.fromfile(name.with_suffix(".hits"), dtype="<i8").reshape(-1, k, 2)
        per_worker = len(records[worker::readers])
        if len(block) != per_worker or len(rank) != per_worker or np.any(block["op"] != 0):
            raise ValueError(f"{name}: query sample counts or operation codes differ from plan")
        records[worker::readers] = block
        hits[worker::readers] = rank
    if phase == "open" and not np.array_equal(records["intended"], dues):
        raise ValueError(f"{phase} case {case['id']}: intended sends differ from the shared schedule")
    if not records["end"].max():
        raise ValueError(f"{phase} case {case['id']}: no elapsed query time")
    return records, hits


def collect(engine, work, logs, plan, truths, rate, dues, row):
    base, mutated, queries, exact, changed, float_truth, float_changed = truths
    k = plan["k"]
    phases = [json.loads(line) for line in (logs / "stdout.jsonl").read_text().splitlines()]
    stored = phases.pop().get("stored_rows") if phases else None
    if stored != plan["rows"]:
        raise ValueError(f"{engine} holds {stored} rows after the run, not {plan['rows']}")
    states = list(dict.fromkeys(case["state"] for case in plan["cases"]))
    phase_names = ["build"] + states[1:]
    if [phase["phase"] for phase in phases] != phase_names:
        raise ValueError("engine did not report exactly the planned build and mutation stages")
    for phase in phases:
        tail = plan["mutations"] if phase["phase"] == "unstepped" else 0
        if phase["ns"] <= 0 or phase["index_bytes"] <= 0 or phase["tail_rows"] != tail:
            raise ValueError(f"incorrect {phase['phase']} time, size or tail count")
        if engine == "hirsel-ivf":
            if phase["phase"] == "build" and phase["published"] < 1:
                raise ValueError("IVF projector did not confirm base publication")
            if phase["phase"] == "stepped" and phase["projector_steps"] < 1:
                raise ValueError("IVF projector did not step the mutations")
    row["phases"] = phases
    row["windows"] = []
    for case in plan["cases"]:
        threshold = case["threshold"]
        is_base = case["state"] == "base"
        codes, truth, secondary = (base, exact, float_truth) if is_base else (mutated, changed, float_changed)
        for readers in plan["readers"]:
            window = dict(case, readers=readers)
            for phase, count in (("closed", plan["closed_ops"]), ("open", plan["open_ops"])):
                records, hits = collect_window(work, case, readers, phase, dues, count, k)
                order = np.arange(count) % len(queries)
                verify_against = (truth[threshold][0][order], truth[threshold][1][order])
                scores = hits[:, :, 1] if engine.startswith("hirsel-") else None
                proof = oracle.verify(hits[:, :, 0], scores, codes, queries[order], plan["metric"], threshold,
                                      verify_against, exact_order=engine in ("hirsel-flat", "numpy-flat"))
                if (case["kind"] == "sweep" and engine in EXACT_RERANK and case["width"] == plan["clusters"]
                        and proof["recall_i8"] < FULL_SCAN_RECALL):
                    raise ValueError(f"{engine} read every partition and still missed true neighbours "
                                     f"(recall {proof['recall_i8']:.6f}, floor {FULL_SCAN_RECALL})")
                if secondary is not None:
                    proof["recall_float"] = oracle.set_recall(hits[:, :, 0], secondary[threshold][0][order])
                window[phase] = proof
                if phase == "open":
                    report = shared.latency_report(records, rate)
                    # There is one operation code, so the HDR "read" distribution equals "all".
                    del report["ops_by_type"]["read"]
                    window["hdr"] = report
                else:
                    window["qps"] = count * 1e9 / int(records["end"].max())
            row["windows"].append(window)


def engine_run(engine, rnd, position, args, root, out, plan, truths, workload, thresholds, stem):
    name = f"r{rnd}-{engine}"
    inputs, work, logs = root / "inputs", root / name, out / "logs" / name
    work.mkdir()
    logs.mkdir(parents=True)
    plan = dict(plan, cases=cases_for(engine, plan, thresholds, workload))
    (work / "plan.json").write_text(json.dumps(plan) + "\n")
    if engine.startswith("hirsel-"):
        for state in ("base", "unstepped", "stepped"):
            np.array([(c["id"], c["width"], c["threshold"]) for c in plan["cases"] if c["state"] == state],
                     dtype="<u8").tofile(work / f"{state}.cases")
        command = [DRIVER, inputs.relative_to(DATA), work.relative_to(DATA), engine, plan["dims"],
                   plan["clusters"], plan["metric"], args.resident_limit, math.ceil(plan["rows"] / SHARD_ROWS),
                   math.ceil(plan["mutations"] / SHARD_ROWS), SHARD_ROWS, plan["mutations"], plan["closed_ops"],
                   plan["rows"]]
    else:
        command = ["/usr/bin/env", "OPENBLAS_NUM_THREADS=1", "OMP_NUM_THREADS=1", "MKL_NUM_THREADS=1",
                   "LANCE_CPU_THREADS=8", "LANCE_IO_THREADS=8", "LANCE_INCLUDE_VECTOR_CENTROIDS=false",
                   sys.executable, PEERS, engine, inputs, work]
    row = dict(engine=engine, round=rnd, position=position)
    try:
        row.update(timed(command, args, work, logs, f"store-bench-vector-{stem}-{name}", timeout=args.vector_timeout))
        row["noisy"] = row["max_load"] >= shared.NOISY_LOAD
        if row["status"] == "ok":
            requested = shared.cpu_set(args.cpus)
            effective = shared.cpu_set(row["scope"]["cpus"])
            if effective != requested:
                raise ValueError(f"effective cpuset {effective} differs from requested {requested}")
            memory = memory_bytes(args.memory_max)
            if row["scope"]["memory.max"] != memory:
                raise ValueError(f"effective memory.max differs from requested {memory}")
            dues = np.fromfile(inputs / "open.sched", dtype="<u8")
            collect(engine, work, logs, plan, truths, args.vector_rate, dues, row)
    except (ValueError, KeyError, OSError) as error:
        row.update(status="failed", reason=str(error))
    if row["status"] == "ok" and not args.keep:
        shutil.rmtree(work)
    return row


def memory_bytes(text):
    text = text.upper()
    if text == "INFINITY":
        return "max"
    if text[-1] in "KMGT":
        return str(int(float(text[:-1]) * 1024 ** ("KMGT".index(text[-1]) + 1)))
    return str(int(text))


def main(args):
    if args.diag:
        sys.exit("vector search is a timed suite")
    if args.rounds is None:
        args.rounds = 3
    args.memory_max = args.memory_max or "24G"
    args.resident_limit = args.resident_limit or 1 << 30
    args.vector_rate = args.vector_rate if args.vector_rate is not None else (100 if args.smoke else 250)
    if (args.rounds < 1 or any(value is not None and value < 1 for value in
            (args.vector_queries, args.vector_closed_ops, args.vector_open_ops)) or
            any(not math.isfinite(v) or v <= 0 for v in (args.vector_rate, args.vector_timeout)) or
            not math.isfinite(args.idle) or args.idle < 0):
        sys.exit("vector runs need positive rounds, operation counts, rate and timeout, and nonnegative idle")
    engines = tuple(args.engines.split(",")) if args.engines else tuple(
        e for e in ENGINES if args.dataset == "siftsmall" or e != "hirsel-flat")
    if set(engines) - set(ENGINES) or len(engines) != len(set(engines)):
        sys.exit(f"vector engines are {', '.join(ENGINES)}")
    if "hirsel-flat" in engines and args.dataset != "siftsmall":
        sys.exit("Hirsel Form A runs only on siftsmall")
    if not args.smoke and shared.loadavg() >= shared.LOAD_GATE and not args.allow_noisy:
        sys.exit(f"full vector runs wait for load < {shared.LOAD_GATE:g} or --allow-noisy")
    manifest = json.loads(shared.MANIFEST.read_text())
    pins = manifest["peers"]["vector"]["python_packages"]
    actual = {package: version(package) for package in pins}
    if actual != pins:
        sys.exit(f"vector Python package versions differ from the manifest: {actual}")
    if any(e.startswith("hirsel-") for e in engines) and not DRIVER.is_file():
        sys.exit("build the pinned vector driver with make vector")
    workload = manifest["workloads"]["vector"]
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    stem = f"{stamp}-{args.dataset}" + ("-smoke" if args.smoke else "")
    out = Path(args.out).resolve() if args.out else shared.SUITE / "results/linux-x86_64/vector" / stem
    root = DATA / stem
    root.mkdir(parents=True)
    out.mkdir(parents=True)
    archive, = shared.dataset_files(args.dataset, DATA / "downloads", vector=True)["vectors"]
    prepared, truths = prepare(args, workload, root / "inputs", archive)
    toolchain = Path(os.environ.get("HIRSEL", manifest["hirsel"]["toolchain"]))
    host = shared.host_identity(args, manifest, toolchain)
    for key in ("redb_commit_pinned", "redb_clone_head", "peer_crates", "model_crates"):
        del host[key]
    if any(e.startswith("hirsel-") for e in engines):
        if host["hirsel_toolchain_source_head"] != manifest["hirsel"]["commit"]:
            sys.exit("the vector runner needs the pinned Hirsel source checkout from the toolchain recipe")
        host.update(shared.kit_identity(toolchain))
    host.update(suite="vector", dataset=args.dataset, stamp=stamp, smoke=args.smoke, data_dir=str(DATA),
                data_fs=shared.block_device(DATA), engines=engines, rounds=args.rounds, idle_seconds=args.idle,
                rate=args.vector_rate, resident_limit=args.resident_limit, hirsel_untied=args.untied,
                toolchain_sha256=shared.sha256(toolchain) if toolchain.is_file() else None,
                driver_sha256=shared.sha256(DRIVER) if DRIVER.is_file() else None, python_packages=actual,
                dataset_pin=manifest["vector_datasets"][args.dataset], workload=workload, **prepared)
    host_path = out / "host.json"
    host_path.write_text(json.dumps(host, indent=2) + "\n")
    rows = []
    with (out / "raw.jsonl").open("w") as raw:
        for rnd in range(args.rounds):
            shift = rnd % len(engines)
            for position, engine in enumerate(engines[shift:] + engines[:shift]):
                if rows and args.idle:
                    time.sleep(args.idle)
                row = engine_run(engine, rnd + 1, position + 1, args, root, out, prepared["plan"], truths,
                                 workload, prepared["thresholds"], stamp)
                rows.append(row)
                raw.write(json.dumps(row) + "\n")
                raw.flush()
                report = subprocess.check_output([shared.SUITE.parent / "target/judge", "vector"], cwd=out)
                (out / "SUMMARY.md").write_bytes(report)
                print(f"round {rnd + 1} {engine}: {row['status']}", flush=True)
    host["load_after"] = shared.read("/proc/loadavg")
    host_path.write_text(json.dumps(host, indent=2) + "\n")
    print(out)
    return int(any(row["status"] != "ok" for row in rows))
