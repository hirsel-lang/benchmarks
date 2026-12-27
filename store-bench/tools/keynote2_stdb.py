"""The keynote2 SpacetimeDB peer: upstream's Rust module as Wasm on 2.16.3 (METHOD.md §16.11).

The stage-full target builds this peer. It compiles the module from the full release
tree, optimizes it the way `spacetime build` does for a release build, and generates both
clients' bindings from the optimized bytes. The admit_* checks run in both launchers
(keynote2_run.py over the image and keynote2_split.py over the native binaries). Each check
refuses a peer row it cannot attest.
"""

import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import time
import urllib.parse
import urllib.request

import run as base

STDB = base.BUILD / "keynote2-stdb"
ARTIFACT = STDB / "module.wasm"
PROVENANCE = STDB / "module.json"
BINDINGS = base.BUILD / "keynote2" / "module_bindings"
# Compiled paths end up in panic locations, so the source tree always sits at one path.
SOURCE = Path("/tmp/store-bench-keynote2-rust")
DATABASE = "test-1"
WS_PROTOCOL = "v3.bsatn.spacetimedb"
NATIVE_WS_PROTOCOL = "v2.bsatn.spacetimedb"
SCHEMA = {
    "columns": [["id", "U32"], ["balance", "I64"]],
    "primary_key": [0],
    "reducers": {"seed": [["n", "U32"], ["initial_balance", "I64"]],
                 "transfer": [["from", "U32"], ["to", "U32"], ["amount", "I64"]]},
}

_RC = [0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000,
       0x000000000000808B, 0x0000000080000001, 0x8000000080008081, 0x8000000000008009,
       0x000000000000008A, 0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
       0x000000008000808B, 0x800000000000008B, 0x8000000000008089, 0x8000000000008003,
       0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
       0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008]
_ROT = [[0, 36, 3, 41, 18], [1, 44, 10, 45, 2], [62, 6, 43, 15, 61], [28, 55, 25, 21, 56],
        [27, 20, 39, 8, 14]]
_M = (1 << 64) - 1


class Refused(RuntimeError):
    """The peer row cannot be admitted."""


def _rol(x, n):
    return ((x << n) | (x >> (64 - n))) & _M if n else x


