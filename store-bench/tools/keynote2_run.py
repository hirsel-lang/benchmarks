"""Tier 2a: the keynote-2 reactive app backend, end-to-end durable ack (METHOD.md §16).

  run.py --suite keynote2 [--scale N] [--engines a,b] [--rounds R] [--k2-clients 32[,64]]
         [--k2-alpha 0,1.5] [--k2-inflight off,40] [--k2-rate ladder] [--k2-seconds S] [--k2-warmup S]

Every engine serves upstream's keynote-2 transfer workload (a SpacetimeDB repository template,
pinned in datasets/MANIFEST.json peers.keynote2, patched by engines/keynote2/patches) to the
same Node bench client (`src/storebench.ts`, upstream's runOne). Per (round, engine):

  1. a fresh server (and database container) in the server cpuset (--cpus, MemoryMax
     --memory-max): a systemd scope for host processes, `--cpuset-cpus/--memory` for Docker;
  2. seed 100,000 accounts at 1e9; the seed's totals, read on a fresh connection, must be exact;
  3. a durability probe: one unrecorded window (alpha 0, pipelining off) with bpftrace on the
     cgroup that writes the database, counting journal durability completions per ack (§16.4);
  4. the cells alpha x in-flight x clients in a fixed order, each one bench-client process in
     the client cpuset (--k2-client-cpus): warmup, a measured window, then the strict verify()
     oracle on a fresh connection (count, sum, min >= 0, changed > 0; FR13). A cell that fails
     the oracle is excluded from aggregates and the suite exits non-zero.

Rounds rotate the engine order (F9). --idle seconds separate engine runs. --scale > 1 is the
smoke: 15 s windows after 5 s warmup; --scale 1 is the publishable 300 s after 30 s warmup.

Writes results/linux-x86_64/keynote2/<stamp>-s<scale>/{host.json, raw.jsonl, SUMMARY.md, logs/}.
Replay receipts with the native judge as documented in METHOD.md §16.
"""

import datetime
import json
import math
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import durability
import keynote2_policy as policy_mod
import keynote2_stdb as stdb
import run as base

K2 = base.BUILD / "keynote2"
SDK = base.BUILD / "keynote2-sdk"
CLIENT = SDK / "client"  # emitted by `hirsel sdk ts` beside the bindings
PLACE = base.BUILD / "bin/hirsel-keynote2"
ROOT = base.DATA / "keynote2"
HIRSEL_STORE = ROOT / "hirsel"  # baked into the place by make keynote2
ACCOUNTS = 100_000
INITIAL = 1_000_000_000
N_PLACE = 1 << 20
ENGINES = ("hirsel", "node-pg", "bun-pg", "node-sqlite-full", "node-sqlite-default",
           "spacetimedb", "convex", "hirsel-memclient")
# The matched arm has its own freshly built Place and client in the prepared tree.
MATCHED = "hirsel-matched"
DIAGNOSTIC = {"hirsel-memclient"}
NOT_DURABLE = {"node-sqlite-default"}  # synchronous=NORMAL in WAL: not durable on power loss
NOFILE = 1048576  # the host's open-file limit, given to every server container too
IMAGES = {}  # name -> image@digest, from datasets/MANIFEST.json peers.keynote2.images
WS_AUDIT = Path(__file__).with_name("keynote2_ws_audit.mjs")
PG_SETTINGS = ["fsync=on", "synchronous_commit=on", "full_page_writes=on",
               "default_transaction_isolation=serializable", "shared_buffers=4GB",
               "max_wal_size=8GB", "max_connections=200"]
FIXED_RATES = tuple(250 << i for i in range(7))
ARRIVAL_SEED = 20261128

# Each system's durable-ack contract, verbatim from its own source or documentation at the
# pinned version (METHOD.md §16.2 gives file and line). "ack" is the transfer call's answer.
CONTRACTS = json.loads(base.MANIFEST.read_text())["peers"]["keynote2"]["contracts"]


def add_arguments(parser):
    parser.add_argument("--k2-clients", default="32", help="keynote-2 client workers (32,64)")
    parser.add_argument("--k2-alpha", default="0,1.5", help="keynote-2 Zipf exponents")
    parser.add_argument("--k2-inflight", default="off,40",
                        help="closed-loop pipelining: off, in-flight calls per worker, or empty")
    parser.add_argument("--k2-rate", choices=("ladder", *map(str, FIXED_RATES)),
                        help="add the fixed-arrival ladder or one rung (arrivals/s)")
    parser.add_argument("--k2-seconds", type=float, help="measured window (300; smoke 15)")
    parser.add_argument("--k2-warmup", type=float, help="warmup window (30; smoke 5)")
    parser.add_argument("--k2-probe", type=float, help="durability probe window (30; smoke 5)")
    parser.add_argument("--k2-probe-cells", action="store_true",
                        help="run an extra journal durability probe at each closed-loop setting")
    parser.add_argument("--k2-client-cpus", default="8-15,24-31")
    parser.add_argument("--k2-cell-timeout", type=float, default=1800)
    parser.add_argument("--k2-policy-mode", choices=policy_mod.VALID_MODES, default=None,
                        help="memory policy tier (qualification <= 2G, diagnostic <= 4G)")


# ---------------------------------------------------------------- processes and cgroups

