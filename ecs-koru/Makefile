HIRSEL ?= hirsel
CC ?= cc
OUT ?= target
TARGET_CPU ?= x86-64-v3
SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.PHONY: build check test

build:
	mkdir -p "$(OUT)"
	"$(HIRSEL)" build . --release --frozen --target-cpu "$(TARGET_CPU)" -o "$(OUT)/hirsel"
	$(CC) -O3 -march=$(TARGET_CPU) -ffp-contract=off -std=c17 -Wall -Wextra -Werror peer.c -o "$(OUT)/peer"

test:
	"$(HIRSEL)" test . --all --locked

check: build test
	@jq -e '(.rows|length) == 29 and ([.rows[].id]|unique|length) == 29' workload.json >/dev/null
	@jq -r '.rows[] | [.id, .checks.expect["/checksum"], .checks.expect["/work_count"]] | @tsv' workload.json | \
	while read -r id checksum work; do \
	  for engine in hirsel peer; do \
	    result=$$("$(OUT)/$$engine" "$$id"); \
	    jq -e --arg id "$$id" --argjson checksum "$$checksum" --argjson work "$$work" \
	      '.id == $$id and .checksum == $$checksum and .work_count == $$work and (.kernel_ns|type == "number" and . > 0)' \
	      <<<"$$result" >/dev/null || { echo "$$engine $$id mismatch $$result" >&2; exit 1; }; \
	    printf '%s %s\n' "$$engine" "$$result"; \
	  done; \
	done
