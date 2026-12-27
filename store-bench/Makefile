# Build on the staging host, outside the measured windows. The suite's pinned
# engines use their own toolchains. target/judge is the current Direct build.
export HIRSEL_MAX_JOBS := 2
.NOTPARALLEL:
.DELETE_ON_ERROR:
.DEFAULT_GOAL := help
MANIFEST := $(CURDIR)/datasets/MANIFEST.json
JUDGE := $(abspath ../target/judge)
BUILD := $(abspath $(or $(STORE_BENCH_BUILD),/tmp/store-bench-build))
DATA := $(abspath $(or $(STORE_BENCH_DATA),/workspace/tmp/store-bench-data))
VECTOR_DATA := $(abspath $(or $(STORE_BENCH_DATA),data))/vector
TARGET := $(BUILD)/cargo-target
SCALE ?= 1
export SCALE
pin = $(shell jq -er '.$(1)' "$(MANIFEST)")
HIRSEL ?= $(call pin,hirsel.toolchain)
HIRSEL_S4 ?= $(call pin,hirsel_s4.toolchain)
REDB = $(call pin,peers.redb.path)
BENCH = $(if $(filter 1,$(SCALE)),$(REDB)/crates/redb-bench,$(BUILD)/redb-bench-s$(SCALE))
COMPARE = $(BUILD)/redb-compare-s$(SCALE)
K2 := $(BUILD)/keynote2
SDK := $(BUILD)/keynote2-sdk
K2_SRC := $(CURDIR)/engines/keynote2
K2_REPO = $(call pin,peers.keynote2.path)
K2_PIN = $(call pin,peers.keynote2.commit)
VEC := $(CURDIR)/build/vector
TT := $(CURDIR)/build/turso-tatp
export LC_ALL := C

.PHONY: help all probe model peers hirsel ycsb oltp tatp postgres tigerbeetle bm25 vector \
        check-redb check-ycsb check-turso_tatp check-keynote2 keynote2 keynote2-hirsel keynote2-layered
help:
	@echo 'make all | probe | model | peers [SCALE=N] | hirsel | ycsb | oltp | tatp | postgres | tigerbeetle | bm25 | vector | keynote2 | keynote2-hirsel | keynote2-layered | keynote2-arm | native-hirsel | native-spacetimedb'
all: probe model peers hirsel ycsb oltp bm25 vector keynote2

check-redb check-ycsb check-turso_tatp check-keynote2: check-%:
	@set -eu; root=$$(jq -er '.peers["$*"].path' "$(MANIFEST)"); \
	cd "$$root"; head=$$(git rev-parse HEAD); \
	dirty=$$(git status --porcelain $(if $(filter keynote2,$*),-- templates/keynote-2/)); \
	test -z "$$dirty" || { echo "dirty $* clone: $$dirty" >&2; exit 1; }; \
	"$(JUDGE)" peer "$*" "$$head" < "$(MANIFEST)"

probe:
	@mkdir -p "$(BUILD)/bin"
	$(CC) -O2 -Wall -o "$(BUILD)/bin/fdatasync-probe" tools/fdatasync_probe.c

model:
	cargo build --release --manifest-path engines/model/Cargo.toml --target-dir "$(TARGET)/model"

peers: check-redb
	@case "$$SCALE" in ''|0*|*[!0-9]*) echo "invalid SCALE" >&2; exit 1;; esac
	mkdir -p "$(COMPARE)/src"
ifneq ($(SCALE),1)
	rm -rf -- "$(BENCH)"
	cp -R "$(REDB)/crates/redb-bench" "$(BENCH)"
	"$(JUDGE)" redb-scale "$$SCALE" < "$(REDB)/crates/redb-bench/src/lib.rs" > "$(BENCH)/src/lib.rs"
	sed -E -i -e '/^(rust-version|license|homepage|repository|authors)\.workspace = true$$/d' \
	    -e 's/edition.workspace = true/edition = "2024"/' -e 's|path = "../.."|path = "$(REDB)"|' "$(BENCH)/Cargo.toml"
	printf '\n[workspace]\n' >> "$(BENCH)/Cargo.toml"
