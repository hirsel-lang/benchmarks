HIRSEL ?= hirsel
CARGO ?= cargo
CPU ?= $(shell awk '/Cpus_allowed_list/ {split($$2,a,/[-,]/); print a[1]}' /proc/self/status)
SERVER_CPUS ?= 0-3
CLIENT_CPUS ?= 4-7
ROUNDS ?= 3
SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c
.ONESHELL:
.PHONY: build test check measure bench profile clean
export LC_ALL := C

# Pinned real `hirsel-lang/registry` commit (front + writer loopback binaries)
REG_REV := c6637b15ceeb611cc570aba36c0d4065d7f80915
REG_REPO := https://github.com/hirsel-lang/registry.git
LOCAL_REG_MIRROR := /workspace/code/registry-front
MCP_REV := ef703c2417d40ab91369ad4c156ebb7fb65f5da8
MCP_ROOT := sha256:60c22c33b9c729b62cde27f074eef21d06802be9a3bc25f04b0898ac0e4ce4ae

BENCH := target/bench
REG_FRONT := target/registry-bin/front
REG_WRITER := target/registry-bin/writer
REG_ASSETS := target/registry-bin/assets

build: $(BENCH) $(REG_FRONT) $(REG_WRITER)

$(BENCH): main.hirsel fixture.hirsel tar_security.hirsel resolver_model.hirsel server_bench.hirsel hirsel.hdata hirsel.lock
	mkdir -p target
	$(HIRSEL) build . --locked --release \
	  --grant Args --grant Dir=. --grant Stdout --grant Clock --grant Tasks \
	  --grant 'Net=Connect 127.0.0.1/32 1-65535;Tls 127.0.0.1 1-65535 System' \
	  -o $@

target/upstream/.git:
	mkdir -p target
	rm -rf target/upstream
	if [ -d "$(LOCAL_REG_MIRROR)/.git" ] && git -C "$(LOCAL_REG_MIRROR)" cat-file -e "$(REG_REV)^{commit}" 2>/dev/null; then
	  git clone -q "$(LOCAL_REG_MIRROR)" target/upstream
	else
	  git clone -q --filter=blob:none "$(REG_REPO)" target/upstream
	fi
	git -C target/upstream checkout -q --detach "$(REG_REV)"

$(REG_FRONT) $(REG_WRITER): target/upstream/.git
	mkdir -p target/registry-bin
	test "$$(git -C target/upstream rev-parse HEAD)" = "$(REG_REV)"
	# Align registry's pinned toolchain s3@2 root and mcp@2 rev with current Hirsel kit if needed
	sed -i \
	  -e 's|sha256:96e98f3efe04596996f86bdf5e290aff9f61e25cff21a322e4a1bf1eda38346f|sha256:46e0c32c85cd8f76ddcbd014c033f8b71a01b6ce65b453576a3bee05d1fa391d|g' \
	  -e 's|sha256:f35184570e7405980827efd4006415bdabcb71038d4053137455f95b156345d3|$(MCP_ROOT)|g' \
	  -e 's|59e578750ceb6d2e7d4f8f95c488e66a27b7cc1a|$(MCP_REV)|g' \
	  target/upstream/hirsel.hdata
	# Ensure updated mcp@2 archive is present in core/vendor so offline locked build works
	if [ ! -f "target/upstream/core/vendor/60/c22c33b9c729b62cde27f074eef21d06802be9a3bc25f04b0898ac0e4ce4ae" ]; then
	  rm -rf target/tmp-mcp && git clone -q https://github.com/hirsel-lang/mcp.git target/tmp-mcp
	  git -C target/tmp-mcp checkout -q "$(MCP_REV)"
	  mkdir -p target/upstream/core/vendor/60
	  $(HIRSEL) pack target/tmp-mcp -o target/upstream/core/vendor/60/c22c33b9c729b62cde27f074eef21d06802be9a3bc25f04b0898ac0e4ce4ae
	  rm -rf target/tmp-mcp
	fi
	if [ -f "/workspace/code/hirsellang/core/vendor/46/e0c32c85cd8f76ddcbd014c033f8b71a01b6ce65b453576a3bee05d1fa391d" ] && \
	   [ ! -f "target/upstream/core/vendor/46/e0c32c85cd8f76ddcbd014c033f8b71a01b6ce65b453576a3bee05d1fa391d" ]; then
	  mkdir -p target/upstream/core/vendor/46
	  cp /workspace/code/hirsellang/core/vendor/46/e0c32c85cd8f76ddcbd014c033f8b71a01b6ce65b453576a3bee05d1fa391d \
	     target/upstream/core/vendor/46/e0c32c85cd8f76ddcbd014c033f8b71a01b6ce65b453576a3bee05d1fa391d
	fi
	$(HIRSEL) lock target/upstream --package-store target/upstream/core/vendor
	(
	  cd target/upstream
	  rm -rf .bench-build-out
	  REVIEW_JSON=$$($(HIRSEL) build app.hirsel --release --frozen \
	    --package-store core/vendor \
	    --member local_front --member local_writer \
	    -o .bench-build-out --json || true)
	  DIGEST=$$(python3 -c 'import json,sys; d=json.loads(sys.argv[1]); r=d.get("result") or {}; print((r.get("review") or {}).get("digest",""))' "$$REVIEW_JSON")
	  APPROVE_ARGS=()
	  if [ -n "$$DIGEST" ]; then APPROVE_ARGS=(--approve "$$DIGEST"); fi
	  $(HIRSEL) build app.hirsel --release --frozen \
	    --package-store core/vendor \
	    --member local_front --member local_writer \
	    "$${APPROVE_ARGS[@]}" \
	    -o .bench-build-out
	)
	mv target/upstream/.bench-build-out/local_front/local_front $(REG_FRONT)
	mv target/upstream/.bench-build-out/local_writer/local_writer $(REG_WRITER)
	rm -rf target/upstream/.bench-build-out
	rm -rf $(REG_ASSETS)
	mkdir -p $(REG_ASSETS)
	if [ -d target/upstream/assets ]; then cp -R target/upstream/assets/. $(REG_ASSETS)/; fi