class Proc:
    """A host process in its own transient systemd scope; the scope is its cgroup."""

    def __init__(self, name, cmd, env, cpus, memory, logs, cwd=None, *,
                 strict_limits=False, data_limit=None, policy=None, slice_name=None):
        self.name = name
        env_policy = policy_mod.active_policy_from_env(env)
        if policy is None:
            effective_policy = env_policy or policy_mod.policy_for_mode(
                policy_mod.QUALIFICATION, multi_process=True
            )
        elif env_policy is not None:
            if env_policy.mode != policy.mode:
                raise policy_mod.PolicyViolation(
                    f"{name}: policy mode mismatch ({policy.mode!r} vs parent {env_policy.mode!r})"
                )
            effective_policy = policy_mod.MemoryPolicy(
                mode=policy.mode,
                process_max_bytes=min(policy.process_max_bytes, env_policy.process_max_bytes),
                parent_max_bytes=min(policy.parent_max_bytes, env_policy.parent_max_bytes),
                swap_max_bytes=0,
                parent_slice=env_policy.parent_slice or policy.parent_slice,
                parent_cgroup=env_policy.parent_cgroup or policy.parent_cgroup,
                multi_process=policy.multi_process or env_policy.multi_process,
            )
        else:
            effective_policy = policy
        self.policy = effective_policy
        mem_bytes = effective_policy.validate_process_memory(
            memory, role=name, strict_limits=strict_limits
        )
        attached_slice = effective_policy.validate_child_slice(slice_name)

        self.scope_file = logs / f"{name}.scope.json"
        self.scope_file.unlink(missing_ok=True)
        cmd = [shutil.which(str(cmd[0])) or str(cmd[0]), *cmd[1:]]
        if strict_limits:
            dlimit = policy_mod.QUALIFICATION_PROCESS_MAX_BYTES if data_limit is None else int(data_limit)
            max_data = min(
                max(effective_policy.process_max_bytes, policy_mod.MIN_NODE_DATA_LIMIT_BYTES),
                policy_mod.QUALIFICATION_PROCESS_MAX_BYTES,
            )
            if dlimit <= 0 or dlimit > max_data:
                raise policy_mod.PolicyViolation(
                    f"{name}: RLIMIT_DATA {dlimit} B exceeds cap {max_data} B"
                )
            cmd = [shutil.which("prlimit"), f"--data={dlimit}", "--", *cmd]
            self.data_limit = dlimit
        else:
            self.data_limit = None
        unit = f"store-bench-k2-{name}-{os.getpid()}-{time.monotonic_ns()}"
        trampoline = policy_mod.build_scope_trampoline_cmd(
            cmd,
            max_memory_bytes=mem_bytes,
            max_swap_bytes=effective_policy.swap_max_bytes,
            parent_slice=attached_slice,
            parent_cgroup=effective_policy.parent_cgroup,
            parent_max_bytes=(
                effective_policy.parent_max_bytes
                if (attached_slice or effective_policy.parent_cgroup)
                else None
            ),
            scope_file=self.scope_file,
        )
        slice_args = [f"--slice={attached_slice}"] if attached_slice else []
        wrapped = [
            "systemd-run", "--user", "--scope", "--quiet", *slice_args, f"--unit={unit}",
            "-p", f"AllowedCPUs={cpus}",
            "-p", f"MemoryMax={mem_bytes}",
            "-p", f"MemorySwapMax={effective_policy.swap_max_bytes}",
            "taskset", "--cpu-list", cpus,
            *trampoline,
        ]
        (logs / f"{name}.command.txt").write_text(" ".join(map(str, cmd)) + "\n")
        self.unit = unit + ".scope"
        self.out = open(logs / f"{name}.log", "a")
        self.proc = subprocess.Popen(wrapped, stdout=self.out, stderr=subprocess.STDOUT,
                                     env=env, cwd=cwd)
        deadline = time.monotonic() + 30
        while not (self.scope_file.exists() and self.scope_file.stat().st_size):
            if self.proc.poll() is not None or time.monotonic() > deadline:
                self.out.close()
                raise RuntimeError(f"{name}: scope did not start (see {self.out.name})")
            time.sleep(0.02)
        self.cgroup = Path(json.loads(self.scope_file.read_text())["path"])
        try:
            policy_mod.verify_cgroup_policy(
                self.cgroup,
                max_memory_bytes=mem_bytes,
                max_swap_bytes=effective_policy.swap_max_bytes,
                parent_cgroup=effective_policy.parent_cgroup,
                parent_slice=attached_slice,
                parent_max_bytes=(
                    effective_policy.parent_max_bytes
                    if (attached_slice or effective_policy.parent_cgroup)
                    else None
                ),
            )
        except Exception:
            self.stop(grace=5)
            raise

    def alive(self):
        return self.proc.poll() is None

    def stop(self, grace=30):
        # systemd-run --scope execs in place: self.proc is the process we started.
        if self.proc.poll() is None:
            subprocess.run(["systemctl", "--user", "stop", "--no-block", self.unit], check=True)
            try:
                self.proc.wait(timeout=grace)
            except subprocess.TimeoutExpired:
                subprocess.run(["systemctl", "--user", "kill", "-s", "SIGKILL", self.unit], check=True)
                self.proc.wait(timeout=30)
        self.out.close()
        return self.proc.returncode


class Container:
    def __init__(self, name, run_args, image, cmd, logs, *, policy=None):
        effective_policy = policy or policy_mod.active_policy_from_env() or policy_mod.policy_for_mode(
            policy_mod.QUALIFICATION, multi_process=True
        )
        policy_mod.validate_docker_memory_args(run_args, effective_policy, role=name)
        self.policy = effective_policy
        self.name = f"store-bench-k2-{name}-{os.getpid()}"
        self.logs = logs / f"{name}.log"
        # Every server gets the host processes' open-file limit; Docker's default soft limit
        # (1024) made Convex exit on `accept` EMFILE at 1,280 connections (METHOD.md §16).
        r = base.sh(["docker", "run", "-d", "--name", self.name,
                     "--ulimit", f"nofile={NOFILE}:{NOFILE}", *run_args, image, *cmd])
        if r.returncode:
            raise RuntimeError(f"docker run {name}: {r.stderr.strip()}")
        self.id = r.stdout.strip()
        self.cgroup = Path(f"/sys/fs/cgroup/system.slice/docker-{self.id}.scope")
        self.image = image
        self.pid = base.sh(["docker", "inspect", "-f", "{{.State.Pid}}", self.name]).stdout.strip()

    def alive(self):
        # The container's init process, read once at start: `docker inspect` can stall or fail
        # under load and must not count as an exit.
        return self.pid not in ("", "0") and Path(f"/proc/{self.pid}").exists()

    def exec(self, *cmd):
        return base.sh(["docker", "exec", self.name, *cmd])

    def stop(self, grace=30):
        base.sh(["docker", "stop", "-t", str(grace), self.name])
        r = base.sh(["docker", "logs", self.name])
        self.logs.write_text(r.stdout + r.stderr)
        base.sh(["docker", "rm", "-f", self.name])


def cpu_usec(cgroup):
    for line in base.read(cgroup / "cpu.stat").splitlines():
        if line.startswith("usage_usec"):
            return int(line.split()[1])
    return 0


def mem_current(cgroup):
    try:
        return int(base.read(cgroup / "memory.current", "0"))
    except ValueError:
        return 0


def place_usage(pid):
    """Actual Place RSS and its leader thread's user + kernel CPU time."""
    status = base.read(f"/proc/{pid}/status")
    rss = next((int(line.split()[1]) * 1024 for line in status.splitlines()
                if line.startswith("VmRSS:")), 0)
    stat = base.read(f"/proc/{pid}/task/{pid}/stat").rpartition(") ")[2].split()
    ticks = int(stat[11]) + int(stat[12]) if stat else 0
    return rss, ticks


def wait_tcp(port, deadline_s=120, alive=lambda: True):
    deadline = time.monotonic() + deadline_s
    while time.monotonic() < deadline:
        if not alive():
            raise RuntimeError(f"server for port {port} exited")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError(f"port {port} did not open in {deadline_s} s")