endif
	sed -e 's|@REDB_BENCH@|$(BENCH)|g' -e 's|@REDB@|$(REDB)|g' engines/redb-compare/Cargo.toml.in > "$(COMPARE)/Cargo.toml"
	cp engines/redb-compare/src/main.rs engines/redb-compare/src/witness.rs "$(COMPARE)/src/"
	cp "$(REDB)/crates/redb-bench-compare/benches/common/mod.rs" "$(COMPARE)/src/common.rs"
	cp engines/redb-compare/Cargo.lock "$(COMPARE)/"
	cargo build --locked --release --manifest-path "$(COMPARE)/Cargo.toml" --target-dir "$(TARGET)/s$(SCALE)"

# $(1) engine, $(2) output root, $(3) toolchain, $(4) build arguments. RELOCK=1 builds with that
# toolchain's own library packages in place of the locked ones.
define driver
	mkdir -p "$(2)/bin"
	rm -rf -- "$(2)/hirsel-$(1)"
	cp -R engines/hirsel/$(1) "$(2)/hirsel-$(1)"
	compiler=$$(command -v "$(3)" | xargs -r realpath) && cd "$(2)" && \
	    $(if $(RELOCK),"$$compiler" lock "hirsel-$(1)" --offline &&) "$$compiler" build "hirsel-$(1)" --locked --release -o "bin/hirsel-$(subst _,-,$(1))" $(4)
endef

CLI = --grant Clock --grant Random --grant Tasks --grant Stdout
PLACE = --grant Clock --grant Random --grant Tasks --grant Process --grant Stderr
hirsel:
	mkdir -p "$(DATA)/hirsel"
	$(call driver,redb_parity,$(BUILD),$(HIRSEL),--dir "$(DATA)/hirsel" --set build.root_limit=2147483648 $(CLI))
	$(call driver,verify_place,$(BUILD),$(HIRSEL),)

ycsb: check-ycsb
oltp: tatp
ycsb oltp: check-redb
	rm -rf -- "$(PROJECT)"
	mkdir -p "$(PROJECT)" "$(DATA)/$@"
	cp -R engines/$@/src engines/$@/Cargo.lock "$(PROJECT)/"
	sed 's|@REDB@|$(REDB)|g' engines/$@/Cargo.toml.in > "$(PROJECT)/Cargo.toml"
	@if test "$@" = oltp; then mkdir -p build/ycsb/src; cp engines/ycsb/src/trace.rs build/ycsb/src/; fi
	cargo build --locked --release --manifest-path "$(PROJECT)/Cargo.toml" --target-dir "$(TARGET)/ycsb"
	$(call driver,$@,$(BUILD),$(HIRSEL),--dir "$(DATA)/$@" --set build.root_limit=2147483648 $(CLI))
ycsb: PROJECT := $(BUILD)/ycsb
oltp: PROJECT := $(CURDIR)/build/oltp-rust

tatp: check-turso_tatp
	test -d "$(TT)" || git clone --shared --no-checkout "$(call pin,peers.turso_tatp.path)" "$(TT)"
	git -C "$(TT)" checkout --detach "$(call pin,peers.turso_tatp.commit)"
	git -C "$(TT)" restore -- perf/tatp/main.rs perf/tatp/Cargo.toml
	git -C "$(TT)" apply --unidiff-zero "$(CURDIR)/engines/turso-tatp/upstream.patch"
	cp engines/turso-tatp/adapter.rs engines/turso-tatp/export.rs engines/turso-tatp/hirsel_engine.rs "$(TT)/perf/tatp/"
	printf '\n[[bin]]\nname = "tatp-export"\npath = "export.rs"\n' >> "$(TT)/perf/tatp/Cargo.toml"
	cargo build --locked --release --target-dir build/turso-target --manifest-path "$(TT)/perf/tatp/Cargo.toml" --bins

