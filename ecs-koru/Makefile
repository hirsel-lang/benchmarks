HIRSEL ?= hirsel
CC ?= cc
RUSTC ?= rustc
OUT ?= target
TARGET_CPU ?= x86-64-v3
ENGINES := hirsel peer rust
SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.PHONY: build check test

build:
	mkdir -p "$(OUT)"
	"$(HIRSEL)" build . --release --frozen --target-cpu "$(TARGET_CPU)" -o "$(OUT)/hirsel"
	$(CC) -O3 -march=$(TARGET_CPU) -ffp-contract=off -std=c17 -Wall -Wextra -Werror peer.c -o "$(OUT)/peer"
	$(RUSTC) --edition=2021 -O -C target-cpu=$(TARGET_CPU) -C codegen-units=1 -C panic=abort -D warnings peer.rs -o "$(OUT)/rust"

test:
	"$(HIRSEL)" test . --all --locked

check: build test
	@jq -e '(.rows|length) == 29 and ([.rows[].id]|unique|length) == 29' workload.json >/dev/null
	@reject() { \
	  local answer code=0; \
	  answer=$$("$(OUT)/$$engine" "$$@" 2>/dev/null) || code=$$?; \
	  [[ -z "$$answer" && "$$code" -gt 0 && "$$code" -lt 128 ]] || { echo "$$engine accepted or crashed on: $$*" >&2; exit 1; }; \
	}; \
	for engine in $(ENGINES); do \
	  reject; reject churn extra; reject unknown; reject rf-fused-3; reject rf-stripe-01; \
	done
	@jq -r '.rows[] | [.id, .checks.expect["/checksum"], .checks.expect["/work_count"]] | @tsv' workload.json | \
	while read -r id checksum work; do \
	  for engine in $(ENGINES); do \
	    result=$$("$(OUT)/$$engine" "$$id"); \
	    jq -e --arg id "$$id" --argjson checksum "$$checksum" --argjson work "$$work" \
	      '.id == $$id and .checksum == $$checksum and .work_count == $$work and (.kernel_ns|type == "number" and . > 0)' \
	      <<<"$$result" >/dev/null || { echo "$$engine $$id mismatch $$result" >&2; exit 1; }; \
	    printf '%s %s\n' "$$engine" "$$result"; \
	  done; \
	done
