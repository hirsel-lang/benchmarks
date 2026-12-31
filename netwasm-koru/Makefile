HIRSEL ?= hirsel
OUT ?= target
TARGET_CPU ?= x86-64-v3
SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.PHONY: build check

build:
	mkdir -p "$(OUT)"
	"$(HIRSEL)" build . --release --frozen --target-cpu "$(TARGET_CPU)" -o "$(OUT)/hirsel"
	gcc -O3 -march=$(TARGET_CPU) -ffp-contract=off -std=c17 -Wall -Wextra -Werror peer.c -lm -o "$(OUT)/peer"

check: build
	"$(HIRSEL)" test . --locked
	@jq -e '([.rows[].id]|sort) == ["crc32", "nbody", "sort"]' workload.json >/dev/null
	@jq -r '.rows[] | [.id, .checks.expect["/checksum"], .checks.expect["/work_count"]] | @tsv' workload.json | \
	while read -r id checksum work; do \
	  for engine in hirsel peer; do \
	    record=$$("$(OUT)/$$engine" "$$id"); \
	    jq -se --arg id "$$id" --arg answer "$$checksum" --argjson work "$$work" \
	      'length == 1 and (.[0] | .id == $$id and .checksum == $$answer and .work_count == $$work and .live == true and (.kernel_ns|type == "number" and . > 0))' \
	      <<<"$$record" >/dev/null || { echo "$$engine $$id mismatch $$record" >&2; exit 1; }; \
	    echo "$$engine $$record"; \
	  done; \
	done
