# Compiler generations

A faster compiler executable can hide a more expensive pass, and a slower one can hide a cheaper
pass. This workload measures the two apart on one frozen corpus, the LangArena ports:

| Row | Compiler that runs | Follows |
|---|---|---|
| `cost-to-optimize` | the revision, compiled by the pinned seed | the work the revision's passes do |
| `self-application` | the revision, compiled by itself | that work and the code the passes emit |

Both compilers must turn the corpus into the same images, or no row runs. The
[`langarena`](../langarena/) workload times those programs, which is the quality of the emitted
code.

```sh
python3 generations.py prepare seed/hirsel /path/to/hirsel COMMIT
```

`prepare` stages both compilers into `bin/`. Then pack this directory with
`hirsel-perf bundle --commit COMMIT --workload "$PWD"` and compare two commits' bundles on one
machine with `--baseline`. `workload.json` pins the seed compiler's SHA-256 and the corpus commit,
so results from another seed or corpus never compare. The seed is a staged compiler directory
kept in `seed/`, outside Git. To move to a new seed, replace it and its digest in
`workload.json`, then measure the old revision again.