def keccak256(data):
    """Keccak-256 with the original 0x01 padding, the server's program hash (sats/src/hash.rs)."""
    rate = 136
    data = bytearray(data) + b"\x01" + bytes((-len(data) - 1) % rate)
    data[-1] |= 0x80
    a = [[0] * 5 for _ in range(5)]
    for off in range(0, len(data), rate):
        for i in range(rate // 8):
            a[i % 5][i // 5] ^= int.from_bytes(data[off + 8 * i:off + 8 * i + 8], "little")
        for rc in _RC:
            c = [a[x][0] ^ a[x][1] ^ a[x][2] ^ a[x][3] ^ a[x][4] for x in range(5)]
            d = [c[(x - 1) % 5] ^ _rol(c[(x + 1) % 5], 1) for x in range(5)]
            b = [[0] * 5 for _ in range(5)]
            for x in range(5):
                for y in range(5):
                    b[y][(2 * x + 3 * y) % 5] = _rol(a[x][y] ^ d[x], _ROT[x][y])
            a = [[b[x][y] ^ (~b[(x + 1) % 5][y] & b[(x + 2) % 5][y]) for y in range(5)] for x in range(5)]
            a[0][0] ^= rc
    return b"".join(a[i % 5][i // 5].to_bytes(8, "little") for i in range(4))


def program_hash(data):
    """The hash as the server prints it: the digest read as a little-endian u256."""
    return "0x" + keccak256(data)[::-1].hex()


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def tree_digest(root):
    root = Path(root)
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        digest.update(f"{path.relative_to(root)}\0{sha256(path)}\n".encode())
    return digest.hexdigest()


def _run(cmd, **kw):
    print("+", " ".join(map(str, cmd)), flush=True)
    return subprocess.run([str(c) for c in cmd], check=True, **kw)


def build(pin, image, suite):
    """Build, optimize and generate bindings. Refuses any input or output off its pin."""
    clone = Path(pin["path"])
    head = _run(["git", "-C", clone, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    if head != pin["commit"]:
        raise Refused(f"{clone} is at {head}, MANIFEST pins {pin['commit']}")
    if _run(["git", "-C", clone, "status", "--porcelain"], capture_output=True, text=True).stdout.strip():
        raise Refused(f"{clone} has local changes")
    for rel, want in pin["files"].items():
        if sha256(clone / rel) != want:
            raise Refused(f"{rel}: sha256 {sha256(clone / rel)}, MANIFEST pins {want}")
    lock = suite / pin["lock"]["path"]
    if sha256(lock) != pin["lock"]["sha256"]:
        raise Refused(f"{lock}: sha256 does not match MANIFEST")
    shutil.rmtree(STDB, ignore_errors=True)
    STDB.mkdir(parents=True)
    src = SOURCE
    shutil.rmtree(src, ignore_errors=True)
    src.mkdir()
    archive = subprocess.Popen(["git", "-C", str(clone), "archive", pin["commit"]], stdout=subprocess.PIPE)
    _run(["tar", "-x", "-C", src], stdin=archive.stdout)
    if archive.wait():
        raise Refused("git archive failed")
    module = src / pin["subdir"]
    shutil.copyfile(lock, module / "Cargo.lock")
    toolchain = pin["toolchain"]
    cargo = Path(_run(["rustup", "which", "--toolchain", toolchain["channel"], "cargo"],
                      capture_output=True, text=True).stdout.strip())
    env = {"PATH": f"{cargo.parent}:/usr/bin:/bin", "HOME": os.environ["HOME"]}
    rustc = _run([cargo.parent / "rustc", "-vV"], env=env, capture_output=True, text=True).stdout
    if f"commit-hash: {toolchain['commit']}" not in rustc:
        raise Refused(f"rustc is not {toolchain}:\n{rustc}")
    # cwd is the module so its .cargo/config.toml (panic=abort, debuginfo=0) applies.
    _run([cargo, *pin["cargo_args"]], cwd=module, env=env)
    raw = module / "target/wasm32-unknown-unknown/release/spacetime_module.wasm"
    shutil.copyfile(raw, STDB / "module.raw.wasm")
    opt = pin["wasm_opt"]
    user = ["--user", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/tmp", "-v", f"{STDB}:/w"]
    version = _run(["docker", "run", "--rm", *user, "--entrypoint", "wasm-opt", image, "--version"],
                   capture_output=True, text=True).stdout.strip()
    if version != opt["version"]:
        raise Refused(f"wasm-opt is {version!r}, MANIFEST pins {opt['version']!r}")
    _run(["docker", "run", "--rm", *user, "--entrypoint", "wasm-opt", image, *opt["args"],
          "/w/module.raw.wasm", "-o", "/w/module.wasm"])
    want = pin["artifact"]
    got = {"raw_sha256": sha256(STDB / "module.raw.wasm"), "sha256": sha256(ARTIFACT),
           "keccak256": keccak256(ARTIFACT.read_bytes()).hex()}
    if got != want:
        raise Refused(f"artifact {got} differs from MANIFEST {want}")
    bindings = {}
    for lang, out in (("typescript", "bindings-ts"), ("rust", "bindings-rust")):
        (STDB / out).mkdir()
        _run(["docker", "run", "--rm", *user, "--entrypoint", "spacetime", image, "generate",
              "--lang", lang, "--bin-path", "/w/module.wasm", "--out-dir", f"/w/{out}", "-y"])
        bindings[lang] = tree_digest(STDB / out)
    shutil.rmtree(BINDINGS, ignore_errors=True)
    shutil.copytree(STDB / "bindings-ts", BINDINGS)
    shutil.rmtree(src)
    record = {"release_commit": pin["commit"], "subdir": pin["subdir"], "files": pin["files"],
              "lock_sha256": pin["lock"]["sha256"], "rustc": rustc, "cargo_args": pin["cargo_args"],
              "wasm_opt": {"image": image, "version": version, "args": opt["args"]},
              "artifact": got, "program_hash": program_hash(ARTIFACT.read_bytes()),
              "host_type": "Wasm", "bindings": bindings}
    PROVENANCE.write_text(json.dumps(record, indent=2) + "\n")
    return record


def admit_inputs(pin, bindings=BINDINGS, provenance=PROVENANCE, lang="typescript"):
    """Launch-time check of the staged artifact and bindings against the MANIFEST."""
    if not Path(provenance).exists() or not ARTIFACT.exists():
        raise Refused(f"missing {provenance} or {ARTIFACT}; run make keynote2")
    record = json.loads(Path(provenance).read_text())
    data = ARTIFACT.read_bytes()
    if data[:4] != b"\0asm":
        raise Refused(f"{ARTIFACT} is not a Wasm module")
    got = {"sha256": hashlib.sha256(data).hexdigest(), "keccak256": keccak256(data).hex()}
    for key, value in got.items():
        if value != pin["artifact"][key] or value != record["artifact"][key]:
            raise Refused(f"artifact {key} {value} is not the pinned build")
    if record["release_commit"] != pin["commit"] or record["lock_sha256"] != pin["lock"]["sha256"]:
        raise Refused("build provenance names other sources than the MANIFEST")
    if f"commit-hash: {pin['toolchain']['commit']}" not in record["rustc"]:
        raise Refused("build provenance names another toolchain")
    if record["wasm_opt"]["version"] != pin["wasm_opt"]["version"] or record["wasm_opt"]["args"] != pin["wasm_opt"]["args"]:
        raise Refused("build provenance names another optimizer")
    if not Path(bindings).is_dir() or tree_digest(bindings) != record["bindings"][lang]:
        raise Refused(f"{bindings} were not generated from {ARTIFACT}")
    return dict(record, staged=got)


def _get(url, data=None):
    request = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read())


def refuse_memory(argv):
    if "--in-memory" in map(str, argv):
        raise Refused("server would run --in-memory")


def wait_facts(url, alive, timeout=120):
    """server_facts once the database answers (a reopened server replays its log first)."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            return server_facts(url)
        except (OSError, ValueError, KeyError, IndexError) as e:
            if not alive() or time.monotonic() > deadline:
                raise Refused(f"no server facts from {url}: {e}") from e
            time.sleep(0.5)


def server_facts(url):
    """What the running server says it loaded."""
    base_url = f"{url}/v1/database/{DATABASE}"
    rows = _get(f"{base_url}/sql", b"SELECT program_kind, program_hash FROM st_module")[0]["rows"]
    return {"database": _get(base_url), "st_module": rows,
            "schema": _get(f"{base_url}/schema?version=9")}


def _schema(raw):
    types = raw["typespace"]["types"]
    tables = {t["name"]: t for t in raw["tables"]}
    table = tables.get("accounts")
    if set(tables) != {"accounts"} or table["table_access"] != {"Public": []}:
        return None
    columns = [[e["name"]["some"], next(iter(e["algebraic_type"]))]
               for e in types[table["product_type_ref"]]["Product"]["elements"]]
    reducers = {r["name"]: [[e["name"]["some"], next(iter(e["algebraic_type"]))] for e in r["params"]["elements"]]
                for r in raw["reducers"]}
    return {"columns": columns, "primary_key": table["primary_key"], "reducers": reducers}


def admit_server(facts, argv, data_dir, record):
    """The loaded program, host type, schema and storage mode of the running server."""
    refuse_memory(argv)
    want = record["program_hash"]
    database = facts.get("database") or {}
    if database.get("host_type") != {"Wasm": []}:
        raise Refused(f"host type {database.get('host_type')}, need Wasm")
    if database.get("initial_program") != want:
        raise Refused(f"server loaded {database.get('initial_program')}, published {want}")
    if facts.get("st_module") != [[0, want]]:
        raise Refused(f"st_module {facts.get('st_module')}, need [[0 (Wasm), {want}]]")
    schema = _schema(facts["schema"]) if facts.get("schema") else None
    if schema != SCHEMA:
        raise Refused(f"schema {schema} is not upstream's accounts and reducers")
    clog = sorted(Path(data_dir).glob("replicas/*/clog/*.stdb.log"))
    if not clog:
        raise Refused(f"no commitlog segments under {data_dir}")
    return {"program_hash": want, "host_type": "Wasm", "schema": "accounts(id u32 pk hash, balance i64)",
            "commitlog": {str(p.relative_to(data_dir)): p.stat().st_size for p in clog}}


def commitlog_bytes(data_dir):
    return sum(p.stat().st_size for p in Path(data_dir).glob("replicas/*/clog/*.stdb.log"))


def ws_audits(logs):
    """Every `k2-ws-audit` line the transport hook printed in the given client logs."""
    audits = []
    for log in logs:
        for line in Path(log).read_text(errors="replace").splitlines():
            if line.startswith("k2-ws-audit "):
                audits.append(json.loads(line.removeprefix("k2-ws-audit ")))
    return audits


def admit_transport(audits, protocol=WS_PROTOCOL):
    """Each SpacetimeDB connection negotiated the expected protocol with confirmed reads on."""
    opens = [o for audit in audits for o in audit.get("opens", []) if o["path"].endswith(f"/{DATABASE}/subscribe")]
    if not opens:
        raise Refused("no SpacetimeDB connection was observed")
    bad = [o for o in opens if o.get("protocol") != protocol or o.get("query", {}).get("confirmed") != "true"]
    if bad:
        raise Refused(f"{sum(o.get('count', 1) for o in bad)} connections without {protocol} "
                      f"and confirmed=true: {bad[0]}")
    summary = {}
    for o in opens:
        key = json.dumps({"protocol": o.get("protocol"), "extensions": o.get("extensions", ""),
                          "query": o.get("query", {})}, sort_keys=True)
        summary[key] = summary.get(key, 0) + o.get("count", 1)
    return [dict(json.loads(k), connections=n) for k, n in summary.items()]


# The privileged half of HandshakeObserver: open one filtered loopback packet socket, hand it back.
_OPEN_CAPTURE = """
import ctypes, socket, struct, sys
port = int(sys.argv[1])
code = [
    (0x30, 0, 0, 0), (0x54, 0, 0, 0xf0), (0x15, 0, 18, 0x40),  # IPv4
    (0x30, 0, 0, 9), (0x15, 0, 16, 6),                         # TCP
    (0x28, 0, 0, 6), (0x45, 14, 0, 0x1fff),                    # first fragment
    (0xb1, 0, 0, 0),                                           # X = IP header length
    (0x48, 0, 0, 0), (0x15, 2, 0, port),                       # either end is the server port
    (0x48, 0, 0, 2), (0x15, 0, 9, port),
    (0x50, 0, 0, 12), (0x54, 0, 0, 0xf0), (0x74, 0, 0, 2),     # TCP header length
    (0x0c, 0, 0, 0), (0x07, 0, 0, 0),                          # X = payload start
    (0x40, 0, 0, 0), (0x15, 1, 0, 0x47455420), (0x15, 0, 1, 0x48545450),  # "GET " or "HTTP"
    (0x06, 0, 0, 0x40000), (0x06, 0, 0, 0),
]
raw = b"".join(struct.pack("HBBI", *c) for c in code)
buf = ctypes.create_string_buffer(raw, len(raw))
capture = socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, 0)
capture.setsockopt(socket.SOL_SOCKET, 26, struct.pack("HL", len(code), ctypes.addressof(buf)))
capture.setsockopt(socket.SOL_SOCKET, 33, 1 << 22)
capture.bind(("lo", 0x0800))
socket.send_fds(socket.socket(fileno=0), [b"k"], [capture.fileno()])
"""


def parse_handshake(packet, port):
    """The admitted facts of one upgrade request or response, never its credentials."""
    ip = (packet[0] & 15) * 4
    source, target = struct.unpack_from("!HH", packet, ip)
    payload = packet[ip + (packet[ip + 12] >> 4) * 4:struct.unpack_from("!H", packet, 2)[0]]
    head, end, _ = payload.partition(b"\r\n\r\n")
    if not end:
        raise Refused("an HTTP upgrade head spans packets")
    first, *lines = head.decode("latin-1").split("\r\n")
    headers = {}
    for line in lines:
        name, _, value = line.partition(":")
        headers.setdefault(name.strip().lower(), []).append(value.strip())
    if target == port and first.startswith("GET "):
        path, _, query = first.split(" ")[1].partition("?")
        query = urllib.parse.parse_qs(query, keep_blank_values=True)
        key = "".join(headers.get("sec-websocket-key", []))
        digest = hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
        return "request", source, {
            "path": path, "confirmed": query.get("confirmed"), "compression": query.get("compression"),
            "protocol": headers.get("sec-websocket-protocol"), "accept": base64.b64encode(digest).decode()}
    if source == port and first.startswith("HTTP/1.1 "):
        return "response", target, {
            "status": first.split(" ")[1], "protocol": headers.get("sec-websocket-protocol"),
            "accept": "".join(headers.get("sec-websocket-accept", []))}
    raise Refused("an unexpected HTTP head reached the SpacetimeDB port")


class HandshakeObserver:
    """Reads the WebSocket upgrades to `port` from loopback, off the connections' own path.

    The kernel filter keeps only packets whose payload starts an HTTP head. They wait in the
    socket until `finish`, which closes it, so nothing is captured or processed in the window.
    """

    def __init__(self, port):
        self.port = port
        ours, theirs = socket.socketpair()
        with ours, theirs:
            subprocess.run(["sudo", "-n", "python3", "-I", "-c", _OPEN_CAPTURE, str(port)],
                           stdin=theirs, check=True, timeout=15)
            _, fds, _, _ = socket.recv_fds(ours, 1, 1)
        self.capture = socket.socket(fileno=fds[0])
        self.capture.setblocking(False)

    def finish(self):
        """Every observed connection, once capture has stopped."""
        requests, responses = [], []
        with self.capture as capture:
            while True:
                try:
                    packet = capture.recv(1 << 18)
                except BlockingIOError:
                    break
                kind, client, facts = parse_handshake(packet, self.port)
                (requests if kind == "request" else responses).append((client, facts))
            _, dropped = struct.unpack("II", capture.getsockopt(263, 6, 8))
        if dropped:
            raise Refused(f"the handshake capture dropped {dropped} packets")
        return pair_handshakes(requests, responses)

    def close(self):
        self.capture.close()


def pair_handshakes(requests, responses):
    """One record per connection; its response must answer its own request's key."""
    for kind, seen in (("request", requests), ("response", responses)):
        if len({client for client, _ in seen}) != len(seen):
            raise Refused(f"a client port carried more than one upgrade {kind}")
    answers = dict(responses)
    if {client for client, _ in requests} != answers.keys():
        raise Refused(f"{len(requests)} upgrade requests but {len(responses)} matching responses")
    return [{"client_port": client, "path": asked["path"], "confirmed": asked["confirmed"],
             "compression": asked["compression"], "requested_protocol": asked["protocol"],
             "status": answers[client]["status"], "negotiated_protocol": answers[client]["protocol"],
             "accept_ok": answers[client]["accept"] == asked["accept"]}
            for client, asked in sorted(requests)]


def connected_ports(pid, port, *, server):
    """Client ports of the established connections to `port` that process `pid` holds."""
    inodes = set()
    for fd in Path(f"/proc/{pid}/fd").iterdir():
        try:
            link = os.readlink(fd)
        except FileNotFoundError:
            continue
        if link.startswith("socket:["):
            inodes.add(link[8:-1])
    ports = []
    for line in Path(f"/proc/{pid}/net/tcp").read_text().splitlines()[1:]:
        fields = line.split()
        local, remote = (int(end.rpartition(":")[2], 16) for end in fields[1:3])
        near, far = (local, remote) if server else (remote, local)
        if fields[3] == "01" and near == port and fields[9] in inodes:
            ports.append(far)
    return sorted(ports)


def admit_measured_transport(handshakes, *, clients, driver_ports, server_ports, protocol=NATIVE_WS_PROTOCOL):
    """Bind one confirmed, negotiated upgrade to each live connection the timed driver holds."""
    observed = [h["client_port"] for h in handshakes]
    if len(observed) != clients:
        raise Refused(f"observed {len(observed)} measured handshakes, need {clients}")
    if sorted(observed) != sorted(driver_ports):
        raise Refused("the observed handshakes are not the timed driver's connections")
    if sorted(observed) != sorted(server_ports):
        raise Refused("the observed handshakes are not the attested server's connections")
    want = {"path": f"/v1/database/{DATABASE}/subscribe", "confirmed": ["true"], "compression": ["None"],
            "requested_protocol": [protocol], "status": "101", "negotiated_protocol": [protocol],
            "accept_ok": True}
    for h in handshakes:
        wrong = {k: h.get(k) for k, v in want.items() if h.get(k) != v}
        if wrong:
            raise Refused(f"client port {h['client_port']} negotiated {wrong}, need "
                          f"{ {k: want[k] for k in wrong} }")
    return {"source": "loopback capture of each HTTP upgrade, closed before the window",
            "connections": clients, "confirmed_reads": True, "negotiated_protocol": protocol,
            "compression": "None", "handshakes": handshakes}


def row_problems(readback, pin, *, protocol=WS_PROTOCOL):
    """Why a recorded peer row is not an attested Rust Wasm row, or {} when it is."""
    attestation = readback.get("attestation") or {}
    want = "0x" + bytes.fromhex(pin["artifact"]["keccak256"])[::-1].hex()
    problems = {}
    if attestation.get("host_type") != "Wasm" or attestation.get("program_hash") != want:
        problems["attestation"] = {k: attestation.get(k) for k in ("host_type", "program_hash")}
    transport = readback.get("transport") or []
    if not transport or any(t.get("protocol") != protocol or t.get("query", {}).get("confirmed") != "true"
                            for t in transport):
        problems["transport"] = transport
    return problems


if __name__ == "__main__":
    peer = json.loads(base.MANIFEST.read_text())["peers"]["keynote2"]
    record = build(peer["rust_module"], peer["images"]["spacetimedb"]["ref"], base.SUITE)
    print(json.dumps(record["artifact"]))
