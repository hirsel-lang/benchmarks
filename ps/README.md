# Read a process snapshot

Capture a live process listing. The driver reads PID and parent PID from the two-column text or the JSON snapshot and hashes the PID 1 row. Other processes can change between invocations. This checks only the stable PID 1 relationship, and requires visibility of PID 1.

Run from this directory on x86-64 Linux. Install `ps` on `PATH`.
The [shared build](../cli/compare.mk) uses [hps](https://github.com/hirsel-lang/htools/tree/main/tools/hps)
and downloads [bpm 0.1.3](https://anoma.ly/release/bpm/cli/stable.json) with a pinned SHA-256.

```sh
make measure
make measure CPU=2 FILTER=snapshot
```

See the [case manifest](cases.json) for arguments and expected hashes and
the [suite guide](../cli-suite/) for setup, local binaries and timing rules.
