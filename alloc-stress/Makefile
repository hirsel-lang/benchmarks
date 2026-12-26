HIRSEL ?= hirsel
FIRST_CPU ?= 16
.ONESHELL:
.SHELLFLAGS := -eu -c
.PHONY: build test check bench
build: target/hirsel target/c target/rust

test:
	$(HIRSEL) test . --all --locked --grant Tasks --grant Cores=4

target/hirsel: main.hirsel hirsel.hdata hirsel.lock
	mkdir -p target
	$(HIRSEL) build . --release -o $@

target/c: peer.c
	mkdir -p target
	$(CC) -O3 -march=native -pthread -Wall -Wextra $< -o $@

target/rust: peer.rs Cargo.toml Cargo.lock
	cargo build --locked --release
	cp target/release/alloc-peer $@

check: test build
	@for name in alloc-test larson xmalloc cache-scratch; do
	  for t in 1 4 8 16; do
	    cpus=$(FIRST_CPU)-$$(( $(FIRST_CPU) + t - 1 ))
	    for peer in c rust hirsel; do
	      taskset -c $$cpus target/$$peer $$name $$t check > target/check
	      grep -Eq '^[0-9]+$$' target/check
	      if [ "$$peer" = c ]; then cp target/check target/$$name-$$t; fi
	      cmp target/check target/$$name-$$t
	    done
	    read sum < target/check
	    echo "$$name $$t $$sum"
	  done
	done

bench: check
	@echo 'workload threads peer checksum ns peak_KiB Mops_s' > target/results.tmp
	for name in alloc-test larson xmalloc cache-scratch; do
	  ops=1048576
	  if [ $$name = cache-scratch ]; then ops=16384; fi
	  for t in 1 4 8 16; do
	    cpus=$(FIRST_CPU)-$$(( $(FIRST_CPU) + t - 1 ))
	    read expected < target/$$name-$$t
	    for peer in c rust hirsel rust hirsel c hirsel c rust; do
	      taskset -c $$cpus /usr/bin/time -f %M -o target/rss target/$$peer $$name $$t > target/out
	      read sum ns < target/out
	      test "$$sum" = "$$expected"
	      read rss < target/rss
	      rate=$$(awk "BEGIN {printf \"%.6f\", $$t * $$ops * 1000 / $$ns}")
	      echo "$$name $$t $$peer $$sum $$ns $$rss $$rate" >> target/results.tmp
	    done
	  done
	done
	mv target/results.tmp target/results.txt