# The pinned image's server, client and libraries as plain files, so the measured host needs no
# Docker. The C library must match the loader, so it stays the host's.
postgres:
	mkdir "$(BUILD)/postgres"
	docker run --rm -i --network none --entrypoint sh "$(call pin,peers.postgres.image_id)" -es \
	    < tools/postgres_files.sh > "$(BUILD)/postgres/image.tar"
	tar -xf "$(BUILD)/postgres/image.tar" -C "$(BUILD)/postgres"
	printf '%s' "$(call pin,peers.postgres.image_id)" > "$(BUILD)/postgres/image-id"

tigerbeetle:
	@set -eu; release=$$(jq -er .peers.tigerbeetle.release "$(MANIFEST)"); \
	archive=$$(jq -er '.peers.tigerbeetle.url | split("/") | last' "$(MANIFEST)"); \
	mkdir -p "build/tigerbeetle/$$release"; cd "build/tigerbeetle/$$release"; \
	test -f "$$archive" || gh release download "$$release" --repo tigerbeetle/tigerbeetle --pattern "$$archive"; \
	printf '%s  %s\n' "$(call pin,peers.tigerbeetle.archive_sha256)" "$$archive" | sha256sum -c -; \
	tmp=$$(mktemp .binary.XXXXXXXX); trap 'rm -f -- "$$tmp"' EXIT; \
	unzip -p "$$archive" tigerbeetle > "$$tmp"; \
	printf '%s  %s\n' "$(call pin,peers.tigerbeetle.sha256)" "$$tmp" | sha256sum -c -; \
	chmod 755 "$$tmp"; mv -fT "$$tmp" tigerbeetle

bm25:
	cargo build --release --locked --workspace --all-targets --manifest-path engines/bm25/Cargo.toml --target-dir "$(TARGET)/bm25"
	mkdir -p "$(BUILD)/bin" "$(DATA)/bm25"
	cp -p "$(TARGET)/bm25/release/store-bench-bm25" "$(BUILD)/bin/"
	$(call driver,bm25,$(BUILD),$(HIRSEL),--dir "$(DATA)/bm25" --set build.root_limit=25769803776 $(CLI))

vector:
	mkdir -p "$(VECTOR_DATA)"
	$(call driver,vector,$(VEC),$(HIRSEL),--dir "$(VECTOR_DATA)" --set build.root_limit=25769803776 $(CLI))

# Both the profiler and the staging target consume the same detached image proof.
.PHONY: image
export IMAGE
image:
	@set -eu; test -n "$$IMAGE"; exe=$$(realpath -e -- "$$IMAGE"); \
	notes=$$(readelf -n "$$exe"); id=$$(printf '%s\n' "$$notes" | sed -n 's/^.*Build ID: \([0-9a-f]*\).*/\1/p' | head -1); \
	parent=$$(dirname "$$exe"); digest=; debug=; proof=null; \
	if test -n "$$id"; then \
	    rel=".build-id/$$(printf %.2s "$$id")/$$(echo "$$id" | cut -c3-).debug"; \
	    for root in "$$parent" /usr/lib/debug; do if test -f "$$root/$$rel"; then debug="$$root/$$rel"; break; fi; done; \
	else \
	    digest=$$("$(JUDGE)" image-digest < "$$exe"); \
	    if test -f "$$parent/.hirsel-debug/$$digest.debug"; then debug="$$parent/.hirsel-debug/$$digest.debug"; fi; \
	fi; \
	if test -n "$$debug"; then \
	    notes=$$(readelf -n "$$debug"); \
	    if test -n "$$id"; then \
	        found=$$(printf '%s\n' "$$notes" | sed -n 's/^.*Build ID: \([0-9a-f]*\).*/\1/p' | head -1); test "$$found" = "$$id"; \
	    else \
	        found=$$(printf '%s\n' "$$notes" | awk '/Displaying notes found in:/{p=($$NF==".note.hirsel.image-digest")} p && /description data:/ {sub(/.*description data:/,"");gsub(/ /,"");print;exit}'); test "$$found" = "$$digest"; \
	    fi; \
	    hash=$$(sha256sum < "$$debug"); proof=$$(jq -n --arg path "$$debug" --arg sha "$$(echo "$$hash"|cut -c1-64)" '{path:$$path,sha256:$$sha}'); \
	fi; \
	hash=$$(sha256sum < "$$exe"); \
	jq -n --arg exe "$$exe" --arg sha "$$(echo "$$hash"|cut -c1-64)" --arg id "$$id" --arg digest "$$digest" --argjson proof "$$proof" \
	    'def nullable: if .=="" then null else . end; {executable:$$exe,sha256:$$sha,build_id:($$id|nullable),hirsel_image_digest:($$digest|nullable),debug:$$proof}'

