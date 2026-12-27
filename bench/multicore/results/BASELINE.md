# 212 cells, 636 paired observations on dedicated benchmark host

21 December 2026. 13th Gen Intel(R) Core(TM) i9-13900, Linux x86-64, CPU 16 through 15 + width, one thread per efficiency core. The 4-core L2 boundaries are 4, 8, 12 and 16. The allowed set exposed only four performance cores, which were excluded. Both executor services remained active. The box lock, idle cgroups and load below 1 were checked before timed groups. These are directional samples without exclusive reservation or three-window noise qualification.

[Raw pairs](i9-13900-e.csv) use three repetitions in Direct/Go, Go/Direct, Direct/Go order. Wall, CPU, RSS, faults, context switches, migrations and user instructions/cycles include launch, time/setpriv wrappers and validation. Divide totals by completions for per-item costs. Work time excludes final scalar validation. Direct release compiler eddf08b5eebb7213a6d864e0d312d5c9b43941586e5f3a645b3fbc0b99d245b2, automatic pool, Go 1.27.4 with GOMAXPROCS set to width. The coarse, idle/busy and 10,000-timer groups explicitly set the 1 GiB root. Earlier groups used the compiler default with the same manifest. A burst admission fix reduced reservations on empty sources during collection. Treat groups as separate diagnostics.

| 256 independent seeds, median work ms, Direct / Go | Serial | Pool 1 | Pool 2 | Pool 4 | Pool 8 | Pool 12 | Pool 16 |
|---|---|---|---|---|---|---|---|
| 0 | 0.019 / 0.004 | 6.839 / 0.358 | 6.955 / 0.204 | 8.292 / 0.290 | 9.286 / 0.372 | 8.239 / 0.362 | 9.431 / 0.350 |
| 64 | 0.063 / 0.037 | 6.932 / 0.380 | 6.807 / 0.236 | 8.070 / 0.291 | 10.034 / 0.279 | 12.322 / 0.302 | 9.697 / 0.345 |
| 640 | 0.453 / 0.289 | 7.169 / 0.629 | 6.583 / 0.321 | 7.505 / 0.330 | 9.944 / 0.360 | 10.925 / 0.501 | 9.692 / 0.403 |
| 6400 | 4.303 / 2.798 | 11.382 / 3.073 | 7.652 / 1.590 | 7.784 / 1.096 | 7.596 / 0.716 | 13.500 / 0.598 | 10.518 / 0.825 |
| 64000 | 41.097 / 25.738 | 47.635 / 26.340 | 26.867 / 13.558 | 14.480 / 8.241 | 9.515 / 4.673 | 8.115 / 4.990 | 9.472 / 3.636 |

At 64,000 rounds, pool 8 took 9.293–10.241 ms Direct and 3.521–6.503 ms Go. Median pool speedups were 5.01× / 5.64×, efficiency 63% / 70%, and serial speedups 4.32× / 5.51×. The first sampled round count where all three pool-8 times beat every serial observation was 64,000 / 6,400. With sixteen coarse partitions it was 6,400 / 640. Subtracting zero-round 4,000-seed calibration gives 176 / 103 ns, 1,682 / 1,059 ns, 16,032 / 9,932 ns and 164,271 / 94,358 ns per seed for the four nonzero grains.

[Participation](participation.csv) used 512 waves of 16 at 64,000 rounds. Lower bounds from user ticks per elapsed interval were 1.60, 2.85, 4.24, 4.22 and 5.14 CPU equivalents at widths 2, 4, 8, 12 and 16. Every local control stayed below 1. The 16-worker capture initially crossed DRAIN and was discarded. Widths 12 and 16 use a shorter 120 ms interval. All quiet windows had zero observed user ticks at 100 Hz, which cannot establish idle power.

| Other median work ms at 640 rounds | Direct 1 → 8 | Go 1 → 8 |
|---|---|---|
| Single pair | 1.492 → 0.993 | 0.395 → 0.479 |
| Fan-in | 1.309 → 0.902 | 0.329 → 0.185 |
| Pipeline | 4.547 → 1.533 | 2.364 → 0.903 |
| Spawn chains | 7.082 → 12.796 | 0.480 → 0.296 |
| Depth-six trees | 14.547 → 19.134 | 0.640 → 0.555 |
| One producer | 8.122 → 11.709 | 0.722 → 0.505 |
| Four producers | 8.214 → 10.644 | 0.721 → 0.412 |
| Sixteen producers | 8.271 → 13.384 | 0.718 → 0.376 |

[Socket observations](services.csv) used CPU 16–23 for each server and 24–31 for the generator, a 20 ms deadline and zero allowed misses or errors. At 10,000 requests/s both arms delivered all 1,024 on time with 64 and 1,024 connections. A 40 ms slow reader made four late on each arm. At 400,000/s with 64,000-round mixed work, 6,778 / 6,920 of 8,192 completed on time, p99 was 42.32 / 28.94 ms, and full drain took 43.18 / 23.44 ms after the final intended arrival. Single bursts cannot establish sustainable rates.

## Runtime follow-up

1. Profile admission and wake cost on fine independent units first. At zero grain, Direct 1 → 8 showed 5 → 520 context switches, 0 → 37 migrations and 6.84 → 14.48 ms system CPU, with 1,408 → 1,407 minor faults. A separate 128-wave width-8 cycle sample saw lock 5.10%, spawn 4.88%, discard 3.07% and slab_block 3.06%, with no reported sample loss and unresolved samples. Measure lock hold time, useful and empty steals, signals per ready unit and wake-to-work before changing policy.
2. Compare the same 256 seeds in 16 coarse jobs. At 6,400 rounds Direct width 8 fell from 7.60 to 1.45 ms. Measure unit setup and reclamation before attributing the gap to donor selection. [Single and multiple producers](sources.csv) both slowed down. The measurements do not identify a winning steal policy.
3. Preserve timer and messaging progress. At 1,000 timers under compute, median maximum Direct wake lateness fell from 46.54 to 0.43 ms at width 8. Reject batching that reverses this, strands a waiter, changes turn boundaries or increases idle CPU.

Native checks covered all five application outputs on small fixtures, per-ID evidence, equal-sum substitutions, a non-center matrix mutation, FIFO, cancellation and core reuse. The CLI refused simulation and reports replay unavailable. This dataset excludes Store/Runner durability, board qualification, per-worker steal attribution and any scheduler change.
