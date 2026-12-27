# Regression probes on Linux x86-64

Rows `regress/*` in hirsel-perf (`tools/perf/suites/regress.hirsel`). One receipt
covers SHA-256 throughput, Direct Exec starts and the guard and sync hooks, clock reads in
the empty and Tasks shells, nested byte limits, and channel waiters.

* `probe/` is the release probe. Its `main` entry runs in the empty shell and its
  `tasks_main` entry in the Tasks shell. `clock`, `limit` and `waiters` write
  `begin NAME` and `end NAME` to stderr around the measured window.
* `rust/sha256.rs` is the rustc twin. It has a SHA-NI compressor and a scalar
  compressor on the same input, byte i = (131 i + 7) mod 256.
* `spawn/` times sequential Exec starts, each from spawn to reaped exit. Each
  start re-verifies the helper and the image pins, so the samples include
  `hirsel-exec-helper` and image hashing. `cold` starts a second driver that
  makes one static start. Each sample is a whole short-lived CLI.

* `spawn sync-main` sends a prompt event from a clean, current checkout whose last
  refresh is recent, so it times the path most prompts take and never fetches.

Run from this directory with a fresh `target`. Set `H` to the native compiler,
`GUARD` to a built `hirsel-guard-hook`, `SYNC` to a built `hirsel-sync-main-hook` with
its `sync-main.policy` alongside, and `WT` to a new directory path the sync hook
accepts. Use an idle machine and keep the
`target` directory with the receipt.

```bash
set -eu
export HIRSEL_MAX_JOBS=2
K=$PWD/target
mkdir -p target probe/target spawn/target
G="--grant Args --grant Stdout --grant Stderr --grant Clock"
(cd probe && "$H" build . --release --entry local/regress_probe@1/main/main $G -o target/probe \
  && "$H" build . --release --entry local/regress_probe@1/main/tasks_main $G --grant Tasks -o target/probe-tasks)
cp probe/target/probe probe/target/probe-tasks target/
rustc --edition 2021 -C opt-level=3 rust/sha256.rs -o target/sha256-rust
cp "$GUARD" target/guard
cp "$SYNC" target/sync-main
cp "$(dirname "$SYNC")/sync-main.policy" target/
chmod 555 target/probe target/probe-tasks target/guard target/sync-main
cat >spawn/exec.policy <<EOF
exec_v1.Policy(profiles: [
 ("static", Profile(image: "/usr/bin/busybox", argv0: "true", args: [[]], env: [], dirs: [("kit", "$K")])),
 ("probe", Profile(image: "$K/probe", argv0: "probe", args: [[Lit("noop")]], env: [], dirs: [("kit", "$K")])),
 ("git", Profile(image: "/usr/bin/git", argv0: "git", args: [[Lit("--version")]], env: [], dirs: [("kit", "$K")])),
 ("guard", Profile(image: "$K/guard", argv0: "guard", args: [[]], env: [], dirs: [("kit", "$K")])),
 ("sync-main", Profile(image: "$K/sync-main", argv0: "sync-main", args: [[Any]], env: [("PATH", Fixed("/usr/bin:/bin"))], dirs: [("kit", "$K")]))
])
EOF
(cd spawn && "$H" build . --release --grant Args --grant Stdout --grant Clock \
  --grant 'Exec=exec.policy static,probe,git,guard,sync-main' -o target/spawn)
cp spawn/target/spawn spawn/exec.policy target/ && chmod 555 target/spawn
cat >spawn/cold.policy <<EOF
exec_v1.Policy(profiles: [
 ("cold", Profile(image: "$K/spawn", argv0: "spawn", args: [[Any, Lit("static"), Lit("1")]], env: [], dirs: [("kit", "$K")]))
])
EOF
(cd spawn && "$H" build . --release --grant Args --grant Stdout --grant Clock \
  --grant 'Exec=cold.policy cold' -o target/spawn-cold)
cp spawn/target/spawn-cold spawn/cold.policy target/
rm spawn/exec.policy spawn/cold.policy

cd target
P='--hirsel-exec=exec.policy static,probe,git,guard,sync-main'
git init -q -b main origin
git -C origin -c user.name=bench -c user.email=bench@localhost commit -q --allow-empty -m seed
git clone -q --bare origin "$WT.git"
git -C "$WT.git" fetch -q origin '+refs/heads/main:refs/remotes/origin/main'
git -C "$WT.git" worktree add -q -b t3/bench "$WT" main
date >"$WT.git/hirsel-sync-main" && touch -d '+1 hour' "$WT.git/hirsel-sync-main"
for n in 64 4096 65536 4194304; do
  for api in hash blocks; do
    ./probe sha256 $api $n $((16777216 / n)) | sed 's/^/hirsel /'
    for kind in shani scalar; do
      ./sha256-rust sha256 $kind $api $n $((16777216 / n)) | sed "s/^/$kind /"
    done
  done
done >receipt.txt
for role in static probe git guard; do ./spawn "$P" $role 10; done >>receipt.txt
./spawn "$P" sync-main 100 "$WT" >>receipt.txt
git -C "$WT.git" worktree remove --force "$WT" && rm -rf "$WT.git"
./spawn-cold '--hirsel-exec=cold.policy cold' cold 5 "$P" >>receipt.txt
./probe clock 100000 2>/dev/null >>receipt.txt
./probe-tasks clock 100000 2>/dev/null >>receipt.txt
./probe limit 100 48 2>/dev/null >>receipt.txt
for w in 1 16 256; do ./probe-tasks waiters 20 $w 2>/dev/null; done >>receipt.txt
T='trace=write,clock_gettime,mmap,munmap,mprotect'
strace -f -qq -e "$T" -o clock-empty.trace ./probe clock 10000 >/dev/null 2>&1
strace -f -qq -e "$T" -o clock-tasks.trace ./probe-tasks clock 10000 >/dev/null 2>&1
strace -f -qq -e "$T" -o limit.trace ./probe limit 100 48 >/dev/null 2>&1
```

`hirsel-perf inspect regress DIR`, with `DIR` below its data grant holding
`receipt.txt` and the three traces, checks the receipt. It requires all three
SHA arms at every size for both APIs. Every arm's hash must be the reference
digest, and the arms must agree on the raw compression state. A traced window
must open and close. The command fails with a regression when an empty or Tasks
shell clock window makes a `clock_gettime` call, or when the limit window maps,
unmaps or protects memory.

## Attribution

Profile the same release images with `hirsel prof attach PID --duration 2 --out
FILE.hprof` while a longer run of the same command is live, then `hirsel prof top
FILE.hprof`. Timed numbers come only from the unattached runs above.

## What each row measures

* `std-hash` is `std.sha256.hash`. `std-blocks` is the bare compression
  `sha256.blocks` from the IV over whole blocks. Both use the compiler's
  embedded compressor, not the runtime's `hirsel_core_sha256_blocks`. The runtime
  compressor runs on every Exec start and in TLS. The `regress/spawn/*` rows carry
  its cost end to end.
* `waiters W` parks W senders on a full one-slot channel, receives once and
  records when the first sender returns. It then cancels and joins the other
  W - 1. The wake time is first send return minus the receive start. Sweep time
  per waiter is the cancel and join time divided by the number cancelled. A
  per-waiter sweep that grows with W means the traversal holds the ring lock
  for O(W) work per cancellation.