def wait_rpc(url, deadline_s=120, alive=lambda: True):
    deadline = time.monotonic() + deadline_s
    body = json.dumps({"name": "health", "args": {}}).encode()
    while time.monotonic() < deadline:
        if not alive():
            raise RuntimeError(f"server {url} exited")
        try:
            req = urllib.request.Request(url + "/rpc", body, {"content-type": "application/json"})
            with urllib.request.urlopen(req, timeout=2) as r:
                if json.loads(r.read()).get("ok"):
                    return
        except Exception:
            pass
        time.sleep(0.3)
    raise RuntimeError(f"{url} not healthy in {deadline_s} s")


def docker_rm_tree(path):
    """Remove a directory a container wrote as root (Convex runs as root in its image)."""
    if path.exists():
        base.sh(["docker", "run", "--rm", "-v", f"{path.parent}:/p", "--entrypoint", "rm",
                 IMAGES["postgres"], "-rf", f"/p/{path.name}"])
    shutil.rmtree(path, ignore_errors=True)


# ---------------------------------------------------------------- engines

def manifest_pin():
    return json.loads(base.MANIFEST.read_text())["peers"]["keynote2"]


def sigkill(proc, binary):
    """SIGKILL the server process we started, after checking it is that binary in its scope."""
    pid = proc.proc.pid
    if Path(f"/proc/{pid}/exe").resolve(strict=True) != Path(binary).resolve(strict=True):
        raise RuntimeError(f"refusing crash read-back: PID {pid} is not {binary}")
    if str(pid) not in (proc.cgroup / "cgroup.procs").read_text().split():
        raise RuntimeError(f"refusing crash read-back: PID {pid} left its cgroup")
    proc.proc.kill()
    if proc.proc.wait(timeout=30) != -signal.SIGKILL:
        raise RuntimeError(f"{proc.name} did not exit from SIGKILL")
    proc.stop()


