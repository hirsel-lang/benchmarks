HIRSEL ?= hirsel
CC ?= cc
OUT ?= target
SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
CASES = simple-iter-f32 simple-iter-f64 simple-iter-1col-f32 simple-iter-1col-f64 simple-insert-f32 simple-insert-f64 heavy-compute-f32 heavy-compute-f64 fragmented-iter-f32 fragmented-iter-f64 add-remove-i32 add-remove-i64 rf-sweeps-1 rf-sweeps-2 rf-sweeps-4 rf-sweeps-8 rf-fused-1 rf-fused-2 rf-fused-4 rf-fused-8 rf-stripe-1 rf-stripe-2 rf-stripe-4 rf-stripe-8 layout-aos layout-soa sparse-mask sparse-index churn
.PHONY: test build check measure

test:
	$(HIRSEL) test . --all --locked
build: $(OUT)/hirsel $(OUT)/peer
$(OUT)/hirsel: main.hirsel columns.hirsel matrix.hirsel controls.hirsel laws.hirsel hirsel.hdata hirsel.lock
	mkdir -p $(OUT)
	$(HIRSEL) build . --release --locked --offline -o $@
$(OUT)/peer: peer.c
	mkdir -p $(OUT)
	$(CC) -O3 -march=native -std=c17 -Wall -Wextra -Werror $< -o $@
check: build test
	@for c in $(CASES); do \
	 h=$$($(OUT)/hirsel $$c); p=$$($(OUT)/peer $$c); \
	 test "$$(printf '%s' "$$h" | jq -r .checksum)" = "$$(printf '%s' "$$p" | jq -r .checksum)"; \
	 test "$$(printf '%s' "$$h" | jq -r .work_count)" = "$$(printf '%s' "$$p" | jq -r .work_count)"; \
	 test "$$(printf '%s' "$$h" | jq -r .kernel_ns)" -gt 0; \
	 printf '%s %s\n' "$$c" "$$h"; \
done
measure: check
	@for c in $(CASES); do for e in hirsel peer; do /usr/bin/time -f "$$c $$e %e sec %M KiB" $(OUT)/$$e $$c >/dev/null; done; done
