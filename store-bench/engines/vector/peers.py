"""In-process vector peer drivers and the common peer query windows."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import threading
import time

import numpy as np

SUITE = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(SUITE / "tools"), str(SUITE / "oracle")]
import ann_ground_truth as oracle
from run import LATENCY_RECORD


def tree_bytes(root):
    return sum(file.stat().st_size for file in root.rglob("*") if file.is_file())


class NumpyFlat:
    def __init__(self, base, plan):
        self.codes = base
        self.metric = plan["metric"]
        self.k = plan["k"]
        self.bytes = base.nbytes

    def prepare(self, case):
        threshold = case["threshold"]
        codes = self.codes[threshold:]

        def query(q):
            if self.metric == "l2":
                delta = np.subtract(codes, q, dtype=np.int32)
                scores = -np.einsum("ij,ij->i", delta, delta, dtype=np.int32)
            else:
                scores = np.matmul(codes, q, dtype=np.int32)
            return oracle.top_k(scores, self.k) + threshold

        return query

    def update(self, ids, codes):
        self.codes[ids] = codes

    def stored(self):
        return len(self.codes)


class Faiss:
    def __init__(self, base, plan, rabitq):
        import faiss

        self.faiss = faiss
        self.rabitq = rabitq
        self.k = plan["k"]
        self.rows, dims = base.shape
        self.codes = base if rabitq else None
        self.metric = plan["metric"]
        faiss.omp_set_num_threads(1)
        metric = faiss.METRIC_L2 if plan["metric"] == "l2" else faiss.METRIC_INNER_PRODUCT
        quantizer = faiss.IndexFlat(dims, metric)
        if rabitq:
            self.index = faiss.IndexIVFRaBitQ(quantizer, dims, plan["clusters"], metric, True, 4)
        else:
            self.index = faiss.IndexIVFFlat(quantizer, dims, plan["clusters"], metric)
        cp = self.index.cp
        cp.seed = plan["seed"]
        cp.niter = 8
        cp.min_points_per_centroid = cp.max_points_per_centroid = plan["training_per_cluster"]
        self.index.train(base[:plan["training_rows"]].astype(np.float32))
        for start in range(0, self.rows, 65536):
            block = base[start:start + 65536].astype(np.float32)
            self.index.add_with_ids(block, np.arange(start, start + len(block), dtype=np.int64))

    @property
    def bytes(self):
        return self.faiss.serialize_index(self.index).nbytes + (0 if self.codes is None else self.codes.nbytes)

    def prepare(self, case):
        faiss = self.faiss
        params = faiss.IVFRaBitQSearchParameters() if self.rabitq else faiss.SearchParametersIVF()
        params.nprobe = case["width"]
        selector = faiss.IDSelectorRange(case["threshold"], self.rows) if case["threshold"] else None
        if selector is not None:
            params.sel = selector
        if self.rabitq:
            params.qb = 4
        candidate_count = min(10 * self.k, self.rows) if self.rabitq else self.k

        # The search parameters retain a native pointer, so the closure keeps the selector alive.
        def query(q, _selector=selector):
            _, raw_ids = self.index.search(q[None, :].astype(np.float32), candidate_count, params=params)
            ids = raw_ids[0, raw_ids[0] != -1]
            if self.codes is None:
                return ids
            ids.sort()
            scores = oracle.hit_scores(self.codes[ids][None, :, :], q[None, :], self.metric)[0]
            return ids[oracle.top_k(scores, self.k)]

        return query

    def update(self, ids, codes):
        if self.index.remove_ids(ids) != len(ids):
            raise ValueError("FAISS removed a different number of rows")
        self.index.add_with_ids(codes.astype(np.float32), ids)
        if self.codes is not None:
            self.codes[ids] = codes
        if self.index.ntotal != self.rows:
            raise ValueError("FAISS update changed the row count")

    def stored(self):
        return self.index.ntotal


class USearch:
    def __init__(self, base, plan):
        from usearch.index import Index, ScalarKind

        metric = "l2sq" if plan["metric"] == "l2" else "ip"
        self.index = Index(ndim=base.shape[1], metric=metric, dtype="i8", connectivity=16,
                           expansion_add=128)
        if self.index.dtype != ScalarKind.I8:
            raise ValueError("USearch did not build a native i8 index")
        self.k = plan["k"]
        self.rows = len(base)
        for start in range(0, self.rows, 65536):
            block = base[start:start + 65536]
            self.index.add(np.arange(start, start + len(block)), block, threads=1)

    @property
    def bytes(self):
        return self.index.serialized_length

    def prepare(self, case):
        self.index.expansion_search = case["width"]
        threshold = case["threshold"]
        count = self.k if threshold == 0 else min(
            self.rows, (2 * self.k * self.rows + self.rows - threshold - 1) // (self.rows - threshold))

        def query(q):
            hits = self.index.search(q, count=count, threads=1).keys
            return hits[hits >= threshold][:self.k]

        return query

    def update(self, ids, codes):
        self.index.remove(ids, threads=1)
        self.index.add(ids, codes, threads=1)
        if len(self.index) != self.rows:
            raise ValueError("USearch update changed the row count")

    def stored(self):
        return len(self.index)


class Lance:
    def __init__(self, base, plan, root):
        import faiss
        import lance
        import pyarrow as pa

        self.pa = pa
        self.root = root
        self.k = plan["k"]
        self.pad = -base.shape[1] % 8
        self.clusters = plan["clusters"]
        dims = base.shape[1] + self.pad
        faiss.omp_set_num_threads(1)
        per_cluster = plan["training_per_cluster"]
        trainer = faiss.Kmeans(dims, self.clusters, niter=8, seed=plan["seed"],
                               spherical=plan["metric"] == "dot",
                               min_points_per_centroid=per_cluster, max_points_per_centroid=per_cluster)
        trainer.train(self.float_codes(base[:plan["training_rows"]]))
        schema = pa.schema([("id", pa.int64()), ("vector", pa.list_(pa.float32(), dims))])
        batches = (self.batch(np.arange(start, min(start + 65536, len(base)), dtype=np.int64),
                              base[start:start + 65536]) for start in range(0, len(base), 65536))
        self.ds = lance.write_dataset(pa.RecordBatchReader.from_batches(schema, batches), root)
        self.ds = self.ds.create_index("vector", "IVF_RQ", name="rq", metric=plan["metric"],
                                       num_partitions=self.clusters, ivf_centroids=trainer.centroids,
                                       num_bits=5)
        self.check_tail(0)

    def float_codes(self, codes):
        codes = codes.astype(np.float32)
        if self.pad:
            codes = np.pad(codes, ((0, 0), (0, self.pad)))
        return codes

    def batch(self, ids, codes):
        vectors = self.float_codes(codes)
        pa = self.pa
        fixed = pa.FixedSizeListArray.from_arrays(pa.array(vectors.ravel()), vectors.shape[1])
        return pa.record_batch({"id": ids, "vector": fixed})

    @property
    def bytes(self):
        return tree_bytes(self.root)

    def check_tail(self, rows):
        stats = self.ds.index_statistics("rq")
        if stats["index_type"] != "IVF_RQ" or stats["num_unindexed_rows"] != rows:
            raise ValueError("Lance index type or unindexed row count differs from the plan")
        if any(segment["num_partitions"] != self.clusters for segment in stats["indices"]):
            raise ValueError("Lance segment does not have the planned IVF partition count")

    def prepare(self, case):
        predicate = f"id >= {case['threshold']}" if case["threshold"] else None
        width = case["width"]

        def query(q):
            nearest = dict(column="vector", q=self.float_codes(q[None, :])[0], k=self.k,
                           minimum_nprobes=width, maximum_nprobes=width, refine_factor=10)
            return self.ds.scanner(columns=["id"], filter=predicate, prefilter=True, nearest=nearest,
                                   disable_scoring_autoprojection=True).to_table()["id"].to_numpy()

        return query

    def update(self, ids, codes):
        table = self.pa.Table.from_batches([self.batch(ids, codes)])
        result = self.ds.merge_insert("id").when_matched_update_all().execute(table)
        if result["num_updated_rows"] != len(ids):
            raise ValueError("Lance updated a different number of rows")
        self.check_tail(len(ids))

    def step(self):
        self.ds.optimize.optimize_indices(num_indices_to_merge=0, retrain=False, index_names=["rq"])
        self.check_tail(0)

    def stored(self):
        return self.ds.count_rows()


def wait_until(deadline):
    while (remaining := deadline - time.monotonic_ns()) > 0:
        if remaining > 200_000:
            time.sleep((remaining - 100_000) / 1e9)


def measure(query, queries, case, plan, schedule, work, readers, pool):
    zero = 0

    def release():
        nonlocal zero
        zero = time.monotonic_ns() + 20_000_000

    ready = threading.Barrier(readers, action=release)
    phase, count = ("closed", plan["closed_ops"]) if schedule is None else ("open", len(schedule))
    k = plan["k"]

    def reader(worker):
        records = np.empty(len(range(worker, count, readers)), dtype=LATENCY_RECORD)
        ranks = np.zeros((len(records), k, 2), dtype="<i8")
        ranks[:, :, 0] = -1
        try:
            query(queries[worker % len(queries)])
        except BaseException:
            ready.abort()
            raise
        ready.wait()
        wait_until(zero)
        for row, i in enumerate(range(worker, count, readers)):
            if schedule is not None:
                intended = int(schedule[i])
                wait_until(zero + intended)
            else:
                intended = time.monotonic_ns() - zero
            start = time.monotonic_ns() - zero
            hits = query(queries[i % len(queries)])
            end = time.monotonic_ns() - zero
            records[row] = intended, start, end, 0
            ranks[row, :len(hits), 0] = hits
        path = work / f"{phase}-{case['id']}-{readers}-{worker}"
        records.tofile(path.with_suffix(".lat"))
        ranks.tofile(path.with_suffix(".hits"))

    # Consume all worker results so an engine refusal makes this process fail.
    list(pool.map(reader, range(readers)))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("engine", choices=("numpy-flat", "faiss-flat", "faiss-rabitq", "usearch", "lance-rq"))
    ap.add_argument("inputs", type=Path)
    ap.add_argument("work", type=Path)
    args = ap.parse_args()
    work, inputs = args.work, args.inputs
    plan = json.loads((work / "plan.json").read_text())
    base = np.load(inputs / "base.npy")
    queries = np.load(inputs / "queries.npy")
    ids = np.load(inputs / "mutation-ids.npy")
    codes = np.load(inputs / "mutation-codes.npy")
    dues = np.fromfile(inputs / "open.sched", dtype="<u8")
    started = time.monotonic_ns()
    if args.engine == "numpy-flat":
        index = NumpyFlat(base, plan)
    elif args.engine == "usearch":
        index = USearch(base, plan)
    elif args.engine == "lance-rq":
        index = Lance(base, plan, work / "index")
    else:
        index = Faiss(base, plan, args.engine == "faiss-rabitq")

    def record(phase, start, tail):
        ns = time.monotonic_ns() - start
        print(json.dumps(dict(phase=phase, ns=ns, tail_rows=tail, index_bytes=index.bytes)), flush=True)

    record("build", started, 0)
    for state in dict.fromkeys(case["state"] for case in plan["cases"]):
        if state in ("updated", "unstepped"):
            started = time.monotonic_ns()
            index.update(ids, codes)
            record(state, started, len(ids) if state == "unstepped" else 0)
        elif state == "stepped":
            started = time.monotonic_ns()
            index.step()
            record(state, started, 0)
        for readers in plan["readers"]:
            with ThreadPoolExecutor(max_workers=readers) as pool:
                for case in plan["cases"]:
                    if case["state"] != state:
                        continue
                    query = index.prepare(case)
                    for schedule in (None, dues):
                        measure(query, queries, case, plan, schedule, work, readers, pool)
    print(json.dumps(dict(stored_rows=index.stored())), flush=True)


if __name__ == "__main__":
    main()