def node_env(extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SB_", "HIRSEL_"))}
    env.pop("VERIFY", None)
    env["NODE_OPTIONS"] = f"{env.get('NODE_OPTIONS', '')} --import={WS_AUDIT}".strip()
    env.update({"SEED_ACCOUNTS": str(ACCOUNTS), "SEED_INITIAL_BALANCE": str(INITIAL),
                "MAX_POOL": "64", "LOG_ERRORS": "0", "BENCH_PRECOMPUTED_TRANSFER_PAIRS": "1000000"})
    env.update(extra)
    return env


class Engine:
    """One engine's servers for one round. start() leaves it seeded-ready; stop() tears down."""

    def __init__(self, name, args, work, logs):
        self.name, self.args, self.work, self.logs = name, args, work, logs
        self.parts = []          # Proc / Container, the server side
        self.strict_limits = getattr(args, "strict_limits", False)
        existing_policy = getattr(args, "policy", None)
        if existing_policy is not None:
            self.policy = existing_policy
        else:
            mode = policy_mod.DIAGNOSTIC if name in DIAGNOSTIC else policy_mod.QUALIFICATION
            self.policy = policy_mod.resolve_cell_policy(
                mode=mode,
                memory_max=args.memory_max,
                strict_limits=self.strict_limits,
                multi_process=True,
            )
        self.durable = None      # the part whose cgroup writes the database
        self.client_env = {}
        self.readback = {}

    def server_cgroups(self):
        return [p.cgroup for p in self.parts]

    def alive(self):
        return all(p.alive() for p in self.parts)

    def stop(self):
        for p in reversed(self.parts):
            p.stop()

    # -- per engine
    def start(self):
        getattr(self, "start_" + self.name.split("-")[0])()

    def reopen(self):
        """SIGKILL the durable server and restart it on the same data, without seeding."""
        getattr(self, "reopen_" + self.name.split("-")[0])()

    def start_hirsel(self, reopen=False):
        if not reopen:
            if HIRSEL_STORE.exists():
                shutil.rmtree(HIRSEL_STORE)
            HIRSEL_STORE.mkdir(parents=True)
        p = Proc("place", [PLACE, f"--hirsel-n-place={N_PLACE}", "--listen", "127.0.0.1:4110"],
                 dict(os.environ), self.args.cpus, self.args.memory_max, self.logs,
                 strict_limits=self.strict_limits, policy=self.policy)
        self.parts.append(p)
        self.durable = p
        wait_tcp(4110, alive=p.alive)
        self.client_env = {"SB_CONNECTOR": "hirsel", "HIRSEL_SDK": str(SDK),
                           "HIRSEL_URL": "ws://127.0.0.1:4110/hirsel",
                           "HIRSEL_STORAGE": "matched" if self.name == MATCHED else "memory"
                           if self.name == "hirsel-memclient" else "node"}
        if self.name != MATCHED:
            state = self.work / "client-state"
            state.mkdir(exist_ok=True)
            self.client_env["HIRSEL_STATE_DIR"] = str(state)
        self.readback = {"store": str(HIRSEL_STORE), "client_storage": self.client_env["HIRSEL_STORAGE"]}

    def reopen_hirsel(self):
        place = self.durable
        sigkill(place, PLACE)
        self.parts.remove(place)
        self.start_hirsel(reopen=True)

    def pg(self):
        pg = self.work / "pg"
        (pg / "data").mkdir(parents=True)
        (pg / "sock").mkdir(parents=True)
        image = IMAGES["postgres"]
        run_args = ["--user", f"{os.getuid()}:{os.getgid()}", "-v", "/etc/passwd:/etc/passwd:ro",
                    # docker-default can deny pg_ctl's SIGINT to the entrypoint's temporary server.
                    "--security-opt", "apparmor=unconfined",
                    "-v", f"{pg / 'data'}:/var/lib/postgresql/data",
                    "-v", f"{pg / 'sock'}:/var/run/postgresql",
                    "-e", "POSTGRES_HOST_AUTH_METHOD=trust", "-e", "POSTGRES_USER=postgres",
                    "--cpuset-cpus", self.args.cpus, "--memory", self.args.memory_max.lower(),
                    "--memory-swap", self.args.memory_max.lower(),
                    "--network", "none"]
        cmd = []
        for s in PG_SETTINGS:
            cmd += ["-c", s]
        c = Container("pg", run_args, image, cmd, self.logs, policy=self.policy)
        self.parts.append(c)
        self.durable = c
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            ready = c.exec("pg_isready", "-h", "/var/run/postgresql", "-U", "postgres")
            logs = base.sh(["docker", "logs", c.name])
            if ready.returncode == 0 and "PostgreSQL init process complete" in logs.stdout + logs.stderr:
                break
            time.sleep(0.5)
        else:
            raise RuntimeError("postgres did not become ready in 180 s")
        # upstream init_pglike.ts DDL, verbatim
        r = c.exec("psql", "-h", "/var/run/postgresql", "-U", "postgres", "-v", "ON_ERROR_STOP=1",
                   "-c", "CREATE TABLE IF NOT EXISTS accounts (id INT PRIMARY KEY, "
                         "balance BIGINT NOT NULL);")
        if r.returncode:
            raise RuntimeError(f"psql: {r.stderr}")
        self.readback["pg_image"] = image
        return f"postgresql://postgres@localhost/postgres?host={pg / 'sock'}"

    def start_node(self):
        if self.name == "node-pg":
            url = self.pg()
            p = Proc("rpc", ["node", "--import", "tsx", "src/rpc-servers/postgres-rpc-server.ts"],
                     node_env({"PG_URL": url, "PG_RPC_PORT": "4101"}), self.args.cpus,
                     self.args.memory_max, self.logs, cwd=K2, policy=self.policy)
            self.parts.append(p)
            wait_rpc("http://127.0.0.1:4101", alive=p.alive)
            self.client_env = {"SB_CONNECTOR": "postgres_rpc", "PG_RPC_URL": "http://127.0.0.1:4101"}
        else:
            # node-sqlite-full: SQLITE_MODE=realistic (WAL, synchronous=FULL).
            # node-sqlite-default: SQLITE_MODE unset, upstream's default preset realistic_cached
            # (WAL, synchronous=MEMORY, not a synchronous keyword; SQLite stores it as NORMAL
            # on a fresh file it reads back as wal/1 (METHOD.md §16.3).
            db = self.work / "accounts.sqlite"
            env = {"SQLITE_FILE": str(db), "SQLITE_RPC_PORT": "4103"}
            if self.name == "node-sqlite-full":
                env["SQLITE_MODE"] = "realistic"
            p = Proc("rpc", ["node", "--import", "tsx", "src/rpc-servers/sqlite-rpc-server.ts"],
                     node_env(env),
                     self.args.cpus, self.args.memory_max, self.logs, cwd=K2, policy=self.policy)
            self.parts.append(p)
            self.durable = p
            wait_rpc("http://127.0.0.1:4103", alive=p.alive)
            self.client_env = {"SB_CONNECTOR": "sqlite_rpc", "SQLITE_RPC_URL": "http://127.0.0.1:4103"}
            self.readback["sqlite_mode_env"] = env.get("SQLITE_MODE", "unset (realistic_cached)")

    def start_bun(self):
        url = self.pg()
        p = Proc("bun", [K2 / "node_modules/.bin/bun", "bun/bun-server.ts"],
                 node_env({"BUN_PG_URL": url, "PG_URL": url, "PORT": "4000"}),
                 self.args.cpus, self.args.memory_max, self.logs, cwd=K2, policy=self.policy)
        self.parts.append(p)
        wait_rpc("http://127.0.0.1:4000", alive=p.alive)
        self.client_env = {"SB_CONNECTOR": "bun", "BUN_URL": "http://127.0.0.1:4000"}
        self.readback["bun_version"] = base.sh([K2 / "node_modules/.bin/bun", "--version"]).stdout.strip()

    def start_spacetimedb(self, reopen=False):
        image = IMAGES["spacetimedb"]
        data, home = self.work / "stdb", self.work / "stdb-home"
        if not reopen:
            self.provenance = stdb.admit_inputs(manifest_pin()["rust_module"])
            data.mkdir()
            home.mkdir()
        user = ["--user", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/home/stdb",
                "-v", f"{home}:/home/stdb"]
        argv = ["start", "--listen-addr", "127.0.0.1:3300", "--data-dir", "/stdb", "--non-interactive",
                *getattr(self.args, "stdb_flags", ())]
        stdb.refuse_memory(argv)
        c = Container("stdb-reopen" if reopen else "stdb",
                      [*user, "-v", f"{data}:/stdb", "--network", "host",
                       "--cpuset-cpus", self.args.cpus, "--memory", self.args.memory_max.lower(),
                       "--memory-swap", self.args.memory_max.lower(),
                       "--entrypoint", "spacetime"], image, argv, self.logs, policy=self.policy)
        self.parts.append(c)
        self.durable = c
        wait_tcp(3300, alive=c.alive)
        if not reopen:
            r = base.sh(["docker", "run", "--rm", *user, "-v", f"{stdb.STDB}:/module:ro",
                         "--network", "host", "--entrypoint", "spacetime", image, "publish",
                         "--server", "http://127.0.0.1:3300", "--bin-path", "/module/module.wasm",
                         "-y", stdb.DATABASE])
            (self.logs / "stdb-publish.log").write_text(r.stdout + r.stderr)
            if r.returncode:
                raise RuntimeError(f"spacetime publish: {r.stderr[-500:]}")
        args = json.loads(base.sh(["docker", "inspect", "-f", "{{json .Args}}", c.name]).stdout)
        self.attestation = stdb.admit_server(stdb.wait_facts("http://127.0.0.1:3300", c.alive),
                                             args, data, self.provenance)
        self.client_env = {"SB_CONNECTOR": "spacetimedb", "STDB_URL": "ws://127.0.0.1:3300",
                           "STDB_MODULE": stdb.DATABASE,
                           "STDB_CONFIRMED_READS": getattr(self.args, "stdb_confirmed", "1")}

    def reopen_spacetimedb(self):
        c = self.durable
        if base.sh(["docker", "kill", "-s", "KILL", c.name]).returncode:
            raise RuntimeError(f"docker kill {c.name} failed")
        c.stop(grace=1)
        self.parts.remove(c)
        self.start_spacetimedb(reopen=True)

    def start_convex(self):
        image = IMAGES["convex"]
        data = self.work / "convex"
        data.mkdir()
        secret = os.urandom(32).hex()
        env = ["-e", "APPLICATION_MAX_CONCURRENT_MUTATIONS=16",
               "-e", "APPLICATION_MAX_CONCURRENT_QUERIES=16",
               "-e", "CONVEX_CLOUD_ORIGIN=http://127.0.0.1:3210",
               "-e", "CONVEX_SITE_ORIGIN=http://127.0.0.1:3211",
               "-e", "DISABLE_BEACON=true", "-e", "INSTANCE_NAME=storebench",
               "-e", f"INSTANCE_SECRET={secret}", "-e", "DOCUMENT_RETENTION_DELAY=172800"]
        c = Container("convex", [*env, "-v", f"{data}:/convex/data", "--network", "host",
                                 "--cpuset-cpus", self.args.cpus,
                                 "--memory", self.args.memory_max.lower(),
                                 "--memory-swap", self.args.memory_max.lower()],
                      image, [], self.logs, policy=self.policy)
        self.parts.append(c)
        self.durable = c
        deadline = time.monotonic() + 120
        while True:
            try:
                with urllib.request.urlopen("http://127.0.0.1:3210/version", timeout=2):
                    break
            except Exception:
                if time.monotonic() > deadline or not c.alive():
                    raise RuntimeError("convex backend did not come up")
                time.sleep(0.5)
        key = c.exec("./generate_admin_key.sh").stdout.strip().splitlines()[-1]
        tmp = self.work / "convex-tmp"
        tmp.mkdir()
        env = dict(os.environ, CONVEX_SELF_HOSTED_URL="http://127.0.0.1:3210",
                   CONVEX_SELF_HOSTED_ADMIN_KEY=key, CONVEX_TMPDIR=str(tmp))
        r = subprocess.run(["npx", "convex", "deploy", "-y"], cwd=K2 / "convex-app", env=env,
                           capture_output=True, text=True, timeout=600)
        (self.logs / "convex-deploy.log").write_text(r.stdout + r.stderr)
        if r.returncode:
            raise RuntimeError(f"convex deploy: {(r.stdout + r.stderr)[-800:]}")
        self.client_env = {"SB_CONNECTOR": "convex", "CONVEX_URL": "http://127.0.0.1:3210"}

    def convex_readback(self):
        """journal mode from the live database file's header; synchronous is per connection."""
        db = self.work / "convex/db.sqlite3"
        r = base.sh(["docker", "run", "--rm", "-v", f"{db.parent}:/d:ro", "--entrypoint",
                     "od", IMAGES["postgres"], "-An", "-v", "-tu1", "-N20", "/d/db.sqlite3"])
        fields = r.stdout.split()
        header_error = None
        if r.returncode:
            header_error = r.stderr.strip() or f"od exited {r.returncode}"
        elif len(fields) != 20 or fields[:16] != [str(byte) for byte in b"SQLite format 3\x00"]:
            header_error = "expected the first 20 bytes of a SQLite 3 database header"
        versions = fields[18:20]
        return {"journal_header_error": header_error, "file_format_write_read": versions,
                "journal_mode_from_header": {"1 1": "rollback journal (DELETE family)",
                                             "2 2": "WAL"}.get(" ".join(versions), "unknown")}


# ---------------------------------------------------------------- client runs

def client(engine, phase, extra, out_json, args, timeout, label):
    env = node_env({**engine.client_env, **extra})
    if out_json:
        env["SB_OUT"] = str(out_json)
    proc = Proc(f"client-{label}", ["node", "--import", "tsx", "src/storebench.ts", phase], env,
                args.k2_client_cpus, args.memory_max,
                engine.logs, cwd=K2, strict_limits=engine.strict_limits, policy=engine.policy)
    cg = engine.server_cgroups()
    cpu0 = [cpu_usec(g) for g in cg]
    t0 = time.monotonic()
    peak = [mem_current(g) for g in cg]
    place_pid = engine.durable.proc.pid if engine.name == MATCHED else None
    rss_peak, leader_start = place_usage(place_pid) if place_pid else (0, 0)
    cpeak = 0
    load = base.loadavg()
    deadline = t0 + timeout
    while proc.alive():
        if time.monotonic() > deadline:
            proc.stop(grace=5)
            raise RuntimeError(f"{label}: client timed out after {timeout} s")
        if not engine.alive():
            proc.stop(grace=5)
            state = [(type(x).__name__, getattr(x, "pid", None), getattr(x, "name", None),
                      x.alive()) for x in engine.parts]
            raise RuntimeError(f"{label}: server exited during the run: {state}")
        peak = [max(a, mem_current(g)) for a, g in zip(peak, cg)]
        if place_pid:
            rss_peak = max(rss_peak, place_usage(place_pid)[0])
        cpeak = max(cpeak, mem_current(proc.cgroup))
        load = max(load, base.loadavg())
        time.sleep(0.25)
    code = proc.stop()
    wall = time.monotonic() - t0
    cpu = [(cpu_usec(g) - a) / 1e6 for g, a in zip(cg, cpu0)]
    if code:
        tail = (engine.logs / f"client-{label}.log").read_text(errors="replace")[-1500:]
        raise RuntimeError(f"{label}: client exit {code}: {tail}")
    metrics = {"wall_s": wall, "server_cpu_s": cpu, "server_mem_peak": peak,
               "client_peak": cpeak, "max_load": load}
    if place_pid:
        rss, leader_stop = place_usage(place_pid)
        metrics.update(server_rss_peak=max(rss_peak, rss),
                       server_leader_cpu_s=(leader_stop - leader_start) / os.sysconf("SC_CLK_TCK"))
    return metrics


def oracle(totals):
    """FR13: balance conservation and no negative balance, on every engine."""
    if not isinstance(totals, dict) or "count" not in totals:
        return f"no totals: {totals}"
    count, total, low, changed = (int(totals[k]) for k in ("count", "sum", "min", "changed"))
    problems = []
    if count != ACCOUNTS:
        problems.append(f"count {count} != {ACCOUNTS}")
    if total != ACCOUNTS * INITIAL:
        problems.append(f"sum {total} != {ACCOUNTS * INITIAL}")
    if low < 0:
        problems.append(f"min {low} < 0")
    return "; ".join(problems) or None


def seed(engine, args):
    t0 = time.monotonic()
    client(engine, "seed", {}, None, args, 1800, "seed")
    seeded = None
    for line in (engine.logs / "client-seed.log").read_text(errors="replace").splitlines():
        if line.startswith('{"seeded"'):
            seeded = json.loads(line)["seeded"]
    totals = (seeded or {}).get("totals")
    bad = oracle(totals) or (None if int(totals["changed"]) == 0 else "changed != 0 after seed")
    if bad:
        raise RuntimeError(f"seed check: {bad}")
    return {"seed_s": time.monotonic() - t0, "seeded": seeded}


def window_env(seconds, warmup, alpha, clients, inflight):
    env = {"SB_SECONDS": str(seconds), "WARMUP_SECONDS": str(warmup), "SB_ALPHA": str(alpha),
           "SB_CONCURRENCY": str(clients)}
    if inflight == "off":
        env["BENCH_PIPELINED"] = "0"
    else:
        env.update({"BENCH_PIPELINED": "1", "MAX_INFLIGHT_PER_WORKER": str(inflight)})
    return env


def fixed_schedule(out, rate, warmup, seconds, *, seed=ARRIVAL_SEED):
    """Write one replay shared by engines, exponents and rounds, covering both windows."""
    end = round((warmup + seconds) * 1e9)
    ops = max(1, math.ceil((warmup + seconds) * rate * 1.05))
    due = base.schedule(ops, rate, seed)
    while due[-1] < end:
        ops *= 2
        due = base.schedule(ops, rate, seed)
    path = (out / f"rate-{rate}.schedule").resolve()
    stop = int(due.searchsorted(end))
    due[:stop].tofile(path)
    return path, stop - int(due.searchsorted(round(warmup * 1e9)))


def fixed_arrival_metrics(path, offered, result):
    paths = path if isinstance(path, (list, tuple)) else [path]
    chunks = [p.read_bytes() for p in paths]
    if any(len(part) % 32 for part in chunks):
        raise ValueError("partial latency record in worker shard")
    return json.loads(base.latency("fixed", offered, result["admitted"], result["completed_total"],
                                   result["samples"], result["failed"], data=b"".join(chunks)))


def fixed_progress(metrics):
    counts = " ".join(f"{key}={metrics[key]}" for key in ("offered", "admitted", "acked", "unsent"))
    return f"{counts} p50={fixed_ms(metrics, 'p50')} ms p99={fixed_ms(metrics, 'p99')} ms" + (
        " SAT" if metrics["saturated"] else "")


def probe(engine, args, seconds, cell=(0.0, "off", 32), label="probe"):
    """Count completed journal durability operations per ack in a separate window."""
    out = engine.work / f"{label}.json"
    trace = engine.logs / f"{label}.trace"
    tracer = durability.start(str(engine.durable.cgroup), trace)
    try:
        alpha, inflight, clients = cell
        res = client(engine, "run", window_env(seconds, 0, alpha, clients, inflight), out, args,
                     args.k2_cell_timeout, label)
    finally:
        tracer.stop()
    data = json.loads(out.read_text())
    count = durability.summarize(engine.name, trace)
    acks = data["result"]["completed_total"]
    verify = data.get("verify")
    if engine.name == MATCHED:
        completions = count["journal_completions"]
        totals = verify.get("totals") if isinstance(verify, dict) else None
        problem = oracle(totals)
        if problem or not int(totals["changed"]) or not acks or not completions:
            raise RuntimeError(f"{label}: probe failed: {problem}, {acks} acks, "
                               f"{completions} journal completions")
    stats = verify.get("stats") if isinstance(verify, dict) else None
    return {"stats": stats if isinstance(stats, dict) and "retries" in stats else None,
            "window_s": seconds, "acks": acks, **count,
            "cgroup": str(engine.durable.cgroup), "server_wall_s": res["wall_s"]}


def reopen_readback(engine, args, expected, *, expect_changed=True):
    engine.reopen()
    oracle_env = {"SB_ACCOUNT_ORACLE": "1"} if "checksum" in expected else {}
    client(engine, "verify", oracle_env, None, args, args.k2_cell_timeout, "reopen")
    for line in (engine.logs / "client-reopen.log").read_text().splitlines():
        if line.startswith('{"verified"'):
            actual = json.loads(line)["verified"]["totals"]
            if oracle(actual) or (expect_changed and not int(actual["changed"])) or actual != expected:
                raise RuntimeError(f"crash reopen: expected {expected}, found {actual}")
            reopened = {"ok": True, "exit_signal": "SIGKILL", "totals": actual}
            if engine.name == "spacetimedb":
                reopened["attestation"] = engine.attestation
            return reopened
    raise RuntimeError("crash reopen: missing verification output")


def readback_problems(name, rb, client_data):
    if name.startswith("hirsel"):
        if not isinstance(rb, dict) or not rb:
            return {"readback": "missing evidence"}
        want_storage = "matched" if name == MATCHED else "memory" if name == "hirsel-memclient" else "node"
        problems = {}
        if not rb.get("store"):
            problems["store"] = rb.get("store")
        if rb.get("client_storage") != want_storage:
            problems["client_storage"] = rb.get("client_storage")
        if "ok" in rb and rb.get("ok") is False:
            problems["ok"] = False
        reopen = rb.get("round_crash_reopen")
        if isinstance(reopen, dict) and not reopen.get("ok"):
            problems["round_crash_reopen"] = reopen
        return problems
    if name in ("node-pg", "bun-pg"):
        settings = rb.get("pg_settings", {})
        want = {"fsync": "on", "synchronous_commit": "on", "full_page_writes": "on",
                "default_transaction_isolation": "serializable",
                "transaction_isolation": "serializable"}
        return {k: settings.get(k) for k, v in want.items() if settings.get(k) != v}
    if name.startswith("node-sqlite"):
        pragmas = rb.get("sqlite_pragmas", {})
        sync = str(pragmas.get("synchronous"))
        want = "2" if name == "node-sqlite-full" else "1"
        if sync != want or str(pragmas.get("journal_mode")).lower() != "wal":
            return {"sqlite_pragmas": pragmas}
    if name == "convex":
        if rb.get("journal_header_error"):
            return {"journal_header": rb["journal_header_error"]}
        versions = rb.get("file_format_write_read")
        if versions != ["1", "1"]:
            return {"file_format_write_read": versions, "expected": ["1", "1"]}
    if name == "spacetimedb":
        # Only the attested Rust Wasm module is a peer; earlier JavaScript-reducer rows fail here.
        confirmed = client_data.get("stdb_confirmed_reads")
        if confirmed is not True:
            return {"stdb_confirmed_reads": confirmed}
        return stdb.row_problems(rb, manifest_pin()["rust_module"])
    return {}


def readbacks(engine, verify, client_data, transport=None):
    rb = dict(engine.readback)
    name = engine.name
    if name in ("node-pg", "bun-pg"):
        rb["pg_settings"] = verify.get("settings", {})
    elif name.startswith("node-sqlite"):
        rb["sqlite_pragmas"] = verify.get("pragmas", {})
        sync = str(rb["sqlite_pragmas"].get("synchronous"))
        rb["synchronous_label"] = {"2": "FULL", "1": "NORMAL (upstream default)"}.get(sync, sync)
    elif name == "convex":
        rb.update(engine.convex_readback())
    elif name == "spacetimedb":
        rb["stdb_confirmed_reads"] = client_data.get("stdb_confirmed_reads")
        rb["attestation"] = engine.attestation
        rb["transport"] = transport
        rb["provenance"] = {k: engine.provenance[k] for k in ("release_commit", "artifact", "program_hash", "bindings")}
    problems = readback_problems(name, rb, client_data)
    return dict(rb, ok=not problems, problems=problems)


def run_engine(name, rnd, position, args, out, cells, schedules):
    work = ROOT / f"{name}-r{rnd}"
    if work.exists():
        docker_rm_tree(work)
    work.mkdir(parents=True)
    logs = out / "logs" / f"{name}-r{rnd}"
    logs.mkdir(parents=True, exist_ok=True)
    engine = Engine(name, args, work, logs)
    rows = []
    head = {"engine": name, "round": rnd, "position": position, "diagnostic": name in DIAGNOSTIC,
            "contract": CONTRACTS[name][0], "contract_note": CONTRACTS[name][1],
            "load_before": base.loadavg()}
    try:
        t0 = time.monotonic()
        engine.start()
        head["start_s"] = time.monotonic() - t0
        head.update(seed(engine, args))
        head["probe"] = probe(engine, args, args.k2_probe)
        # Require at least one successful journal durability operation when the
        # engine acknowledges transfers under a durable contract.
        if name not in NOT_DURABLE and not head["probe"]["journal_completions"]:
            raise RuntimeError(f"probe: {head['probe']['acks']} acks with 0 journal durability completions "
                               f"in {head['probe']['cgroup']}")
        prev_stats = head["probe"].pop("stats")
        stopped = set()
        for alpha, inflight, clients, rate in cells:
            if rate and alpha in stopped:
                continue
            mode = f"rate{rate}" if rate else inflight
            cell = f"a{alpha:g}-{mode}-c{clients}"
            out_json = work / f"{cell}.json"
            row = dict(head, cell=cell, alpha=alpha, inflight=inflight, clients=clients,
                       seconds=args.k2_seconds, warmup=args.k2_warmup)
            env = window_env(args.k2_seconds, args.k2_warmup, alpha, clients, inflight)
            if rate:
                row["rate"] = rate
                schedule, offered = schedules[rate]
                records = (work / f"{cell}.latency").resolve()
                env.update(SB_ARRIVAL_SCHEDULE=str(schedule), SB_ARRIVAL_RECORDS=str(records))
            try:
                admission_deadline = time.monotonic() + args.k2_cell_timeout
                admission_load = base.loadavg()
                while args.scale == 1 and admission_load >= base.NOISY_LOAD:
                    if time.monotonic() >= admission_deadline:
                        raise RuntimeError(f"admission: load {admission_load:.2f} stayed at or above {base.NOISY_LOAD:g}")
                    time.sleep(2)
                    admission_load = base.loadavg()
                row["admission_load"] = admission_load
                row["cell_started_unix"] = time.time()
                res = client(engine, "run", env, out_json, args, args.k2_cell_timeout, cell)
                row["cell_finished_unix"] = time.time()
                data = json.loads(out_json.read_text())
                verify = data.pop("verify")
                result = data.pop("result")
                row.update(res, client=data, result=result, verify=verify)
                if rate:
                    row["fixed_arrival"] = fixed_arrival_metrics(records, offered, result)
                    if not args.keep:
                        records.unlink()
                totals = verify.get("totals") if isinstance(verify, dict) else None
                bad = oracle(totals) if totals else f"verify error: {verify}"
                if not bad and int(totals["changed"]) == 0:
                    bad = "no account changed"
                stats = verify.get("stats") if isinstance(verify, dict) else None
                if isinstance(stats, dict) and "retries" in stats:
                    base_stats = prev_stats or {"retries": 0, "exhausted": 0}
                    row["retries"] = int(stats["retries"]) - int(base_stats["retries"])
                    row["retries_exhausted"] = int(stats["exhausted"]) - int(base_stats["exhausted"])
                    prev_stats = stats
                transport = (stdb.admit_transport(stdb.ws_audits([logs / f"client-{cell}.log"]))
                             if name == "spacetimedb" else None)
                row["readback"] = readbacks(engine, verify, data, transport)
                if not bad and not row["readback"].get("ok"):
                    bad = f"durability read-back: {row['readback'].get('problems', row['readback'])}"
                row["verify_ok"] = bad is None
                row["verify_problem"] = bad
            except Exception as e:  # a failed cell is reported, never silently dropped
                row.update(verify_ok=False, verify_problem=f"error: {e}")
            row["load_after"] = base.loadavg()
            row["noisy"] = max(row.get("max_load", 0), row["load_before"], row["load_after"]) >= base.NOISY_LOAD
            rows.append(row)
            fixed = row.get("fixed_arrival")
            if rate:
                progress = fixed_progress(fixed) if fixed else "no result"
                if not row["verify_ok"] or fixed["saturated"]:
                    stopped.add(alpha)
            else:
                progress = (f"{row['result']['tps']:.0f} TPS p99 {row['result']['p99_ms']} ms"
                            if row.get("result") else "no result")
            print(f"  {name} r{rnd} {cell}: {progress}"
                  + ("" if row["verify_ok"] else f"  VERIFY FAIL {row['verify_problem']}"),
                  flush=True)
            if not engine.alive():
                break
        if name in (MATCHED, "spacetimedb") and rows and engine.alive() and all(row["verify_ok"] for row in rows):
            closed = [row for row in rows if not row.get("rate")]
            if args.k2_probe_cells and closed:
                for row in closed:
                    setting = row["alpha"], row["inflight"], row["clients"]
                    row["cell_probe"] = probe(engine, args, args.k2_probe, setting, f"probe-{row['cell']}")
                # The extra probes changed balances. Re-verify before checking the reopened image.
                client(engine, "verify", {}, None, args, args.k2_cell_timeout, "before-reopen")
                verified = next(line for line in (logs / "client-before-reopen.log").read_text().splitlines()
                                if line.startswith('{"verified"'))
                expected = json.loads(verified)["verified"]["totals"]
            else:
                expected = rows[-1]["verify"]["totals"]
            readback = reopen_readback(engine, args, expected)
            for row in rows:
                row["readback"]["round_crash_reopen"] = readback
    except Exception as e:
        rows.append(dict(head, cell="setup", verify_ok=False, verify_problem=f"error: {e}"))
        print(f"  {name} r{rnd}: SETUP FAILED {e}", flush=True)
    finally:
        engine.stop()
        if not args.keep:
            docker_rm_tree(work)
            if name.startswith("hirsel") and HIRSEL_STORE.exists():
                shutil.rmtree(HIRSEL_STORE)
    return rows


# ---------------------------------------------------------------- summary

def fmt(v, digits=0):
    return "—" if v is None else f"{v:,.{digits}f}"


def load_rows(source, stamp):
    judge = base.SUITE.parent / "target/judge"
    checked = subprocess.run([judge, "interference"], cwd=source, capture_output=True)
    if checked.returncode:
        raise ValueError(f"{source}: {checked.stderr.decode().strip()}")
    rows = json.loads(checked.stdout)
    for r in rows:
        r["session"] = r.get("sample_origin", {}).get("stamp", stamp)
        if r.get("verify_ok") and r.get("result"):
            bad = readback_problems(r["engine"], r.get("readback", {}), r.get("client", {}))
            if bad:
                r.update(verify_ok=False, verify_problem=f"durability read-back: {bad}")
    return rows


def fixed_ms(metrics, key):
    ns = metrics["latency_ns"].get(key)
    return fmt(None if ns is None or math.isinf(ns) else ns / 1e6, 3)


def summarize(out):
    judge = base.SUITE.parent / "target/judge"
    with base.MANIFEST.open("rb") as manifest:
        checked = subprocess.run([judge, "keynote2"], cwd=out, stdin=manifest, capture_output=True)
    if not checked.stdout:
        raise ValueError(f"{out}: {checked.stderr.decode().strip()}")
    (out / "SUMMARY.md").write_bytes(checked.stdout)
    return checked.returncode == 0


# ---------------------------------------------------------------- main

def main(args):
    smoke = args.scale != 1
    short = smoke and not args.k2_rate
    if args.k2_seconds is None:
        args.k2_seconds = 15 if short else 300
    if args.k2_warmup is None:
        args.k2_warmup = 5 if short else 30
    args.k2_probe = args.k2_probe or (5 if smoke else 30)
    engines = [e for e in args.engines.split(",") if e] or list(ENGINES)
    for e in engines:
        if e not in (*ENGINES, MATCHED):
            sys.exit(f"unknown keynote2 engine {e}; known: {', '.join((*ENGINES, MATCHED))}")
    if MATCHED in engines and len(engines) != 1:
        sys.exit("hirsel-matched needs its own prepared Place and SDK tree")
    requested_mode = getattr(args, "k2_policy_mode", None)
    if requested_mode == policy_mod.QUALIFICATION and any(e in DIAGNOSTIC for e in engines):
        sys.exit("policy refused: diagnostic engines cannot run under qualification policy")
    mode = requested_mode or (
        policy_mod.DIAGNOSTIC if set(engines) <= DIAGNOSTIC else policy_mod.QUALIFICATION
    )
    try:
        args.policy = policy_mod.resolve_cell_policy(
            mode=mode,
            memory_max=args.memory_max,
            strict_limits=getattr(args, "strict_limits", False),
            multi_process=True,
        )
        policy_mod.validate_current_process_policy(args.policy)
    except policy_mod.PolicyViolation as err:
        sys.exit(f"policy refused: {err}")
    alphas = [float(a) for a in args.k2_alpha.split(",")]
    inflights = [x if x == "off" else str(int(x)) for x in args.k2_inflight.split(",") if x]
    clients = [int(c) for c in args.k2_clients.split(",")]
    cells = [(a, f, c, None) for a in alphas for f in inflights for c in clients]
    rates = ()
    if args.k2_rate:
        if (args.k2_seconds != 300 or args.k2_warmup != 30 or clients != [32]
                or not set(alphas) <= {0, 1.5}):
            sys.exit("fixed arrivals require 300s measured, 30s warmup, 32 clients and alpha 0 and/or 1.5")
        rates = FIXED_RATES if args.k2_rate == "ladder" else (int(args.k2_rate),)
        cells.extend((a, "40", 32, rate) for a in alphas for rate in rates)
    if not cells:
        sys.exit("select closed-loop cells with --k2-inflight or fixed arrivals with --k2-rate")
    manifest = json.loads(base.MANIFEST.read_text())
    IMAGES.update({k: v["ref"] for k, v in manifest["peers"]["keynote2"]["images"].items()})
    needs = {"hirsel": [PLACE, SDK, CLIENT], "hirsel-memclient": [PLACE, SDK, CLIENT],
             MATCHED: [PLACE, SDK, CLIENT]}
    if "spacetimedb" in engines:
        stdb.admit_inputs(manifest["peers"]["keynote2"]["rust_module"])
    for e in engines:
        for p in [K2 / "node_modules"] + needs.get(e, []):
            if not Path(p).exists():
                sys.exit(f"{p}: missing; run make keynote2")
    load = base.loadavg()
    if not smoke and load >= base.LOAD_GATE and not args.allow_noisy:
        sys.exit(f"load average {load:.2f} >= {base.LOAD_GATE}: wait for a quiet slot")
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = Path(args.out) if args.out else (
        base.SUITE / "results/linux-x86_64/keynote2" / f"{stamp}-s{args.scale}")
    out.mkdir(parents=True, exist_ok=True)
    ROOT.mkdir(parents=True, exist_ok=True)
    schedules = {rate: fixed_schedule(out, rate, args.k2_warmup, args.k2_seconds) for rate in rates}
    toolchain = Path(os.environ.get("HIRSEL_S4", manifest["hirsel_s4"]["toolchain"]))
    host = base.host_identity(args, manifest, toolchain)
    host.update({"stamp": stamp, "suite": "keynote2", "scale": args.scale, "rounds": args.rounds,
                 "engines": engines, "cells": cells, "k2_seconds": args.k2_seconds,
                 "k2_warmup": args.k2_warmup, "k2_probe": args.k2_probe, "cpus": args.cpus,
                 "memory_max": args.memory_max, "memory_policy": args.policy.to_dict(),
                 "k2_client_cpus": args.k2_client_cpus,
                 "load_start": load, "images": dict(IMAGES),
                 "node": base.sh(["node", "--version"]).stdout.strip(),
                 "keynote2": manifest["peers"]["keynote2"]["commit"],
                 "stdb_rust_module": manifest["peers"]["keynote2"]["rust_module"]["artifact"],
                 "hirsel_s4": manifest["hirsel_s4"]["commit"],
                 "hirsel_client": manifest["hirsel_s4"]["client_commit"]})
    if rates:
        host["k2_arrival_seed"] = ARRIVAL_SEED
    if MATCHED in engines:
        host.update(hirsel_s4=os.environ["S4_HIRSEL_SHA"],
                    hirsel_client=os.environ["S4_HIRSEL_CLIENT_SHA"],
                    hirsel_client_storage=os.environ["S4_HIRSEL_STORAGE_IMPL"])
    (out / "host.json").write_text(json.dumps(host, indent=2) + "\n")
    measurement_failed = False
    with open(out / "raw.jsonl", "w") as raw:
        for rnd in range(args.rounds):
            order = engines[rnd % len(engines):] + engines[:rnd % len(engines)]
            for position, engine in enumerate(order):
                if position or rnd:
                    time.sleep(args.idle)
                print(f"[keynote2] round {rnd} {engine}", flush=True)
                for row in run_engine(engine, rnd, position, args, out, cells, schedules):
                    measurement_failed |= not row["verify_ok"]
                    raw.write(json.dumps(row) + "\n")
                    raw.flush()
    host["load_after"] = base.read("/proc/loadavg")
    (out / "host.json").write_text(json.dumps(host, indent=2) + "\n")
    summarize(out)
    print(out)
    return int(measurement_failed)
