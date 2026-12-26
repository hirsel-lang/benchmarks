# How to run and read the UI suite

The suite builds the [Hirsel UI benchmark](https://github.com/hirsel-lang/ui/tree/5c5a8f32c36f0bd12c2f29c4ffc9e94ba28ed320/examples/bench) and its [Vulkan entry point](https://github.com/hirsel-lang/ui/tree/5c5a8f32c36f0bd12c2f29c4ffc9e94ba28ed320/examples/bench_gpu) directly. [pins.json](pins.json) identifies the three source trees, peer fonts and the exact peer executables used for the published run. It also records the Hirsel approval for the pinned Linux GPU archive, which links the host Vulkan loader.

## Reproduce

Use x86-64 Linux, a recent Hirsel kit, Bash, GNU Make, Git, jq, coreutils, awk and taskset. Run these commands in `ui/`. Change the affinity to CPUs available to you. Choose separate physical cores and keep the same set for both engines. Run on a quiet machine.

```sh
export CPU=2,4,6,8
make prepare
make check
make measure GPU=0 WORKLOAD=controls.mixed.one_edit
make measure-peers GPU=0
make pair
```

`prepare` fetches the exact commit into `target/ui` and builds in release mode using the upstream lock. It checks the compiler identity before and after the build. If you change a source pin, move its old checkout aside first. `make check` runs `bench check` on all CPU workloads. The driver replays each case twice and checks the picture, invariants and counts. Timed runs also check the output. `make measure` defaults to the six Rune workloads with built-in fonts, and adds the offscreen workloads when GPU support is enabled. Set `WORKLOAD=all` for every CPU workload. Standalone runs go in a new `target/out/measure.*` directory.

For peers, use Cargo with the toolchains in the external checkouts (Rune 1.99.1 and GPUI 1.100.0), or put the two recorded executables in `target/bin/`. The Makefile accepts prebuilt files only if their SHA-256 hashes match the pins. Otherwise it builds the external sources with their lockfiles. The peer builds are optional. `prepare`, `check`, `measure` and `chat` use only Hirsel. The upstream build commands run in `target/rune` and `target/gpui` respectively.

```sh
cargo build --locked --profile perf -p perf-bench
cargo bench --locked -p gpui_platform --features bench-support --bench dashboard_table --no-run
```

For GPU measurements use a Vulkan 1.3 device with a writable render node. The default checks for a writable `/dev/dri/renderD128` and a Vulkan loader. Set `GPU=0` to skip this or `GPU=1` to require it. Select a single hardware driver and use a host where it exposes **one** adapter. GPUI reports GPU timings but does not put an adapter identifier in Criterion samples. The peer description therefore uses the device name reported by Hirsel under that same driver. Do not rank runs if adapter selection is ambiguous.

```sh
export VK_DRIVER_FILES=/usr/share/vulkan/icd.d/intel_icd.json
make measure-peers GPU=1 ROUNDS=3
make pair
```

This runs both peers. To run just the dashboard use `PEERS=gpui GPU=1`. Each paired measurement uses a new directory. `make pair` reads the last completed paired run, or select its directory name with `RUN=paired.XXXXXXXX`. The driver reads and appends under `target/out/`. The Makefile recreates the imported records on each replay.

To check the published comparison without building either peer or using a GPU, run the following in a fresh checkout.

```sh
make prepare GPU=0
cp -R results/i9-13900 target/out/recorded
make pair RUN=recorded
diff -u results/i9-13900/table.md target/out/recorded/table.md
```

## What is timed

For each case, run a fresh process for each side in turn. Odd rounds start with the peer, even rounds with Hirsel. The result is the median of at least three round medians. Within a round, divide each sample by its operation count before taking the median. For even counts the driver averages the middle two. Keep the range of round medians alongside the result. Shared-host load and changing clock speeds can move timings. Avoid declaring a winner if ranges overlap or the spread is as large as the difference.

- **Rune** measures CPU work through a finished draw list. [Lists](https://github.com/anomalyco/rune/blob/1d6ebfb311180ac2d591df58555df4571419e1d6/examples/perf-bench/src/lists.rs#L275-L451) and [typing](https://github.com/anomalyco/rune/blob/1d6ebfb311180ac2d591df58555df4571419e1d6/examples/perf-bench/src/editor.rs#L78-L125) use Inter Regular and Medium at scale 2. Each Rune case in the pin file records logical width, height, warmup count and operations per sample, in that order. Resize alternates widths 960 and 1280. Each round keeps 11 samples. Typing includes two operations per sample. Rune already reports its median per operation.
- **GPUI** measures the [dashboard table](https://github.com/zed-industries/gpui/blob/2bb35aa7117c7b0ff138026fa4c451ed7e654ab6/crates/gpui_platform/benches/dashboard_table.rs#L218-L378) through Vulkan submission at 1280 × 800 logical pixels, scale 2, using IBM Plex Sans Regular and SemiBold. GPUI `refresh` maps to Hirsel `repaint` because both rebuild, lay out and paint the table. The other actions share names. Criterion warms up for 500 ms and targets two seconds of measurements. Ten sample sizes grow linearly. Criterion calibrates the first size, while Hirsel fixes it at 63, 11 or 1 steps for 30, 300 or 3,000 rows. The importer checks the growth and normalizes per operation. For the 3,000-row dashboard, Criterion warned that its ten linearly growing samples would take longer than the target. It completed those samples. The table uses samples from `base/sample.json`, independent of Criterion's regression estimate.
- **Clock limits** matter. Hirsel pauses between steps to make room for an earlier submission. GPUI's step can include GPU backpressure. Its 30-row steps take about as long as a GPU frame, so all three peer descriptions declare that difference. The driver refuses those ratios. At 300 and 3,000 rows GPUI's measured GPU time was much shorter than its step. Compare submission CPU costs only and inspect the GPU times separately. Neither clock measures presentation, and a short submission can leave a long queue of GPU work.

## Evidence

`bench import` validates Rune's revision, profile, sample and operation counts or the Criterion case path, sample shape and times. It retains each raw file's SHA-256 and median. `bench pair` checks the mapped case, revisions, host, timing boundary, renderer, fonts, inputs, repeated work, faults and distinct rounds. The suite also requires GPUI's per-round logs to show GPU samples. Only the three expected 30-row refusals are accepted. Inspect `pair.txt` for the native verdicts and `table.md` for ratios calculated from the accepted integer medians. The two toolkits have independent renderers. These checks do not establish pixel identity across implementations.

`make chat` runs the separate [chat benchmark](https://github.com/hirsel-lang/ui/tree/5c5a8f32c36f0bd12c2f29c4ffc9e94ba28ed320/examples/chat_bench) for 1, 1,000 and 10,000 turns. It writes `target/out/chat.txt` in microseconds. The default font root is `/usr/share/fonts/truetype` with Liberation Sans Regular, Bold and Italic plus Liberation Mono Regular under `liberation/`. For a different absolute font root set `CHAT_FONTS` and supply the matching read-only directory approval printed by Hirsel as `CHAT_APPROVE`. The published run used only those four files. The chat driver renders a scene in memory and checks scroll changes and sidebar clicks. Its results are separate from the GPUI dashboard.

## Published run

The [recorded run](results/i9-13900/) used UI `5c5a8f32c36f0bd12c2f29c4ffc9e94ba28ed320` and the shared Hirsel kit `c3eaffa50dc05c05bb378b48f816ccb3bc76973f`. The [compiler](results/i9-13900/compiler), [binary hashes](results/i9-13900/binaries.sha256), [font hashes](results/i9-13900/fonts.sha256) and [round order with one-minute host load](results/i9-13900/order.txt) identify this run. The two peer executables came from previous builds of the pinned sources. Every timing here was collected anew. The three release binaries were built from a Git archive of the UI commit and matched the executables from the Makefile checkout byte for byte.

The 51-case check and standalone chat used CPU 10. The paired run used CPUs 2, 4, 6 and 8. The only render node was an Intel integrated GPU using the [Intel Vulkan driver](results/i9-13900/driver). [Hirsel records](results/i9-13900/ours.jsonl) include per-sample times, work counts, GPU timestamps and waits. [Peer records](results/i9-13900/peers.jsonl) refer to [Rune JSON files](results/i9-13900/rune/) and [Criterion samples and GPU logs](results/i9-13900/gpui/). For the three withheld ratios the README gives side-by-side times using the same median calculation. For Hirsel GPU p50 we use the middle recorded timestamp duration in sorted order, averaging the two middle durations for even counts. GPUI prints its GPU p50 directly.
