SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.ONESHELL:
HIRSEL ?= hirsel
OUT ?= target
CASES := $(shell cut -d' ' -f1 oracles.txt)

.PHONY: build check
build: $(OUT)/hirsel $(addprefix $(OUT)/c/,$(CASES))

$(OUT)/hirsel: main.hirsel hirsel.hdata hirsel.lock Makefile
	mkdir -p "$(OUT)"
	$(HIRSEL) build . --locked --release -o "$@"

$(OUT)/c/%: reference/%.c reference/bench_seed.h Makefile
	mkdir -p "$(OUT)/c"
	gcc -std=c11 -O3 -Wall -Wextra "$<" -o "$@"

check: build
	@$(HIRSEL) test . --locked --all
	while read -r name expected; do
	    printf '%s\n' "$$expected" > "$(OUT)/expected"
	    "$(OUT)/hirsel" "$$name" > "$(OUT)/actual"
	    cmp "$(OUT)/expected" "$(OUT)/actual"
	    "$(OUT)/c/$$name" > "$(OUT)/actual"
	    cmp "$(OUT)/expected" "$(OUT)/actual"
	    printf 'PASS %s %s\n' "$$name" "$$expected"
	done < oracles.txt
