#!/usr/bin/env python3
"""Untimed local parity checks for the keynote2 native Rust SDK drivers. It reports no rates.

  keynote2_native_smoke.py hirsel <recovered|send-once> <driver build> <Place binary> <store> <out>
  keynote2_native_smoke.py spacetimedb <driver build> <stdb bin dir> <out>

Each check runs count-bounded windows of 32 clients at depth off and 40 against a local
server on a fresh store, then holds the result to an oracle that does not come from the driver:
- the acknowledged-transfer checksum (keynote2_split.ack_checksum) equals the server's balances;
- the frames on the wire are the arm's own starts: NumberedStart for the recovered FIFO,
  OnceStart for the send-once slots, and never StreamStart or LocalStart;
- a reconnect while calls are in flight leaves recovered balances exact, sends no send-once
  intent twice, and leaves every send-once balance change explained by a LocallyUnknown intent;
- a returned Error is Retained until Acknowledge (CLIENT-SPEC section 6, "Retained failures");
- the balances survive SIGKILL and a reopen of the same store;
- SpacetimeDB: the server runs the attested module (keynote2_stdb.admit_server), and every
  connection's upgrade request, seen by a relay in front of the server, asks for confirmed
  reads; an unconfirmed control run shows the check refuses one.
"""

import json
import os
from pathlib import Path
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).parent))
import keynote2_run as k2  # noqa: E402
import keynote2_stdb as stdb  # noqa: E402
from keynote2_split import ack_checksum  # noqa: E402

CLIENTS = 32


class Server:
    def __init__(self, argv, port, log, env=None):
        self.argv, self.port, self.log, self.env = argv, port, log, env
        self.proc = None

    def start(self):
        self.proc = subprocess.Popen([str(a) for a in self.argv], stdout=self.log.open("a"),
                                     stderr=subprocess.STDOUT, env=self.env)
        deadline = time.monotonic() + 120
        while True:
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=1).close()
                return
            except OSError:
                if self.proc.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError(f"server on {self.port} did not start; see {self.log}")
                time.sleep(0.2)

    def kill(self):
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGKILL)
            self.proc.wait(timeout=30)


def driver(binary, *args, timeout=240):
    done = subprocess.run([str(binary), *map(str, args)], capture_output=True, text=True, timeout=timeout)
    if done.returncode:
        raise RuntimeError(f"{binary.name} {' '.join(map(str, args))}: {done.stderr[-2000:]}")
    return done.stdout


def last_json(text, key):
    for line in reversed(text.splitlines()):
        if line.startswith("{") and key in line:
            return json.loads(line)[key]
    raise RuntimeError(f"no {key} in {text[-500:]}")


def oracle_ok(totals):
    return k2.oracle(totals)


class Checks:
    def __init__(self, out):
        self.out, self.rows = out, []

    def check(self, name, ok, detail):
        self.rows.append({"check": name, "pass": bool(ok), "detail": detail})
        print(("PASS " if ok else "FAIL ") + name + " " + json.dumps(detail)[:400], flush=True)

    def write(self):
        (self.out / "checks.json").write_text(json.dumps(self.rows, indent=1) + "\n")
        return all(r["pass"] for r in self.rows)


def window(binary, out, name, arm_args, depth, ops, extra=()):
    path = out / f"{name}.json"
    driver(binary, "run", *arm_args, "--clients", CLIENTS, "--depth", depth, "--ops", ops,
           "--oracle", "--out", path, *extra)
    return path, json.loads(path.read_text())


