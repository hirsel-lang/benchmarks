SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c
.ONESHELL:
.DELETE_ON_ERROR:

HIRSEL ?= hirsel
GO ?= go
LOCK_FLAGS ?= --offline
PACKAGES := $(if $(PACKAGE_STORE),--package-store "$(abspath $(PACKAGE_STORE))")
OUT := $(CURDIR)/target
REF := $(shell awk '/^const reference = / {gsub(/"/,"",$$4); print $$4}' driver/main.go)
LASH := 94e6a0e704bd956ec1d2796f3a26d349798b92b6
LASH_LOCK := 850fdc5601dd44cf58ab95b99ac6a70acadc5a4427dd7d17a5d67e63778bd5d1
export CGO_ENABLED := 0
export GOWORK := off

.PHONY: all native worker lash-child check peer
all: native lash-child

native: worker target/w4 target/loadgen

target:
	mkdir -p "$@"

target/w4: driver/*.go driver/go.mod Makefile | target
	cd driver
	"$(GO)" build -trimpath -buildvcs=false -o "$(OUT)/w4" .

target/loadgen: driver/main.go Makefile | target
	: "$${RESTATE_SRC:?set RESTATE_SRC to a clone of restatedev/durable-execution-benchmark}"
	src=$$(mktemp -d "$(OUT)/upstream.XXXXXXXX")
	trap 'rm -r -- "$${src:?}"' EXIT
	git -C "$$RESTATE_SRC" archive "$(REF)" loadgen | tar -xf - -C "$$src"
	cd "$$src/loadgen"
	"$(GO)" build -mod=readonly -trimpath -buildvcs=false -o "$(OUT)/loadgen" .

# Optional Linux x86-64 control. The pinned app is built separately from
# the Hirsel targets so normal checks need neither Node nor Restate.
peer: target/w4 target/loadgen target/peer/restate-server

target/peer/restate-server: | target
	: "$${RESTATE_SRC:?set RESTATE_SRC to the pinned upstream checkout}"
	: "$${RESTATE_SERVER:?set RESTATE_SERVER to the extracted Linux x86-64 binary}"
	test "$$(node --version)" = v26.15.1
	printf '%s  %s\n' e5111d26eb6d2bf87582c3d583140bb465aa457309b065416f1f223aa9876a43 "$$RESTATE_SERVER" | sha256sum -c -
	src=$$(mktemp -d "$(OUT)/peer.XXXXXXXX")
	trap 'rm -r -- "$${src:?}"' EXIT
	git -C "$$RESTATE_SRC" archive "$(REF)" restate | tar -xf - -C "$$src"
	mkdir "$$src/runtime"
	cp "$$RESTATE_SERVER" "$$src/runtime/restate-server"
	cp "$$(command -v node)" "$$src/runtime/node"
	cd "$$src/restate"
	npm ci --ignore-scripts --no-audit --no-fund
	npm run build
	npm prune --omit=dev --ignore-scripts --no-audit --no-fund
	mv dist node_modules package.json "$$src/runtime/"
	mv -T "$$src/runtime" "$(OUT)/peer"

worker: | target
	"$(HIRSEL)" build store --release --frozen $(PACKAGES) --compile-timeout 30m -o "$(OUT)/worker"

lash-child: | target
	: "$${LASH_SRC:?set LASH_SRC to a clone of hirsel-lang/lash}"
	src=$$(mktemp -d "$(OUT)/lash.XXXXXXXX")
	trap 'rm -r -- "$${src:?}"' EXIT
	git -C "$$LASH_SRC" archive "$(LASH)" harness hirsel.lock | tar -xf - -C "$$src"
	mkdir "$$src/child"
	cp lash/main.hirsel lash/agent.hirsel "$$src/child/"
	cp lash/package.hdata "$$src/child/hirsel.hdata"
	cd "$$src"
	echo 'pkg_v1.Workspace(members: ["harness", "child"])' > hirsel.hdata
	"$(HIRSEL)" lock . $(LOCK_FLAGS) $(PACKAGES)
	echo '$(LASH_LOCK)  hirsel.lock' | sha256sum -c -
	"$(HIRSEL)" build child --release --frozen $(PACKAGES) --compile-timeout 30m -o "$(OUT)/lash-child"

check: all
	cd driver
	export W4_PARENT="$(OUT)/worker"
	W4_CHILD="$$W4_PARENT" "$(GO)" test -v .
	W4_CHILD="$(OUT)/lash-child" "$(GO)" test -v -run '^TestReplay$$' .

# Report-only targets do not rebuild or run the benchmark.
.PHONY: report published
PEAK ?= $(RESULTS)/peak/peak.json
report:
	@: "$${RESULTS:?set RESULTS to the experiment output directory}"
	cd "$(RESULTS)"
	jq -s --arg published "" -f "$(CURDIR)/report.jq" manifest.json "$(abspath $(PEAK))" \
		s2/{result,retention}.json s2/s2/{merged/report.json,metrics.jsonl}

published:
	@: "$${RESTATE_SRC:?set RESTATE_SRC to a clone of restatedev/durable-execution-benchmark}"
	src=$$(mktemp -d)
	trap 'rm -r -- "$${src:?}"' EXIT
	base='results/2026-12-10/*/ebs/standard/*/w4'
	git -C "$$RESTATE_SRC" archive "$(REF)" "$$base/max/max.json" \
	  "$$base/s2/main/evaluation.json" "$$base/s2/main/merged/report.json" | tar -xf - -C "$$src"
	for key in restate dbos temporal temporal-6n; do
	  dir="$$src/results/2026-12-10/$$key/ebs/standard"
	  jq -s --arg published "$$key" -f report.jq "$$dir"/*/w4/max/max.json \
	    "$$dir"/*/w4/s2/main/{evaluation,merged/report}.json
	done | jq -s .
