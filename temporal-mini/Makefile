SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.ONESHELL:
HIRSEL ?= hirsel
CC ?= cc
OUT ?= target
CFLAGS ?= -O3 -std=c17 -Wall -Wextra -Werror
.PHONY: build check

build: $(OUT)/hirsel $(OUT)/peer

$(OUT)/hirsel: frame.hirsel wal.hirsel main.hirsel hirsel.hdata hirsel.lock
	mkdir -p "$(OUT)"
	"$(HIRSEL)" build . --frozen --release --local -o "$@"

$(OUT)/peer: peer.c
	mkdir -p "$(OUT)"
	$(CC) $(CFLAGS) $< -lz -o "$@"

check: build
	@out="$(abspath $(OUT))"
	work=$$(mktemp -d "$$out/check.XXXXXXXX")
	trap 'rm -rf -- "$$work"' EXIT
	cd "$$work"
	for pair in 251:250 10000:250 10000:1000; do
		n=$${pair%:*}
		b=$${pair#*:}
		if [[ $$n == 251 ]]; then
			bytes=115075
			checksum=12776562938537529227
			digest=boundary.sha256
		else
			bytes=4635674
			checksum=16462073416123139251
			digest=full.sha256
		fi
		for mode in in-mem buffered fsync; do
			printf '{"mode":"%s","steps":3,"workflows":%s,"batch":%s,"replay":0,"events":%s,"wal_bytes":%s,"commits":%s,"checksum":%s}\n' \
				"$$mode" "$$n" "$$b" "$$((n * 8))" "$$bytes" "$$(((n + b - 1) / b))" "$$checksum" > expected
			for engine in hirsel peer; do
				"$$out/$$engine" "$$mode" "$$n" "$$b" > "$$engine.json"
				cmp expected "$$engine.json"
				if [[ $$mode == in-mem ]]; then
					test ! -e seq3.wal
				else
					sha256sum --check --quiet "$(CURDIR)/$$digest"
					mv seq3.wal "$$engine.wal"
				fi
			done
			if [[ $$mode != in-mem ]]; then
				cmp hirsel.wal peer.wal
				sha256sum hirsel.wal
			fi
			printf 'PASS %s\n' "$$(<expected)"
		done
	done