def hirsel(arm, build, place, store, out):
    binary = build / "target/release/keynote2-hirsel"
    checks = Checks(out)
    if store.exists():
        shutil.rmtree(store)
    store.mkdir(parents=True)
    server = Server([place, f"--hirsel-n-place={k2.N_PLACE}", "--listen", "127.0.0.1:4110"], 4110,
                    out / "place.log")
    arm_args = ["--arm", arm]
    start = "NumberedStart" if arm == "recovered" else "OnceStart"
    server.start()
    try:
        seeded = last_json(driver(binary, "seed", *arm_args), "seeded")["totals"]
        checks.check("seed oracle", oracle_ok(seeded) is None and seeded["changed"] == "0", seeded)
        probe = json.loads(driver(binary, "probe", *arm_args).strip().splitlines()[-1])
        checks.check("returned Error retained until Acknowledge", probe["pass"], probe)
        results = []
        for depth, ops in (("off", 100), ("40", 400)):
            path, row = window(binary, out, f"depth-{depth}", arm_args, depth, ops)
            results.append(path)
            wire, result = row["wire"], row["result"]
            others = {k: v for k, v in wire["starts"].items() if k != start}
            checks.check(f"depth {depth}: only {start} on the wire",
                         wire["starts"].get(start, 0) > 0 and not others, wire["starts"])
            checks.check(f"depth {depth}: no failures", result["failed"] == 0 and wire["failures_not_retained"] == 0,
                         {"failures": result["failures"], "not_retained": wire["failures_not_retained"]})
            checks.check(f"depth {depth}: queue placement", wire["queue_ready"].get("Owned", 0) > 0,
                         wire["queue_ready"])
            if arm == "send-once":
                checks.check(f"depth {depth}: each send-once intent sent once",
                             wire["starts"].get(start, 0) == wire["submitted"],
                             {"OnceStart": wire["starts"].get(start, 0), "submitted": wire["submitted"]})
        verified = last_json(driver(binary, "verify", *arm_args), "verified")["totals"]
        acks = ack_checksum(results)
        checks.check("acknowledged transfers equal the Place's balances",
                     verified["checksum"] == acks and oracle_ok(verified) is None,
                     {"place": verified["checksum"], "acks": acks})

        driver(binary, "seed", *arm_args)
        path, row = window(binary, out, "reconnect", arm_args, "40", 400, ("--reconnect-at", 200))
        wire = row["wire"]
        checks.check("reconnect: the session dialed again", wire["dials"] > CLIENTS, {"dials": wire["dials"]})
        others = {k: v for k, v in wire["starts"].items() if k != start}
        checks.check(f"reconnect: only {start} on the wire", not others, wire["starts"])
        if arm == "recovered":
            verified = last_json(driver(binary, "verify", *arm_args), "verified")["totals"]
            acks = ack_checksum([path])
            checks.check("reconnect: recovered balances exact", verified["checksum"] == acks and row["result"]["failed"] == 0,
                         {"place": verified["checksum"], "acks": acks, "failures": row["result"]["failures"]})
        else:
            checks.check("reconnect: no send-once intent sent twice", wire["starts"].get(start, 0) == wire["submitted"],
                         {"OnceStart": wire["starts"].get(start, 0), "submitted": wire["submitted"],
                          "fates": wire["fates"]})
            checks.check("reconnect: the cut found send-once intents in flight", wire["locally_unknown"],
                         {"locally_unknown": len(wire["locally_unknown"])})
            explained = unknown_explains(binary, arm_args, out, [path], wire["locally_unknown"])
            checks.check("reconnect: every unacknowledged change is a LocallyUnknown intent", explained["ok"], explained)
        before = last_json(driver(binary, "verify", *arm_args), "verified")["totals"]
        server.kill()
        server.start()
        after = last_json(driver(binary, "verify", *arm_args), "verified")["totals"]
        checks.check("SIGKILL reopen keeps the balances", before == after, {"before": before, "after": after})
    finally:
        server.kill()
    return checks.write()


class Relay:
    """A TCP relay to the server that records the WebSocket upgrade request of each connection."""

    def __init__(self, port, target):
        self.listener = socket.create_server(("127.0.0.1", port))
        self.target, self.opens, self.lock = target, [], threading.Lock()
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while True:
            try:
                client, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self.serve, args=(client,), daemon=True).start()

    def serve(self, client):
        upstream = socket.create_connection(("127.0.0.1", self.target))
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = client.recv(65536)
            if not chunk:
                break
            head += chunk
        lines = head.split(b"\r\n\r\n")[0].decode(errors="replace").split("\r\n")
        target = lines[0].split(" ")[1] if " " in lines[0] else ""
        path, _, query = target.partition("?")
        headers = {k.strip().lower(): v.strip() for k, _, v in (line.partition(":") for line in lines[1:])}
        with self.lock:
            self.opens.append({"path": path, "query": dict(q.partition("=")[::2] for q in query.split("&") if q),
                               "protocol": headers.get("sec-websocket-protocol")})
        upstream.sendall(head)
        threading.Thread(target=pump, args=(upstream, client), daemon=True).start()
        pump(client, upstream)

    def take(self):
        with self.lock:
            opens, self.opens = self.opens, []
        return [o for o in opens if o["path"].endswith(f"/{stdb.DATABASE}/subscribe")]

    def close(self):
        self.listener.close()


def pump(source, sink):
    try:
        while chunk := source.recv(262144):
            sink.sendall(chunk)
    except OSError:
        pass
    finally:
        for sock in (source, sink):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def confirmed(opens):
    return bool(opens) and all(o["query"].get("confirmed") == "true" for o in opens)


