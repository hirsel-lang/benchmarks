"""Exact top-k for signed byte L2/dot codes and original float cosine vectors."""

from dataclasses import dataclass
import tarfile

import numpy as np


@dataclass
class Vectors:
    base: np.ndarray
    queries: np.ndarray
    neighbors: np.ndarray
    metric: str
    float_base: np.ndarray | None = None
    float_queries: np.ndarray | None = None
    scales: np.ndarray | None = None


def fvecs(archive, name, width, dtype):
    with archive.extractfile("siftsmall/siftsmall_" + name) as stream:
        words = np.frombuffer(stream.read(), dtype="<i4").reshape(-1, width + 1)
    if not np.all(words[:, 0] == width):
        raise ValueError(f"{name}: unexpected vector width")
    return words[:, 1:].view(dtype).copy()


def signed_sift(values):
    if not np.all((values >= 0) & (values <= 255) & (values == np.floor(values))):
        raise ValueError("SIFT values must be integral coordinates in [0, 255]")
    return (values.astype(np.int16) - 128).astype(np.int8)


def unit_rows(values):
    values = values.astype(np.float64)
    norms = np.linalg.norm(values, axis=1)
    if not np.all(np.isfinite(norms) & (norms > 0)):
        raise ValueError("cosine requires finite, nonzero vectors")
    return values / norms[:, None]


def load(path, dataset):
    if dataset == "siftsmall":
        with tarfile.open(path, "r:gz") as archive:
            base = fvecs(archive, "base.fvecs", 128, "<f4")
            queries = fvecs(archive, "query.fvecs", 128, "<f4")
            neighbors = fvecs(archive, "groundtruth.ivecs", 100, "<i4")
        return Vectors(signed_sift(base), signed_sift(queries), neighbors, "l2")
    import h5py

    with h5py.File(path, "r") as h5:
        base, queries, neighbors = (h5[key][:] for key in ("train", "test", "neighbors"))
    if dataset == "sift1m":
        return Vectors(signed_sift(base), signed_sift(queries), neighbors, "l2")
    if dataset != "glove-100-i8":
        raise ValueError(f"unknown dataset {dataset}")
    base, queries = unit_rows(base), unit_rows(queries)
    scales = np.max(np.abs(base), axis=0) / 127
    scales[scales == 0] = 1

    def quantize(values):
        return np.clip(np.rint(values / scales), -127, 127).astype(np.int8)

    return Vectors(quantize(base), quantize(queries), neighbors, "dot", base, queries, scales)


def top_k(scores, k):
    """Rank higher scores first and break ties by ascending key."""
    if len(scores) <= k:
        candidates = np.arange(len(scores))
    else:
        cutoff = np.partition(scores, len(scores) - k)[-k]
        better = np.flatnonzero(scores > cutoff)
        equal = np.flatnonzero(scores == cutoff)[:k - len(better)]
        candidates = np.concatenate((better, equal))
    return candidates[np.lexsort((candidates, -scores[candidates]))]


def exact(base, queries, metric, k, thresholds):
    """Return canonical IDs and the kth score for each allowed suffix.

    Float64 represents all partial integer sums and squared distances exactly
    for these i8 dimensions. Unit float inputs use float64 cosine scores.
    """
    as_float = np.ascontiguousarray(base, dtype=np.float64)
    norms = np.einsum("ij,ij->i", as_float, as_float) if metric == "l2" else None
    truths = {threshold: [] for threshold in thresholds}
    boundaries = {threshold: [] for threshold in thresholds}
    for first in range(0, len(queries), 16):
        query = queries[first:first + 16].astype(np.float64)
        scores = query @ as_float.T
        if norms is not None:
            scores *= 2
            scores -= norms
            scores -= np.einsum("ij,ij->i", query, query)[:, None]
        for row in scores:
            for threshold in thresholds:
                ids = top_k(row[threshold:], k) + threshold
                truths[threshold].append(ids)
                boundaries[threshold].append(row[ids[-1]])
    return {t: (np.stack(truths[t]), np.array(boundaries[t])) for t in thresholds}


def hit_scores(vectors, queries, metric):
    """Score returned IDs independently of the batched ground-truth path."""
    dots_or_delta = vectors.astype(np.int32)
    queries = queries[:, None, :].astype(np.int32)
    if metric == "l2":
        return -np.einsum("ijk,ijk->ij", dots_or_delta - queries, dots_or_delta - queries, dtype=np.int64)
    return np.einsum("ijk,ijk->ij", dots_or_delta, queries, dtype=np.int64)


def verify(ids, reported, base, queries, metric, threshold, truth, exact_order=False):
    k = truth[0].shape[1]
    if ids.shape != (len(queries), k):
        raise ValueError("wrong top-k shape")
    present = ids != -1
    if np.any(present & ((ids < threshold) | (ids >= len(base)))):
        raise ValueError("search returned a disallowed or invalid ID")
    if np.any(present[:, 1:] & ~present[:, :-1]):
        raise ValueError("search returned an ID after a missing slot")
    ordered = np.sort(ids, axis=1)
    if np.any((ordered[:, 1:] == ordered[:, :-1]) & (ordered[:, 1:] != -1)):
        raise ValueError("search returned a duplicate ID")
    scores = hit_scores(base[np.maximum(ids, 0)], queries, metric)
    if reported is not None:
        if np.any(present & (reported != scores)):
            raise ValueError("Hirsel returned a score that differs from the exact i8 score")
        pair = present[:, 1:]
        prior, next_ = scores[:, :-1], scores[:, 1:]
        if np.any(pair & ((next_ > prior) | ((next_ == prior) & (ids[:, 1:] < ids[:, :-1])))):
            raise ValueError("Hirsel hits are outside exact score and key order")
    canonical, boundary = truth
    matches = np.count_nonzero(present & (scores >= boundary[:, None]))
    recall = float(matches / ids.size)
    if exact_order and (recall != 1.0 or not np.array_equal(ids, canonical)):
        raise ValueError(f"exact flat search differs from the ordered oracle (recall {recall:.6f})")
    return {"recall_i8": recall, "filled": int(present.sum()), "slots": ids.size}


def set_recall(ids, truth):
    return float(np.any(ids[:, :, None] == truth[:, None, :], axis=2).mean())
