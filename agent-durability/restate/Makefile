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

.PHONY: all native worker lash-child check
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
