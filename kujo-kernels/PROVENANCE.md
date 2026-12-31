# Provenance

- Source repository: https://github.com/kujolang/kujo
- Pinned source revision: `2256c9425e3cb8dd4c67579c118ad78fe603944`
- Source directory: `benchmarks/grace-ichor`
- Upstream license: MIT, retained in `LICENSE.kujo`.
- The Kujo executable is not built or run by this suite. Hirsel and the
  independent Go peer are the only measured arms, with exact answer and
  work-count checks.
- The JSON fixture is regenerated from the upstream prepare shape by
  `peer.go prepare`, yielding 100,000 objects and 7,827,791 bytes. Additional
  fixtures exercise empty, nested, escaped, and trailing-input behavior during
  the focused Makefile check.