def spacetimedb(build, bindir, out):
    """The SpacetimeDB driver against the attested upstream module on a local durable server."""
    # The server and CLI size their pools by visible CPUs; eight keep them under the consumer task cap.
    os.sched_setaffinity(0, range(min(8, os.cpu_count())))
    binary = build / "target/release/keynote2-spacetimedb"
    checks = Checks(out)
    record = stdb.admit_inputs(k2.manifest_pin()["rust_module"])
    work = out / "server"
    data = work / "stdb"
    data.mkdir(parents=True)
    keys = work / "jwt-private.pem", work / "jwt-public.pem"
    subprocess.run(["openssl", "genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256",
                    "-out", keys[0]], check=True, timeout=15)
    subprocess.run(["openssl", "pkey", "-in", keys[0], "-pubout", "-out", keys[1]], check=True, timeout=15)
    env = {**os.environ, "HOME": str(work)}
    argv = [bindir / "spacetimedb-standalone", "start", "--listen-addr", "127.0.0.1:3300", "--data-dir", data,
            "--non-interactive", "--jwt-priv-key-path", keys[0], "--jwt-pub-key-path", keys[1]]
    server = Server(argv, 3300, out / "stdb.log", env)
    relay = Relay(3301, 3300)
    url = ["--url", "ws://127.0.0.1:3301"]
    alive = lambda: server.proc.poll() is None  # noqa: E731
    server.start()
    try:
        subprocess.run([bindir / "spacetimedb-cli", "publish", "--server", "http://127.0.0.1:3300",
                        "--bin-path", stdb.ARTIFACT, "-y", stdb.DATABASE], env=env, check=True,
                       stdout=(out / "publish.log").open("w"), stderr=subprocess.STDOUT, timeout=60)
        attested = stdb.admit_server(stdb.wait_facts("http://127.0.0.1:3300", alive),
                                     [str(a) for a in argv], data, record)
        checks.check("server runs the attested upstream Wasm module", True, attested)
        seeded = last_json(driver(binary, "seed", *url), "seeded")["totals"]
        checks.check("seed oracle", oracle_ok(seeded) is None and seeded["changed"] == "0", seeded)
        relay.take()
        results = []
        for depth, ops in (("off", 100), ("40", 400)):
            path, row = window(binary, out, f"depth-{depth}", url, depth, ops)
            results.append(path)
            opens = relay.take()
            result = row["result"]
            checks.check(f"depth {depth}: no failures", result["failed"] == 0, {"failures": result["failures"]})
            checks.check(f"depth {depth}: every connection asked for confirmed reads", confirmed(opens),
                         {"connections": len(opens), "protocols": sorted({o["protocol"] for o in opens}),
                          "queries": sorted({json.dumps(o["query"], sort_keys=True) for o in opens})})
        verified = last_json(driver(binary, "verify", *url), "verified")["totals"]
        acks = ack_checksum(results)
        checks.check("acknowledged transfers equal the server's balances",
                     verified["checksum"] == acks and oracle_ok(verified) is None,
                     {"server": verified["checksum"], "acks": acks})
        relay.take()
        driver(binary, "run", *url, "--confirmed", "false", "--clients", 2, "--ops", 10, "--out", out / "unconfirmed.json")
        unconfirmed = relay.take()
        checks.check("control: the confirmed-reads check refuses an unconfirmed run", unconfirmed and not confirmed(unconfirmed),
                     {"queries": sorted({json.dumps(o["query"], sort_keys=True) for o in unconfirmed})})
        before = last_json(driver(binary, "verify", *url), "verified")["totals"]
        server.kill()
        server.start()
        stdb.wait_facts("http://127.0.0.1:3300", alive)
        after = last_json(driver(binary, "verify", *url), "verified")["totals"]
        checks.check("SIGKILL reopen keeps the balances", before == after, {"before": before, "after": after})
    finally:
        relay.close()
        server.kill()
    return checks.write()


def unknown_explains(binary, arm_args, out, results, unknown):
    """Each account differs from the acknowledged transfers only by LocallyUnknown transfers
    that ran: each ran or did not, as a whole."""
    dump = out / "balances.bin"
    driver(binary, "dump", *arm_args, "--out", dump, timeout=600)
    balances = struct.unpack(f"<{k2.ACCOUNTS}Q", dump.read_bytes())
    expected = [k2.INITIAL] * k2.ACCOUNTS
    for path in results:
        for account, delta in enumerate(struct.unpack(f"<{k2.ACCOUNTS}d", path.with_suffix(".json.deltas").read_bytes())):
            expected[account] += int(delta)
    diff = {a: balances[a] - expected[a] for a in range(k2.ACCOUNTS) if balances[a] != expected[a]}
    touched = {a for pair in unknown for a in pair}
    ran = 0
    shared = len(touched) != 2 * len(unknown)
    if not shared:
        for frm, to in unknown:
            pair = (diff.pop(frm, 0), diff.pop(to, 0))
            if pair == (-1, 1):
                ran += 1
            elif pair != (0, 0):
                return {"ok": False, "transfer": [frm, to], "diff": pair}
    return {"ok": not diff and not shared, "unknown": len(unknown), "ran": ran,
            "unexplained": dict(list(diff.items())[:8]), "accounts_shared": shared}


def main():
    kind, *rest = sys.argv[1:]
    if kind == "hirsel":
        arm, build, place, store, out = rest
        out = Path(out).resolve()
        out.mkdir(parents=True)
        ok = hirsel(arm, Path(build).resolve(), Path(place).resolve(), Path(store), out)
    elif kind == "spacetimedb":
        build, bindir, out = rest
        out = Path(out).resolve()
        out.mkdir(parents=True)
        ok = spacetimedb(Path(build).resolve(), Path(bindir).resolve(), out)
    else:
        sys.exit(__doc__)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
