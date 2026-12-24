SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c
.ONESHELL:
.PHONY: hirsel server database test check sqlite bench routes FORCE

PORT ?= 3000

# make bench
USERS ?= 2500
RAMP_UP ?= 60s
HOLD ?= 5m
SERVER_CPU ?= 0
LOAD_CPUS ?= 1-$(shell expr $$(nproc --all) - 1)
RESULT ?= $(OUT)/bench/result

# make routes
ROUTE_TIME ?= 5s

pin = $(shell jq -er '$(1)' pins.json)
OUT := $(CURDIR)/target
HIRSEL := $(OUT)/hirsel/hirsel
SYSROOT := $(OUT)/sysroot
LLVM := $(OUT)/llvm
SQLITE := $(OUT)/sqlite
locked = $(shell sed -n 's/^ *source: Git(url: "\(.*\)", rev: "\(.*\)"),$$/\$(1)/p' app/hirsel.lock)
CHALLENGE := $(OUT)/challenge
SUBMISSION := $(CHALLENGE)/submissions/hirsel
SERVER := $(OUT)/server

hirsel: $(OUT)/hirsel.ok

server: $(SERVER)

# fetch URL SHA256
define fetch
mkdir -p $(@D)
curl --proto '=https' --tlsv1.2 -fsSL --retry 3 '$(1)' -o $@.part
printf '%s  %s\n' '$(2)' $@.part | sha256sum --check --strict --quiet -
mv $@.part $@
endef

# checkout REPOSITORY COMMIT DIRECTORY
define checkout
git init --quiet $(3)
git -C $(3) fetch --quiet --depth 1 '$(1)' '$(2)'
git -C $(3) -c advice.detachedHead=false checkout --quiet --force FETCH_HEAD
endef

$(OUT)/download/hirsel.tar.gz: pins.json
	$(call fetch,$(call pin,.hirsel.url),$(call pin,.hirsel.sha256))

$(OUT)/download/libc.deb: pins.json
	$(call fetch,$(call pin,.glibc_headers.url),$(call pin,.glibc_headers.sha256))

$(OUT)/download/linux.deb: pins.json
	$(call fetch,$(call pin,.linux_headers.url),$(call pin,.linux_headers.sha256))

$(OUT)/hirsel.ok: $(OUT)/download/hirsel.tar.gz
	mkdir -p $(OUT)/hirsel
	tar -xzf $< -C $(OUT)/hirsel
	test "$$(cat $(OUT)/hirsel/revision)" = '$(call pin,.hirsel.commit)'
	touch $@

$(OUT)/download/llvm.tar.xz: pins.json
	$(call fetch,$(call pin,.llvm.url),$(call pin,.llvm.sha256))

$(OUT)/download/lld: pins.json
	$(call fetch,$(call pin,.lld.url),$(call pin,.lld.sha256))

$(OUT)/llvm.ok: $(OUT)/download/llvm.tar.xz $(OUT)/download/lld
	mkdir -p $(LLVM)
	tar -xJf $< -C $(LLVM)
	install -m 755 $(OUT)/download/lld $(LLVM)/bin/ld.lld
	touch $@

$(OUT)/sysroot.ok: $(OUT)/llvm.ok $(OUT)/download/libc.deb $(OUT)/download/linux.deb
	mkdir -p $(SYSROOT)
	for deb in $(filter %.deb,$^); do $(LLVM)/bin/llvm-ar p $$deb data.tar.xz | tar -xJ -C $(SYSROOT); done
	touch $@

# Compiles the archive of the locked SQLite package from source with the package's pinned
# tools. It has to match the archive in the package byte for byte.
sqlite: $(OUT)/sqlite.ok

$(OUT)/sqlite.ok: $(OUT)/hirsel.ok $(OUT)/sysroot.ok app/hirsel.lock
	$(call checkout,$(call locked,1),$(call locked,2),$(SQLITE))
	cd $(SQLITE)
	rm libhirsel_sqlite.a
	HIRSEL=$(OUT)/hirsel/hirsel LLVM_PREFIX=$(LLVM) HIRSEL_X86_64_SYSROOT=$(SYSROOT) sh build.sh --x86-64
	git diff --exit-code HEAD -- libhirsel_sqlite.a
	touch $@

# Changes only when HIRSEL names another compiler, which rebuilds the server.
$(OUT)/toolchain.sha256: $(OUT)/hirsel.ok FORCE
	sha256sum < $(HIRSEL) > $@.new
	cmp -s $@.new $@ || cp $@.new $@