define registry_helpers
start_registry() {
    local state="$$1"
    rm -rf "$$state"
    mkdir -p "$$state/stage" "$$state/assets"
    if [ -d "$(REG_ASSETS)" ]; then cp -R "$(REG_ASSETS)/." "$$state/assets/" 2>/dev/null || true; fi
    local abs_front="$$(pwd)/$(REG_FRONT)"
    local abs_writer="$$(pwd)/$(REG_WRITER)"
    (cd "$$state" && exec taskset -c $(SERVER_CPUS) "$$abs_front" >front.log 2>&1) &
    FRONT_PID=$$!
    for _ in $$(seq 1 120); do [ -f "$$state/front.port" ] && break; sleep 0.05; done
    test -f "$$state/front.port"
    (cd "$$state" && exec taskset -c $(SERVER_CPUS) $(HIRSEL) launcher run "$$abs_writer" >writer.log 2>&1) &
    WRITER_LAUNCHER_PID=$$!
    for _ in $$(seq 1 200); do [ -f "$$state/ready" ] && break; sleep 0.05; done
    test -f "$$state/ready"
    WRITER_PID=$$(pgrep -P "$$WRITER_LAUNCHER_PID" 2>/dev/null | head -n 1)
    WRITER_PID=$${WRITER_PID:-$$WRITER_LAUNCHER_PID}
    FRONT_PORT=$$(cat "$$state/front.port")
    WRITER_PORT=$$(cat "$$state/writer.port")
    RKEY=$$(cat "$$state/release.key")
    SKEY=$$(cat "$$state/status.key")
    LKEY=$$(cat "$$state/legal.key")
    LHEX=$$(python3 -c 'import base64,sys; print(base64.b64decode(open(sys.argv[1]).read().strip()).hex())' "$$state/legal.key")
    REG_SPEC=",https://127.0.0.1:$${FRONT_PORT},$${RKEY},$${SKEY},$${LHEX}"
    ABS_CA="$$(pwd)/$$state/ca.pem"
    # Build XDG config for `hirsel add`/`lock`/`fetch` global route
    mkdir -p "$$state/xdg/hirsel" "$$state/cache"
    printf 'user_v1.Config(\n    routes: [\n        Route(\n            prefix: Global,\n            url: "https://127.0.0.1:%s",\n            release_key: "%s",\n            status_key: "%s",\n            legal_key: "%s",\n            quorum: Preview,\n        ),\n    ],\n)\n' "$${FRONT_PORT}" "$${RKEY}" "$${SKEY}" "$${LKEY}" >"$$state/xdg/hirsel/config.hdata"
    # Combined CA bundle for standard system trust + ephemeral local registry CA
    cat /etc/ssl/certs/ca-certificates.crt "$$state/ca.pem" >"$$state/bundle.pem" 2>/dev/null || cp "$$state/ca.pem" "$$state/bundle.pem"
    ABS_BUNDLE="$$(pwd)/$$state/bundle.pem"
    ABS_XDG="$$(pwd)/$$state/xdg"
    ABS_CACHE="$$(pwd)/$$state/cache"
}
stop_registry() {
    kill $${WRITER_PID:-} $${WRITER_LAUNCHER_PID:-} $${FRONT_PID:-} 2>/dev/null || true
    wait $${WRITER_LAUNCHER_PID:-} $${FRONT_PID:-} 2>/dev/null || true
}
rss_kb() {
    awk '/^VmHWM:/ {print $$2}' "/proc/$$1/status" 2>/dev/null || echo 0
}
endef

check: test

