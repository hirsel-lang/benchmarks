SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.ONESHELL:
HIRSEL ?= hirsel
RUSTC ?= rustc
OUT ?= target
CASES := $(shell cut -d' ' -f1 oracles.txt)

.PHONY: build check
build: $(OUT)/hirsel $(OUT)/rust $(addprefix $(OUT)/c/,$(CASES))

$(OUT)/hirsel: main.hirsel hirsel.hdata hirsel.lock Makefile
	mkdir -p "$(OUT)"
	$(HIRSEL) build . --locked --release -o "$@"

$(OUT)/c/%: reference/%.c reference/bench_seed.h Makefile
	mkdir -p "$(OUT)/c"
	gcc -std=c11 -O3 -Wall -Wextra "$<" -o "$@"

$(OUT)/rust: peer.rs Makefile
	mkdir -p "$(OUT)"
	"$(RUSTC)" --edition=2021 -O -C codegen-units=1 -C panic=abort "$<" -o "$@"

check: build
	@$(HIRSEL) test . --locked
	while read -r name expected; do
	    printf '%s\n' "$$expected" > "$(OUT)/expected"
	    for engine in hirsel rust; do
	        "$(OUT)/$$engine" "$$name" > "$(OUT)/actual"
	        cmp "$(OUT)/expected" "$(OUT)/actual"
	    done
	    "$(OUT)/c/$$name" > "$(OUT)/actual"
	    cmp "$(OUT)/expected" "$(OUT)/actual"
	    printf 'PASS %s %s\n' "$$name" "$$expected"
	done < oracles.txt
	for engine in hirsel rust; do
	    for args in '' 'unknown' 'fib extra'; do
	        rc=0
	        "$(OUT)/$$engine" $$args > "$(OUT)/actual" || rc=$$?
	        test "$$rc" = 2 && test ! -s "$(OUT)/actual" || exit 1
	    done
	done
