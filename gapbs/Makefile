HIRSEL ?= hirsel
CXX ?= g++
CPU ?= 25
PAIR ?= 25,26
SCALE ?= 13
ROUNDS ?= 5
export OMP_NUM_THREADS := 1
export OMP_DYNAMIC := FALSE
SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c

.PHONY: measure check test build
test:
	$(HIRSEL) test . --all --locked

measure check: build
	@taskset -c $(CPU) target/h generate $(SCALE)
	@taskset -c $(CPU) target/c generate 1 -g $(SCALE) >target/build.log
	@cmp target/graph target/peer.graph
	@sha256sum target/graph
	@printf 'kernel\tworkers\tround\thirsel_ns\tcpp_ns\n' >target/results.tsv; \
	for r in $$(seq 0 $(if $(filter measure,$@),$(ROUNDS),0)); do \
	  for n in 1 2; do \
	    cpus=$(CPU); if (( n == 2 )); then cpus=$(PAIR); fi; \
	    for k in bfs pr cc sssp tc; do \
	      h=$$(taskset -c $$cpus target/h $$k $$n); \
	      c=$$(taskset -c $$cpus target/c $$k $$n -g $(SCALE) | tail -1); \
	      cmp target/h.out target/c.out; test "$${h% *}" = "$${c% *}"; \
	      if (( r == 0 )); then \
	        printf '%s %s\n' "$${h% *}" "$$(sha256sum target/h.out | cut -d' ' -f1)"; \
	        cp target/h.out target/$$k-$$n.ref; \
	      else \
	        cmp target/h.out target/$$k-$$n.ref; \
	        printf '%s\t%s\t%s\t%s\t%s\n' $$k $$n $$r "$${h##* }" "$${c##* }" >>target/results.tsv; \
	      fi; \
	    done; \
	  done; \
	done
	@tail -n +1 target/results.tsv
	$(if $(filter check,$@),$(HIRSEL) test . --all --locked)

build: target/c
	$(HIRSEL) build --offline --release . -o target/h

target/c: peer.cc $(wildcard upstream/*.cc upstream/*.h) Makefile
	mkdir -p target
	$(CXX) -O3 -march=native -ffp-contract=off -std=c++17 -pthread -fopenmp peer.cc -o $@
