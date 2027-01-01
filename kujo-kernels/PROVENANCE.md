# Provenance

The [Kujo Grace–Ichor suite](https://github.com/kujolang/kujo/tree/2256c9425e3cb8dd4c67579c118ad78fe6039443/benchmarks/grace-ichor)
at commit `2256c9425e3cb8dd4c67579c118ad78fe6039443` supplies the algorithms,
input sizes and expected results. Its [MIT notice](LICENSE.kujo) is retained.

- The six faithful programs follow `tail_lcg.kujo`, `vec_sum.kujo`,
  `json.kujo`, `mandelbrot.kujo`, `collatz.kujo` and `sort.kujo`.
  [compare.kujo](https://github.com/kujolang/kujo/blob/2256c9425e3cb8dd4c67579c118ad78fe6039443/benchmarks/grace-ichor/compare.kujo)
  and `samples.csv` provide the exact answers.
- `jump.kujo` and `hoisted.kujo` supply the source controls. Their oracle
  is the corresponding direct computation. Work counts are local and use
  the units defined in [the suite description](README.md).
- `peer.go prepare` reproduces the byte stream in `prepare.sh`.
  The Makefile checks the generated file against the SHA-256 of that stream
  before any measurement. The small JSON fixtures are local correctness cases.
- All three ports allocate typed integer storage directly and sort it in place.
  Their JSON parsers construct a full document. Rust uses
  [serde_json 1.0.151](https://crates.io/crates/serde_json/1.0.151) with
  the default standard library features. The [archive hashes](rust-sources.sha256)
  also pin its four dependencies. No timings from upstream are imported.
