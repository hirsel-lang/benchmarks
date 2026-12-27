# Cross compile

Builds `hello` and the Git client for Arm64 Linux and for macOS. The toolchain in the bundle must
hold both targets' files, which a kit for one platform does not. Without them the runner reports
every row as `UNMET`.

`workload.json` is generated: build [`../compile-suite/drive`](../compile-suite/drive) and run
`./DRIVE cross > workload.json`.