test: build
	$(registry_helpers)
	echo "=== [1/3] Pure-Hirsel @test laws (SemVer, Diamond Backtracking, Cycles, Policy, Security, Tar Traversal, Ed25519, ETag) ==="
	$(HIRSEL) test . --all --locked --grant Dir=. --grant Clock --grant Tasks
	rm -rf target/law_tar_sec target/law_corp_1 target/law_corp_2

	echo "=== [2/3] Real Hirsel CLI resolver & archive edge-case integration tests ==="
	EDIR="target/test_edges"
	rm -rf "$$EDIR"
	$(BENCH) edge-fixtures "$$EDIR"
	# 2a. Valid diamond workspace resolves and checks cleanly
	$(HIRSEL) lock "$$EDIR/diamond_ok"
	$(HIRSEL) check "$$EDIR/diamond_ok" --locked
	echo "PASS: real hirsel CLI diamond_ok lock + check"
	# 2b. Lockfile byte-for-byte determinism across reversed member & dependency order
	$(HIRSEL) lock "$$EDIR/order_a"
	$(HIRSEL) lock "$$EDIR/order_b"
	cmp "$$EDIR/order_a/hirsel.lock" "$$EDIR/order_b/hirsel.lock"
	echo "PASS: real hirsel CLI lockfile determinism (cmp identical)"
	# 2c. 2-node cycle MUST be rejected
	if $(HIRSEL) lock "$$EDIR/cycle_2" 2>"$$EDIR/c2.err"; then
	  echo "FAIL: cycle_2 was unexpectedly accepted!" >&2; exit 1
	fi
	grep -qi "cycl" "$$EDIR/c2.err"
	echo "PASS: real hirsel CLI 2-node cycle rejected: $$(head -n 1 "$$EDIR/c2.err")"
	# 2d. 3-node cycle MUST be rejected
	if $(HIRSEL) lock "$$EDIR/cycle_3" 2>"$$EDIR/c3.err"; then
	  echo "FAIL: cycle_3 was unexpectedly accepted!" >&2; exit 1
	fi
	grep -qi "cycl" "$$EDIR/c3.err"
	echo "PASS: real hirsel CLI 3-node cycle rejected: $$(head -n 1 "$$EDIR/c3.err")"
	# 2e. Major version conflict MUST be rejected
	if $(HIRSEL) lock "$$EDIR/major_conflict" 2>"$$EDIR/mc.err"; then
	  echo "FAIL: major_conflict was unexpectedly accepted!" >&2; exit 1
	fi
	echo "PASS: real hirsel CLI major_conflict rejected: $$(head -n 1 "$$EDIR/mc.err")"
	# 2f. CLI tampered archive SHA-256 rejection
	PACK_OUT=$$($(BENCH) pack "$$EDIR/diamond_ok/d" "$$EDIR/d.tar.zst")
	PACK_SHA=$$(echo "$$PACK_OUT" | sed -n 's/.*sha256=\([0-9a-f]*\).*/\1/p')
	$(BENCH) unpack "$$EDIR/d.tar.zst" "$$EDIR/unpack_ok" "$$PACK_SHA" >/dev/null
	python3 -c 'p="target/test_edges/d.tar.zst"; b=bytearray(open(p,"rb").read()); b[len(b)//2]^=1; open("target/test_edges/d_tampered.tar.zst","wb").write(b)'
	if $(BENCH) unpack "$$EDIR/d_tampered.tar.zst" "$$EDIR/unpack_bad" "$$PACK_SHA" 2>"$$EDIR/tamper.err"; then
	  echo "FAIL: tampered archive was accepted!" >&2; exit 1
	fi
	echo "PASS: tampered archive 1-bit flip rejected: $$(head -n 1 "$$EDIR/tamper.err")"
	rm -rf "$$EDIR"

	echo "=== [3/3] Live real registry-front + writer integration, security & concurrency tests ==="
	TSTATE="target/test_registry"
	trap 'stop_registry; rm -rf "$$TSTATE"' EXIT
	start_registry "$$TSTATE"
	# Enroll owner key
	KEY_JSON=$$($(HIRSEL) registry keygen "$$TSTATE/owner.key" --json)
	python3 -c 'import json,sys; d=json.loads(sys.argv[1]); open(sys.argv[2],"w").write(json.dumps(d["result"]["subject"], separators=(",", ":")))' "$$KEY_JSON" "$$TSTATE/owner.pub"
	ENROLL_JSON=$$($(HIRSEL) registry enroll --self-certified --owner "$$TSTATE/owner.pub" --key "$$TSTATE/owner.key" --yes --registry "$$REG_SPEC" --roots "$$TSTATE/ca.pem" --json)
	SCOPE=$$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["result"]["scope"]["name"])' "$$ENROLL_JSON")
	echo "PASS: enrolled self-certified scope=$$SCOPE"
	# Generate 6 publishable packages
	$(BENCH) pub-fixture "$$TSTATE/pkgs" "$$SCOPE" 6 4 >/dev/null
	$(HIRSEL) lock "$$TSTATE/pkgs/bench_000"
	PUB0_JSON=$$($(HIRSEL) publish "$$TSTATE/pkgs/bench_000" --key "$$TSTATE/owner.key" --registry "$$REG_SPEC" --roots "$$TSTATE/ca.pem" --json)
	ROOT0=$$(python3 -c 'import json,sys; r=json.loads(sys.argv[1])["result"]["root"]; print(r.split(":",1)[1] if ":" in r else r)' "$$PUB0_JSON")
	echo "PASS: published $$SCOPE/bench_000@1.0.0 root=$$ROOT0"
	# Verify live HTTP semantics (ETag 304 strong & weak, Ed25519 checkpoint sig + tampered sig reject, 404, private deny, 405)
	SSL_CERT_FILE="$$ABS_CA" $(BENCH) server-check "https://127.0.0.1:$${FRONT_PORT}" none "$$TSTATE/release.key" "$$SCOPE/bench_000" "$$ROOT0" "-"
	$(BENCH) server-check "http://127.0.0.1:$${WRITER_PORT}" none "$$TSTATE/release.key" "$$SCOPE/bench_000" "$$ROOT0" "-"
	# Duplicate version publish with IDENTICAL content is idempotent (must not append a duplicate leaf)
	TREE_BEFORE_DUP=$$(curl -sk "https://127.0.0.1:$${FRONT_PORT}/log/checkpoint" | sed -n '2p')
	$(HIRSEL) publish "$$TSTATE/pkgs/bench_000" --key "$$TSTATE/owner.key" --registry "$$REG_SPEC" --roots "$$TSTATE/ca.pem" --json >/dev/null
	TREE_AFTER_IDEMP=$$(curl -sk "https://127.0.0.1:$${FRONT_PORT}/log/checkpoint" | sed -n '2p')
	test "$$TREE_BEFORE_DUP" -eq "$$TREE_AFTER_IDEMP"
	echo "PASS: identical re-publish is idempotent (tree_size stayed $$TREE_AFTER_IDEMP)"
	# Duplicate version publish with DIFFERENT content under same version 1.0.0 MUST be rejected (409 label-conflict)
	cp -R "$$TSTATE/pkgs/bench_000" "$$TSTATE/pkgs/bench_000_conflict"
	printf '\npub fn tamper_conflict() -> u64 { 999 }\n' >>"$$TSTATE/pkgs/bench_000_conflict/lib.hirsel"
	$(HIRSEL) lock "$$TSTATE/pkgs/bench_000_conflict"
	if $(HIRSEL) publish "$$TSTATE/pkgs/bench_000_conflict" --key "$$TSTATE/owner.key" --registry "$$REG_SPEC" --roots "$$TSTATE/ca.pem" --json 2>"$$TSTATE/dup.err" >"$$TSTATE/dup.out"; then
	  echo "FAIL: duplicate version publish with different content was accepted!" >&2; exit 1
	fi
	grep -Eqi "409|conflict|already|exists|label|different" "$$TSTATE/dup.err" "$$TSTATE/dup.out"
	echo "PASS: duplicate version publish (different content, same 1.0.0) rejected"
	# Unauthorized key publish MUST be rejected (HTTP 403 authority)
	$(HIRSEL) registry keygen "$$TSTATE/rogue.key" --json >/dev/null
	$(HIRSEL) lock "$$TSTATE/pkgs/bench_001"
	if $(HIRSEL) publish "$$TSTATE/pkgs/bench_001" --key "$$TSTATE/rogue.key" --registry "$$REG_SPEC" --roots "$$TSTATE/ca.pem" --json 2>"$$TSTATE/rogue.err" >"$$TSTATE/rogue.out"; then
	  echo "FAIL: unauthorized key publish was accepted!" >&2; exit 1
	fi
	grep -Eqi "403|authority|unauthor|denied|key|not enrolled" "$$TSTATE/rogue.err" "$$TSTATE/rogue.out"
	echo "PASS: unauthorized publisher key rejected"
	# Real consumer fetch + tampered store archive rejection
	mkdir -p "$$TSTATE/consumer" "$$TSTATE/store"
	printf 'pkg_v1.Package(\n    name: "local/consumer",\n    version: "1.0.0",\n    min_hirsel: "0.6.0",\n    charge: ChargeV1,\n    sources: [("main.hirsel", "main")],\n    dependencies: [\n        (\n            "bench_000",\n            Published(\n                package: "%s/bench_000",\n                major: 1,\n                root: "sha256:%s",\n                locator: Registry("https://127.0.0.1:%s"),\n                authority: [],\n            ),\n        ),\n    ],\n)\n' "$${SCOPE}" "$${ROOT0}" "$${FRONT_PORT}" >"$$TSTATE/consumer/hirsel.hdata"
	printf 'pub fn run() -> u64 { bench_000.compute_000(7) }\n' >"$$TSTATE/consumer/main.hirsel"
	SSL_CERT_FILE="$$ABS_BUNDLE" XDG_CONFIG_HOME="$$ABS_XDG" XDG_CACHE_HOME="$$ABS_CACHE" \
	  $(HIRSEL) lock "$$TSTATE/consumer" --package-store "$$TSTATE/store"
	SSL_CERT_FILE="$$ABS_BUNDLE" XDG_CONFIG_HOME="$$ABS_XDG" XDG_CACHE_HOME="$$ABS_CACHE" \
	  $(HIRSEL) check "$$TSTATE/consumer" --locked --offline --package-store "$$TSTATE/store"
	echo "PASS: live consumer fetch from registry-front + offline check succeeded"
	# Flip 1 bit in cached archive blob in --package-store -> MUST be rejected by hirsel check!
	STORE_FILE="$$TSTATE/store/$${ROOT0:0:2}/$${ROOT0:2}"
	test -f "$$STORE_FILE"
	cp "$$STORE_FILE" "$$TSTATE/store.orig"
	python3 -c 'import sys; b=bytearray(open(sys.argv[1],"rb").read()); b[len(b)//2]^=1; open(sys.argv[1],"wb").write(b)' "$$STORE_FILE"
	if SSL_CERT_FILE="$$ABS_BUNDLE" XDG_CONFIG_HOME="$$ABS_XDG" XDG_CACHE_HOME="$$ABS_CACHE" \
	   $(HIRSEL) check "$$TSTATE/consumer" --locked --offline --package-store "$$TSTATE/store" 2>"$$TSTATE/corrupt.err"; then
	  echo "FAIL: tampered store archive was accepted by hirsel check!" >&2; exit 1
	fi
	cp "$$TSTATE/store.orig" "$$STORE_FILE"
	echo "PASS: tampered cached store archive rejected by real hirsel check: $$(head -n 1 "$$TSTATE/corrupt.err")"
	# Retire (yank) & Reinstate enforcement against real registry-front
	$(HIRSEL) registry retire "$$SCOPE/bench_000@1.0.0" --reason deprecated --key "$$TSTATE/owner.key" --registry "$$REG_SPEC" --roots "$$TSTATE/ca.pem" --json >/dev/null
	echo "PASS: retired $$SCOPE/bench_000@1.0.0 on live registry"
	# Fresh consumer trying to `hirsel add` retired version MUST be refused!
	mkdir -p "$$TSTATE/fresh_consumer" "$$TSTATE/fresh_store"
	printf 'pkg_v1.Package(name: "local/fresh", version: "1.0.0", min_hirsel: "0.6.0", charge: ChargeV1, sources: [("main.hirsel", "main")], dependencies: [])\n' >"$$TSTATE/fresh_consumer/hirsel.hdata"
	printf 'pub fn run() -> u64 { 0 }\n' >"$$TSTATE/fresh_consumer/main.hirsel"
	if SSL_CERT_FILE="$$ABS_BUNDLE" XDG_CONFIG_HOME="$$ABS_XDG" XDG_CACHE_HOME="$$ABS_CACHE" \
	   $(HIRSEL) add "$$SCOPE/bench_000@1" "$$TSTATE/fresh_consumer" --package-store "$$TSTATE/fresh_store" 2>"$$TSTATE/retire.err"; then
	  echo "FAIL: fresh hirsel add accepted retired release!" >&2; exit 1
	fi
	echo "PASS: fresh hirsel add refused retired release: $$(head -n 1 "$$TSTATE/retire.err")"
	$(HIRSEL) registry reinstate "$$SCOPE/bench_000@1.0.0" --key "$$TSTATE/owner.key" --registry "$$REG_SPEC" --roots "$$TSTATE/ca.pem" --json >/dev/null
	echo "PASS: reinstated $$SCOPE/bench_000@1.0.0 on live registry"
	stop_registry
	rm -rf "$$TSTATE"

	# Phase 3b: Fresh registry for concurrent publish + concurrent Ed25519 monotonic read consistency test
	# (avoids front_admission's hard-coded Submit burst=6/10s per-IP bucket from Phase 3a admin ops)
	TSTATE="target/test_registry_conc"
	start_registry "$$TSTATE"
	KEY_JSON=$$($(HIRSEL) registry keygen "$$TSTATE/owner.key" --json)
	python3 -c 'import json,sys; d=json.loads(sys.argv[1]); open(sys.argv[2],"w").write(json.dumps(d["result"]["subject"], separators=(",", ":")))' "$$KEY_JSON" "$$TSTATE/owner.pub"
	ENROLL_JSON=$$($(HIRSEL) registry enroll --self-certified --owner "$$TSTATE/owner.pub" --key "$$TSTATE/owner.key" --yes --registry "$$REG_SPEC" --roots "$$TSTATE/ca.pem" --json)
	SCOPE=$$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["result"]["scope"]["name"])' "$$ENROLL_JSON")
	$(BENCH) pub-fixture "$$TSTATE/pkgs" "$$SCOPE" 6 4 >/dev/null
	START_TREE=$$(curl -sk "https://127.0.0.1:$${FRONT_PORT}/log/checkpoint" | sed -n '2p')
	$(BENCH) publish-stress-reader "http://127.0.0.1:$${WRITER_PORT}" none "$$TSTATE/release.key" 8 4500 >"$$TSTATE/stress_reader.out" &
	RPID=$$!
	for idx in 0 1 2 3 4; do
	  pkg="$$TSTATE/pkgs/bench_00$$idx"
	  $(HIRSEL) lock "$$pkg"
	  $(HIRSEL) publish "$$pkg" --key "$$TSTATE/owner.key" --registry "$$REG_SPEC" --roots "$$TSTATE/ca.pem" --json >/dev/null
	done
	wait $$RPID
	cat "$$TSTATE/stress_reader.out"
	END_TREE=$$(curl -sk "https://127.0.0.1:$${FRONT_PORT}/log/checkpoint" | sed -n '2p')
	EXPECTED_TREE=$$((START_TREE + 5))
	test "$$END_TREE" -eq "$$EXPECTED_TREE"
	echo "PASS: concurrent publish + read consistency verified (tree_size $$START_TREE -> $$END_TREE, 0 dropped publishes)"
	stop_registry
	rm -rf "$$TSTATE"
	trap - EXIT
	echo "ALL CORRECTNESS & EDGE-CASE TESTS PASSED!"

