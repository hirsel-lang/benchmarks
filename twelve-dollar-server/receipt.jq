def metric($value; $unit): {value: $value, unit: $unit};
def check($name; $value; $limit; $pass): {name: $name, value: $value, limit: $limit, pass: $pass};
def number: if type == "number" then . else null end;

$pins[0] as $p
| $k6[0].metrics as $m
| $server[0] as $s
| $m.http_req_duration as $d
| $m.http_req_failed.value as $failed
| [
    check("p95_ms"; $d["p(95)"]; 500; $d["p(95)"] < 500),
    check("p99_ms"; $d["p(99)"]; 1000; $d["p(99)"] < 1000),
    check("failed_ratio"; $failed; 0.01; $failed < 0.01),
    check("k6_exit"; $status; 0; $status == 0),
    check("ramp_up"; $ramp; "60s"; $ramp == "60s"),
    check("hold"; $hold; "5m"; $hold == "5m"),
    check("server_state"; $s.ActiveState; "active"; $s.ActiveState == "active"),
    check("harness_dirty"; $dirty; false; $dirty | not),
    check("toolchain"; $toolchain[:64]; $pinned_toolchain[:64]; $toolchain[:64] == $pinned_toolchain[:64]),
    check("host_load1_before"; $load1; 0.25; ($load1 | number) != null and $load1 >= 0 and $load1 < 0.25)
  ] as $checks
| {
    cpu_model: $cpu,
    cpus: $cpus,
    memory_bytes: $memory,
    kernel: $kernel,
    storage: $storage
  } as $machine
| {
    schema: "hirsel-benchmarks/receipt/1",
    suite: "twelve-dollar-server",
    case: "local/users=\($users)/hold=\($hold)",
    subject: {
      name: "hirsel",
      version: $p.hirsel.release,
      release: {tag: $p.hirsel.release, source_commit: $p.hirsel.commit, prerelease: true},
      artifacts: [{url: $p.hirsel.url, sha256: $p.hirsel.sha256}],
      compiler_sha256: $toolchain[:64],
      server_sha256: $server_sha256
    },
    peers: [
      {name: "twelve-dollar-server-challenge", version: $p.challenge.commit},
      {name: "hirsel.ai/sqlite", version: $sqlite_commit},
      {name: "k6", version: $p.k6.version, artifacts: [{url: $p.k6.url, sha256: $p.k6.sha256}]}
    ],
    protocol: "HTTP/1.1 over loopback",
    durability: {
      arm: "none",
      ack_contract: "A write commits to the WAL before its reply. With synchronous=NORMAL a power loss can lose recent commits.",
      kill_drill: null
    },
    host: {
      topology: "single-host",
      nodes: [
        ($machine + {role: "subject", cpuset: $server_cpu, memory_limit_bytes: 2147483648}),
        ($machine + {role: "loadgen", cpuset: $load_cpus})
      ]
    },
    gate: {checks: $checks},
    qualified: ($checks | all(.pass)),
    refusals: [$checks[] | select(.pass | not) | "\(.name) is \(.value), limit \(.limit)"],
    metrics: {
      users: metric($users; "users"),
      requests: metric($m.http_reqs.count; "requests"),
      request_rate: metric($m.http_reqs.rate; "requests/s"),
      latency_p95: metric($d["p(95)"]; "ms"),
      latency_p99: metric($d["p(99)"]; "ms"),
      latency_max: metric($d.max; "ms"),
      failed_ratio: metric($failed; "ratio"),
      server_cpu_per_request: metric(($s.CPUUsageNSec | number) as $n | if $n then $n / 1000 / $m.http_reqs.count else null end; "us"),
      server_memory_peak: metric($s.MemoryPeak | number; "bytes"),
      server_user_per_request: metric($s.user_usec / $m.http_reqs.count; "us"),
      server_system_per_request: metric($s.system_usec / $m.http_reqs.count; "us"),
      connections_peak: metric($s.connections_peak; "connections"),
      host_load1_before: metric($load1; "tasks")
    },
    routes: ([$m | to_entries[] | select(.key | startswith("http_req_duration{name:"))
      | {(.key[23:-1]): (.value | del(.thresholds))}] | add),
    statuses: ([$m | to_entries[] | select(.key | startswith("http_reqs{status:"))
      | {(.key[17:-1]): .value.count}] | add),
    reproduce: {
      command: "make -C twelve-dollar-server bench USERS=\($users) RAMP_UP=\($ramp) HOLD=\($hold) SERVER_CPU=\($server_cpu) LOAD_CPUS=\($load_cpus)",
      requires: ["x86-64 Linux with a systemd user session"]
    },
    raw: $raw,
    harness: {repo: "https://github.com/hirsel-lang/benchmarks", commit: $commit, dirty: $dirty},
    measured_at: $now
  }
