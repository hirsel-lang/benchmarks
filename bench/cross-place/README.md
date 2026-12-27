# Cross-Place calls

The probe runs two workloads over three carriers. The caller is a Hub
Place that holds two classes of the callee Template: `near` children share the
caller's pack host, and `apart` children run in their own process. The App also
hosts the same callee as a Place of its own, packed in the caller's tenant pool
with its own loopback listener. The probe drives the caller over ordinary Wire
through its loopback listener, which the deploy binds on a concrete port. The
caller then calls its callee:

- `tier0` opens a `places.wire` link to the `near` child (a Tier 0 carrier).
- `tier1` opens a `places.wire` link to the `apart` child (a Tier 1 carrier).
- `public` dials the hosted callee's listener with `route()`, the control.

A class child has no public route, so the control cannot be the `near` child.

Each Place keeps a Directory Store. The Place recipes use Cranelift from the
release toolchain to reduce cold assembly time before each measured window.

The compiler has a known memory regression during deployment. A standalone
`pack_host --describe` for the packed `near` callee peaked at 1,853,804 KiB
(1.77 GiB RSS). A 2 GiB limit shared with the launcher can therefore kill
Describe before sampling starts. The per-call timings begin after deployment.

- The read workload measures a warm unrecovered transaction that reads a
  u64 cell. The probe checks the returned value and the stable callee version.
- The write workload measures `steps.deliver` from its entry until
  the durable result returns. The call writes the next u64 value through a
  recovered Wire entry. The probe checks the two caller commits, the one
  callee commit and the final cell value. Trigger scheduling and settlement
  are outside the timed interval.

A call is refused as a sample when its session's carrier is not the arm's:
a link arm whose session fell to the public route, or a public arm that rode a
link. The launcher logs the carrier it mints for each link, and the receipt
records it. A `tier0` or `tier1` run fails unless the launcher minted exactly
that carrier, and a `public` run fails if it minted any.

The probe prints one line per measured call. `read` carries the callee Wire
start and end and the callee version. `write` carries the delivery start, the
Wire start and end, the delivery end, the caller version before and after, the
callee version and the value. The Wire interval includes the callee's
durability fence. The read median is the warm transport control. Subtracting it
from the write median estimates the extra durable path, including the callee's
mutation work.

## Build and run

`hirsel.hdata` lists the sources and the `store` and `runner` libraries. From
this directory:

```sh
hirsel check .
hirsel build . --release --entry local/cross_place@1/probe/main \
  --grant Args --grant 'Net=Connect 127.0.0.1/32 1024-65535' --grant Clock \
  --grant Random --grant Tasks --grant Stdout -o probe
./probe CALLER_PORT tier0 WARMUP SAMPLES CONTROL_PORT
```

The carrier is `tier0`, `tier1` or `public`. The probe needs a running
deployment of the three Places in `place.hirsel`: `caller`, `callee` and
`control`. Each deployment must use the toolchain and compiler cache that checked
the sources, because a recipe that uses core work cursors assembles only against
that cache.

The `systems/place/rpc` rows of `hirsel-perf` measure calls between Places on the current
compiler. This probe adds the split between transport and durable time, and has no
current result.

## Real-link laws

The cases are in `link_laws.hirsel`. Run one against a deployment whose holder is
the `law_callee` Place. The last three also need a holder controller on loopback
port PORT, which pauses the holder and arms the journal gate. Neither repository
has that controller:

```sh
./probe CALLER_PORT idle-floor
./probe CALLER_PORT covered-reads
./probe CALLER_PORT admission
./probe CALLER_PORT held-release PORT
./probe CALLER_PORT drain PORT
./probe CALLER_PORT mid-call-close PORT
```

The covered-reads case sends two 64-byte arguments, a 65-byte argument and
another 64-byte argument to each placement. The near reader must answer its
64-byte reads over the link, reusing its first queue and reopening a fresh one
after the 65-byte read. A covered read off that link has no carrier, because
the Front refuses a class child's birth-label path: the 65-byte read and every
apart read must fail with `ConnectDenied`. The launcher log must show exactly
two Tier 0 opens.

The law holder binds a named caller for recovery. The fence and drain cases
use Linux FUSE, `fuse-overlayfs`, `fusermount3`, and `journal_gate.c` to hold one
write to the holder's active Directory journal. The caller checks for an early
reply while that write is held. During drain, the holder must send the reply,
close the link and exit within its two-second grace period. The mid-call close
case checks the replacement link in the launcher log and reads back the cell
after settling the pending write.