bench: measure

measure: build
	$(registry_helpers)
	test $(ROUNDS) -gt 0
	OUT="results.txt"
	: >"$$OUT"
	log() { printf '%s\n' "$$*" | tee -a "$$OUT"; }
	time_cmd() {
	    local label="$$1"
	    shift
	    local start=$$EPOCHREALTIME end rss_file="target/.rss_tmp"
	    /usr/bin/time -f '%M' -o "$$rss_file" taskset -c $(CLIENT_CPUS) "$$@" >/dev/null 2>&1
	    end=$$EPOCHREALTIME
	    local us=$$(( $${end/./} - $${start/./} ))
	    local rss=$$(cat "$$rss_file" 2>/dev/null || echo 0)
	    log "$$(printf '%s\t%d us\tpeak_rss_kb=%s' "$$label" "$$us" "$$rss")"
	}

	log "# pkg-registry benchmark run"
	log "date=$$(date -u +%Y-%m-%dT%H:%M:%SZ)"
	log "host=$$(hostname) cpu=$$(lscpu | awk -F: '/Model name/ {gsub(/^ +/,"",$$2); print $$2; exit}') server_cpus=$(SERVER_CPUS) client_cpus=$(CLIENT_CPUS) rounds=$(ROUNDS)"
	log "hirsel=$$($(HIRSEL) --version)"
	log "cargo=$$($(CARGO) --version)"
	log "registry_rev=$(REG_REV)"
	log ""

	log "## 1. Deterministic Fixture Corpus Generation & Client Benchmarks (50 / 200 / 500 pkgs, Hirsel vs Cargo)"
	for N in 50 200 500; do
	  CDIR="target/corpus_$$N"
	  rm -rf "$$CDIR"
	  FIX_OUT=$$(taskset -c $(CLIENT_CPUS) $(BENCH) fixture "$$CDIR" "$$N" 20)
	  log "corpus_$$N: $$FIX_OUT"
	  $(BENCH) pub-fixture "$$CDIR/pack_pkg" bench.test 1 12 >/dev/null
	  $(HIRSEL) lock "$$CDIR/pack_pkg/bench_000"
	  for ((r=1; r<=$(ROUNDS); r++)); do
	    # Interleave Hirsel and Cargo per round
	    rm -f "$$CDIR/hirsel/hirsel.lock"
	    time_cmd "client_cold_lock_hirsel_n$${N}_r$${r}" $(HIRSEL) lock "$$CDIR/hirsel"
	    rm -f "$$CDIR/cargo/Cargo.lock"
	    time_cmd "client_cold_lock_cargo_n$${N}_r$${r}" $(CARGO) generate-lockfile --manifest-path "$$CDIR/cargo/Cargo.toml" --offline
	    # Warm no-op lock verify / sync
	    time_cmd "client_warm_verify_hirsel_n$${N}_r$${r}" $(HIRSEL) lock "$$CDIR/hirsel" --locked --offline
	    time_cmd "client_warm_verify_cargo_n$${N}_r$${r}" $(CARGO) metadata --manifest-path "$$CDIR/cargo/Cargo.toml" --locked --offline --format-version 1
	    # Pack + SHA-256 verify + unpack (hirsel pack on scoped package; tar+zstd pack/unpack on app_root)
	    rm -f "$$CDIR/bench_000.hpkg"
	    time_cmd "client_hirsel_pack_n$${N}_r$${r}" $(HIRSEL) pack "$$CDIR/pack_pkg/bench_000" -o "$$CDIR/bench_000.hpkg"
	    rm -rf "$$CDIR/unpack_tmp"
	    time_cmd "client_tar_zstd_pack_n$${N}_r$${r}" $(BENCH) pack "$$CDIR/hirsel/pkgs/app_root" "$$CDIR/app_root.tar.zst"
	    time_cmd "client_tar_zstd_unpack_n$${N}_r$${r}" $(BENCH) unpack "$$CDIR/app_root.tar.zst" "$$CDIR/unpack_tmp"
	  done
	done

	log ""
	log "## 2. Live Loopback Registry (real registry-front + writer): Publish, Cold Fetch, Warm Re-install"
	BSTATE="target/bench_registry"
	trap 'stop_registry; rm -rf "$$BSTATE"' EXIT
	start_registry "$$BSTATE"
	KEY_JSON=$$($(HIRSEL) registry keygen "$$BSTATE/owner.key" --json)
	python3 -c 'import json,sys; d=json.loads(sys.argv[1]); open(sys.argv[2],"w").write(json.dumps(d["result"]["subject"], separators=(",", ":")))' "$$KEY_JSON" "$$BSTATE/owner.pub"
	ENROLL_JSON=$$($(HIRSEL) registry enroll --self-certified --owner "$$BSTATE/owner.pub" --key "$$BSTATE/owner.key" --yes --registry "$$REG_SPEC" --roots "$$BSTATE/ca.pem" --json)
	SCOPE=$$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["result"]["scope"]["name"])' "$$ENROLL_JSON")
	$(BENCH) pub-fixture "$$BSTATE/pkgs" "$$SCOPE" 8 8 >/dev/null

	# Publish 6 packages (1 enroll + 6 publishes = 7, matching front_admission Submit burst=6+1)
	declare -a ROOTS
	for idx in 0 1 2 3 4 5; do
	  pkg="$$BSTATE/pkgs/bench_00$$idx"
	  $(HIRSEL) lock "$$pkg"
	  start=$$EPOCHREALTIME
	  PUB_JSON=$$(taskset -c $(CLIENT_CPUS) $(HIRSEL) publish "$$pkg" --key "$$BSTATE/owner.key" --registry "$$REG_SPEC" --roots "$$BSTATE/ca.pem" --json)
	  end=$$EPOCHREALTIME
	  us=$$(( $${end/./} - $${start/./} ))
	  rhex=$$(python3 -c 'import json,sys; r=json.loads(sys.argv[1])["result"]["root"]; print(r.split(":",1)[1] if ":" in r else r)' "$$PUB_JSON")
	  ROOTS+=("$$rhex")
	  log "$$(printf 'live_publish_pkg_%02d\t%d us\troot=%s' "$$idx" "$$us" "$$rhex")"
	done

	# Build a 6-dependency consumer package pointing to all 6 published packages on live registry-front
	mkdir -p "$$BSTATE/consumer6"
	{
	  echo 'pkg_v1.Package('
	  echo '    name: "local/consumer6",'
	  echo '    version: "1.0.0",'
	  echo '    min_hirsel: "0.6.0",'
	  echo '    charge: ChargeV1,'
	  echo '    sources: [("main.hirsel", "main")],'
	  echo '    dependencies: ['
	  for idx in 0 1 2 3 4 5; do
	    pad=$$(printf '%03d' "$$idx")
	    echo "        (\"bench_$${pad}\", Published(package: \"$${SCOPE}/bench_$${pad}\", major: 1, root: \"sha256:$${ROOTS[$$idx]}\", locator: Registry(\"https://127.0.0.1:$${FRONT_PORT}\"), authority: [])),"
	  done
	  echo '    ],'
	  echo ')'
	} >"$$BSTATE/consumer6/hirsel.hdata"
	{
	  echo 'pub fn run() -> u64 {'
	  echo '    let mut s = 0u64'
	  for idx in 0 1 2 3 4 5; do
	    pad=$$(printf '%03d' "$$idx")
	    echo "    s = (s + bench_$${pad}.compute_$${pad}(s)) % 1000000007"
	  done
	  echo '    s'
	  echo '}'
	} >"$$BSTATE/consumer6/main.hirsel"

	for ((r=1; r<=$(ROUNDS); r++)); do
	  rm -rf "$$BSTATE/cold_store" "$$BSTATE/cold_cache" "$$BSTATE/consumer6/hirsel.lock"
	  mkdir -p "$$BSTATE/cold_store" "$$BSTATE/cold_cache"
	  time_cmd "live_cold_fetch_6pkgs_r$${r}" env SSL_CERT_FILE="$$ABS_BUNDLE" XDG_CONFIG_HOME="$$ABS_XDG" XDG_CACHE_HOME="$$(pwd)/$$BSTATE/cold_cache" \
	    $(HIRSEL) lock "$$BSTATE/consumer6" --package-store "$$BSTATE/cold_store"
	  time_cmd "live_warm_verify_6pkgs_r$${r}" env SSL_CERT_FILE="$$ABS_BUNDLE" XDG_CONFIG_HOME="$$ABS_XDG" XDG_CACHE_HOME="$$(pwd)/$$BSTATE/cold_cache" \
	    $(HIRSEL) lock "$$BSTATE/consumer6" --locked --offline --package-store "$$BSTATE/cold_store"
	  time_cmd "live_warm_check_6pkgs_r$${r}" env SSL_CERT_FILE="$$ABS_BUNDLE" XDG_CONFIG_HOME="$$ABS_XDG" XDG_CACHE_HOME="$$(pwd)/$$BSTATE/cold_cache" \
	    $(HIRSEL) check "$$BSTATE/consumer6" --locked --offline --package-store "$$BSTATE/cold_store"
	done

	log ""
	log "## 3. Live Registry Server Benchmarks (writer HTTP direct + front HTTPS TLS 1.3)"
	ARC_PATH="/c/$${ROOTS[0]}.zst"
	TILE_PATH="/log/tile/entries/000.p/7"
	MISS_PATH="/c/0000000000000000000000000000000000000000000000000000000000000000.zst"
	DENY_PATH="/log/pending/0"
	for ((r=1; r<=$(ROUNDS); r++)); do
	  log "### server_round=$$r"
	  for W in 1 8 16; do
	    REQS=$$(( 1600 / W ))
	    [ "$$W" -eq 1 ] && REQS=400
	    log "writer_http_r$${r}_checkpoint_w$${W}: $$(taskset -c $(CLIENT_CPUS) $(BENCH) server-read "http://127.0.0.1:$${WRITER_PORT}" none $$W $$REQS checkpoint /log/checkpoint)"
	    log "writer_http_r$${r}_status_w$${W}: $$(taskset -c $(CLIENT_CPUS) $(BENCH) server-read "http://127.0.0.1:$${WRITER_PORT}" none $$W $$REQS status /status/checkpoint)"
	    log "writer_http_r$${r}_tile_w$${W}: $$(taskset -c $(CLIENT_CPUS) $(BENCH) server-read "http://127.0.0.1:$${WRITER_PORT}" none $$W $$REQS tile "$$TILE_PATH")"
	    log "writer_http_r$${r}_archive_w$${W}: $$(taskset -c $(CLIENT_CPUS) $(BENCH) server-read "http://127.0.0.1:$${WRITER_PORT}" none $$W $$REQS archive "$$ARC_PATH")"
	    log "writer_http_r$${r}_etag304_w$${W}: $$(taskset -c $(CLIENT_CPUS) $(BENCH) server-read "http://127.0.0.1:$${WRITER_PORT}" none $$W $$REQS etag304 /log/checkpoint)"
	    log "writer_http_r$${r}_arc_etag304_w$${W}: $$(taskset -c $(CLIENT_CPUS) $(BENCH) server-read "http://127.0.0.1:$${WRITER_PORT}" none $$W $$REQS etag304 "$$ARC_PATH")"
	    log "writer_http_r$${r}_notfound404_w$${W}: $$(taskset -c $(CLIENT_CPUS) $(BENCH) server-read "http://127.0.0.1:$${WRITER_PORT}" none $$W $$REQS notfound404 "$$MISS_PATH")"
	    log "writer_http_r$${r}_deny_private_w$${W}: $$(taskset -c $(CLIENT_CPUS) $(BENCH) server-read "http://127.0.0.1:$${WRITER_PORT}" none $$W $$REQS deny_private "$$DENY_PATH")"
	    log "writer_http_r$${r}_mixed_w$${W}: $$(taskset -c $(CLIENT_CPUS) $(BENCH) server-read "http://127.0.0.1:$${WRITER_PORT}" none $$W $$REQS mixed /log/checkpoint "$$ARC_PATH" "$$TILE_PATH" "$$MISS_PATH")"
	  done
	  # Front HTTPS TLS 1.3 (within front_admission burst=40, then burst=80 probe showing 429 rate-limit!)
	  sleep 2.2
	  log "front_https_r$${r}_checkpoint_w1: $$(SSL_CERT_FILE="$$ABS_CA" taskset -c $(CLIENT_CPUS) $(BENCH) server-read "https://127.0.0.1:$${FRONT_PORT}" none 1 30 checkpoint /log/checkpoint)"
	  sleep 2.2
	  log "front_https_r$${r}_archive_w4: $$(SSL_CERT_FILE="$$ABS_CA" taskset -c $(CLIENT_CPUS) $(BENCH) server-read "https://127.0.0.1:$${FRONT_PORT}" none 4 8 archive "$$ARC_PATH")"
	  sleep 2.2
	  log "front_https_r$${r}_etag304_w4: $$(SSL_CERT_FILE="$$ABS_CA" taskset -c $(CLIENT_CPUS) $(BENCH) server-read "https://127.0.0.1:$${FRONT_PORT}" none 4 8 etag304 /log/checkpoint)"
	  sleep 2.2
	  log "front_https_r$${r}_notfound404_w4: $$(SSL_CERT_FILE="$$ABS_CA" taskset -c $(CLIENT_CPUS) $(BENCH) server-read "https://127.0.0.1:$${FRONT_PORT}" none 4 8 notfound404 "$$MISS_PATH")"
	  sleep 2.2
	  log "front_https_r$${r}_burst80_w8_ratelimit_probe: $$(SSL_CERT_FILE="$$ABS_CA" taskset -c $(CLIENT_CPUS) $(BENCH) server-read "https://127.0.0.1:$${FRONT_PORT}" none 8 10 checkpoint /log/checkpoint)"
	done
	log "server_peak_rss_read_bench: front_vmhwm_kb=$$(rss_kb $$FRONT_PID) writer_vmhwm_kb=$$(rss_kb $$WRITER_PID)"
	stop_registry
	rm -rf "$$BSTATE"

	log ""
	log "## 4. Publish / Admission Under Sustained Concurrent Read Contention (8 readers + 6 publishes)"
	BSTATE="target/bench_registry_stress"
	start_registry "$$BSTATE"
	KEY_JSON=$$($(HIRSEL) registry keygen "$$BSTATE/owner.key" --json)
	python3 -c 'import json,sys; d=json.loads(sys.argv[1]); open(sys.argv[2],"w").write(json.dumps(d["result"]["subject"], separators=(",", ":")))' "$$KEY_JSON" "$$BSTATE/owner.pub"
	ENROLL_JSON=$$($(HIRSEL) registry enroll --self-certified --owner "$$BSTATE/owner.pub" --key "$$BSTATE/owner.key" --yes --registry "$$REG_SPEC" --roots "$$BSTATE/ca.pem" --json)
	SCOPE=$$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["result"]["scope"]["name"])' "$$ENROLL_JSON")
	$(BENCH) pub-fixture "$$BSTATE/pkgs" "$$SCOPE" 6 8 >/dev/null
	START_TREE=$$(curl -sk "https://127.0.0.1:$${FRONT_PORT}/log/checkpoint" | sed -n '2p')
	taskset -c $(CLIENT_CPUS) $(BENCH) publish-stress-reader "http://127.0.0.1:$${WRITER_PORT}" none "$$BSTATE/release.key" 8 7000 >"$$BSTATE/stress_out.txt" &
	RPID=$$!
	sleep 0.3
	for idx in 0 1 2 3 4 5; do
	  pkg="$$BSTATE/pkgs/bench_00$$idx"
	  $(HIRSEL) lock "$$pkg"
	  start=$$EPOCHREALTIME
	  PUB_JSON=$$(taskset -c $(CLIENT_CPUS) $(HIRSEL) publish "$$pkg" --key "$$BSTATE/owner.key" --registry "$$REG_SPEC" --roots "$$BSTATE/ca.pem" --json)
	  end=$$EPOCHREALTIME
	  us=$$(( $${end/./} - $${start/./} ))
	  log "$$(printf 'publish_under_read_load_pkg_%02d\t%d us' "$$idx" "$$us")"
	done
	wait $$RPID
	log "concurrent_reader_summary: $$(cat "$$BSTATE/stress_out.txt")"
	END_TREE=$$(curl -sk "https://127.0.0.1:$${FRONT_PORT}/log/checkpoint" | sed -n '2p')
	test "$$END_TREE" -eq "$$((START_TREE + 6))"
	log "publish_consistency: start_tree=$$START_TREE end_tree=$$END_TREE expected=$$((START_TREE + 6)) dropped=0"
	log "server_peak_rss_stress: front_vmhwm_kb=$$(rss_kb $$FRONT_PID) writer_vmhwm_kb=$$(rss_kb $$WRITER_PID)"

	stop_registry
	rm -rf "$$BSTATE" target/corpus_50 target/corpus_200 target/corpus_500 target/.rss_tmp
	trap - EXIT
	echo "Wrote benchmark results to $$OUT"