.PHONY: stage-keynote2 stage-layered stage-full dedicated
dedicated:
	@test -n "$(STORE_BENCH_BUILD)" && test -n "$(STORE_BENCH_DATA)" || { echo "keynote2-layered requires dedicated STORE_BENCH_BUILD and STORE_BENCH_DATA" >&2; exit 1; }

keynote2: stage-full
keynote2-hirsel: stage-keynote2
keynote2-layered: dedicated stage-layered
keynote2-layered: PORT := 44110
PORT ?= 4110
stage-keynote2: check-keynote2
	mkdir -p "$(DATA)/keynote2/hirsel"
	$(call driver,keynote2,$(BUILD),$(HIRSEL_S4),--dir "$(DATA)/keynote2/hirsel" --set build.root_limit=8589934592 --set place.n_place=1048576 $(PLACE) --grant Telemetry --grant 'Net=Listen 127.0.0.1/32 $(PORT)-$(PORT)')
	@$(MAKE) --no-print-directory image IMAGE="$(BUILD)/bin/hirsel-keynote2" > "$(BUILD)/keynote2-place.json"
	rm -rf -- "$(SDK)"
	"$(HIRSEL_S4)" sdk ts "$(BUILD)/bin/hirsel-keynote2" --output "$(SDK)/main"
	test -f "$(SDK)/client/live.js"
	rm -rf -- "$(K2)"
	mkdir -p "$(K2)"
	git -C "$(K2_REPO)" archive --output="$(BUILD)/keynote2.tar" "$(K2_PIN)" templates/keynote-2/
	tar -xf "$(BUILD)/keynote2.tar" --strip-components=2 -C "$(K2)"
	rm "$(BUILD)/keynote2.tar"
	@set -e; for patch in "$(K2_SRC)"/patches/*.patch; do git -C "$(K2)" apply --whitespace=nowarn -p1 "$$patch"; done
	cp "$(K2_SRC)/package-lock.json" "$(K2)/"
	cd "$(K2)" && npm ci --no-audit --no-fund

stage-full: stage-keynote2
	cp "$(K2_SRC)/convex-app-package-lock.json" "$(K2)/convex-app/package-lock.json"
	cd "$(K2)/convex-app" && npm ci --no-audit --no-fund
	rm -rf -- "$(K2)/spacetimedb"
	python3 -B tools/keynote2_stdb.py

stage-layered: stage-keynote2
	git -C "$(K2)" apply -p1 "$(K2_SRC)/layered/runner.patch"
	cp "$(K2_SRC)"/layered/*.mjs "$(K2)/src/"
	mkdir -p "$(BUILD)/native-src/src"
	cp "$(K2_SRC)"/layered/native/Cargo.toml "$(K2_SRC)"/layered/native/Cargo.lock "$(BUILD)/native-src/"
	cp "$(K2_SRC)/layered/native/src/main.rs" "$(BUILD)/native-src/src/"
	@set -e; for f in codec.rs codec_embed.rs; do \
	    git -C "$(call pin,hirsel_s4.repo)" show "$(call pin,hirsel_s4.commit):crates/hirsel-core-rt/src/embed/$$f" > "$(BUILD)/native-src/src/$$f"; \
	done
	cd "$(BUILD)/native-src" && rustup run 1.99.0 cargo build --locked --release -j 2
	install -m 755 "$(BUILD)/native-src/target/release/keynote2-native" "$(BUILD)/bin/keynote2-native"
	jq --arg store "$(DATA)/keynote2/hirsel" '{store:$$store,place:.hirsel_s4.commit,sdk:.hirsel_s4.client_commit,upstream:.peers.keynote2.commit,native_codec:.hirsel_s4.commit}' "$(MANIFEST)" > "$(BUILD)/keynote2-layered.json"

# Isolated diagnostic arms use the selected Direct kit for both compilation and SDK generation.
DIRECT ?= hirsel
CLI_PATH = $(shell command -v "$(DIRECT)" | xargs -r realpath)
ARM ?= fair
NATIVE := engines/keynote2/sdk-native
STDB := $(BUILD)/keynote2-stdb
export OUT ARM STORE PLACE_BIN KERNEL_REPO KERNEL_REV
.PHONY: keynote2-arm native-hirsel native-spacetimedb stage-native-hirsel stage-native-spacetimedb
keynote2-arm:
	@test -n "$$OUT" && test -n "$$STORE" && test ! -e "$$OUT" || { echo "set STORE and a fresh OUT" >&2; exit 1; }
	@case "$$ARM" in fair|send-once) ;; *) echo "unknown ARM" >&2; exit 1;; esac
	mkdir -p "$$OUT/stage" "$$OUT/build/bin" "$$STORE"
	cp engines/hirsel/keynote2/hirsel.hdata "$$OUT/stage/hirsel.hdata"
	cp engines/hirsel/keynote2/hirsel.lock "$$OUT/stage/"
	"$(JUDGE)" keynote-arm "$$ARM" < engines/hirsel/keynote2/main.hirsel > "$$OUT/stage/main.hirsel"
	store=$$(realpath "$$STORE") && cd "$$OUT" && "$(CLI_PATH)" build stage --frozen --release -o build/bin/hirsel-keynote2 \
	    --dir "$$store" --set build.root_limit=8589934592 --set place.n_place=1048576 \
	    $(PLACE) --grant Telemetry --grant 'Net=Listen 127.0.0.1/32 4110-4110'
	cd "$$OUT" && "$(CLI_PATH)" sdk ts build/bin/hirsel-keynote2 -o build/keynote2-sdk/main
	@set -eu; version=$$("$(DIRECT)" --version); \
	jq -n --arg arm "$$ARM" --arg compiler "$$version" --arg store "$$STORE" \
	    '{arm:$$arm,compiler:$$compiler,store:$$store}' > "$$OUT/arm.json"

stage-native-hirsel stage-native-spacetimedb: stage-native-%:
	@test -n "$$OUT" && test ! -e "$$OUT" || { echo "choose a fresh OUT" >&2; exit 1; }
	@set -eu; mkdir -p "$$OUT"; tar --exclude=target -cf "$$OUT/source.tar" -C "$(NATIVE)" ops "$*"
	tar -xf "$$OUT/source.tar" -C "$$OUT"
	rm "$$OUT/source.tar"

.PHONY: sdk-hirsel sdk-spacetimedb
sdk-hirsel: stage-native-hirsel
	@test -n "$$PLACE_BIN" && test -n "$$KERNEL_REPO" && test -n "$$KERNEL_REV" || { echo "set PLACE_BIN, KERNEL_REPO and KERNEL_REV" >&2; exit 1; }
	place=$$(realpath -e "$$PLACE_BIN") && cd "$$OUT" && "$(CLI_PATH)" sdk rust-remote "$$place" -o gen/keynote2_place
	@set -eu; set -- "$$OUT"/gen/hirsel-client-*; test "$$#" = 1 && test -d "$$1" || exit 1; \
	kernel=$$(basename "$$1"); cp -R "$$OUT/gen/keynote2_place" "$$OUT/keynote2_place"; \
	file="$$OUT/keynote2_place/Cargo.toml"; test "$$(grep -oF "path = \"../$$kernel\"" "$$file" | wc -l)" = 1; \
	sed -i "s|path = \"../$$kernel\"|path = \"../hirsel-client\"|" "$$file"; \
	cp -R "$$1" "$$OUT/hirsel-client"; rm -rf -- "$$OUT/hirsel-client/src"; \
	rev=$$(git -C "$$KERNEL_REPO" rev-parse --verify "$$KERNEL_REV^{commit}"); \
	git -C "$$KERNEL_REPO" archive --output="$$(realpath "$$OUT")/kernel.tar" "$$rev" crates/hirsel-client/src; \
	tar -xf "$$OUT/kernel.tar" --strip-components=2 -C "$$OUT/hirsel-client"; \
	cmp "$$OUT/hirsel-client/src/protocol.rs" "$$1/src/protocol.rs"; \
	printf '%s\n' "$$rev" > "$$OUT/kernel-rev"

native-hirsel: sdk-hirsel
	cargo build --locked --release --manifest-path "$$OUT/hirsel/Cargo.toml" --target-dir "$$OUT/target"
	@set -eu; kernel=$$(basename "$$OUT"/gen/hirsel-client-*); \
	place=$$(sha256sum < "$$PLACE_BIN"); binary=$$(sha256sum < "$$OUT/target/release/keynote2-hirsel"); \
	(cd "$$OUT/hirsel-client/src" && sha256sum -- *) > "$$OUT/kernel-files"; \
	jq -Rn --arg path "$$(realpath "$$PLACE_BIN")" --arg place "$$(echo "$$place" | cut -c1-64)" \
	    --arg rev "$$(cat "$$OUT/kernel-rev")" --arg kernel "$$kernel" --arg binary "$$(echo "$$binary" | cut -c1-64)" \
	    '{driver:"hirsel",place:{path:$$path,sha256:$$place},kernel_commit:$$rev,kernel_src:([inputs | {key:.[66:],value:.[0:64]}]|from_entries),emitted_kernel:$$kernel,binary_sha256:$$binary}' \
	    < "$$OUT/kernel-files" > "$$OUT/build.json"
	@cat "$$OUT/build.json"

sdk-spacetimedb: stage-native-spacetimedb
	cp -R "$(STDB)/bindings-rust" "$$OUT/spacetimedb/src/module_bindings"
	@set -eu; expected=$$(jq -er .bindings.rust "$(STDB)/module.json"); \
	found=$$(cd "$$OUT/spacetimedb/src/module_bindings" && "$(JUDGE)" tree-digest); \
	test "$$found" = "$$expected" || { echo "bindings differ from the attested module" >&2; exit 1; }

native-spacetimedb: sdk-spacetimedb
	cargo build --locked --release --manifest-path "$$OUT/spacetimedb/Cargo.toml" --target-dir "$$OUT/target"
	@set -eu; hash=$$(sha256sum < "$$OUT/target/release/keynote2-spacetimedb"); \
	jq --arg sha "$$(echo "$$hash" | cut -c1-64)" \
	    '{driver:"spacetimedb",sdk:"spacetimedb-sdk 2.16.3",bindings_rust:.bindings.rust,program_hash,binary_sha256:$$sha}' "$(STDB)/module.json" > "$$OUT/build.json"
	@cat "$$OUT/build.json"
