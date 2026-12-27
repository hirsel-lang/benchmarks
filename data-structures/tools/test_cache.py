import unittest

from bench_all import REPS, WARMUP, valid_cached


class CacheTests(unittest.TestCase):
    def test_exact_identity_required(self):
        current = dict(binary_sha256="a" * 64, build_flags=["-O3"], host=["box", "kernel", "machine", "cpu"],
                       topology=[[0, [0, 1]]], core_smt_siblings=[0, 1])
        row = dict(current, ok=True, ds="heap", case="push", lang="c", n=4, core=0, reps=REPS,
                   warmup=WARMUP, initial_core_smt_busy_fraction_1s={}, timed=[{}] * REPS)
        def reuse(old, new):
            return valid_cached(old, "heap", "push", "c", 4, 0, new)
        self.assertTrue(reuse(row, current))
        self.assertFalse(reuse(dict(row, binary_sha256="old"), dict(current, binary_sha256="new")))
        for key, changed in dict(binary_sha256="b" * 64, build_flags=["-O0"], host=["elsewhere", "kernel", "machine", "cpu"],
                                 topology=[[1, [1]]], core_smt_siblings=[0]).items():
            with self.subTest(key=key):
                self.assertFalse(reuse(dict(row, **{key: changed}), current))
                self.assertFalse(reuse({k: v for k, v in row.items() if k != key}, current))
