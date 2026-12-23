SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c
.ONESHELL:
.PHONY: server check

LLVM_PREFIX ?= /usr
PORT ?= 3000

pin = $(shell jq -er '$(1)' pins.json)
OUT := $(CURDIR)/target
HIRSEL := $(OUT)/hirsel/hirsel
SYSROOT := $(OUT)/sysroot
STAGE := $(OUT)/stage
CHALLENGE := $(OUT)/challenge
SUBMISSION := $(CHALLENGE)/submissions/hirsel
SERVER := $(OUT)/server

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

$(OUT)/sysroot.ok: $(OUT)/download/libc.deb $(OUT)/download/linux.deb
	mkdir -p $(SYSROOT)
	for deb in $^; do $(LLVM_PREFIX)/bin/llvm-ar p $$deb data.tar.xz | tar -xJ -C $(SYSROOT); done
	touch $@

# The package ships SQLite as a compiled archive. This replaces it with one compiled here
# from the pinned amalgamation and pins the staged manifest to the result.
$(OUT)/sqlite.ok: $(OUT)/hirsel.ok $(OUT)/sysroot.ok pins.json
	$(call checkout,$(call pin,.sqlite_package.repository),$(call pin,.sqlite_package.commit),$(STAGE))
	cd $(STAGE)
	grep -q '$(call pin,.sqlite.url)' build.sh
	grep -q '$(call pin,.sqlite.sha3_256)' build.sh
	shipped=$$(sha256sum < libhirsel_sqlite.a | cut -d' ' -f1)
	grep -q "$$shipped" hirsel.hdata
	HIRSEL=$(HIRSEL) LLVM_PREFIX=$(LLVM_PREFIX) HIRSEL_X86_64_SYSROOT=$(SYSROOT) sh build.sh --x86-64
	built=$$(sha256sum < libhirsel_sqlite.a | cut -d' ' -f1)
	sed -i -e "s/$$shipped/$$built/" -e 's/Workspace(members: \[/&"app", /' hirsel.hdata
	touch $@

$(SERVER): $(OUT)/sqlite.ok $(wildcard app/*)
	mkdir -p $(STAGE)/app
	cp app/* $(STAGE)/app/
	cd $(STAGE)
	$(HIRSEL) build app --release --local --offline -o $@.new
	mv $@.new $@

$(OUT)/challenge.ok: pins.json
	$(call checkout,$(call pin,.challenge.repository),$(call pin,.challenge.commit),$(CHALLENGE))
	bash $(CHALLENGE)/seed/make-seed.sh
	touch $@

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