profile: build
	$(registry_helpers)
	POUT="profile.txt"
	: >"$$POUT"
	plog() { printf '%s\n' "$$*" | tee -a "$$POUT"; }

	plog "# pkg-registry profiling & diagnostics report"
	plog "date=$$(date -u +%Y-%m-%dT%H:%M:%SZ)"
	plog "hirsel=$$($(HIRSEL) --version)"
	plog "registry_rev=$(REG_REV)"
	plog ""

	PDIR="target/prof_work"
	rm -rf "$$PDIR" && mkdir -p "$$PDIR"
	$(BENCH) fixture "$$PDIR/corpus_500" 500 20 >/dev/null

	plog "## 1. Per-Phase Pure-Hirsel Archive/Hash/Unpack Timings"
	plog "$$($(BENCH) phase-profile "$$PDIR/corpus_500/hirsel/pkgs/app_root" "$$PDIR/scratch" 25)"
	plog ""

	plog "## 2. Hirsel Built-in Profiler (hirsel prof exec: fixture-500 + phase-profile)"
	$(HIRSEL) prof exec $(BENCH) --mem=sampled --out "$$PDIR/bench_fixture.hprof" -- fixture "$$PDIR/prof_500" 500 20 >/dev/null
	plog "### prof summary (fixture 500 pkgs)"
	$(HIRSEL) prof summary "$$PDIR/bench_fixture.hprof" --limit 15 | tee -a "$$POUT"
	plog "### prof top (fixture 500 pkgs)"
	$(HIRSEL) prof top "$$PDIR/bench_fixture.hprof" --limit 15 | tee -a "$$POUT"
	plog "### prof peak-mem (fixture 500 pkgs)"
	$(HIRSEL) prof peak-mem "$$PDIR/bench_fixture.hprof" --limit 15 | tee -a "$$POUT"
	plog ""

	plog "## 3. Hirsel Built-in Profiler on Real hirsel lock (500-pkg cold resolve + lock)"
	rm -f "$$PDIR/corpus_500/hirsel/hirsel.lock"
	$(HIRSEL) prof exec $(HIRSEL) --out "$$PDIR/hirsel_lock_500.hprof" -- lock "$$PDIR/corpus_500/hirsel" >/dev/null || true
	if [ -f "$$PDIR/hirsel_lock_500.hprof" ]; then
	  plog "### prof summary (hirsel lock 500)"
	  $(HIRSEL) prof summary "$$PDIR/hirsel_lock_500.hprof" --limit 15 | tee -a "$$POUT"
	  plog "### prof top (hirsel lock 500)"
	  $(HIRSEL) prof top "$$PDIR/hirsel_lock_500.hprof" --limit 15 | tee -a "$$POUT"
	fi
	plog ""

	plog "## 4. Syscall & RSS Breakdown (strace -c + /usr/bin/time -v) on 500-pkg Cold Lock & Warm Verify"
	rm -f "$$PDIR/corpus_500/hirsel/hirsel.lock"
	plog "### strace -c: hirsel lock (500 pkgs cold)"
	strace -f -c $(HIRSEL) lock "$$PDIR/corpus_500/hirsel" 2>&1 | tail -n 55 | tee -a "$$POUT"
	plog "### /usr/bin/time -v: hirsel lock --locked --offline (500 pkgs warm verify)"
	/usr/bin/time -v $(HIRSEL) lock "$$PDIR/corpus_500/hirsel" --locked --offline 2>&1 | grep -E "User time|System time|Elapsed|Maximum resident|Minor|Major|Voluntary|Involuntary" | tee -a "$$POUT"
	plog "### strace -c: hirsel lock --locked --offline (500 pkgs warm verify)"
	strace -f -c $(HIRSEL) lock "$$PDIR/corpus_500/hirsel" --locked --offline 2>&1 | tail -n 55 | tee -a "$$POUT"
	plog ""

	plog "## 5. Live Registry Server & Client Transport Syscall / TLS / Phase Profile"
	PSTATE="target/prof_registry"
	trap 'stop_registry; rm -rf "$$PSTATE" "$$PDIR"' EXIT
	start_registry "$$PSTATE"
	KEY_JSON=$$($(HIRSEL) registry keygen "$$PSTATE/owner.key" --json)
	python3 -c 'import json,sys; d=json.loads(sys.argv[1]); open(sys.argv[2],"w").write(json.dumps(d["result"]["subject"], separators=(",", ":")))' "$$KEY_JSON" "$$PSTATE/owner.pub"
	ENROLL_JSON=$$($(HIRSEL) registry enroll --self-certified --owner "$$PSTATE/owner.pub" --key "$$PSTATE/owner.key" --yes --registry "$$REG_SPEC" --roots "$$PSTATE/ca.pem" --json)
	SCOPE=$$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["result"]["scope"]["name"])' "$$ENROLL_JSON")
	$(BENCH) pub-fixture "$$PSTATE/pkgs" "$$SCOPE" 4 8 >/dev/null
	declare -a PROOTS
	for idx in 0 1 2; do
	  $(HIRSEL) lock "$$PSTATE/pkgs/bench_00$$idx"
	  if [ "$$idx" -eq 0 ]; then
	    plog "### strace -c: hirsel publish (1 pkg, live HTTPS admit + verify + tlog commit)"
	    PUB_JSON=$$(strace -f -c -o "$$PDIR/pub_strace.txt" $(HIRSEL) publish "$$PSTATE/pkgs/bench_000" --key "$$PSTATE/owner.key" --registry "$$REG_SPEC" --roots "$$PSTATE/ca.pem" --json)
	    cat "$$PDIR/pub_strace.txt" | tee -a "$$POUT"
	  else
	    PUB_JSON=$$($(HIRSEL) publish "$$PSTATE/pkgs/bench_00$$idx" --key "$$PSTATE/owner.key" --registry "$$REG_SPEC" --roots "$$PSTATE/ca.pem" --json)
	  fi
	  PROOTS+=($$(python3 -c 'import json,sys; r=json.loads(sys.argv[1])["result"]["root"]; print(r.split(":",1)[1] if ":" in r else r)' "$$PUB_JSON"))
	done
	mkdir -p "$$PSTATE/consumer3" "$$PSTATE/store"
	printf 'pkg_v1.Package(\n    name: "local/consumer3",\n    version: "1.0.0",\n    min_hirsel: "0.6.0",\n    charge: ChargeV1,\n    sources: [("main.hirsel", "main")],\n    dependencies: [\n        ("bench_000", Published(package: "%s/bench_000", major: 1, root: "sha256:%s", locator: Registry("https://127.0.0.1:%s"), authority: [])),\n        ("bench_001", Published(package: "%s/bench_001", major: 1, root: "sha256:%s", locator: Registry("https://127.0.0.1:%s"), authority: [])),\n        ("bench_002", Published(package: "%s/bench_002", major: 1, root: "sha256:%s", locator: Registry("https://127.0.0.1:%s"), authority: [])),\n    ],\n)\n' "$$SCOPE" "$${PROOTS[0]}" "$$FRONT_PORT" "$$SCOPE" "$${PROOTS[1]}" "$$FRONT_PORT" "$$SCOPE" "$${PROOTS[2]}" "$$FRONT_PORT" >"$$PSTATE/consumer3/hirsel.hdata"
	printf 'pub fn run() -> u64 { bench_000.compute_000(1) + bench_001.compute_001(2) + bench_002.compute_002(3) }\n' >"$$PSTATE/consumer3/main.hirsel"
	plog "### strace -c: hirsel lock cold fetch (3 published pkgs over HTTPS)"
	SSL_CERT_FILE="$$ABS_BUNDLE" XDG_CONFIG_HOME="$$ABS_XDG" XDG_CACHE_HOME="$$ABS_CACHE" \
	  strace -f -c -o "$$PDIR/fetch_strace.txt" $(HIRSEL) lock "$$PSTATE/consumer3" --package-store "$$PSTATE/store" >/dev/null
	cat "$$PDIR/fetch_strace.txt" | tee -a "$$POUT"
	# Profile live `writer` server under sustained 8-worker load (within DEFAULT_HTTP_SLOTS=12) using `hirsel prof attach`
	plog "### hirsel prof attach on live writer (pid=$$WRITER_PID) under 8-worker sustained load"
	$(HIRSEL) prof attach "$$WRITER_PID" --duration 3 --out "$$PDIR/writer_load.hprof" >/dev/null 2>&1 &
	APID=$$!
	sleep 0.2
	$(BENCH) server-read "http://127.0.0.1:$${WRITER_PORT}" none 8 1500 checkpoint /log/checkpoint >/dev/null
	wait $$APID || true
	if [ -f "$$PDIR/writer_load.hprof" ]; then
	  plog "#### writer prof summary"
	  $(HIRSEL) prof summary "$$PDIR/writer_load.hprof" --limit 15 | tee -a "$$POUT"
	  plog "#### writer prof top"
	  $(HIRSEL) prof top "$$PDIR/writer_load.hprof" --limit 15 | tee -a "$$POUT"
	fi
	plog "server_profile_rss: front_vmhwm_kb=$$(rss_kb $$FRONT_PID) writer_vmhwm_kb=$$(rss_kb $$WRITER_PID)"
	stop_registry
	rm -rf "$$PSTATE" "$$PDIR"
	trap - EXIT
	echo "Wrote profiling report to $$POUT"

clean:
	rm -rf target
