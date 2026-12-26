# Llama 2 inference

This compares a pure Hirsel decoder with Andrej Karpathy's [llama2.c at 350e04f](https://github.com/karpathy/llama2.c/tree/350e04fe35433e6d2941dce5a1f53308f87058eb).
The offline build includes the original [run.c](upstream/run.c), [runq.c](upstream/runq.c)
and [MIT license](upstream/LICENSE). [peer.c](peer.c) invokes the upstream checkpoint reader,
tokenizer, forward pass and greedy sampler with the CLI disabled.

## Run

Use GNU Make, GCC, Bash, coreutils, taskset and the Hirsel kit on Linux x86-64.
The default run requires no network or downloaded weights.

```sh
hirsel test . --all --offline
make measure
make check KV_HEADS=4
```

Override `CPU=25 PAIR=25,26 ROUNDS=5 STEPS=32 PROMPT='Once upon a time'` as needed.
The generated files under `target/` use a 128-wide, two-layer transformer,
352 hidden units, four query heads, two KV heads (GQA), 128 positions and 384 tokens.
Four KV heads select MHA. The fixture uses std.rand PCG seeds (42, 17), signed
weights in [−127, 127] scaled by 2⁻¹⁰, unit RMSNorm weights and an untied classifier.
Both checkpoints represent the same weights exactly. The Q8 file uses Karpathy's
version 2 layout with 32 signed bytes per FP32 scale, distinct from GGUF.
The tokenizer has BOS, EOS, byte fallback, printable ASCII and scored BPE merges.

For the optional real-model comparison put [stories15M.bin](https://huggingface.co/karpathy/tinyllamas/resolve/main/stories15M.bin)
and [tokenizer.bin](https://github.com/karpathy/llama2.c/raw/350e04fe35433e6d2941dce5a1f53308f87058eb/tokenizer.bin)
in `target/`. The tested SHA-256 values are in [parity.txt](results/parity.txt).

```sh
make measure MODES=fp FP=target/stories15M.bin TOKENIZER=target/tokenizer.bin
```

For external version 2 weights use `MODES=q Q8=target/model.bin TOKENIZER=target/tokenizer.bin`.
Use paths under the suite directory. Reserve `target/fp.bin`, `target/q.bin` and
`target/tok.bin` for generated inputs. Both tied and untied classifiers work.
Projection widths and vocabulary must be multiples of four, head size even,
and Q8 group size a multiple of eight dividing the model and FFN widths.

## What matches

Round zero checks both widths and both modes before collecting samples. Each worker
starts with fresh KV caches. The default BPE prompt is `[1, 357, 361, 362, 366]`.
Greedy decoding uses no sampling randomness. The 32 positions include the forced
prompt prefix and continue for a fixed number of steps. Every run compares the
entire binary trace using `cmp` and checks it against round zero. The trace holds
the prompt length, prompt IDs, all next-token IDs and all raw FP32 logits in
position order, each word little-endian. The [GQA and real-model receipts](results/parity.txt)
cover 12,288 and 1,024,000 logits per stream respectively. The [miniature MHA check](results/mha.txt)
uses the same comparison. No epsilon or rounded output is used.

**The C math policy matters.** Both sides use separate FP32 multiplies and adds.
GCC builds with `-O3 -march=native -ffp-contract=off`. For the measured peer,
the adapter evaluates sin, cos, pow and exp in double and casts the result back
to float at each call, matching the widening contract of Hirsel's std.float
functions. All weights, dot products, caches, activation inputs and outputs remain
FP32 or Q8 as in the original sources.

`make stock MODES=fp` and `make stock MODES=q` select the original single-precision
libm calls and apply the same strict comparison. On the measured host both matched
the entire 152-byte ID prefix. The first different logit bytes were 6,297 (FP32,
position 4) and 29,337 (Q8, position 19). These runs failed bit parity and
contribute **no timings**. See [stock traces](results/stock.txt).

## Measurements

Medians of five interleaved Hirsel/C pairs per case on an Intel Core i9-13900,
Linux 7.0.0-22-generic, GCC 15.2.0 and Hirsel `e53f109959` release mode.
CPU 25 runs one request. CPUs 25 and 26 run two independent requests concurrently
against shared immutable weights, one thread per request on both sides.
Rates use total positions divided by the interval from first start to last finish.
Two-worker ms/token is reciprocal throughput across both requests.

| Model | Workers | Hirsel tok/s | C tok/s | Hirsel ms/token | C ms/token |
|---|---:|---:|---:|---:|---:|
| Mini FP32 | 1 | 3,689.76 | 3,849.02 | 0.2710 | 0.2598 |
| Mini FP32 | 2 | 5,766.01 | 7,525.15 | 0.1734 | 0.1329 |
| Mini Q8 | 1 | 3,566.68 | 11,033.21 | 0.2804 | 0.0906 |
| Mini Q8 | 2 | 5,855.19 | 20,933.04 | 0.1708 | 0.0478 |
| stories15M FP32 | 1 | 126.68 | 95.09 | 7.8939 | 10.5168 |
| stories15M FP32 | 2 | 245.76 | 171.85 | 4.0690 | 5.8190 |

[Mini samples](results/mini.tsv) · [Real-model samples](results/stories.tsv)

Time includes the forward pass, greedy selection and copying logits into
preallocated buffers. It excludes process startup, checkpoint loading, packing,
BPE encoding, allocation of the KV cache, output serialization and comparison.
Hirsel precomputes RoPE frequencies and packs four FP32 output rows together to
vectorize across outputs while keeping reduction order. Q8 weights are widened
to i16 on load for exact signed pair products. C reads directly from its mapped
checkpoint. These are steady-state decoder measurements.

## Performance findings

The single-worker Q8 median was 3.09 times the C duration. In the measured
Hirsel binary, disassembly at 0x1bbcce through 0x1bbd52 shows four XMM
`pmaddwd` operations per 32 weights, with individual range checks on successive
lane loads. At 0x1bbe22 the i32 reduction goes through stack stores, four scalar
loads and three overflow branches. GCC uses YMM `vpmovsxbw` on packed signed
bytes. Hirsel stores twice as many bytes per quantized weight in memory.
A signed i8 dot product, integer horizontal sum and range-check elimination
across adjacent lane loads are concrete optimization candidates. The profile
does not assign separate costs to these effects. The std.float widening
difference above also affects interoperability with single-precision libm.