FORCE:

$(SERVER): $(OUT)/toolchain.sha256 $(wildcard app/*)
	$(HIRSEL) build app --release --local --locked -o $@.new
	mv $@.new $@

# Each test starts in an empty directory of its own.
test: $(OUT)/hirsel.ok
	$(HIRSEL) test app --all --locked --grant Clock --grant Fs --grant Stderr --grant Tasks \
	  --grant Foreign=hirsel.ai/sqlite@1/sqlite/Sqlite \
	  --grant 'Net=Listen 127.0.0.1/32 0-65535;Connect 127.0.0.1/32 0-65535'

$(OUT)/challenge.ok: pins.json
	$(call checkout,$(call pin,.challenge.repository),$(call pin,.challenge.commit),$(CHALLENGE))
	bash $(CHALLENGE)/seed/make-seed.sh
	touch $@

# A copy for hirsel run to change.
database: $(OUT)/challenge.ok
	mkdir -p $(OUT)/data
	rm -f $(OUT)/data/feed.db-wal $(OUT)/data/feed.db-shm
	cp --reflink=auto $(CHALLENGE)/seed/feed.db $(OUT)/data/feed.db

# The challenge runs build.sh and start.sh from a submission directory.
$(OUT)/submission.ok: $(SERVER) $(OUT)/challenge.ok
	mkdir -p $(SUBMISSION)
	cp $(SERVER) $(SUBMISSION)/server.new
	mv $(SUBMISSION)/server.new $(SUBMISSION)/server
	printf '%s\n' '#!/usr/bin/env bash' > $(SUBMISSION)/build.sh
	printf '%s\n' '#!/usr/bin/env bash' 'set -euo pipefail' \
	  'server="$$(cd "$$(dirname "$$0")" && pwd)/server"' \
	  'cd "$$(dirname "$$SQLITE_PATH")"' 'exec "$$server"' > $(SUBMISSION)/start.sh
	touch $@

check: $(OUT)/submission.ok
	git -C $(CHALLENGE) diff --quiet HEAD
	PORT=$(PORT) bash $(CHALLENGE)/test/run.sh $(SUBMISSION) | tee $(OUT)/check.log
	grep -qx 'passed=$(call pin,.challenge.checks) failed=0' $(OUT)/check.log

$(OUT)/download/k6.tar.gz: pins.json
	$(call fetch,$(call pin,.k6.url),$(call pin,.k6.sha256))

$(OUT)/k6: $(OUT)/download/k6.tar.gz
	tar -xzf $< -C $(OUT) --strip-components=1 --wildcards '*/k6'
	touch $@

# A server on one CPU and 2 GB of this machine, with a fresh copy of the database.
define start_server
git -C $(CHALLENGE) diff --quiet HEAD
mkdir -p $(OUT)/bench $(RESULT)
run=$$(mktemp -d $(OUT)/bench/run.XXXXXX)
unit=twelve-dollar-$$(basename $$run)
cp --reflink=auto $(CHALLENGE)/seed/feed.db $$run/feed.db
systemd-run --user --quiet --collect --unit=$$unit -p CPUAffinity=$(SERVER_CPU) \
  -p MemoryMax=2G -p MemorySwapMax=0 -p LimitNOFILE=65535 \
  -E JWT_SECRET=twelve-dollar-challenge -E HOST=127.0.0.1 -E PORT=$(PORT) \
  -E SQLITE_PATH=$$run/feed.db bash $(SUBMISSION)/start.sh
trap 'systemctl --user stop $$unit 2>/dev/null || true' EXIT
curl --retry 10 --retry-delay 1 --retry-connrefused -fs -o $$run/health.json http://127.0.0.1:$(PORT)/health
systemctl --user is-active --quiet $$unit
cpu=/sys/fs/cgroup$$(systemctl --user show $$unit -p ControlGroup --value)/cpu.stat
endef

# One run of the challenge's load script.
bench: $(OUT)/submission.ok $(OUT)/sqlite.ok $(OUT)/k6
	load1=$$(cut -d' ' -f1 /proc/loadavg)
	$(start_server)
	ulimit -n "$$(ulimit -Hn)"
	while sleep 5; do ss -Htn state established "sport = :$(PORT)" | wc -l; done > $$run/connections &
	sampler=$$!
	trap 'kill $$sampler; systemctl --user stop $$unit 2>/dev/null || true' EXIT
	status=0
	taskset -c $(LOAD_CPUS) $(OUT)/k6 run --quiet --no-usage-report \
	  -e BASE_URL=http://127.0.0.1:$(PORT) -e VUS=$(USERS) -e RAMP_UP=$(RAMP_UP) -e DURATION=$(HOLD) \
	  --summary-export=$(RESULT)/k6.json load.js > $$run/k6.log 2>&1 || status=$$?
	systemctl --user show $$unit -p ActiveState -p MemoryPeak -p CPUUsageNSec \
	  | jq -Rn --rawfile cpu $$cpu --slurpfile connections $$run/connections '
	    [inputs / "=" | {(.[0]): (.[1] | tonumber? // .)}] | add +
	    {connections_peak: ($$connections | max)} +
	    ($$cpu / "\n" | map(select(test("^(user|system)_usec ")) / " " | {(.[0]): (.[1] | tonumber)}) | add)
	  ' > $(RESULT)/server.json
	raw=$$(for f in k6.json server.json; do
	  jq -n --arg path $$f --arg sha256 "$$(sha256sum < $(RESULT)/$$f | cut -d' ' -f1)" \
	    --argjson bytes "$$(stat -c %s $(RESULT)/$$f)" '$$ARGS.named'
	done | jq -s .)
	dirty=true
	if git diff --quiet HEAD -- .; then dirty=false; fi
	jq -n -f receipt.jq --slurpfile pins pins.json --slurpfile k6 $(RESULT)/k6.json \
	  --slurpfile server $(RESULT)/server.json --argjson raw "$$raw" --argjson status $$status \
	  --argjson users $(USERS) --arg ramp $(RAMP_UP) --arg hold $(HOLD) \
	  --arg server_cpu '$(SERVER_CPU)' --arg load_cpus '$(LOAD_CPUS)' --argjson load1 $$load1 \
	  --arg cpu "$$(sed -n 's/^model name[^:]*: //p' /proc/cpuinfo | head -n 1)" \
	  --argjson cpus "$$(nproc --all)" --arg kernel "$$(uname -r)" \
	  --argjson memory "$$(awk '/^MemTotal/ {printf "%d", $$2 * 1024}' /proc/meminfo)" \
	  --arg storage "$$(findmnt -no FSTYPE -T $(OUT))" --arg commit "$$(git rev-parse HEAD)" \
	  --argjson dirty $$dirty --arg now "$$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
	  --arg sqlite_commit '$(call locked,2)' \
	  --arg server_sha256 "$$(sha256sum < $(SERVER) | cut -d' ' -f1)" \
	  --rawfile toolchain $(OUT)/toolchain.sha256 \
	  --arg pinned_toolchain "$$(sha256sum < $(OUT)/hirsel/hirsel)" > $(RESULT)/receipt.json
	jq '{case, qualified, refusals, statuses, metrics: (.metrics | map_values(.value))}' $(RESULT)/receipt.json

# The CPU time and latency of each route on its own.
routes: $(OUT)/submission.ok $(OUT)/k6
	$(start_server)
	for route in 'GET /health' 'GET /feed' 'GET /posts/:id' 'POST /posts/:id/like' 'POST /posts'; do
	  cat $$cpu > $$run/before
	  taskset -c $(LOAD_CPUS) $(OUT)/k6 run --quiet --no-usage-report \
	    -e BASE_URL=http://127.0.0.1:$(PORT) -e ROUTE="$$route" -e DURATION=$(ROUTE_TIME) \
	    --summary-export=$$run/k6.json routes.js > $$run/k6.log 2>&1
	  cat $$cpu > $$run/after
	  jq --arg route "$$route" --rawfile before $$run/before --rawfile after $$run/after '
	    def usec($$name): capture("(^|\n)" + $$name + "_usec (?<n>[0-9]+)").n | tonumber;
	    .metrics | .http_reqs.count as $$n | {
	      route: $$route, requests: $$n, request_rate: .http_reqs.rate,
	      user_us: (($$after | usec("user")) - ($$before | usec("user")) | . / $$n),
	      system_us: (($$after | usec("system")) - ($$before | usec("system")) | . / $$n),
	      latency_ms: .http_req_duration
	    }' $$run/k6.json
	done | jq -s . > $(RESULT)/routes.json
	jq -r '.[] | [.user_us, .system_us, .latency_ms["p(99)"]] as $$n
	  | [.route, ($$n[] * 10 | round / 10)] | @tsv' $(RESULT)/routes.json
