SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.ONESHELL:
OUT ?= target
HIRSEL ?= hirsel
GO ?= $(shell command -v go || echo "$(HOME)/.local/go/bin/go")
RUSTC ?= rustc
engines := hirsel go rust
.PHONY: build check rust
build: rust
	mkdir -p "$(OUT)"
	cp hirsel.hdata hirsel.lock main.hirsel laws.hirsel "$(OUT)/"
	(cd "$(OUT)" && "$(HIRSEL)" build . --locked --release -o hirsel)
	"$(GO)" build -trimpath -o "$(OUT)/go" peer.go
	"$(OUT)/go" prepare > "$(OUT)/payload.json"
	(cd "$(OUT)" && echo '3e902759134b5aea659e3c8204569a7fd767aaf81e6aa6afe8815b2c10f4c156  payload.json' | sha256sum -c -)
	for engine in $(engines); do
		program="$(OUT)/$$engine"
		for item in empty:0 nested:3 escaped:1; do
			path=data/$${item%:*}.json
			expect=$$(printf '{"answer":%s,"work":%s}' "$${item#*:}" "$$(wc -c < "$$path")")
			test "$$("$$program" json-count "$$path")" = "$$expect"
		done
		for file in bad-tail invalid object; do
			rc=0
			"$$program" json-count "data/$$file.json" > "$(OUT)/reject.out" 2> "$(OUT)/reject.err" || rc=$$?
			test $$rc -eq 1 && test ! -s "$(OUT)/reject.out" && grep -q 'invalid' "$(OUT)/reject.err" || exit 1
		done
		echo "$$engine matched three array fixtures and rejected three invalid inputs"
	done
check: build
	cd "$(OUT)"
	for engine in $(engines); do
		while read -r row answer work; do
			extra=()
			if [[ $$row == json-count ]]; then extra=(payload.json); fi
			result=$$("./$$engine" "$$row" "$${extra[@]}")
			echo "$$engine $$row $$result"
			test "$$result" = "$$(printf '{"answer":%s,"work":%s}' "$$answer" "$$work")"
		done < "$(CURDIR)/expected.txt"
	done

rust:
	mkdir -p "$(OUT)/rust-deps"
	cd "$(OUT)/rust-deps"
	declare -A sources
	while read -r hash file; do
		name=$${file%-*}
		if ! printf '%s  %s\n' "$$hash" "$$file" | sha256sum --status -c -; then
			cp "$$HOME"/.cargo/registry/cache/index.crates.io-*/"$$file" . 2>/dev/null || \
			  curl -fsSL --retry 3 "https://static.crates.io/crates/$$name/$$file" -o "$$file"
		fi
		printf '%s  %s\n' "$$hash" "$$file" | sha256sum --quiet -c -
		tar -xzf "$$file"
		sources[$$name]=$${file%.crate}
	done < "$(CURDIR)/rust-sources.sha256"
	flags=(--edition=2021 -C opt-level=3 -C codegen-units=1 -L dependency=.)
	build_rust_library() {
		local name=$$1
		shift
		"$(RUSTC)" "$${flags[@]}" --crate-type rlib --crate-name "$$name" \
		  "$${sources[$$name]}/src/lib.rs" -o "lib$$name.rlib" "$$@"
	}
	build_rust_library itoa
	build_rust_library memchr --cfg 'feature="std"' --cfg 'feature="alloc"'
	build_rust_library zmij
	export OUT_DIR="$$PWD" RUSTC="$(RUSTC)" TARGET=$$("$(RUSTC)" -vV | awk '/^host:/ { print $$2 }')
	"$(RUSTC)" --edition=2021 "$${sources[serde_core]}/build.rs" -o serde-core-build
	CARGO_PKG_VERSION_PATCH=$${sources[serde_core]##*.} ./serde-core-build >/dev/null
	build_rust_library serde_core --cfg 'feature="result"' --cfg 'feature="std"'
	build_rust_library serde_json --cfg 'feature="default"' --cfg 'feature="std"' --cfg 'fast_arithmetic="64"' \
	  --extern itoa=libitoa.rlib --extern memchr=libmemchr.rlib \
	  --extern serde_core=libserde_core.rlib --extern zmij=libzmij.rlib
	"$(RUSTC)" "$${flags[@]}" -C lto=thin --extern serde_json=libserde_json.rlib "$(CURDIR)/peer.rs" -o ../rust
