HIRSEL ?= hirsel
CC := gcc
CPU ?= 25
PAIR ?= 25,26
STEPS ?= 32
ROUNDS ?= 5
KV_HEADS ?= 2
PROMPT ?= Once upon a time
FP ?= target/fp.bin
Q8 ?= target/q.bin
TOKENIZER ?= target/tok.bin
MODES ?= fp q
SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
FLAGS := -O3 -march=native -ffp-contract=off -pthread

.PHONY: measure check test build stock
test:
	$(HIRSEL) test . --all --locked

measure check stock: build
	@taskset -c $(CPU) target/h generate $(KV_HEADS)
	@sha256sum $(TOKENIZER) $(foreach k,$(MODES),$(if $(filter fp,$k),$(FP),$(Q8)))
	@printf 'mode\tworkers\tround\ttokens\thirsel_ns\tc_ns\n' >target/results.tsv; \
	for r in $$(seq 0 $(if $(filter measure,$@),$(ROUNDS),0)); do \
	  for n in 1 2; do \
	    cpus=$(CPU); if (( n == 2 )); then cpus=$(PAIR); fi; \
	    for k in $(MODES); do \
	      file="$(FP)"; if [[ $$k == q ]]; then file="$(Q8)"; fi; \
	      args=("$$file" "$(TOKENIZER)" "$(PROMPT)" $(STEPS) $$n); \
	      h=$$(taskset -c $$cpus target/h "$${args[@]}"); \
	      c=$$(taskset -c $$cpus target/$$k$(if $(filter stock,$@),-stock) "$${args[@]}"); \
	      cmp target/h.out target/c.out; test "$${h% *}" = "$${c% *}"; \
	      if (( r == 0 )); then \
	        printf '%s %s %s\n' $$k $$n "$$(sha256sum target/h.out | cut -d' ' -f1)"; \
	        cp target/h.out target/$$k-$$n.ref; \
	      else \
	        cmp target/h.out target/$$k-$$n.ref; \
	        printf '%s\t%s\t%s\t%s\t%s\t%s\n' $$k $$n $$r "$${h% *}" "$${h##* }" "$${c##* }" >>target/results.tsv; \
	      fi; \
	    done; \
	  done; \
	done
	@awk -F '\t' 'NR==1 {print $$0 "\thirsel_tok_s\tc_tok_s\thirsel_ms_tok\tc_ms_tok"; next} {printf "%s\t%.2f\t%.2f\t%.5f\t%.5f\n",$$0,1e9*$$4/$$5,1e9*$$4/$$6,$$5/1e6/$$4,$$6/1e6/$$4}' target/results.tsv
	$(if $(filter check,$@),$(HIRSEL) test . --all --locked)

stock: target/fp-stock target/q-stock
build: target/fp target/q
	$(HIRSEL) build --offline --release . -o target/h

target/fp target/q target/fp-stock target/q-stock: peer.c upstream/run.c upstream/runq.c Makefile
	mkdir -p target
	$(CC) $(FLAGS) $(if $(findstring /q,$@),-DQ8) $(if $(findstring -stock,$@),-DSTOCK_MATH) peer.c -lm -o $@
