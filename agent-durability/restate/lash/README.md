# W4 Lash branch process

Each process owns one directory-backed Store and one Lash session. Run it from
a dedicated disposable directory. Keep each branch on the same worker across
retries. The executable takes no arguments. Its only program grants are the
current directory, clock, randomness, tasks, stdin, stdout and telemetry.

The worker writes `READY` after opening the Store. Write `C <request-id> <branch-index>`
on stdin, with one space between fields and one request per line. The ID is
1–96 ASCII letters, digits, underscores or hyphens. The index is 0–7. Expect
`OK <new-step-count> <last-step-result>` on stdout, in input order.
Send `AUDIT` after draining. It scans persisted results, validates each branch
identity, checks the three payloads and terminal status, and replies
`COUNTS 0 0 <children> <steps>`. EOF stops the grants task and closes the Store.
A malformed command or a failed turn ends the process. Treat any missing or
unexpected response as a failure.

## Execution

A submission uses the entire command as the Lash client key. A scripted model
asks for one transactional Lash tool at a time. After each tool returns, the
next model round consumes its recorded result. The third tool result becomes
the final answer. The step itself does no I/O. Runner's transaction trigger
driver waits for Store durability before continuing to another trigger.

The Store writer share is 2 GiB. Opening loads checkpoint data eagerly.
The worker uses Store's default checkpoint threshold and performs one
maintenance operation with Runner's default limits when work is due after
a branch.

The pressure hook opens a new prompt frame every eight branches. Lash prunes
older inbox rows and effects on compaction. To keep all W4 results, the
adapter records the command-to-run mapping with admission and appends the
128-byte result to the branch row inside each tool transaction. It marks
that row answered with final settlement only after checking Lash's
`Finished(Answered)` and the model's answer against the third result.
The counter is the change in committed tool results during the command.
A completed duplicate reads the saved answer without starting another turn.
There is no expiry for these rows.

## Build and check

Use [the parent Makefile](../Makefile) and the [pinned build instructions](../README.md#build).
The build places `package.hdata` at `child/hirsel.hdata` next to the exact
Lash harness. The `Path` dependency is local to that temporary workspace.
`make check` sends concurrent duplicates, reopens the Stores and repeats
the requests. It checks all eight returned values and the stored row counts.

To check a single worker directly on Linux, run these commands from
`restate/target` after building.

```bash
set -euo pipefail
worker=$PWD/lash-child
scratch=$(mktemp -d)
mkdir "$scratch/db"
cd "$scratch/db"
pad=$(printf '%0121d' 0 | tr 0 x)
printf 'C first 4\nC first 4\nC first 7\nAUDIT\n' | "$worker" > ../initial.out
printf 'READY\nOK 3 step-4:%s\nOK 0 step-4:%s\nOK 3 step-7:%s\nCOUNTS 0 0 2 6\n' \
  "$pad" "$pad" "$pad" | cmp - ../initial.out
printf 'AUDIT\nC first 4\nAUDIT\n' | "$worker" > ../replay.out
printf 'READY\nCOUNTS 0 0 2 6\nOK 0 step-4:%s\nCOUNTS 0 0 2 6\n' \
  "$pad" | cmp - ../replay.out
cd ../..
rm -r -- "${scratch:?}"
```
